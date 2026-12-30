"""Transaction mempool with fee-ordered eviction and replay guards.

UTXO policy (v018): FIRST_SEEN only, no RBF. A UTXO transaction that
spends an already-pooled outpoint is rejected, never replaces the
first-seen transaction. Confirmed-in-block and reorg-invalidated
transactions are dropped, never held. Unconfirmed transactions are
not settlement-final: only a confirmed, settled output is spendable
after its maturity height.

Validation reuses the transfer guards from validation.py. Pending spends
are tracked per sender, so a sender cannot double-spend the same balance
through several pooled transactions. Registration transactions share
the pool: they carry fee 0.0, pack first so registry liveness never
waits behind fee-paying transfers, and evict last (transfers evict
before registrations). Registration validation lives in validation.py;
the pool only tracks pending nullifiers to catch duplicates early.
Exit notices share the pool under the same fee-zero rule
(v034 launch decision): admission validates against tip
registry, activation, and seen history, one pending notice per
address stands at a time, notices pack beside registrations
before transfers, and eviction takes transfers first.
Registration admission reads exit context, so rejoin inside
cooldown and registration beside a pooled exit notice reject
at the pool, matching block validation.

Resource bounds (v030, proposals under founder trust, veto stands):
one pooled transaction caps at MAX_TX_BYTES, pooled registrations
cap at MAX_REGISTRATIONS_IN_MEMPOOL so free registrations cannot
fill the pool and evict fee-paying transfers, entries expire after
MAX_MEMPOOL_AGE_SEC, and eviction orders every kind by fee rate
(fee per byte), not absolute fee, so a huge low-rate transaction
evicts before a small honest one. Admission reports honestly: a
transaction evicted by its own arrival returns not-ok with a
mempool-full reason instead of ok, so relay never amplifies a
transaction the pool did not keep. Sizes cache at admission, so
byte accounting stays O(1) per add instead of re-encoding the
whole pool on every eviction step.
"""

import time
from collections import deque

from .block import canonical_json
from .daa import is_registration
from .exit_tx import is_exit_tx, validate_exit_tx
from .params import (
    MAX_MEMPOOL_AGE_SEC,
    MAX_MEMPOOL_BYTES,
    MAX_MEMPOOL_TXS,
    MAX_REGISTRATIONS_IN_MEMPOOL,
    MAX_REGISTRATIONS_PER_BLOCK,
    MAX_TX_BYTES,
)
from .validation import is_utxo_tx, validate_registration, validate_tx


def _txid_ok(tx):
    """Bounded string txid, or None. Never raises on peer input."""
    if not isinstance(tx, dict):
        return None
    txid = tx.get("txid")
    if not isinstance(txid, str) or not (1 <= len(txid) <= 128):
        return None
    return txid


def _tx_bytes(tx):
    try:
        return len(canonical_json(tx).encode())
    except (TypeError, ValueError, RecursionError):
        return None


