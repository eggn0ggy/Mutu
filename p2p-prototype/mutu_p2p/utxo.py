"""UTXO layer for the Mutu P2P prototype (v018).

Canonical money model, in integer units only. No floats in consensus.
1 mutu = 100,000,000 units. Amounts in this module are ints.

Pinned structure (proof plan steps 1-2, Oct 31, 2026):
- Payouts folded: after 2% commons off the top, remainder 49% producer
  (+fees) / 51% work. Totals: commons 2%, producer 48.02%, work 49.98%.
  Never 49+51+2=102.
- Work: pro-rata to capped credited work in the window. No sqrt tilt,
  no pay threshold, delegated work full pro-rata.
- Window: prototype window blocks from params (40). Mainnet window is
  28 days = 4,032 blocks at 10 minutes; the prototype uses one window
  as the settlement delay, same rule scaled, so settlement and
  maturity can actually be tested. MATURITY_BLOCKS_MAINNET = 4032 is
  the mainnet value; SETTLEMENT_DELAY_BLOCKS is the prototype value.
- Per-block coinbase: commons, then producer (+fees), both locked
  until window_end + settlement delay. No work outputs in normal
  blocks; work is window-aggregated.
- Settlement block (first block at height >= window_end + delay):
  carries work outputs for window W, spendable immediately at that
  height. Settlement delay and maturity are the same delay, not
  stacked.
- Dust: 1,000 units. A work share below dust is carried forward in a
  deterministic per-system pending balance, never forfeited, never
  folded into producer.
- Fees: rate-based, floor 1 unit/vB. Flat 0.05 is not a fee rule.
  Fee = sum(inputs) - sum(outputs), paid to the block producer.
- Mempool policy: FIRST_SEEN. No RBF. A transaction spending an
  outpoint already pooled is rejected. A 0-confirmation spend is not
  settlement-final until confirmed; first-seen only stops replacement,
  it does not make 0-conf safe for settlement.
- Lightning: format-preserving only. This module keeps Bitcoin tx
  format/semantics (version, sequence, locktime) so a later fork can
  add SegWit + P2WSH + BIP 65/68/112/113. Reserved opaque bytes alone
  do not count as Lightning hooks, and Lightning is not enabled here.
- Script: pay-to-address only. No multisig, no arbitrary opcodes,
  no covenants, no smart contracts, no privacy (no ring signatures,
  no hidden amounts).
- Block size: 2 MB serialized bytes. No binding per-block tx-count
  consensus cap; a count ceiling, if used, is a non-binding safety
  ceiling only, so size, not count, decides throughput.
"""

import hashlib
import math
import re

from .block import canonical_json
from .params import WINDOW_BLOCKS
from .signing import (
    COMMONS_ADDRESS,
    PUB_HEX_LEN,
    SIG_HEX_LEN,
    address_of_pub,
    is_valid_address,
    sign_message,
    verify_signature,
)

UNITS_PER_COIN = 100_000_000
DUST_UNITS = 1_000
FEE_RATE_FLOOR_UNITS_PER_VB = 1
# Hybrid v2 inputs carry ~7.7 KB of hex key material in JSON,
# so the 1 unit/vB floor needs a five-figure unit fee. Still
# only 0.0002 mutu at the default below.
WALLET_DEFAULT_FEE_UNITS = 20_000
MATURITY_BLOCKS_MAINNET = 4_032
SETTLEMENT_DELAY_BLOCKS = WINDOW_BLOCKS
BOND_UNITS = 5 * UNITS_PER_COIN
ACTIVATION_WORK_BAR_TH_DAYS = 10.0

LOCK_SPENDABLE = "spendable"
LOCK_ESCROW = "escrow-locked"
LOCK_BOND = "bond-locked"
LOCK_COMMONS = "commons"


def to_units(coins):
    """Float coins to integer units. Display input only; consensus uses ints."""
    return int(round(float(coins) * UNITS_PER_COIN))


def from_units(units):
    """Integer units to float coins. Display only, never consensus."""
    return int(units) / UNITS_PER_COIN


def split_subsidy(subsidy_units):
    """Split one block subsidy in integer units.

    Returns (commons, producer, work). Commons is floored at 2%;
    producer is floored at 49% of the remainder; work is the exact
    remainder, so the three sum exactly to the subsidy.
    Epoch-0 example: 800,000,000 -> (16,000,000, 384,160,000, 399,840,000).
    """
    subsidy_units = int(subsidy_units)
    if subsidy_units < 0:
        raise ValueError("negative subsidy")
    commons = subsidy_units * 2 // 100
    remainder = subsidy_units - commons
    producer = remainder * 49 // 100
    work = remainder - producer
    return commons, producer, work


