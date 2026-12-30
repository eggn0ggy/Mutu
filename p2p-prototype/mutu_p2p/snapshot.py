"""Verified status and explorer snapshot (v032).

Design status: proposal under founder trust instruction. Veto
stands. Read-only verification; no consensus, payout, queue,
cap, issuance, bond, or registration rule changes.

Status files and explorer pages display numbers derived from
chain state. Display code trusting cached fields can drift
from chain records after a bug or a hand-edited state file.
Verified snapshot recomputes headline numbers from raw blocks
on the active chain and cross-checks cached chain fields.
Mismatch raises SnapshotError loudly. Silent display of a
wrong height, tip, registry count, commons balance, issuance
total, or UTXO hash counts as failure, not as a stale page.

Recomputed from blocks: height, tip linkage, issuance total
from the subsidy schedule, commons total from payout
records, registry addresses from genesis plus registration
transactions. Cross-checked against cached state: height,
tip, total issued, commons, registry, activated and waiting
counts, escrow total, UTXO count, UTXO hash, conservation.
"""

import math

from .activation import count_activated, escrow_total
from .block import GENESIS_HASH, block_hash
from .params import TOL, subsidy_of_height
from .utxo import LOCK_COMMONS, to_units


class SnapshotError(ValueError):
    """Chain state and recomputed snapshot disagree."""


def _fail(message):
    raise SnapshotError(message)


def verified_snapshot(chain):
    """Headline chain numbers, recomputed and cross-checked.

    Returns a dict: height, tip, registry, activated, waiting,
    escrow_total, commons, commons_units, total_issued,
    total_issued_units, utxo_count, utxo_hash. Raises
    SnapshotError on malformed or inconsistent state.
    """
    if chain is None or not hasattr(chain, "blocks"):
        _fail("chain state missing")
    tip = getattr(chain, "tip_hash", None)
    if not isinstance(tip, str) or tip not in chain.blocks:
        _fail("tip missing from block store")
    hashes = chain.chain_hashes_to(tip)
    if not hashes or hashes[0] != GENESIS_HASH or hashes[-1] != tip:
        _fail("active chain linkage broken")
    issued = 0.0
    issued_units = 0
    commons = 0.0
    registry_addrs = []
    for entry in chain.genesis_systems:
        addr = entry.get("address") if isinstance(entry, dict) else None
        if not isinstance(addr, str) or not addr:
            _fail("genesis registry entry malformed")
        if addr not in registry_addrs:
            registry_addrs.append(addr)
    prev_hash = None
    for index, block_hash_value in enumerate(hashes):
        block = chain.blocks.get(block_hash_value)
        if not isinstance(block, dict):
            _fail("block record malformed")
        header = block.get("header")
        if not isinstance(header, dict):
            _fail("block header malformed")
        height = header.get("height")
        if height != index:
            _fail("block height sequence broken")
        if index == 0:
            if block_hash_value != GENESIS_HASH:
                _fail("genesis hash mismatch")
        else:
            if header.get("prev_hash") != prev_hash:
                _fail("block prev-hash linkage broken")
            try:
                recomputed_hash = block_hash(block)
            except (TypeError, ValueError, KeyError):
                _fail("block hash recomputation failed")
            if recomputed_hash != block_hash_value:
                _fail("block hash mismatch")
            subsidy = subsidy_of_height(height)
            issued += subsidy
            issued_units += to_units(subsidy)
            payouts = block.get("payouts")
            if not isinstance(payouts, dict):
                _fail("payout record malformed")
            block_commons = payouts.get("commons")
            if (
                isinstance(block_commons, bool)
                or not isinstance(block_commons, (int, float))
                or not math.isfinite(block_commons)
                or block_commons < 0
            ):
                _fail("commons payout malformed")
            commons += float(block_commons)
            txs = block.get("txs")
            if not isinstance(txs, list):
                _fail("block transaction list malformed")
            for tx in txs:
                if not isinstance(tx, dict):
                    _fail("transaction record malformed")
                if tx.get("type") == "registration":
                    addr = tx.get("payout_address")
                    if not isinstance(addr, str) or not addr:
                        _fail("registration address malformed")
                    if addr not in registry_addrs:
                        registry_addrs.append(addr)
        prev_hash = block_hash_value
    height = len(hashes) - 1
    if chain.height != height:
        _fail("cached height mismatch")
    if abs(chain.total_issued - issued) > TOL:
        _fail("cached issuance mismatch")
    if abs(chain.commons - commons) > TOL:
        _fail("cached commons mismatch")
    cached_registry = [entry.get("address") for entry in chain.systems]
    if cached_registry != registry_addrs:
        _fail("cached registry mismatch")
    if chain.activation_on:
        activated = count_activated(chain.activation, chain.systems)
        escrow = escrow_total(chain.activation)
    else:
        # Legacy mode: every registered system earns producer
        # share, so activated reads as registry and waiting
        # reads zero. Activation mode counts records exactly.
        activated = len(registry_addrs)
        escrow = 0.0
    waiting = len(registry_addrs) - activated
    if waiting < 0:
        _fail("activated count exceeds registry")
    utxo_set = chain.utxo_set
    if utxo_set is None or not hasattr(utxo_set, "outputs"):
        _fail("utxo set missing")
    commons_units = 0
    for output in utxo_set.outputs.values():
        if not isinstance(output, dict):
            _fail("utxo output malformed")
        amount = output.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, int):
            _fail("utxo amount malformed")
        if amount <= 0:
            _fail("utxo amount non-positive")
        if output.get("lock") == LOCK_COMMONS:
            commons_units += amount
    utxo_hash = utxo_set.hash()
    stored_hash = chain.utxo_hashes.get(height)
    if height > 0 and stored_hash != utxo_hash:
        _fail("stored utxo hash mismatch")
    ok, _held = chain.check_conservation()
    if not ok:
        _fail("conservation check failed")
    return {
        "height": height,
        "tip": tip,
        "registry": len(registry_addrs),
        "activated": activated,
        "waiting": waiting,
        "escrow_total": escrow,
        "commons": commons,
        "commons_units": commons_units,
        "total_issued": issued,
        "total_issued_units": issued_units,
        "utxo_count": len(utxo_set.outputs),
        "utxo_hash": utxo_hash,
    }


def check_status_against_snapshot(status, snapshot):
    """Cross-check one status dict against a verified snapshot.

    Returns True on agreement. Raises SnapshotError on any
    present field disagreeing. Absent fields skip, matching
    explorer tolerance for older status files; present wrong
    fields fail loudly.
    """
    if not isinstance(status, dict):
        _fail("status record malformed")
    exact = (
        ("height", snapshot["height"]),
        ("registry", snapshot["registry"]),
        ("utxo_count", snapshot["utxo_count"]),
        ("utxo_hash", snapshot["utxo_hash"]),
        ("tip_full", snapshot["tip"]),
    )
    for key, expected in exact:
        if key in status and status[key] != expected:
            _fail("status field %s mismatch" % key)
    if "tip" in status and status["tip"] != snapshot["tip"][:16]:
        _fail("status field tip mismatch")
    for key in ("total_issued", "commons", "escrow_total"):
        if key in status:
            value = status[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or abs(float(value) - snapshot[key]) > TOL
            ):
                _fail("status field %s mismatch" % key)
    if "activated" in status and status["activated"] != snapshot["activated"]:
        _fail("status field activated mismatch")
    if "waiting" in status and status["waiting"] != snapshot["waiting"]:
        _fail("status field waiting mismatch")
    return True
