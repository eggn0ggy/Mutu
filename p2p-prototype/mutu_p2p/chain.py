"""Chain state: header chains, most-work selection, reorg, orphans.

Validation is replay-based. Every candidate chain is replayed from
genesis, block by block, before adoption. Replay cost grows with chain
length, which is fine at prototype scale and eliminates stale-state bugs.
Mainnet scale needs state snapshots; that optimization is deferred.

State after replay: balances (fees go to the block producer, not a
fee-sink, v018), seen txids, seen nullifiers, total issued, commons,
and the tip registry. A UTXO set is derived in parallel from
coinbase outputs (commons, producer, window-settlement work) and
UTXO-format transactions; legacy transfer transactions remain
balance-model for demo compatibility and are not applied to the
UTXO set. UTXO books close as: UTXO total + pending window work
pool = total issued (UTXO path, fees net to zero). Conservation after every replay:
balances + commons + escrow == total issued, where escrow is zero
without an enabled activation config and holds pre-activation bond
escrow otherwise. The registry starts from the genesis list and grows
through registration transactions: each block replays against its
effective registry, so a side branch never leaks its registrations
into the active tip. Activation records live beside the registry and
recompute during replay, so reorg and persistence both derive the
same activation state from chain history. Exit state derives the
same way (v034 launch decision): notice, effect, bond release,
and cooldown recompute from exit transactions in blocks, with
no stored exit state beside the chain. Replay prepares block
state through the same prepare_block_state path as validation,
so effective registry, bond releases, and queue outcome match
exactly. Coin records convert due-exit bond and escrow locks
to spendable at effect, settlement records for prior work land
spendable after exit, and commons records stay locked always.

Side-branch pruning (v034 launch decision) is node storage
policy, never consensus: side-branch block bodies deeper than
the prune depth below the active tip delete from the block
store, headers stay. Fork choice and work accounting read
headers, so a pruned branch keeps its work; a candidate chain
passing through a pruned body orphans and requests the missing
body instead of rejecting. Re-delivered bodies validate and
restore through the normal path, orphan children drain, and a
branch that then wins adopts with full replay. A branch still
side and deep prunes again, so stored bodies stay bounded by
the active chain plus the depth window.
"""

from .activation import (
    escrow_total,
    initial_activation_for_registry,
    split_work_earnings,
    update_after_block,
)
from .block import GENESIS_BLOCK, GENESIS_HASH, block_hash, hash_header
from .daa import TEST_ROOTS
from .block import canonical_json
from .params import (
    MAX_ORPHAN_BLOCK_BYTES,
    MAX_ORPHANS,
    SIDE_BRANCH_PRUNE_DEPTH,
    TARGET_BITS,
    TOL,
    WINDOW_BLOCKS,
    subsidy_of_height,
)
from .utxo import (UTXOSet, distribute_work, settlement_height, split_subsidy,
                   to_units, window_of_height as utxo_window_of_height)
from .difficulty import bits_of_header, config_or_default, difficulty_on
from .exit_tx import is_exit_tx
from .validation import (
    header_structure_ok,
    prepare_block_state,
    resolve_registrations,
    validate_block,
    validate_header,
)