def tx_content_for_signing(tx):
    """Canonical tx content with every input signature blanked."""
    content = {k: v for k, v in tx.items() if k != "txid"}
    inputs = []
    for inp in tx.get("inputs", []):
        item = {k: v for k, v in inp.items() if k != "signature"}
        inputs.append(item)
    content["inputs"] = inputs
    return content


def compute_utxo_txid(tx):
    return hashlib.sha256(
        canonical_json(tx_content_for_signing(tx)).encode()
    ).hexdigest()


def create_utxo_tx(priv_bytes, pub_hex, inputs, outputs, locktime=0, sequence=0):
    """Build and sign a UTXO transaction.

    inputs: list of (txid, vout). outputs: list of dicts with amount
    (int units), address, lock (default spendable). The caller must
    supply inputs in the order they are to be signed; signatures cover
    the full tx content with signatures blanked.
    """
    tx = {
        "version": 2,
        "inputs": [
            {"txid": txid, "vout": int(vout), "pub": pub_hex, "signature": ""}
            for txid, vout in inputs
        ],
        "outputs": [
            {
                "amount": int(out["amount"]),
                "address": out["address"],
                "lock": out.get("lock", LOCK_SPENDABLE),
            }
            for out in outputs
        ],
        "locktime": int(locktime),
        "sequence": int(sequence),
    }
    tx["txid"] = compute_utxo_txid(tx)
    message = canonical_json(tx_content_for_signing(tx)).encode()
    signature = sign_message(priv_bytes, message)
    for inp in tx["inputs"]:
        inp["signature"] = signature
    return tx


def tx_size_bytes(tx):
    return len(canonical_json(tx).encode())


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_hex(value, length):
    if not isinstance(value, str) or len(value) != length:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


