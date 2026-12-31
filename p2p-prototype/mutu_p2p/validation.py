"""Block, payout, and transaction validation.

Payout math mirrors the testnet window logic, settled per block instead of
per window (prototype simplification). Folded payouts (v018): after 2%
commons, remainder 49% producer (+fees) / 51% work, no dividend, no sqrt
tilt, no pay threshold. Delegated work is full pro-rata.
The registry starts from the genesis list and grows through registration
transactions recorded in blocks. Each block validates payouts against its
effective registry: the prior registry plus that block registrations.
Attestation is deferred to a possible future upgrade and is not a
launch requirement. Registration records may carry attested status
as deferred scaffolding, and the flag grants no mining, payout,
work-counting, or activation advantage. With an enabled activation
config, payout
gating follows the activation module: producer payouts require
activation, pre-activation work earnings escrow toward the bond,
and the activation queue gates new activations. Exit follows
the same module (v034 launch decision): notice drops queue
place, effect removes the registry entry before payouts and
releases bond escrow to spendable balance, cooldown gates
rejoin registration, and commons outputs stay locked under
every state. Block state preparation lives in one function,
prepare_block_state, shared by block validation, chain replay,
and template building, so effective registry, queue outcome,
and bond releases can never diverge between paths. No dividend slice. Uptime is
assumed 1.0, so credited work is min(device_th, cap); the testnet
models uptime 0.85-0.99.
"""

import math
import time

from .block import (
    GENESIS_BLOCK,
    canonical_json,
    hash_header,
    hash_list,
    header_meets_target,
)
from .difficulty import (
    config_or_default,
    difficulty_on,
    median_time_past,
    required_bits,
)
from .params import (
    CLAIM_TOL,
    COMMONS_FRAC,
    DIV_FRAC,
    MAX_BLOCK_BYTES,
    MAX_FUTURE_SEC,
    MAX_REGISTRATIONS_PER_BLOCK,
    MIN_FEE,
    PRODUCER_FRAC,
    PROTOCOL_VERSION,
    TARGET_BITS,
    TOL,
    WORK_FRAC,
    cap_of_height,
    subsidy_of_height,
)
from .activation import (
    apply_due_exits,
    apply_exit_notices,
    ensure_records,
    process_queue,
    split_work_earnings,
)
from .exit_tx import is_exit_tx, validate_exit_tx


def is_utxo_tx(tx):
    """True for UTXO-format transactions (v018), not legacy transfers."""
    return (
        isinstance(tx, dict)
        and "inputs" in tx
        and "outputs" in tx
        and "version" in tx
        and tx.get("type") not in ("registration", "exit")
    )
from .daa import (
    TEST_ROOTS,
    compute_registration_txid,
    is_registration,
    verify_attestation,
)
from .registration import (
    MAX_DEVICE_TH,
    MAX_REJOIN_NONCE_LEN,
    MAX_SOFTWARE_REGISTRATION_BYTES,
    SOFTWARE_REGISTRATION_FIELDS,
    SOFTWARE_REGISTRATION_FIELDS_WITH_NONCE,
    compute_software_registration_txid,
    is_software_registration,
    software_registration_message,
)
from .signing import (
    PUB_HEX_LEN,
    SIG_HEX_LEN,
    TX_VERSION,
    address_of_pub,
    compute_txid,
    is_valid_address,
    tx_signing_message,
    verify_signature,
)


def _close(a, b, tol=TOL):
    return abs(a - b) <= tol


def _dict_close(got, want, tol=TOL):
    if set(got.keys()) != set(want.keys()):
        return False
    return all(_close(got[k], want[k], tol) for k in want)


def credited_work(device_th, cap):
    return min(device_th, cap)


def compute_payouts(subsidy, systems, producer, cap):
    """Compute the payout record for one block, folded (v018).

    systems: list of dicts with address, device_th, delegated.
    An attested flag may be present as deferred scaffolding and
    changes no payout.
    Returns (payouts dict, work_claims dict). Work is pro-rata to
    capped credited work, delegated work full pro-rata, no sqrt tilt,
    no dividend slice, no pay threshold.
    """
    claims = {}
    for s in systems:
        claims[s["address"]] = credited_work(s["device_th"], cap)
    net = subsidy * (1.0 - COMMONS_FRAC)
    commons = subsidy * COMMONS_FRAC
    producer_pay = {producer: net * PRODUCER_FRAC}
    total_claimed = sum(claims.values())
    work_pay = {}
    if total_claimed > 0:
        for addr, claim in claims.items():
            if claim > 0:
                work_pay[addr] = net * WORK_FRAC * claim / total_claimed
    payouts = {
        "commons": commons,
        "producer": producer_pay,
        "work": work_pay,
        "dividend": {},
    }
    return payouts, claims


HEADER_FIELDS = {
    "version",
    "height",
    "prev_hash",
    "timestamp",
    "tx_root",
    "payout_root",
    "producer",
    "nonce",
}
MAX_PRODUCER_LEN = 128
_HEX64 = set("0123456789abcdef")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_hex64(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in _HEX64 for ch in value)
    )


