"""Exit transaction for the Mutu prototype (v034 launch decision).

Exit with notice, bond back, cooldown. A registered system signs
one exit transaction as notice. Notice in block H takes effect
at H plus two windows: registry entry leaves at effect block
start, bond escrow releases to spendable balance at effect,
earnings forfeit is zero, and queue place drops at notice.
Cooldown runs two windows past effect. Rejoin registration
during cooldown rejects; rejoin after cooldown restarts the
full activation path under standard rules.

Exit moves no funds at notice and carries fee 0. Bond release
is a consensus state transition at effect height, never a
transfer inside the notice transaction, so notice plus bond
spend in one block cannot pull the bond early.

One key, one address, same as registration: address must equal
the address derived from identity_pub, and the identity
signature covers the full exit content except the signature
field. A registry entry carrying an identity_pub must match it.
Exit of another system therefore fails validation.

An optional exit_nonce distinguishes a later exit after rejoin
from the first notice, whose txid stays in seen history forever.
Without a nonce, exit content is deterministic and replay
rejects on txid. With a nonce, txid and signature cover the
nonce. First-exit transactions carry no nonce field.

Exit requires an enabled activation config. Legacy chains
without activation reject exit transactions outright, so legacy
behavior stands unchanged.
"""

import hashlib

from .block import canonical_json
from .signing import (
    PUB_HEX_LEN,
    SIG_HEX_LEN,
    address_of_pub,
    is_valid_address,
    sign_message,
    verify_signature,
)

EXIT_FIELDS = frozenset(
    {"type", "version", "txid", "address", "identity_pub", "fee",
     "signature"}
)
EXIT_FIELDS_WITH_NONCE = EXIT_FIELDS | {"exit_nonce"}
MAX_EXIT_BYTES = 16384
MAX_EXIT_NONCE_LEN = 64

_HEX64 = set("0123456789abcdef")


def is_exit_tx(tx):
    """True for an exit notice transaction."""
    return isinstance(tx, dict) and tx.get("type") == "exit"


def _is_hex(value, length):
    return (
        isinstance(value, str)
        and len(value) == length
        and all(ch in _HEX64 for ch in value)
    )


def _is_address(value):
    return is_valid_address(value)


def compute_exit_txid(address, identity_pub, exit_nonce=None):
    """Deterministic exit id over content, not signatures."""
    content = {
        "address": address,
        "domain": "mutu-exit-v2",
        "version": 2,
        "identity_pub": identity_pub,
        "type": "exit",
    }
    if exit_nonce is not None:
        content["exit_nonce"] = exit_nonce
    return hashlib.sha256(canonical_json(content).encode()).hexdigest()


def exit_signing_message(tx):
    """Canonical bytes an exit signature covers.

    Full transaction content except the signature field, txid
    included, so fee, address, identity, and nonce all sit under
    the signature.
    """
    content = {k: v for k, v in tx.items() if k != "signature"}
    return canonical_json(content).encode()


def build_exit_tx(priv_bytes, identity_pub, exit_nonce=None):
    """Build and sign one exit notice transaction.

    priv_bytes stays with the caller. The transaction carries
    the derived address, the identity public key, fee zero, and
    the identity signature. Nothing else, apart from an optional
    exit_nonce for a later exit after rejoin.
    """
    address = address_of_pub(identity_pub)
    tx = {
        "type": "exit",
        "version": 2,
        "txid": compute_exit_txid(address, identity_pub, exit_nonce),
        "address": address,
        "identity_pub": identity_pub,
        "fee": 0.0,
    }
    if exit_nonce is not None:
        tx["exit_nonce"] = exit_nonce
    tx["signature"] = sign_message(priv_bytes, exit_signing_message(tx))
    return tx


def validate_exit_tx(tx, registry, activation, seen_txids, config):
    """Exit notice checks against parent registry and activation.

    Registry and activation describe parent state, with due-exit
    transitions for the current block already applied to
    activation by the caller, so a second notice in the effect
    block rejects as already exited. Strict field set: any extra
    field rejects. Notice rejects when activation stands
    disabled, when the address holds no registry entry, when a
    notice already stands, and after exit effect. Waiting and
    activated systems both exit under the same notice rule.
    Malformed input rejects with a reason and never raises.
    """
    if config is None or not getattr(config, "enabled", False):
        return False, "exit requires activation"
    if not isinstance(tx, dict):
        return False, "exit not an object"
    try:
        size = len(canonical_json(tx).encode())
    except (TypeError, ValueError, RecursionError):
        return False, "exit not serializable"
    if size > MAX_EXIT_BYTES:
        return False, "exit over size cap"
    if set(tx) not in (EXIT_FIELDS, EXIT_FIELDS_WITH_NONCE):
        return False, "bad exit field set"
    if tx.get("type") != "exit" or tx.get("version") != 2:
        return False, "bad exit type"
    txid = tx["txid"]
    address = tx["address"]
    identity_pub = tx["identity_pub"]
    fee = tx["fee"]
    signature = tx["signature"]
    exit_nonce = tx.get("exit_nonce")
    if exit_nonce is not None and not (
        isinstance(exit_nonce, str)
        and 1 <= len(exit_nonce) <= MAX_EXIT_NONCE_LEN
    ):
        return False, "bad exit nonce"
    if not _is_hex(txid, 64):
        return False, "bad exit txid"
    if txid in seen_txids:
        return False, "replayed txid"
    if not _is_address(address):
        return False, "bad exit address"
    if not _is_hex(identity_pub, PUB_HEX_LEN):
        return False, "bad identity public key"
    if address_of_pub(identity_pub) != address:
        return False, "exit address does not match identity key"
    if isinstance(fee, bool) or not isinstance(fee, (int, float)) or fee != 0.0:
        return False, "exit fee must be zero"
    if compute_exit_txid(address, identity_pub, exit_nonce) != txid:
        return False, "exit txid mismatch"
    if not _is_hex(signature, SIG_HEX_LEN):
        return False, "bad exit signature"
    if not verify_signature(
        identity_pub, exit_signing_message(tx), signature
    ):
        return False, "bad exit signature"
    entry = None
    for candidate in registry or []:
        if isinstance(candidate, dict) and candidate.get("address") == address:
            entry = candidate
            break
    if entry is None:
        return False, "exit address not registered"
    if entry.get("identity_pub") not in (None, identity_pub):
        return False, "exit identity does not match registry"
    record = (activation or {}).get(address)
    if record is not None:
        if record.get("exited"):
            return False, "system already exited"
        if record.get("exit_notice_height") is not None:
            return False, "exit notice already standing"
    return True, ""