def validate_utxo_tx(tx, utxo_set, height, spent_in_block, activated_addrs=None,
                     fee_floor_per_vb=FEE_RATE_FLOOR_UNITS_PER_VB):
    """Validate one non-coinbase UTXO transaction.

    utxo_set: UTXOSet. spent_in_block: set of outpoints already spent
    in the block being validated. activated_addrs: set of addresses
    whose activation lock is satisfied; activation-locked outputs are
    spendable only for those addresses. Returns (ok, reason, fee_units).

    Attack hardening (v026): strict field sets and types, txid must
    match transaction content, amounts are integer units only, and
    normal transactions create spendable outputs only. Bond, escrow,
    and commons records come from settlement and coinbase derivation.
    Malformed input rejects with a reason. Malformed input never
    raises into peer handling.
    """
    if activated_addrs is None:
        activated_addrs = set()
    if not isinstance(tx, dict):
        return False, "tx not an object", 0
    if set(tx) != {"version", "inputs", "outputs", "locktime", "sequence", "txid"}:
        return False, "bad tx field set", 0
    version = tx["version"]
    inputs = tx["inputs"]
    outputs = tx["outputs"]
    locktime = tx["locktime"]
    sequence = tx["sequence"]
    if not _is_int(version) or version != 2:
        return False, "unsupported version", 0
    # Count and range bounds run before hashing (v030), so a peer
    # transaction cannot force canonical encoding of unbounded
    # lists or giant integers. Caps sit far above any template a
    # 2 MB block can carry at normal input and output sizes.
    if not isinstance(inputs, list) or not inputs or len(inputs) > 10000:
        return False, "no inputs", 0
    if not isinstance(outputs, list) or not outputs or len(outputs) > 10000:
        return False, "no outputs", 0
    if not _is_int(locktime) or not (0 <= locktime < 2**32):
        return False, "bad locktime", 0
    if not _is_int(sequence) or not (0 <= sequence < 2**32):
        return False, "bad sequence", 0
    if not _is_int(height) or height < 0:
        return False, "bad height", 0
    if locktime > 0 and height < locktime:
        return False, "locktime not reached", 0
    for inp in inputs:
        if not isinstance(inp, dict) or set(inp) != {
                "txid", "vout", "pub", "signature"}:
            return False, "bad input field set", 0
        # Input txid stays a bounded string, not strict hex:
        # settlement outputs key under settle-<height>-<hash> ids.
        if not isinstance(inp["txid"], str) or not (1 <= len(inp["txid"]) <= 128):
            return False, "bad input txid", 0
        if not _is_int(inp["vout"]) or not (0 <= inp["vout"] < 2**32):
            return False, "bad input vout", 0
        if not _is_hex(inp["pub"], PUB_HEX_LEN) or not _is_hex(
                inp["signature"], SIG_HEX_LEN):
            return False, "bad input key material", 0
    for out in outputs:
        if not isinstance(out, dict) or not (
                {"amount", "address"} <= set(out) <= {"amount", "address", "lock"}):
            return False, "bad output field set", 0
        if not _is_int(out["amount"]) or not (0 < out["amount"] <= 10**16):
            return False, "bad output amount", 0
        if not isinstance(out["address"], str) or len(out["address"]) > 128:
            return False, "bad output address", 0
        if not isinstance(out.get("lock", LOCK_SPENDABLE), str):
            return False, "bad output lock", 0
    try:
        expected_txid = compute_utxo_txid(tx)
    except (TypeError, ValueError, RecursionError):
        return False, "tx not serializable", 0
    if tx["txid"] != expected_txid:
        return False, "txid mismatch", 0
    message = canonical_json(tx_content_for_signing(tx)).encode()
    total_in = 0
    seen_inputs = set()
    for inp in inputs:
        if not isinstance(inp, dict) or set(inp) != {
                "txid", "vout", "pub", "signature"}:
            return False, "bad input field set", 0
        if not isinstance(inp["txid"], str) or not inp["txid"]:
            return False, "bad input txid", 0
        if not _is_int(inp["vout"]) or inp["vout"] < 0:
            return False, "bad input vout", 0
        pub = inp["pub"]
        signature = inp["signature"]
        if not _is_hex(pub, PUB_HEX_LEN):
            return False, "bad input pub", 0
        if not _is_hex(signature, SIG_HEX_LEN):
            return False, "bad signature", 0
        outpoint = (inp["txid"], inp["vout"])
        if outpoint in seen_inputs:
            return False, "duplicate input in tx", 0
        seen_inputs.add(outpoint)
        if outpoint in spent_in_block:
            return False, "double spend in block", 0
        prev = utxo_set.get(outpoint)
        if prev is None:
            return False, "input not found", 0
        if not _is_int(prev.get("amount")) or prev["amount"] <= 0:
            return False, "bad prev amount", 0
        if prev.get("lock") == LOCK_COMMONS:
            return False, "commons output not spendable", 0
        maturity = prev.get("maturity_height", 0)
        if not _is_int(maturity):
            return False, "bad prev maturity", 0
        if height < maturity:
            return False, "output not mature", 0
        if prev.get("lock") == LOCK_ESCROW and prev.get("address") not in activated_addrs:
            return False, "escrow output not activated", 0
        if prev.get("lock") == LOCK_BOND:
            return False, "bond output locked", 0
        if prev.get("lock") not in (
                LOCK_SPENDABLE, LOCK_ESCROW, LOCK_BOND, LOCK_COMMONS):
            return False, "bad prev lock kind", 0
        if address_of_pub(pub) != prev.get("address"):
            return False, "input key does not match output address", 0
        if not verify_signature(pub, message, signature):
            return False, "bad signature", 0
        total_in += prev["amount"]
    total_out = 0
    for out in outputs:
        if not isinstance(out, dict) or not (
                {"amount", "address"} <= set(out) <= {"amount", "address", "lock"}):
            return False, "bad output field set", 0
        amount = out["amount"]
        address = out["address"]
        lock = out.get("lock", LOCK_SPENDABLE)
        if not _is_int(amount) or amount <= 0:
            return False, "bad output amount", 0
        if amount < DUST_UNITS:
            return False, "dust output", 0
        if lock != LOCK_SPENDABLE:
            return False, "normal tx outputs must be spendable", 0
        if not is_valid_address(address):
            return False, "bad output address", 0
        total_out += amount
    if total_in < total_out:
        return False, "outputs exceed inputs", 0
    fee = total_in - total_out
    size = tx_size_bytes(tx)
    if fee < fee_floor_per_vb * size:
        return False, "fee below rate floor", 0
    return True, "", fee


class UTXOSet:
    """In-memory UTXO set: outpoint -> output dict."""

    def __init__(self):
        self.outputs = {}

    def get(self, outpoint):
        return self.outputs.get(outpoint)

    def add(self, txid, vout, output):
        self.outputs[(txid, int(vout))] = dict(output)

    def spend(self, outpoint):
        self.outputs.pop(outpoint, None)

    def __len__(self):
        return len(self.outputs)

    def hash(self):
        items = [
            {"txid": txid, "vout": vout, "output": out}
            for (txid, vout), out in sorted(self.outputs.items())
        ]
        return hashlib.sha256(canonical_json(items).encode()).hexdigest()

    def totals(self, height):
        """Return (count, spendable_total, locked_total) in units."""
        spendable = 0
        locked = 0
        for out in self.outputs.values():
            amount = int(out["amount"])
            mature = int(height) >= int(out.get("maturity_height", 0))
            if out.get("lock") == LOCK_SPENDABLE and mature:
                spendable += amount
            else:
                locked += amount
        return len(self.outputs), spendable, locked

    def total(self):
        return sum(int(out["amount"]) for out in self.outputs.values())