def _is_hex(value, length):
    return (
        isinstance(value, str)
        and len(value) == length
        and all(ch in _HEX64 for ch in value)
    )


def _finite_number(value, bound=1e15):
    """True for a finite int or float inside a sane magnitude.

    A huge JSON integer (10**400) previously raised OverflowError
    inside math.isfinite, crashing validation on peer input.
    Magnitude checks run on the integer itself, before any float
    conversion, so no peer number can raise here.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int):
        return -bound <= value <= bound
    return math.isfinite(value) and -bound <= value <= bound


def _is_address(value):
    return is_valid_address(value)


def header_structure_ok(header, difficulty_enabled=True):
    """Structural header checks. Never raises on peer input.

    Exact field set, exact types, bounded values. Difficulty
    mode (default since v034) requires the bits field on every
    non-genesis header; explicit legacy mode
    (difficulty_enabled=False) forbids the field, so a bits claim
    can never inflate legacy work accounting. Version must match
    the protocol version. Genesis carries no bits field and
    stays exempt in both modes; exact genesis equality checks
    separately.
    """
    if not isinstance(header, dict):
        return False, "header not an object"
    fields = set(header)
    expected = HEADER_FIELDS | ({"bits"} if difficulty_enabled else set())
    if fields != expected and header != GENESIS_BLOCK["header"]:
        return False, "header field set mismatch"
    if not _is_int(header.get("version")) or header["version"] != PROTOCOL_VERSION:
        return False, "bad header version"
    if not _is_int(header.get("height")) or not (0 <= header["height"] <= 2**31):
        return False, "bad header height"
    for field in ("prev_hash", "tx_root", "payout_root"):
        if not _is_hex64(header.get(field)):
            return False, "bad header %s" % field
    if not _is_int(header.get("timestamp")) or not (
        0 <= header["timestamp"] <= 253402300799
    ):
        return False, "bad header timestamp"
    producer = header.get("producer")
    if not isinstance(producer, str) or not (1 <= len(producer) <= MAX_PRODUCER_LEN):
        return False, "bad header producer"
    if not _is_int(header.get("nonce")) or not (0 <= header["nonce"] < 2**64):
        return False, "bad header nonce"
    if "bits" in header:
        if not _is_int(header["bits"]) or not (1 <= header["bits"] <= 256):
            return False, "bad header bits"
    return True, ""


def validate_header(header, prev_header, now=None, ancestors=None,
                    difficulty_config=None):
    """Header checks against ancestors. Genesis has no parent.

    A missing config (None) resolves to the default enabled
    config (v034): difficulty mode is the default everywhere.
    Difficulty mode: bits must equal required_bits over ancestors
    (genesis first, parent last), proof of work checks at that
    bits value, and timestamp must exceed median-time-past instead
    of the parent timestamp. Explicit legacy mode (disabled
    config): fixed TARGET_BITS proof of work, timestamp after
    parent, future limit MAX_FUTURE_SEC, no bits field.
    Structural checks run first in both modes, so malformed peer
    headers reject without raising.
    """
    if now is None:
        now = time.time()
    difficulty_config = config_or_default(difficulty_config)
    enabled = difficulty_on(difficulty_config)
    if header == GENESIS_BLOCK["header"]:
        return True, ""
    ok, reason = header_structure_ok(header, difficulty_enabled=enabled)
    if not ok:
        return False, reason
    if header["height"] == 0:
        return False, "genesis hash mismatch"
    if prev_header is None:
        return False, "missing parent header"
    if header["height"] != prev_header["height"] + 1:
        return False, "height does not follow parent"
    if header["prev_hash"] != hash_header(prev_header):
        return False, "prev_hash does not match parent"
    future_limit = difficulty_config.max_future_sec if enabled else MAX_FUTURE_SEC
    if header["timestamp"] > now + future_limit:
        return False, "timestamp too far in future"
    if enabled:
        if ancestors is None and header["height"] == 1:
            # Height 1 has exactly one ancestor, the parent, so a
            # direct validation call without an ancestor list
            # still checks median-time-past and required bits
            # exactly. Taller headers require the full list.
            ancestors = [prev_header]
        if ancestors is None or len(ancestors) != header["height"]:
            return False, "missing ancestor headers"
        if header["timestamp"] <= median_time_past(ancestors, difficulty_config):
            return False, "timestamp not after median time past"
        if header["bits"] != required_bits(ancestors, difficulty_config):
            return False, "bits does not match required difficulty"
        if not header_meets_target(header, header["bits"]):
            return False, "proof of work below target"
    else:
        if header["timestamp"] <= prev_header["timestamp"]:
            return False, "timestamp not after parent"
        if not header_meets_target(header, TARGET_BITS):
            return False, "proof of work below target"
    return True, ""


def _payouts_structure_ok(block):
    """Exact payout record shape. Never raises on peer input.

    Baseline holes (v030 probes): a payout record missing commons,
    carrying a string commons, or carrying a list producer raised
    KeyError, TypeError, and AttributeError inside block validation
    and chain adoption, and an extra payout key rode along inside
    an accepted block. Roots commit to the record, and proof of
    work at prototype difficulty is cheap, so a peer block reaches
    this code with any record shape at all.
    """
    payouts = block.get("payouts") if isinstance(block, dict) else None
    claims = block.get("work_claims") if isinstance(block, dict) else None
    if not isinstance(payouts, dict) or set(payouts) != {
        "commons", "producer", "work", "dividend"
    }:
        return False
    if not _finite_number(payouts["commons"]):
        return False
    for key in ("producer", "work", "dividend"):
        table = payouts[key]
        if not isinstance(table, dict):
            return False
        for addr, amt in table.items():
            if not isinstance(addr, str) or len(addr) > 128:
                return False
            if not _finite_number(amt):
                return False
    if not isinstance(claims, dict):
        return False
    for addr, claim in claims.items():
        if not isinstance(addr, str) or len(addr) > 128:
            return False
        if not _finite_number(claim):
            return False
    return True


def validate_payouts(block, systems):
    """Recompute the expected payout record and compare it to the block."""
    if not _payouts_structure_ok(block):
        return False, "malformed payout record"
    height = block["header"]["height"]
    subsidy = subsidy_of_height(height)
    cap = cap_of_height(height)
    producer = block["header"]["producer"]
    by_addr = {s["address"]: s for s in systems}
    if producer not in by_addr:
        return False, "producer not in registry"
    expected_payouts, expected_claims = compute_payouts(subsidy, systems, producer, cap)
    got = block["payouts"]
    if not _close(got["commons"], expected_payouts["commons"]):
        return False, "commons mismatch"
    for key in ("producer", "work", "dividend"):
        if not _dict_close(got[key], expected_payouts[key]):
            return False, "payout %s mismatch" % key
    if not _dict_close(block["work_claims"], expected_claims, CLAIM_TOL):
        return False, "work claim mismatch"
    for addr, claim in block["work_claims"].items():
        if claim > cap + CLAIM_TOL:
            return False, "work claim above cap"
    return True, ""


def compute_activation_payouts(subsidy, systems, activation_for_block, producer, cap):
    """Activation-gated payout record for one block, folded (v018).

    Producer pay goes to the producer only when activated; otherwise
    the producer share redirects into the work pool. Work pay is
    pro-rata to capped credited work, delegated full pro-rata, no
    dividend, no sqrt tilt, no pay threshold. Returned work pay is
    total work earnings before the escrow split: callers split
    pre-activation work earnings into escrowed and spendable parts
    through split_work_earnings.
    """
    claims = {}
    for s in systems:
        claims[s["address"]] = credited_work(s["device_th"], cap)
    net = subsidy * (1.0 - COMMONS_FRAC)
    commons = subsidy * COMMONS_FRAC
    producer_rec = activation_for_block.get(producer, {})
    producer_activated = bool(producer_rec.get("activated"))
    producer_pay = {producer: net * PRODUCER_FRAC} if producer_activated else {}
    producer_share = 0.0 if producer_activated else net * PRODUCER_FRAC
    total_claimed = sum(claims.values())
    work_pool = net * WORK_FRAC + producer_share
    work_pay = {}
    if total_claimed > 0:
        for addr, claim in claims.items():
            if claim > 0:
                work_pay[addr] = work_pool * claim / total_claimed
    payouts = {
        "commons": commons,
        "producer": producer_pay,
        "work": work_pay,
        "dividend": {},
    }
    return payouts, claims


def validate_payouts_activation(block, systems, activation_for_block):
    """Recompute activation-gated payouts and compare to the block."""
    if not _payouts_structure_ok(block):
        return False, "malformed payout record"
    height = block["header"]["height"]
    subsidy = subsidy_of_height(height)
    cap = cap_of_height(height)
    producer = block["header"]["producer"]
    by_addr = {s["address"]: s for s in systems}
    if producer not in by_addr:
        return False, "producer not in registry"
    expected_payouts, expected_claims = compute_activation_payouts(
        subsidy, systems, activation_for_block, producer, cap
    )
    got = block["payouts"]
    if not _close(got["commons"], expected_payouts["commons"]):
        return False, "commons mismatch"
    for key in ("producer", "work", "dividend"):
        if not _dict_close(got[key], expected_payouts[key]):
            return False, "payout %s mismatch" % key
    if not _dict_close(block["work_claims"], expected_claims, CLAIM_TOL):
        return False, "work claim mismatch"
    for addr, claim in block["work_claims"].items():
        if claim > cap + CLAIM_TOL:
            return False, "work claim above cap"
    return True, ""


LEGACY_TX_FIELDS = frozenset(
    {"version", "txid", "sender", "sender_pub", "recipient",
     "amount", "fee", "nonce", "signature"}
)


def validate_tx(tx, balances, seen_txids):
    """Transfer checks mirroring the testnet transfer guards, plus signature.

    Strict shape first (v030). Baseline probes raised on a non-object
    transaction, a missing nonce, a non-hex sender key, a huge
    integer amount, and an unhashable txid, and accepted a signed
    transaction carrying a 3 MB junk field or a 1 MB recipient.
    Exact field set, address format, hex key and signature, bounded
    nonce, and magnitude checks before float conversion close each
    hole. Amount, fee, balance, and signature rules stay unchanged.
    """
    if not isinstance(tx, dict):
        return False, "tx not an object"
    if set(tx) != LEGACY_TX_FIELDS:
        return False, "bad tx field set"
    if tx["version"] != TX_VERSION:
        return False, "unsupported tx version"
    amount = tx["amount"]
    fee = tx["fee"]
    sender = tx["sender"]
    recipient = tx["recipient"]
    txid = tx["txid"]
    sender_pub = tx["sender_pub"]
    signature = tx["signature"]
    nonce = tx["nonce"]
    if not _finite_number(amount) or not _finite_number(fee):
        return False, "non-finite amount or fee"
    if amount <= 0 or fee < MIN_FEE:
        return False, "amount or fee below minimum"
    if not _is_address(sender) or not _is_address(recipient):
        return False, "bad address type"
    if sender == recipient:
        return False, "self-send"
    if not _is_hex64(txid):
        return False, "bad txid"
    if txid in seen_txids:
        return False, "replayed txid"
    if not _is_hex(sender_pub, PUB_HEX_LEN):
        return False, "bad sender key"
    if not _is_hex(signature, SIG_HEX_LEN):
        return False, "bad signature"
    if not isinstance(nonce, str) or not (1 <= len(nonce) <= 64):
        return False, "bad nonce"
    if address_of_pub(sender_pub) != sender:
        return False, "sender key does not match sender address"
    if compute_txid(sender, recipient, amount, fee, nonce) != txid:
        return False, "txid mismatch"
    if not verify_signature(sender_pub, tx_signing_message(tx), signature):
        return False, "bad signature"
    if balances.get(sender, 0.0) < amount + fee:
        return False, "insufficient balance"
    return True, ""


def _exit_context_reason(address, identity_pub, activation, height,
                         pending_exits=None):
    """Cooldown and standing-notice gate for one registration.

    Returns a rejection reason, or empty string when registration
    may proceed. A standing exit notice for the same address or
    identity blocks registration, including a registration in
    the same block as the notice, which arrives through
    pending_exits. An exited record blocks registration while
    height stands below cooldown end, matched by address or by
    identity key recorded at notice, so identity reuse under a
    fresh payout address cannot dodge cooldown. Without
    activation context the gate stays open and legacy behavior
    stands unchanged.
    """
    for pending_addr, pending_identity in pending_exits or ():
        if pending_addr == address or (
            pending_identity and pending_identity == identity_pub
        ):
            return "exit notice standing: registration invalid"
    if activation is None or height is None:
        return ""
    for rec_addr, rec in activation.items():
        if rec_addr != address and rec.get("identity_pub") != identity_pub:
            continue
        if rec.get("exit_notice_height") is not None and not rec.get(
            "exited"
        ):
            return "exit notice standing: registration invalid"
        if rec.get("exited"):
            cooldown_until = rec.get("cooldown_until_height") or 0
            if height < cooldown_until:
                return (
                    "exit cooldown until height %d" % cooldown_until
                )
    return ""


def validate_software_registration(
    tx, registry, seen_txids, activation=None, height=None,
    activation_config=None, pending_exits=None,
):
    """Software-identity registration checks (v025 launch path).

    Strict field set: any extra field rejects, so a registration
    cannot claim activated status, attested status, a posted bond,
    escrow, or work history. The one optional field is
    rejoin_nonce, covered by txid and signature when present, for
    rejoin after exit cooldown. Payout address must derive from
    the identity public key, and the identity signature must
    cover the registration content. An address or identity
    already in the registry rejects. Exit context, when supplied,
    rejects registration under a standing notice or inside exit
    cooldown. No attestation field exists on this path.
    """
    if not isinstance(tx, dict):
        return False, "registration not an object"
    try:
        size = len(canonical_json(tx).encode())
    except (TypeError, ValueError, RecursionError):
        return False, "registration not serializable"
    if size > MAX_SOFTWARE_REGISTRATION_BYTES:
        return False, "registration over size cap"
    if set(tx) not in (
        SOFTWARE_REGISTRATION_FIELDS,
        SOFTWARE_REGISTRATION_FIELDS_WITH_NONCE,
    ):
        extra = sorted(
            set(tx) - SOFTWARE_REGISTRATION_FIELDS_WITH_NONCE
        )
        if extra:
            return False, "registration unexpected field %s" % extra[0]
        return False, "registration field set mismatch"
    if tx.get("version") != 2:
        return False, "unsupported registration version"
    rejoin_nonce = tx.get("rejoin_nonce")
    if rejoin_nonce is not None and not (
        isinstance(rejoin_nonce, str)
        and 1 <= len(rejoin_nonce) <= MAX_REJOIN_NONCE_LEN
    ):
        return False, "bad rejoin nonce"
    try:
        identity_pub = tx["identity_pub"]
        payout_address = tx["payout_address"]
        device_th = tx["device_th"]
        fee = tx["fee"]
        identity_sig = tx["identity_sig"]
        txid = tx["txid"]
    except KeyError as exc:
        return False, "registration missing field %s" % exc
    if not _is_hex64(txid):
        return False, "bad registration txid"
    if txid in seen_txids:
        return False, "replayed txid"
    if not _is_hex(identity_pub, PUB_HEX_LEN):
        return False, "bad identity public key"
    if not _is_address(payout_address):
        return False, "bad payout address"
    if address_of_pub(identity_pub) != payout_address:
        return False, "payout address does not match identity key"
    if not _finite_number(device_th, MAX_DEVICE_TH) or device_th <= 0:
        return False, "device_th out of range"
    if isinstance(fee, bool) or not isinstance(fee, (int, float)) or fee != 0.0:
        return False, "registration fee must be zero"
    if (
        compute_software_registration_txid(
            identity_pub, payout_address, device_th, rejoin_nonce
        )
        != txid
    ):
        return False, "registration txid mismatch"
    if not _is_hex(identity_sig, SIG_HEX_LEN):
        return False, "bad identity signature"
    if not verify_signature(
        identity_pub,
        software_registration_message(
            identity_pub, payout_address, device_th, rejoin_nonce
        ),
        identity_sig,
    ):
        return False, "bad identity signature"
    reason = _exit_context_reason(
        payout_address, identity_pub, activation, height, pending_exits
    )
    if reason:
        return False, reason
    for s in registry:
        if s["address"] == payout_address:
            return False, "address already registered"
        if s.get("identity_pub") == identity_pub:
            return False, "identity already registered"
    return True, ""


def validate_registration(
    tx, registry, seen_nullifiers, seen_txids, roots,
    activation=None, height=None, activation_config=None,
    pending_exits=None,
):
    """Registration checks, dispatching on registration kind.

    kind "software" takes the v025 launch path: software identity
    only, no attestation. A registration with no kind takes the
    deferred-attestation scaffolding path below. An unknown kind
    rejects. Both paths enter the same registry under the same
    activation rules, and neither grants an advantage.
    """
    if isinstance(tx, dict) and "kind" in tx:
        if is_software_registration(tx):
            return validate_software_registration(
                tx, registry, seen_txids,
                activation=activation, height=height,
                activation_config=activation_config,
                pending_exits=pending_exits,
            )
        return False, "unknown registration kind"
    return _validate_daa_registration(
        tx, registry, seen_nullifiers, seen_txids, roots,
        activation=activation, height=height,
        pending_exits=pending_exits,
    )


def _validate_daa_registration(
    tx, registry, seen_nullifiers, seen_txids, roots,
    activation=None, height=None, pending_exits=None,
):
    """Deferred-attestation registration checks.

    Attestation is not a launch requirement. This path remains as
    clearly labelled future-upgrade scaffolding: a registration
    carrying an attestation still verifies that attestation, and
    the resulting flag grants no launch-path advantage. Registry
    entries carry an optional identity_pub once registered through
    this path. A payout address already listed as attested rejects
    a second registration through this path. An entry without
    attested status accepts one registration as an upgrade. An
    identity public key already listed under a different payout
    address is rejected.
    """
    # Strict shape (v030): exact fields, hex keys and signatures,
    # bounded device rate, size cap. Baseline accepted extra junk
    # fields of any size and raised OverflowError on a huge integer
    # device rate. Attestation rules stay unchanged.
    if not isinstance(tx, dict) or set(tx) != {
        "type", "txid", "identity_pub", "root_id", "nullifier",
        "group_sig", "identity_sig", "payout_address", "device_th",
        "fee",
    }:
        return False, "bad registration field set"
    try:
        if len(canonical_json(tx).encode()) > 32768:
            return False, "registration over size cap"
    except (TypeError, ValueError, RecursionError):
        return False, "registration not serializable"
    identity_pub = tx["identity_pub"]
    root_id = tx["root_id"]
    nullifier = tx["nullifier"]
    group_sig = tx["group_sig"]
    identity_sig = tx["identity_sig"]
    payout_address = tx["payout_address"]
    device_th = tx["device_th"]
    txid = tx["txid"]
    if not _is_hex64(txid):
        return False, "bad registration txid"
    if txid in seen_txids:
        return False, "replayed txid"
    if not _is_hex(identity_pub, PUB_HEX_LEN) or not _is_hex(nullifier, 64):
        return False, "bad registration key material"
    if not _is_hex(group_sig, SIG_HEX_LEN) or not _is_hex(
            identity_sig, SIG_HEX_LEN):
        return False, "bad registration signature"
    if not isinstance(root_id, str) or not (1 <= len(root_id) <= 64):
        return False, "bad root id"
    if isinstance(tx["fee"], bool) or tx["fee"] != 0.0:
        return False, "registration fee must be zero"
    if not _is_address(payout_address):
        return False, "bad payout address"
    if not _finite_number(device_th, MAX_DEVICE_TH) or device_th <= 0:
        return False, "device_th not positive"
    if (
        compute_registration_txid(
            identity_pub, root_id, nullifier, payout_address, device_th
        )
        != txid
    ):
        return False, "registration txid mismatch"
    ok, reason = verify_attestation(
        {
            "identity_pub": identity_pub,
            "root_id": root_id,
            "nullifier": nullifier,
            "group_sig": group_sig,
            "identity_sig": identity_sig,
        },
        roots,
    )
    if not ok:
        return False, reason
    if nullifier in seen_nullifiers:
        return False, "duplicate nullifier"
    reason = _exit_context_reason(
        payout_address, identity_pub, activation, height, pending_exits
    )
    if reason:
        return False, reason
    by_addr = {s["address"]: s for s in registry}
    for s in registry:
        if s.get("identity_pub") == identity_pub and s["address"] != payout_address:
            return False, "identity already registered"
    existing = by_addr.get(payout_address)
    if existing is not None and existing.get("attested"):
        return False, "address already registered"
    return True, ""


def resolve_registrations(
    prev_registry, prev_nullifiers, prev_seen_txids, txs, roots,
    activation=None, height=None, activation_config=None,
):
    """Validate a block registration set and build the effective registry.

    Returns (effective_registry, new_nullifiers, ok, reason). The
    effective registry is the prior registry plus this block
    registrations. Software-identity registrations append fresh
    pre-activation entries with attested status false and no
    nullifier. Deferred-attestation registrations append fresh
    entries, or upgrade existing entries to attested with the
    identity key and device rate. The upgrade changes no
    launch-path treatment. Sets
    evolve within the block, so intra-block duplicates (nullifier,
    identity, address) are rejected just like cross-block
    duplicates. Registration cap (v034 launch decision): more
    than MAX_REGISTRATIONS_PER_BLOCK registration transactions
    in one block rejects the whole set, so block validation and
    replay enforce the cap as consensus. The count check runs
    before per-registration validation, bounding work on a
    flood block.

    Exit context (v034 launch decision): activation and height
    describe the block under validation, with due-exit
    transitions already applied by the caller. Registration
    under a standing exit notice or inside exit cooldown
    rejects. Exit notices inside the same transaction set count
    as standing, so registration in the same block as an exit
    notice for the same address or identity rejects regardless
    of transaction order. Exit txids join the seen set, so a
    registration reusing an exit txid rejects as replay.
    """
    registration_count = sum(1 for tx in txs if is_registration(tx))
    if registration_count > MAX_REGISTRATIONS_PER_BLOCK:
        return (
            prev_registry,
            prev_nullifiers,
            False,
            "too many registrations in block: %d over cap %d"
            % (registration_count, MAX_REGISTRATIONS_PER_BLOCK),
        )
    registry = [dict(s) for s in prev_registry]
    nullifiers = set(prev_nullifiers)
    seen = set(prev_seen_txids)
    pending_exits = []
    for tx in txs:
        if is_exit_tx(tx):
            if isinstance(tx.get("txid"), str):
                seen.add(tx["txid"])
            pending_exits.append(
                (tx.get("address"), tx.get("identity_pub"))
            )
    for tx in txs:
        if not is_registration(tx):
            continue
        ok, reason = validate_registration(
            tx, registry, nullifiers, seen, roots,
            activation=activation, height=height,
            activation_config=activation_config,
            pending_exits=pending_exits,
        )
        if not ok:
            return prev_registry, prev_nullifiers, False, reason
        if is_software_registration(tx):
            registry.append(
                {
                    "address": tx["payout_address"],
                    "device_th": tx["device_th"],
                    "attested": False,
                    "delegated": False,
                    "identity_pub": tx["identity_pub"],
                }
            )
            seen.add(tx["txid"])
            continue
        existing = None
        for s in registry:
            if s["address"] == tx["payout_address"]:
                existing = s
                break
        if existing is not None:
            existing["attested"] = True
            existing["identity_pub"] = tx["identity_pub"]
            existing["device_th"] = tx["device_th"]
        else:
            registry.append(
                {
                    "address": tx["payout_address"],
                    "device_th": tx["device_th"],
                    "attested": True,
                    "delegated": False,
                    "identity_pub": tx["identity_pub"],
                }
            )
        nullifiers.add(tx["nullifier"])
        seen.add(tx["txid"])
    return registry, nullifiers, True, ""


def prepare_block_state(
    prev_registry, prev_activation, txs, height, activation_config,
    seen_txids, seen_nullifiers, roots,
):
    """Consensus state for one block under an enabled activation config.

    Returns (state, ok, reason). State keys: effective_registry,
    activation_for_block, bond_releases, due_exits, exit_notices,
    nullifiers. One preparation path serves block validation,
    chain replay, and template building, so every path computes
    the same effective registry, queue outcome, and releases.

    Order inside the block: due exits transition first, at block
    start, removing registry entries and releasing escrow in
    full with zero forfeit. Exit notices validate against the
    parent registry and post-transition activation, so a notice
    in the effect block rejects as already exited, a second
    notice rejects, and same-block duplicates reject. Notices
    apply before queue processing, so queue place drops in the
    notice block itself. Registrations resolve against the
    post-exit registry with cooldown context, so rejoin inside
    cooldown and registration beside a same-block notice both
    reject. Queue processing runs last over the effective
    registry. Payouts, escrow splits, and work tracking read
    activation_for_block from the returned state.
    """
    ensured = ensure_records(prev_activation or {}, prev_registry)
    activation, bond_releases = apply_due_exits(ensured, height)
    due_exits = sorted(bond_releases)
    base_registry = [
        dict(entry)
        for entry in prev_registry
        if entry["address"] not in bond_releases
    ]
    exit_txs = [tx for tx in txs if is_exit_tx(tx)]
    registration_txids = {
        tx["txid"]
        for tx in txs
        if is_registration(tx) and isinstance(tx.get("txid"), str)
    }
    seen = set(seen_txids) | registration_txids
    notices = []
    notice_addrs = set()
    for tx in exit_txs:
        ok, reason = validate_exit_tx(
            tx, prev_registry, activation, seen, activation_config
        )
        if not ok:
            return None, False, reason
        if tx["address"] in notice_addrs:
            return None, False, "duplicate exit notice in block"
        notice_addrs.add(tx["address"])
        seen.add(tx["txid"])
        notices.append((tx["address"], tx["identity_pub"]))
    if notices:
        activation = apply_exit_notices(
            activation, notices, height, activation_config
        )
    effective_registry, nullifiers, ok, reason = resolve_registrations(
        base_registry,
        seen_nullifiers,
        seen_txids,
        txs,
        roots,
        activation=activation,
        height=height,
        activation_config=activation_config,
    )
    if not ok:
        return None, False, reason
    ensured = ensure_records(activation, effective_registry)
    activation_for_block = process_queue(
        ensured, effective_registry, height, activation_config
    )
    state = {
        "effective_registry": effective_registry,
        "activation_for_block": activation_for_block,
        "bond_releases": bond_releases,
        "due_exits": due_exits,
        "exit_notices": sorted(notice_addrs),
        "nullifiers": nullifiers,
    }
    return state, True, ""


def block_size_ok(block):
    try:
        return len(canonical_json(block).encode()) <= MAX_BLOCK_BYTES
    except (TypeError, ValueError, RecursionError):
        return False


def validate_block(
    block,
    prev_block,
    systems,
    balances,
    seen_txids,
    seen_nullifiers=None,
    roots=None,
    now=None,
    activation=None,
    activation_config=None,
    utxo_set=None,
    ancestors=None,
    difficulty_config=None,
):
    """Full block validation against a parent block and a balance state.

    Balances, seen_txids, and seen_nullifiers describe the state at the
    parent. Payouts validate against the effective registry: the parent
    registry plus this block registrations, so a miner may register
    itself in the block it produces. The block is valid only if header,
    payouts, registrations, and every transfer check out, and the
    resulting state conserves issuance. Registrations move no funds.
    When activation and an enabled activation config are given,
    payouts validate through activation gating, and the simulation
    counts only the spendable part of pre-activation work earnings:
    escrowed amounts never enter spendable balances. Exit state
    prepares through prepare_block_state: due-exit registry
    removal lands before payouts, bond escrow releases into the
    simulation at block start so a released-bond spend validates
    in the effect block and never before, exit notices validate
    against parent state, and rejoin registration gates on
    cooldown. Coin-record simulation converts due-exit bond and
    escrow locks to spendable and counts exited addresses as
    unlocked; commons locks reject under every state. Without
    activation arguments, legacy behavior applies exactly and
    exit transactions reject.
    """
    if seen_nullifiers is None:
        seen_nullifiers = set()
    if roots is None:
        roots = TEST_ROOTS
    activation_on = (
        activation is not None
        and activation_config is not None
        and getattr(activation_config, "enabled", False)
    )
    if (
        not isinstance(block, dict)
        or set(block) != {"header", "txs", "payouts", "work_claims"}
        or not isinstance(block.get("header"), dict)
        or not isinstance(block.get("txs"), list)
        or not isinstance(block.get("payouts"), dict)
        or not isinstance(block.get("work_claims"), dict)
    ):
        return False, "malformed block"
    if not block_size_ok(block):
        return False, "block over size cap"
    prev_header = prev_block["header"] if prev_block is not None else None
    ok, reason = validate_header(
        block["header"], prev_header, now=now,
        ancestors=ancestors, difficulty_config=difficulty_config,
    )
    if not ok:
        return False, reason
    if block["header"]["tx_root"] != hash_list(block["txs"]):
        return False, "tx_root mismatch"
    if block["header"]["payout_root"] != hash_list([block["payouts"]]):
        return False, "payout_root mismatch"
    height = block["header"]["height"]
    bond_releases = {}
    activation_for_block = None
    if activation_on:
        state, ok, reason = prepare_block_state(
            systems,
            activation,
            block["txs"],
            height,
            activation_config,
            seen_txids,
            seen_nullifiers,
            roots,
        )
        if not ok:
            return False, reason
        effective_systems = state["effective_registry"]
        activation_for_block = state["activation_for_block"]
        bond_releases = state["bond_releases"]
        ok, reason = validate_payouts_activation(
            block, effective_systems, activation_for_block
        )
        if not ok:
            return False, reason
    else:
        if any(is_exit_tx(tx) for tx in block["txs"]):
            return False, "exit requires activation"
        effective_systems, _nullifiers, ok, reason = resolve_registrations(
            systems, seen_nullifiers, seen_txids, block["txs"], roots
        )
        if not ok:
            return False, reason
        ok, reason = validate_payouts(block, effective_systems)
        if not ok:
            return False, reason
    # Simulate application: bond releases at block start, then
    # payouts, then transactions in order. Release-first ordering
    # makes a released-bond spend valid in the effect block while
    # escrow stays unspendable in every earlier block, notice
    # block included.
    sim_balances = dict(balances)
    for addr, amt in bond_releases.items():
        sim_balances[addr] = sim_balances.get(addr, 0.0) + amt
    sim_seen = set(seen_txids)
    payouts = block["payouts"]
    # UTXO rule (v018): fees go to the block producer, not a fee-sink.
    # Legacy transfer fees follow the same rule in simulation.
    for addr, amt in payouts["producer"].items():
        sim_balances[addr] = sim_balances.get(addr, 0.0) + amt
    if activation_on:
        balance_adds, _escrow_adds = split_work_earnings(
            payouts["work"], effective_systems, activation_for_block, activation_config
        )
        for addr, amt in balance_adds.items():
            sim_balances[addr] = sim_balances.get(addr, 0.0) + amt
    else:
        for addr, amt in payouts["work"].items():
            sim_balances[addr] = sim_balances.get(addr, 0.0) + amt
    for addr, amt in payouts["dividend"].items():
        sim_balances[addr] = sim_balances.get(addr, 0.0) + amt
    sim_utxo = None
    sim_spent = set()
    if utxo_set is not None:
        from .utxo import (
            LOCK_BOND as _LOCK_BOND,
            LOCK_ESCROW as _LOCK_ESCROW,
            LOCK_SPENDABLE as _LOCK_SPENDABLE,
            UTXOSet as _UTXOSet,
            validate_utxo_tx as _validate_utxo,
        )
        sim_utxo = _UTXOSet()
        # Deep-enough copy: lock conversion at exit effect must
        # never mutate the caller coin set during validation.
        sim_utxo.outputs = {
            key: dict(out) for key, out in utxo_set.outputs.items()
        }
        if bond_releases:
            for out in sim_utxo.outputs.values():
                if out.get("address") in bond_releases and out.get(
                    "lock"
                ) in (_LOCK_BOND, _LOCK_ESCROW):
                    out["lock"] = _LOCK_SPENDABLE
    for tx in block["txs"]:
        if not isinstance(tx, dict) or not isinstance(tx.get("txid"), str):
            return False, "malformed tx"
        if is_registration(tx) or is_exit_tx(tx):
            # Registration and exit validity settled in state
            # preparation; both move no funds inside the block.
            if tx["txid"] in sim_seen:
                return False, "replayed txid"
            sim_seen.add(tx["txid"])
            continue
        if is_utxo_tx(tx):
            if tx.get("txid") in sim_seen:
                return False, "utxo tx replayed txid"
            if sim_utxo is None:
                # No UTXO set supplied: chain replay validates UTXO
                # transactions separately against its own UTXO set.
                sim_seen.add(tx["txid"])
                continue
            _activated = set()
            if activation_on:
                # Exited addresses count as unlocked: escrow
                # records convert at effect, and settlement
                # records for prior work land spendable after
                # exit. Commons records reject regardless.
                _activated = {
                    a
                    for a, r in activation_for_block.items()
                    if r.get("activated") or r.get("exited")
                }
            else:
                _activated = None
                # No activation config: escrow locks do not apply.
                # validate_utxo_tx treats None as empty; use all addrs.
                _activated = {o["address"] for o in sim_utxo.outputs.values()}
            ok, reason, _fee = _validate_utxo(
                tx, sim_utxo, block["header"]["height"], sim_spent, _activated)
            if not ok:
                return False, "utxo tx %s: %s" % (tx.get("txid", "?")[:12], reason)
            for inp in tx["inputs"]:
                sim_spent.add((inp["txid"], int(inp["vout"])))
                sim_utxo.spend((inp["txid"], int(inp["vout"])))
            for vout, out in enumerate(tx["outputs"]):
                sim_utxo.add(tx["txid"], vout, {
                    "amount": int(out["amount"]), "address": out["address"],
                    "lock": out.get("lock", "spendable"), "maturity_height": 0})
            sim_seen.add(tx["txid"])
            continue
        ok, reason = validate_tx(tx, sim_balances, sim_seen)
        if not ok:
            return False, "tx %s: %s" % (tx.get("txid", "?")[:12], reason)
        sim_balances[tx["sender"]] -= tx["amount"] + tx["fee"]
        sim_balances[tx["recipient"]] = sim_balances.get(tx["recipient"], 0.0) + tx["amount"]
        sim_balances[block["header"]["producer"]] = sim_balances.get(block["header"]["producer"], 0.0) + tx["fee"]
        sim_seen.add(tx["txid"])
    return True, ""