class ChainState:
    def __init__(self, systems, roots=None, activation_config=None,
                 difficulty_config=None,
                 prune_depth=SIDE_BRANCH_PRUNE_DEPTH):
        self.genesis_systems = [dict(s) for s in systems]
        self.systems = list(self.genesis_systems)
        self.roots = roots if roots is not None else TEST_ROOTS
        self.activation_config = activation_config
        self.activation_on = (
            activation_config is not None and getattr(activation_config, "enabled", False)
        )
        # v034: difficulty adjustment runs by default. A missing
        # config resolves to the default enabled config at
        # prototype initial bits; only an explicit disabled
        # config selects legacy fixed difficulty.
        self.difficulty_config = config_or_default(difficulty_config)
        self.difficulty_on = difficulty_on(self.difficulty_config)
        if self.activation_on:
            self.activation = initial_activation_for_registry(self.genesis_systems)
        else:
            self.activation = {}
        # Side-branch prune depth (v034): positive int prunes,
        # None or 0 disables for development. Anything else is
        # a programming error at construction, never peer input.
        if prune_depth is not None and (
            isinstance(prune_depth, bool)
            or not isinstance(prune_depth, int)
            or prune_depth < 0
        ):
            raise ValueError("prune_depth must be a non-negative int or None")
        self.prune_depth = prune_depth
        self.pruned_blocks = set()
        self._add_block_depth = 0
        self.seen_nullifiers = set()
        self.blocks = {GENESIS_HASH: GENESIS_BLOCK}
        self.headers = {GENESIS_HASH: GENESIS_BLOCK["header"]}
        self.header_children = {}
        self.orphan_blocks = {}
        self.orphan_block_bytes = 0
        self.orphan_headers = {}
        self._header_work = {GENESIS_HASH: self._work_of(GENESIS_BLOCK["header"])}
        self.tip_hash = GENESIS_HASH
        self.height = 0
        self.balances = {}
        self.seen_txids = set()
        self.total_issued = 0.0
        self.commons = 0.0
        self.utxo_set = UTXOSet()
        self.utxo_hashes = {}
        self.utxo_pending_work = {}
        self.utxo_pending_dust = {}
        self.utxo_settled_windows = set()
        self.utxo_bond_issued = set()

    # -- chain walking -------------------------------------------------------
    def chain_hashes_to(self, tip):
        """Hashes from genesis to tip, oldest first. Empty if broken."""
        chain = []
        cur = tip
        while cur != GENESIS_HASH:
            block = self.blocks.get(cur)
            if block is None:
                return []
            chain.append(cur)
            cur = block["header"]["prev_hash"]
        chain.append(GENESIS_HASH)
        chain.reverse()
        return chain

    def header_chain_hashes_to(self, tip):
        chain = []
        cur = tip
        while cur != GENESIS_HASH:
            header = self.headers.get(cur)
            if header is None:
                return []
            chain.append(cur)
            cur = header["prev_hash"]
        chain.append(GENESIS_HASH)
        chain.reverse()
        return chain

    def _work_of(self, header):
        default = (
            self.difficulty_config.initial_bits if self.difficulty_on else TARGET_BITS
        )
        return 1 << bits_of_header(header, default=default)

    def header_work(self, tip):
        # Cached cumulative work (v030): header_tip scans every
        # known tip, and recomputing each chain from genesis made
        # tip selection quadratic in stored headers. The cache
        # fills on header admission; the walk below only runs for
        # a tip restored without admission, then caches each step.
        cached = self._header_work.get(tip)
        if cached is not None:
            return cached
        chain = self.header_chain_hashes_to(tip)
        total = 0
        for h in chain:
            total += self._work_of(self.headers[h])
            self._header_work[h] = total
        return total

    def block_work(self, tip):
        # Header work equals body work for every known header,
        # and stays computable after side-branch bodies prune
        # (v034). Body walk remains as fallback for a restored
        # block whose header entry has not re-entered yet.
        if tip in self.headers:
            return self.header_work(tip)
        total = 0
        for h in self.chain_hashes_to(tip):
            total += self._work_of(self.blocks[h]["header"])
        return total

    def missing_body_ancestor(self, tip):
        """First hash from tip toward genesis with no stored body.

        None when every body on the header chain to genesis is
        stored. A pruned ancestor, a header-only ancestor, and
        an unknown ancestor all report here, so orphan handling
        requests the body that blocks replay instead of treating
        the candidate as invalid.
        """
        cur = tip
        seen = set()
        while isinstance(cur, str) and cur not in seen:
            seen.add(cur)
            if cur not in self.blocks:
                return cur
            if cur == GENESIS_HASH:
                return None
            header = self.headers.get(cur)
            if header is None:
                block = self.blocks.get(cur)
                header = (
                    block.get("header") if isinstance(block, dict) else None
                )
            if not isinstance(header, dict):
                return None
            cur = header.get("prev_hash")
        return cur if isinstance(cur, str) else None

    def prune_side_branches(self):
        """Delete deep side-branch bodies, keep headers. Returns count.

        Bodies at height <= tip height minus prune depth delete
        unless the hash sits on the active chain. Genesis and
        active bodies never prune. Pruned hashes record in
        pruned_blocks; headers, header work, and fork choice
        stay intact, and get_block reports a pruned body as
        absent so serving and sync treat it as missing.
        Disabled depth (None or 0) and a broken active chain
        prune nothing.
        """
        if not self.prune_depth:
            return 0
        cutoff = self.height - self.prune_depth
        if cutoff < 1:
            return 0
        active = set(self.chain_hashes_to(self.tip_hash))
        if not active:
            return 0
        pruned = 0
        for h, block in list(self.blocks.items()):
            if h in active or h == GENESIS_HASH:
                continue
            header = block.get("header") if isinstance(block, dict) else None
            height = header.get("height") if isinstance(header, dict) else None
            if isinstance(height, bool) or not isinstance(height, int):
                continue
            if height <= cutoff:
                del self.blocks[h]
                self.pruned_blocks.add(h)
                pruned += 1
        return pruned

    def header_tip(self):
        """Most-work header tip. Ties keep the first-seen tip."""
        best = GENESIS_HASH
        best_work = 0
        known_children = set()
        for h, header in self.headers.items():
            if isinstance(header, dict) and isinstance(header.get("prev_hash"), str):
                known_children.add(header["prev_hash"])
        for h in self.headers:
            if h in known_children:
                continue
            work = self.header_work(h)
            if work > best_work:
                best = h
                best_work = work
        return best, best_work

    # -- replay ---------------------------------------------------------------
    def replay(self, hashes):
        """Replay a hash chain from genesis. Returns (state, ok, reason).

        State is (balances, seen_txids, total_issued, commons, registry,
        seen_nullifiers, activation). The registry starts from the
        genesis list and advances through each block registrations, so
        payouts at every height validate against the registry as of
        that height. Activation starts from genesis entries and
        advances through queue processing, escrow splits, and work
        tracking at every height when enabled; without an enabled
        config, activation stays empty and payouts follow legacy
        rules exactly.
        """
        balances = {}
        seen = set()
        nullifiers = set()
        registry = [dict(s) for s in self.genesis_systems]
        issued = 0.0
        commons = 0.0
        utxo_set = UTXOSet()
        utxo_hashes = {}
        utxo_window_work = {}
        utxo_window_pool = {}
        utxo_pending_dust = {}
        utxo_settled = set()
        utxo_bond_issued = set()
        utxo_activated = {}
        if self.activation_on:
            activation = initial_activation_for_registry(registry)
        else:
            activation = {}
        prev = None
        for index, h in enumerate(hashes):
            block = self.blocks[h]
            if block["header"]["height"] == 0:
                if block != GENESIS_BLOCK:
                    return None, False, "genesis block mismatch"
                prev = block
                continue
            # Ancestor lists only feed difficulty checks; building
            # one per block made legacy replay quadratic in chain
            # length for no rule input (v030).
            ancestors = (
                [self.blocks[ah]["header"] for ah in hashes[:index]]
                if self.difficulty_on else None
            )
            if self.activation_on:
                ok, reason = validate_block(
                    block,
                    prev,
                    registry,
                    balances,
                    seen,
                    nullifiers,
                    self.roots,
                    activation=activation,
                    activation_config=self.activation_config,
                    ancestors=ancestors,
                    difficulty_config=self.difficulty_config,
                )
            else:
                ok, reason = validate_block(
                    block, prev, registry, balances, seen, nullifiers, self.roots,
                    ancestors=ancestors,
                    difficulty_config=self.difficulty_config,
                )
            if not ok:
                return None, False, reason
            height = block["header"]["height"]
            bond_releases = {}
            activation_for_block = None
            if self.activation_on:
                # Same preparation as block validation: due-exit
                # removal and bond release land before payouts,
                # notices drop queue place, rejoin gates on
                # cooldown, queue outcome matches validation.
                state, ok, reason = prepare_block_state(
                    registry,
                    activation,
                    block["txs"],
                    height,
                    self.activation_config,
                    seen,
                    nullifiers,
                    self.roots,
                )
                if not ok:
                    return None, False, reason
                registry = state["effective_registry"]
                nullifiers = state["nullifiers"]
                bond_releases = state["bond_releases"]
                activation_for_block = state["activation_for_block"]
            else:
                registry, nullifiers, ok, reason = resolve_registrations(
                    registry, nullifiers, seen, block["txs"], self.roots
                )
                if not ok:
                    return None, False, reason
            subsidy = subsidy_of_height(height)
            issued += subsidy
            payouts = block["payouts"]
            commons += payouts["commons"]
            # Bond release at block start, before payouts and
            # transfers, mirroring validation simulation exactly.
            for addr, amt in bond_releases.items():
                balances[addr] = balances.get(addr, 0.0) + amt
            for addr, amt in payouts["producer"].items():
                balances[addr] = balances.get(addr, 0.0) + amt
            if self.activation_on:
                balance_adds, escrow_adds = split_work_earnings(
                    payouts["work"], registry, activation_for_block, self.activation_config
                )
                for addr, amt in balance_adds.items():
                    balances[addr] = balances.get(addr, 0.0) + amt
                activation = update_after_block(
                    activation_for_block,
                    registry,
                    block["work_claims"],
                    escrow_adds,
                    height,
                    self.activation_config,
                )
            else:
                for addr, amt in payouts["work"].items():
                    balances[addr] = balances.get(addr, 0.0) + amt
            for addr, amt in payouts["dividend"].items():
                balances[addr] = balances.get(addr, 0.0) + amt
            for tx in block["txs"]:
                if tx.get("txid") in seen:
                    return None, False, "replayed txid"
                if tx.get("type") == "registration" or is_exit_tx(tx):
                    seen.add(tx["txid"])
                    continue
                if "inputs" in tx and "outputs" in tx and "version" in tx:
                    # UTXO-format tx: handled by UTXO derivation below,
                    # not by the legacy balance loop.
                    seen.add(tx["txid"])
                    continue
                balances[tx["sender"]] -= tx["amount"] + tx["fee"]
                balances[tx["recipient"]] = balances.get(tx["recipient"], 0.0) + tx["amount"]
                # v018: fees go to the block producer, not a fee-sink.
                balances[block["header"]["producer"]] = balances.get(block["header"]["producer"], 0.0) + tx["fee"]
                seen.add(tx["txid"])
            # -- UTXO derivation (v018) -------------------------------------
            # Coinbase UTXOs are derived from the block subsidy, not
            # from legacy balances, so UTXO books close independently:
            # UTXO total + pending window work pool = total issued.
            # Legacy balances above remain the demo/status view.
            from .utxo import (
                LOCK_BOND as _LOCK_BOND,
                LOCK_COMMONS as _LOCK_COMMONS,
                LOCK_ESCROW as _LOCK_ESCROW,
                LOCK_SPENDABLE as _LOCK_SPENDABLE,
                build_coinbase_tx as _build_coinbase_tx,
                validate_utxo_tx as _validate_utxo_tx,
            )
            _height = height
            _subsidy_units = to_units(subsidy)
            _commons_u, _producer_u, _work_u = split_subsidy(_subsidy_units)
            _window = utxo_window_of_height(_height)
            _window_end = _window * WINDOW_BLOCKS
            _maturity = _window_end + WINDOW_BLOCKS
            _producer_addr = block["header"]["producer"]
            from .signing import COMMONS_ADDRESS as _COMMONS_ADDR
            _commons_addr = _COMMONS_ADDR
            # UTXO tx fees in this block, validated against the set.
            _fees_u = 0
            _spent = set()
            # Exit effect converts bond and escrow coin records
            # to spendable before coin transactions in the effect
            # block validate, mirroring validation simulation.
            # Commons records never convert. Bond issuance tracking
            # clears for due exits, so a rejoin life can receive a
            # fresh bond record at later settlement.
            if bond_releases:
                for _out in utxo_set.outputs.values():
                    if _out.get("address") in bond_releases and _out.get(
                        "lock"
                    ) in (_LOCK_BOND, _LOCK_ESCROW):
                        _out["lock"] = _LOCK_SPENDABLE
                for _addr in bond_releases:
                    utxo_bond_issued.discard(_addr)
            _activated_addrs = set()
            if self.activation_on:
                _activated_addrs = {
                    a
                    for a, r in activation.items()
                    if r.get("activated") or r.get("exited")
                }
            else:
                _activated_addrs = {o["address"] for o in utxo_set.outputs.values()}
            for _tx in block["txs"]:
                if not ("inputs" in _tx and "outputs" in _tx and "version" in _tx):
                    continue
                _ok, _reason, _fee = _validate_utxo_tx(
                    _tx, utxo_set, _height, _spent, _activated_addrs)
                if not _ok:
                    return None, False, "utxo tx: %s" % _reason
                _fees_u += _fee
                for _inp in _tx["inputs"]:
                    _spent.add((_inp["txid"], int(_inp["vout"])))
                    utxo_set.spend((_inp["txid"], int(_inp["vout"])))
                for _vout, _out in enumerate(_tx["outputs"]):
                    utxo_set.add(_tx["txid"], _vout, {
                        "amount": int(_out["amount"]), "address": _out["address"],
                        "lock": _out.get("lock", _LOCK_SPENDABLE), "maturity_height": 0})
            # Accumulate this block work pool for its window.
            _pool = utxo_window_pool.get(_window, 0)
            if self.activation_on:
                # Pre-activation producer share redirects to work pool.
                _prod_rec = activation.get(_producer_addr, {})
                if not _prod_rec.get("activated"):
                    _pool += _producer_u
                    _producer_u_for_coinbase = 0
                else:
                    _producer_u_for_coinbase = _producer_u
            else:
                _producer_u_for_coinbase = _producer_u
            _pool += _work_u
            utxo_window_pool[_window] = _pool
            _claims = dict(block.get("work_claims", {}))
            for _addr, _claim in _claims.items():
                if _claim > 0:
                    _w = utxo_window_work.setdefault(_window, {})
                    _w[_addr] = _w.get(_addr, 0.0) + float(_claim)
            # Settlement: first block at/after window_end + delay.
            _settlement_work = []
            _settlement_extra = 0
            for _w in sorted(list(utxo_window_pool.keys())):
                if _w in utxo_settled:
                    continue
                if _height < settlement_height(_w):
                    continue
                _work_pool = utxo_window_pool[_w]
                _credited = utxo_window_work.get(_w, {})
                _outs, _new_pending, _rem = distribute_work(
                    _work_pool, _credited, utxo_pending_dust)
                utxo_pending_dust = _new_pending
                _settlement_extra += _rem
                for _addr, _amt in _outs:
                    _settlement_work.append((_addr, _amt))
                utxo_settled.add(_w)
                # Settled pool leaves pending accounting; dust stays
                # in utxo_pending_dust until it reaches dust size.
                utxo_window_pool[_w] = 0
            # Build coinbase UTXO outputs for this block.
            _cb = _build_coinbase_tx(
                _height, _subsidy_units, _producer_addr, _fees_u,
                _commons_addr, _maturity,
                work_outputs=[], settlement_producer_extra=0)
            # Normal coinbase: commons + producer only.
            for _vout, _out in enumerate(_cb["outputs"]):
                if _out["lock"] == _LOCK_COMMONS:
                    _amt = int(_out["amount"])
                elif self.activation_on and not activation.get(_producer_addr, {}).get("activated"):
                    # Pre-activation producer share redirects to work
                    # pool (already added above); only fees stay with
                    # the producer, matching legacy fee handling.
                    _amt = int(_fees_u)
                else:
                    _amt = int(_out["amount"])
                if _amt > 0:
                    utxo_set.add(_cb["txid"], _vout, _out if _amt == int(_out["amount"]) else dict(_out, amount=_amt))
            # Settlement work outputs, split bond/escrow for unactivated.
            if _settlement_work:
                _settle_txid = "settle-%d-%s" % (_height, h[:12])
                # Sequential vouts: a bond split emits two outputs, so
                # index-derived vouts collide and overwrite outputs.
                _vout = 0
                for _addr, _amt in _settlement_work:
                    _record = activation.get(_addr, {}) if self.activation_on else {}
                    _activated = (
                        bool(_record.get("activated") or _record.get("exited"))
                        if self.activation_on else True
                    )
                    if self.activation_on and not _activated:
                        # Escrow-locked work, with bond split at 5 coins.
                        _escrow_total = _amt
                        if _addr not in utxo_bond_issued and _escrow_total >= 5 * 100_000_000:
                            utxo_set.add(_settle_txid, _vout, {
                                "amount": 5 * 100_000_000, "address": _addr,
                                "lock": _LOCK_BOND, "maturity_height": _height})
                            _vout += 1
                            if _escrow_total > 5 * 100_000_000:
                                utxo_set.add(_settle_txid, _vout, {
                                    "amount": _escrow_total - 5 * 100_000_000, "address": _addr,
                                    "lock": _LOCK_ESCROW, "maturity_height": _height})
                                _vout += 1
                            utxo_bond_issued.add(_addr)
                        else:
                            utxo_set.add(_settle_txid, _vout, {
                                "amount": _amt, "address": _addr,
                                "lock": _LOCK_ESCROW, "maturity_height": _height})
                            _vout += 1
                    else:
                        utxo_set.add(_settle_txid, _vout, {
                            "amount": _amt, "address": _addr,
                            "lock": _LOCK_SPENDABLE, "maturity_height": _height})
                        _vout += 1
                if _settlement_extra > 0:
                    # Remainder to settlement producer: add to this
                    # block producer output (create if it was zero).
                    _found = False
                    for _key, _out in list(utxo_set.outputs.items()):
                        if _key[0] == _cb["txid"] and _out["address"] == _producer_addr and _out["lock"] == _LOCK_SPENDABLE:
                            _out["amount"] = int(_out["amount"]) + int(_settlement_extra)
                            _found = True
                            break
                    if not _found:
                        utxo_set.add(_cb["txid"], 99, {
                            "amount": int(_settlement_extra), "address": _producer_addr,
                            "lock": _LOCK_SPENDABLE, "maturity_height": _maturity})
            utxo_hashes[_height] = utxo_set.hash()
            prev = block
        held = sum(balances.values()) + commons + escrow_total(activation)
        if abs(held - issued) > TOL:
            return None, False, "conservation failed on replay"
        _utxo_state = {
            "utxo_set": utxo_set, "utxo_hashes": utxo_hashes,
            "pending_work": dict(utxo_window_pool), "pending_dust": dict(utxo_pending_dust),
            "settled_windows": set(utxo_settled), "bond_issued": set(utxo_bond_issued),
        }
        return (balances, seen, issued, commons, registry, nullifiers, activation, _utxo_state), True, ""

    def _adopt(self, tip, state):
        if len(state) == 8:
            balances, seen, issued, commons, registry, nullifiers, activation, utxo_state = state
        else:
            balances, seen, issued, commons, registry, nullifiers, activation = state
            utxo_state = None
        self.tip_hash = tip
        self.height = self.blocks[tip]["header"]["height"]
        self.balances = balances
        self.seen_txids = seen
        self.total_issued = issued
        self.commons = commons
        self.systems = registry
        self.seen_nullifiers = nullifiers
        self.activation = activation
        if utxo_state is not None:
            self.utxo_set = utxo_state["utxo_set"]
            self.utxo_hashes = utxo_state["utxo_hashes"]
            self.utxo_pending_work = utxo_state["pending_work"]
            self.utxo_pending_dust = utxo_state["pending_dust"]
            self.utxo_settled_windows = utxo_state["settled_windows"]
            self.utxo_bond_issued = utxo_state["bond_issued"]

    # -- headers ---------------------------------------------------------------
    def add_header(self, header):
        """Returns (status, reason). Status: new, known, orphan, invalid.

        Structural checks run before hashing or orphan storage
        (v029), so malformed peer headers reject without raising
        and never occupy the orphan pool. Orphan status covers
        structurally sound headers with an unknown parent only.
        """
        if header == GENESIS_BLOCK["header"]:
            return "known", ""
        ok, reason = header_structure_ok(
            header, difficulty_enabled=self.difficulty_on
        )
        if not ok:
            return "invalid", reason
        if header["height"] == 0:
            return "invalid", "genesis header mismatch"
        h = hash_header(header)
        if h in self.headers:
            return "known", ""
        prev = header["prev_hash"]
        if prev not in self.headers:
            if len(self.orphan_headers) >= MAX_ORPHANS:
                self.orphan_headers.pop(next(iter(self.orphan_headers)))
            self.orphan_headers[h] = header
            return "orphan", ""
        ancestor_hashes = self.header_chain_hashes_to(prev)
        if not ancestor_hashes:
            return "orphan", ""
        ancestors = [self.headers[ah] for ah in ancestor_hashes]
        ok, reason = validate_header(
            header, self.headers[prev],
            ancestors=ancestors,
            difficulty_config=self.difficulty_config,
        )
        if not ok:
            return "invalid", reason
        self.headers[h] = header
        self._header_work[h] = self.header_work(prev) + self._work_of(header)
        self.header_children.setdefault(prev, []).append(h)
        self._drain_orphan_headers()
        return "new", ""

    def _drain_orphan_headers(self):
        progress = True
        while progress:
            progress = False
            for h, header in list(self.orphan_headers.items()):
                # Membership recheck: add_header drains
                # recursively, so an inner drain can remove
                # entries the outer snapshot still lists.
                # Deleting twice raised KeyError, swallowed by
                # send error handling, and stalled fork
                # recovery mid-sync (v028 cold-start test).
                if h not in self.orphan_headers:
                    continue
                if not isinstance(header, dict):
                    del self.orphan_headers[h]
                    continue
                if header.get("prev_hash") in self.headers:
                    del self.orphan_headers[h]
                    self.add_header(header)
                    progress = True

    # -- blocks -----------------------------------------------------------------
    def _store_orphan_block(self, h, block):
        """Store one orphan block inside count and byte caps.

        Count alone allowed 100 orphans at the 2 MB block cap:
        200 MB of peer-controlled storage, persisted to disk.
        Byte cap evicts oldest first, same order as count cap.
        """
        try:
            size = len(canonical_json(block).encode())
        except (TypeError, ValueError, RecursionError):
            return False
        if h in self.orphan_blocks:
            return True
        while self.orphan_blocks and (
            len(self.orphan_blocks) >= MAX_ORPHANS
            or self.orphan_block_bytes + size > MAX_ORPHAN_BLOCK_BYTES
        ):
            oldest = next(iter(self.orphan_blocks))
            evicted = self.orphan_blocks.pop(oldest)
            try:
                self.orphan_block_bytes -= len(
                    canonical_json(evicted).encode())
            except (TypeError, ValueError, RecursionError):
                pass
        if size > MAX_ORPHAN_BLOCK_BYTES:
            return False
        self.orphan_blocks[h] = block
        self.orphan_block_bytes += size
        return True

    def _drop_orphan_block(self, h):
        block = self.orphan_blocks.pop(h, None)
        if block is not None:
            try:
                self.orphan_block_bytes -= len(
                    canonical_json(block).encode())
            except (TypeError, ValueError, RecursionError):
                pass
            if self.orphan_block_bytes < 0:
                self.orphan_block_bytes = 0
        return block

    def add_block(self, block):
        """Returns (status, reason).

        Status: accepted (new active tip or new side branch), orphan,
        duplicate, invalid.

        Pruning runs once, after the outermost acceptance and
        its orphan drain complete (v034). Inner adds from drain
        skip pruning, so a restored deep body stays present
        while every waiting orphan child retries; a branch that
        wins during drain lands on the active chain and never
        prunes, and a branch still side and deep prunes again
        at the end of the same call.
        """
        self._add_block_depth += 1
        try:
            status, reason = self._add_block_inner(block)
        finally:
            self._add_block_depth -= 1
        if self._add_block_depth == 0 and status == "accepted":
            self.prune_side_branches()
        return status, reason

    def _add_block_inner(self, block):
        if not isinstance(block, dict) or not isinstance(
                block.get("header"), dict):
            return "invalid", "malformed block"
        header = block["header"]
        if not isinstance(header.get("height"), int) or isinstance(
                header.get("height"), bool):
            return "invalid", "malformed block header"
        if header["height"] != 0 and not isinstance(
                header.get("prev_hash"), str):
            return "invalid", "malformed block header"
        if not isinstance(block.get("txs"), list) or not isinstance(
                block.get("payouts"), dict) or not isinstance(
                block.get("work_claims"), dict):
            return "invalid", "malformed block body"
        if header["height"] == 0:
            # v029: a forged height-0 block previously replayed as
            # genesis and adopted as tip. Exact genesis only.
            if block != GENESIS_BLOCK:
                return "invalid", "genesis block mismatch"
            return "duplicate", ""
        ok, reason = header_structure_ok(
            header, difficulty_enabled=self.difficulty_on
        )
        if not ok:
            return "invalid", reason
        try:
            h = block_hash(block)
        except (TypeError, ValueError):
            return "invalid", "malformed block"
        # Pruned hashes are absent from blocks by design (v034),
        # so re-delivery reaches validation and restore below
        # instead of reporting duplicate.
        if h in self.blocks:
            return "duplicate", ""
        if header["height"] != 0:
            status, reason = self.add_header(header)
            if status == "invalid":
                return "invalid", reason
            if status == "orphan":
                self._store_orphan_block(h, block)
                return "orphan", ""
        parent = header["prev_hash"]
        if header["height"] != 0 and parent not in self.blocks:
            self._store_orphan_block(h, block)
            return "orphan", ""
        self.blocks[h] = block
        chain = self.chain_hashes_to(h)
        if not chain:
            # Parent body present, deeper ancestor body missing
            # or pruned (v034): candidate needs bodies, never
            # invalid. Store as orphan so drain retries after
            # the missing ancestor restores.
            del self.blocks[h]
            self._store_orphan_block(h, block)
            return "orphan", ""
        state, ok, reason = self.replay(chain)
        if not ok:
            del self.blocks[h]
            return "invalid", reason
        # Restored pruned body (v034): marker clears on valid
        # storage. End-of-call pruning re-adds the marker when
        # the branch stays side and deep.
        self.pruned_blocks.discard(h)
        candidate_work = self.block_work(h)
        active_work = self.block_work(self.tip_hash)
        if candidate_work > active_work:
            self._adopt(h, state)
        # Drain after every acceptance, not only tip adoption:
        # fork-recovery blocks land as a side branch first, and
        # orphan children of a side-branch block must retry or
        # recovery stalls below the honest tip (v028).
        self._drain_orphan_blocks()
        return "accepted", ""

    def _drain_orphan_blocks(self):
        progress = True
        while progress:
            progress = False
            for h, block in list(self.orphan_blocks.items()):
                if h not in self.orphan_blocks:
                    continue
                # Retry only when the full body chain to the
                # parent is present. A parent body beside a
                # pruned deeper ancestor (v034) keeps the orphan
                # stored until the ancestor restores; retrying
                # early would re-orphan in a drain loop.
                if self.missing_body_ancestor(
                    block["header"]["prev_hash"]
                ) is None:
                    self._drop_orphan_block(h)
                    self.add_block(block)
                    progress = True

    def check_conservation(self):
        held = sum(self.balances.values()) + self.commons + escrow_total(self.activation)
        return abs(held - self.total_issued) < TOL, held

    # -- queries ------------------------------------------------------------------
    def get_headers(self, from_height, max_n):
        """Active-chain headers above from_height, oldest first."""
        chain = self.chain_hashes_to(self.tip_hash)
        out = []
        for h in chain:
            header = self.blocks[h]["header"]
            if header["height"] > from_height:
                out.append(header)
            if len(out) >= max_n:
                break
        return out

    def get_block(self, h):
        return self.blocks.get(h)

    def tip_info(self):
        default = (
            self.difficulty_config.initial_bits if self.difficulty_on else TARGET_BITS
        )
        return {
            "height": self.height,
            "tip": self.tip_hash,
            "work": self.block_work(self.tip_hash),
            "bits": bits_of_header(
                self.blocks[self.tip_hash]["header"], default=default
            ),
            "difficulty_enabled": self.difficulty_on,
        }