def window_of_height(height):
    if height <= 0:
        return 0
    return (height - 1) // WINDOW_BLOCKS + 1


def window_end_height(window):
    return window * WINDOW_BLOCKS


def settlement_height(window):
    """First height at which window W work outputs are spendable."""
    return window_end_height(window) + SETTLEMENT_DELAY_BLOCKS


def distribute_work(work_pool_units, credited_work, pending):
    """Distribute one window work pool pro-rata, floored, with dust carry.

    credited_work: addr -> credited TH (float, capped already).
    pending: addr -> carried-forward units from prior windows.
    Returns (outputs, new_pending, remainder_to_producer) where outputs
    is a list of (addr, amount_units) with amount >= DUST_UNITS, and
    outputs + new_pending + remainder == work_pool + sum(pending).
    Remainder (flooring loss, at most N-1 units plus dust-carried
    amounts already in new_pending) goes to the settlement producer.
    Dust shares are never forfeited and never folded into producer
    except as flooring remainder, which is at most N-1 units.
    """
    work_pool_units = int(work_pool_units)
    def _credit(value):
        try:
            credit = float(value)
        except (TypeError, ValueError):
            return 0.0
        return credit if math.isfinite(credit) and credit > 0 else 0.0
    total_credit = sum(_credit(v) for v in credited_work.values())
    outputs = []
    new_pending = {}
    distributed = 0
    if total_credit > 0:
        for addr in sorted(credited_work.keys()):
            credit = _credit(credited_work[addr])
            if credit <= 0:
                if int(pending.get(addr, 0)) > 0:
                    new_pending[addr] = int(pending[addr])
                continue
            share = work_pool_units * credit / total_credit
            share_units = int(share)  # floor
            carried = int(pending.get(addr, 0))
            total_share = share_units + carried
            if total_share < DUST_UNITS:
                if total_share > 0:
                    new_pending[addr] = total_share
                continue
            outputs.append((addr, total_share))
            distributed += total_share
    else:
        for addr, amount in pending.items():
            if int(amount) > 0:
                new_pending[addr] = int(amount)
    pending_total = sum(int(v) for v in new_pending.values())
    remainder = work_pool_units + sum(int(v) for v in pending.values()) - distributed - pending_total
    if remainder < 0:
        remainder = 0
    return outputs, new_pending, remainder


def build_coinbase_tx(height, subsidy_units, producer_addr, fees_units,
                      commons_addr, maturity_height, work_outputs=None,
                      settlement_producer_extra=0):
    """Build a coinbase tx dict (not yet hashed into a block).

    Outputs in order: commons, producer, then work outputs (settlement
    only). Producer amount is its share + fees + settlement remainder.
    Work outputs are spendable immediately at settlement height, so
    their maturity_height is the settlement height itself (already
    reached); caller must only call this at height >= settlement height
    for work outputs. Commons and producer outputs carry maturity_height.
    """
    commons, producer, _work = split_subsidy(int(subsidy_units))
    producer_amount = int(producer) + int(fees_units) + int(settlement_producer_extra)
    outputs = [
        {"amount": int(commons), "address": commons_addr, "lock": LOCK_COMMONS,
         "maturity_height": int(maturity_height)},
        {"amount": int(producer_amount), "address": producer_addr, "lock": LOCK_SPENDABLE,
         "maturity_height": int(maturity_height)},
    ]
    for addr, amount in (work_outputs or []):
        outputs.append({"amount": int(amount), "address": addr, "lock": LOCK_SPENDABLE,
                        "maturity_height": int(height)})
    tx = {
        "version": 2,
        "inputs": [{"txid": "0" * 64, "vout": 0xFFFFFFFF, "pub": "", "signature": ""}],
        "outputs": outputs,
        "locktime": 0,
        "sequence": 0,
        "height": int(height),
    }
    tx["txid"] = compute_utxo_txid(tx)
    return tx


def coinbase_txid_for_block(height, producer_addr, subsidy_units, fees_units):
    """Deterministic coinbase txid for a normal block, for UTXO set keys.

    Matches chain replay derivation exactly: commons address
    mutu2 + 64 zeros, maturity = window_end + one prototype window.
    """
    window = window_of_height(height)
    maturity = window_end_height(window) + SETTLEMENT_DELAY_BLOCKS
    tx = build_coinbase_tx(height, subsidy_units, producer_addr, fees_units,
                           COMMONS_ADDRESS, maturity, work_outputs=None)
    return tx["txid"]