class Mempool:
    def __init__(self, max_txs=MAX_MEMPOOL_TXS, clock=time.time,
                 max_bytes=MAX_MEMPOOL_BYTES, max_age_sec=MAX_MEMPOOL_AGE_SEC):
        self.max_txs = max_txs
        self.max_bytes = max_bytes
        self.max_age_sec = max_age_sec
        self.clock = clock
        self.txs = {}  # txid -> tx
        self.order = {}  # txid -> insertion sequence
        self.sizes = {}  # txid -> canonical byte size at admission
        self.added_at = {}  # txid -> admission time, for age expiry
        self.pool_bytes = 0
        self.seq = 0
        self.pending_spent = {}  # sender -> amount + fee already pooled
        self.pending_nullifiers = set()  # nullifiers of pooled registrations
        self.pending_outpoints = set()  # (txid, vout) spent by pooled UTXO txs
        self.utxo_fees = {}  # txid -> (fee_units, size_bytes) for UTXO txs
        self.seen = set()
        self.seen_order = deque()

    def _note_seen(self, txid):
        if txid not in self.seen:
            self.seen.add(txid)
            self.seen_order.append(txid)
        while len(self.seen_order) > 10000:
            old = self.seen_order.popleft()
            self.seen.discard(old)

    def _prune_expired(self):
        if self.max_age_sec is None:
            return 0
        cutoff = self.clock() - self.max_age_sec
        expired = [t for t, at in self.added_at.items() if at < cutoff]
        for txid in expired:
            self.remove(txid)
        return len(expired)

    def _insert(self, txid, tx, size):
        self.txs[txid] = tx
        self.order[txid] = self.seq
        self.seq += 1
        self.sizes[txid] = size
        self.added_at[txid] = self.clock()
        self.pool_bytes += size

    def _admit(self, txid):
        """Evict to bounds; honest result for the arriving tx."""
        self._evict()
        if txid in self.txs:
            return True, ""
        return False, "mempool full: fee rate too low"

    def add(self, tx, balances):
        """Validate and pool a transaction. Returns (ok, reason)."""
        self._prune_expired()
        txid = _txid_ok(tx)
        if txid is None:
            return False, "missing txid"
        size = _tx_bytes(tx)
        if size is None or size > MAX_TX_BYTES:
            return False, "tx over size cap"
        if txid in self.txs or txid in self.seen:
            return False, "duplicate txid"
        # Effective balance subtracts amounts already pooled from this sender.
        effective = dict(balances)
        sender = tx.get("sender")
        if isinstance(sender, str) and sender in self.pending_spent:
            effective[sender] = effective.get(sender, 0.0) - self.pending_spent[sender]
        ok, reason = validate_tx(tx, effective, self.seen)
        if not ok:
            return False, reason
        self._insert(txid, tx, size)
        self.pending_spent[sender] = self.pending_spent.get(sender, 0.0) + tx["amount"] + tx["fee"]
        return self._admit(txid)

    def add_registration(
        self, tx, registry, seen_nullifiers, seen_txids, roots,
        activation=None, height=None, activation_config=None,
    ):
        """Validate and pool a registration transaction.

        Registry, seen_nullifiers, and seen_txids describe chain tip
        state. Pooled nullifiers join the chain set for duplicate
        detection, so two pending registrations for one element
        cannot both sit in the pool. Software-identity
        registrations carry no nullifier: pooled duplicates on that
        path are caught against the pooled registry entries instead.
        Exit context (activation at tip, height of the next block,
        config) gates rejoin: registration inside exit cooldown,
        under a standing notice, or beside a pooled exit notice
        for the same address or identity rejects at admission.
        """
        self._prune_expired()
        txid = _txid_ok(tx)
        if txid is None:
            return False, "missing txid"
        size = _tx_bytes(tx)
        if size is None or size > MAX_TX_BYTES:
            return False, "tx over size cap"
        pooled_regs = sum(1 for t in self.txs.values() if is_registration(t))
        if pooled_regs >= MAX_REGISTRATIONS_IN_MEMPOOL:
            return False, "mempool full: registration cap"
        if txid in self.txs or txid in self.seen or txid in seen_txids:
            return False, "duplicate txid"
        if tx.get("nullifier") is not None and (
            tx.get("nullifier") in self.pending_nullifiers
        ):
            return False, "duplicate nullifier"
        pooled_registry = list(registry)
        for pooled in self.txs.values():
            if is_registration(pooled):
                pooled_registry.append(
                    {
                        "address": pooled.get("payout_address"),
                        "identity_pub": pooled.get("identity_pub"),
                        "attested": bool(pooled.get("group_sig")),
                    }
                )
        pending_exits = [
            (pooled.get("address"), pooled.get("identity_pub"))
            for pooled in self.txs.values()
            if is_exit_tx(pooled)
        ]
        ok, reason = validate_registration(
            tx,
            pooled_registry,
            set(seen_nullifiers) | self.pending_nullifiers,
            set(seen_txids) | self.seen,
            roots,
            activation=activation,
            height=height,
            activation_config=activation_config,
            pending_exits=pending_exits,
        )
        if not ok:
            return False, reason
        self._insert(txid, tx, size)
        if isinstance(tx.get("nullifier"), str):
            self.pending_nullifiers.add(tx["nullifier"])
        return self._admit(txid)

    def add_exit(self, tx, registry, activation, seen_txids, config):
        """Validate and pool one exit notice. Returns (ok, reason).

        Registry, activation, and seen_txids describe chain tip
        state. Admission rejects without an enabled activation
        config, for an unregistered address, under a standing
        notice, after exit, and beside a second pending notice
        for the same address, matching block validation exactly.
        A pooled registration for the same address also blocks
        admission through the registry check: exit notice needs
        a confirmed registry entry, never a pending one.
        """
        self._prune_expired()
        txid = _txid_ok(tx)
        if txid is None:
            return False, "missing txid"
        size = _tx_bytes(tx)
        if size is None or size > MAX_TX_BYTES:
            return False, "tx over size cap"
        if txid in self.txs or txid in self.seen or txid in seen_txids:
            return False, "duplicate txid"
        for pooled in self.txs.values():
            if is_exit_tx(pooled) and pooled.get("address") == tx.get(
                "address"
            ):
                return False, "duplicate exit notice in mempool"
        ok, reason = validate_exit_tx(
            tx, registry, activation, set(seen_txids) | self.seen, config
        )
        if not ok:
            return False, reason
        self._insert(txid, tx, size)
        return self._admit(txid)

    def prune_exits(self, registry, activation, seen_txids, config):
        """Drop pooled exit notices that no longer validate at the tip.

        Runs after tip adoption: a notice confirmed in the new
        tip, beaten by a competing notice, or overtaken by exit
        effect must not linger to poison a later template.
        Returns the number pruned.
        """
        pruned = 0
        for txid, tx in list(self.txs.items()):
            if not is_exit_tx(tx):
                continue
            ok, _reason = validate_exit_tx(
                tx, registry, activation, seen_txids, config
            )
            if not ok:
                self.remove(txid)
                pruned += 1
        return pruned

    def add_utxo(self, tx, utxo_set, height, activated_addrs):
        """Validate and pool a UTXO transaction. Returns (ok, reason).

        Tracks spent outpoints, not sender balances: a second tx
        spending the same outpoint is rejected, even from a
        different sender. FIRST_SEEN policy: no replacement.
        """
        from .utxo import validate_utxo_tx
        self._prune_expired()
        txid = _txid_ok(tx)
        if txid is None:
            return False, "missing txid"
        size = _tx_bytes(tx)
        if size is None or size > MAX_TX_BYTES:
            return False, "tx over size cap"
        if txid in self.txs or txid in self.seen:
            return False, "duplicate txid"
        ok, reason, fee = validate_utxo_tx(
            tx, utxo_set, height, set(self.pending_outpoints), activated_addrs)
        if not ok:
            return False, reason
        self._insert(txid, tx, size)
        self.utxo_fees[txid] = (fee, size)
        for inp in tx["inputs"]:
            self.pending_outpoints.add((inp["txid"], int(inp["vout"])))
        return self._admit(txid)

    def prune_utxo(self, utxo_set, height, activated_addrs):
        """Drop pooled UTXO txs that no longer validate at the tip.

        Runs after tip adoption or reorg: a tx whose input was
        spent in the new tip, or whose output is no longer mature
        or unlocked, must not linger. Returns the number pruned.
        """
        from .utxo import validate_utxo_tx
        pruned = 0
        for txid, tx in list(self.txs.items()):
            if not is_utxo_tx(tx):
                continue
            # Other pooled txs hold their outpoints; do not count
            # this tx's own outpoints as spent against itself.
            others = set(self.pending_outpoints)
            for inp in tx["inputs"]:
                others.discard((inp["txid"], int(inp["vout"])))
            ok, _reason, _fee = validate_utxo_tx(
                tx, utxo_set, height, others, activated_addrs)
            if not ok:
                self.remove(txid)
                pruned += 1
        return pruned

    def _fee_key(self, tx):
        """Fee rate per byte for every kind, one ordering."""
        txid = tx["txid"]
        size = max(self.sizes.get(txid, 1), 1)
        if txid in self.utxo_fees:
            fee, _size = self.utxo_fees[txid]
            return fee / size
        fee = tx.get("fee", 0.0)
        if isinstance(fee, bool) or not isinstance(fee, (int, float)):
            fee = 0.0
        return fee / size

    def _pool_bytes(self):
        return self.pool_bytes

    def prune_registrations(
        self, registry, seen_nullifiers, seen_txids, roots,
        activation=None, height=None, activation_config=None,
    ):
        """Drop pooled registrations that no longer validate at the tip.

        Runs after tip adoption: a registration confirmed in the new
        tip, beaten by a competing registration for the same
        element, or caught inside exit cooldown by a confirmed
        exit must not linger to poison a later mined block.
        Returns the number pruned.
        """
        pruned = 0
        pending_exits = [
            (pooled.get("address"), pooled.get("identity_pub"))
            for pooled in self.txs.values()
            if is_exit_tx(pooled)
        ]
        for txid, tx in list(self.txs.items()):
            if not is_registration(tx):
                continue
            ok, _reason = validate_registration(
                tx, registry, seen_nullifiers, seen_txids, roots,
                activation=activation, height=height,
                activation_config=activation_config,
                pending_exits=pending_exits,
            )
            if not ok:
                self.remove(txid)
                pruned += 1
        return pruned

    def _evict(self):
        while len(self.txs) > self.max_txs or self.pool_bytes > self.max_bytes:
            # Transfers evict before registrations and exit
            # notices; lowest fee-rate first, oldest first on
            # ties. Same-size legacy ordering matches absolute-fee
            # ordering exactly.
            transfers = [
                t for t in self.txs.values()
                if not is_registration(t) and not is_exit_tx(t)
            ]
            candidates = transfers if transfers else list(self.txs.values())
            victim = min(candidates, key=lambda t: (self._fee_key(t), self.order[t["txid"]]))
            self.remove(victim["txid"])

    def remove(self, txid):
        if not isinstance(txid, str):
            return
        tx = self.txs.pop(txid, None)
        if tx is None:
            return
        self.order.pop(txid, None)
        self.pool_bytes -= self.sizes.pop(txid, 0)
        self.added_at.pop(txid, None)
        if is_registration(tx):
            self.pending_nullifiers.discard(tx.get("nullifier"))
            return
        if is_exit_tx(tx):
            return
        if is_utxo_tx(tx):
            for inp in tx["inputs"]:
                self.pending_outpoints.discard((inp["txid"], int(inp["vout"])))
            self.utxo_fees.pop(txid, None)
            return
        sender = tx["sender"]
        remaining = self.pending_spent.get(sender, 0.0) - tx["amount"] - tx["fee"]
        if remaining > 1e-9:
            self.pending_spent[sender] = remaining
        else:
            self.pending_spent.pop(sender, None)

    def apply_block(self, block):
        """Drop transactions included in a block. Their txids stay seen."""
        txs = block.get("txs") if isinstance(block, dict) else None
        for tx in txs or []:
            txid = _txid_ok(tx)
            if txid is None:
                continue
            self._note_seen(txid)
            self.remove(txid)

    def take_for_block(self, max_n):
        """Registrations and exits first, then transfers, up to max_n.

        Registration selection caps at MAX_REGISTRATIONS_PER_BLOCK
        (v034 consensus cap), so a template built from this
        selection never carries an over-cap registration set.
        Registrations past the cap stay pooled for later blocks;
        transfers fill remaining slots. Exit notices pack in the
        same first group, oldest first among fee-zero entries, so
        notice timing never waits behind fee-paying transfers.
        Pool admission cap MAX_REGISTRATIONS_IN_MEMPOOL stays
        unchanged. Transfer-only pools order exactly as before
        (fee descending, oldest first on ties). Selection never
        removes pooled entries.
        """
        self._prune_expired()
        ordered = sorted(
            self.txs.values(),
            key=lambda t: (
                0 if (is_registration(t) or is_exit_tx(t)) else 1,
                -self._fee_key(t),
                self.order[t["txid"]],
            ),
        )
        taken = []
        registrations = 0
        for tx in ordered:
            if len(taken) >= max_n:
                break
            if is_registration(tx):
                if registrations >= MAX_REGISTRATIONS_PER_BLOCK:
                    continue
                registrations += 1
            taken.append(tx)
        return taken

    def __len__(self):
        return len(self.txs)

    def __contains__(self, txid):
        return txid in self.txs
