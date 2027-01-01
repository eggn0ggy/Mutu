"""Full node: handshake, sync, validation gating, relay, mining.

Locking rule: state changes happen under one reentrant lock. Outbound
messages are collected during locked handling and sent after the lock is
released, so synchronous transports cannot deadlock on reentrant delivery.
Mining performs proof of work outside the lock and discards stale work if
the tip moved during mining.
"""

import secrets
import threading
import time as _time

from .activation import (
    count_activated,
    due_exit_addresses,
    escrow_total,
)
from .block import GENESIS_HASH, block_hash, build_block, mine_header
from .chain import ChainState
from .daa import TEST_ROOTS, is_registration
from .exit_tx import is_exit_tx, validate_exit_tx
from .difficulty import (
    config_or_default,
    difficulty_on,
    median_time_past,
    required_bits,
)
from .mempool import Mempool
from .messages import (
    addr_msg,
    block_msg,
    headers_msg,
    tx_msg,
    version_msg,
)
from .params import (
    MAX_ADDR_ACCEPTED_PER_CONN,
    MAX_ADDRS_PER_MSG,
    FEELER_INTERVAL_SEC,
    MAX_FEELERS,
    MAX_HEADERS_PER_MSG,
    MAX_MSG_PER_SEC,
    MAX_ORPHANS_PER_PEER,
    MAX_PEERS_IN,
    MAX_PEERS_OUT,
    MAX_REGISTRATIONS_PER_BLOCK,
    MAX_TXS_PER_BLOCK,
    PROTOCOL_VERSION,
    SIDE_BRANCH_PRUNE_DEPTH,
    TARGET_BITS,
    cap_of_height,
    subsidy_of_height,
)
from .peer import PeerManager
from .signing import address_of_pub, create_tx
from .validation import (
    compute_activation_payouts,
    compute_payouts,
    is_utxo_tx,
    prepare_block_state,
    resolve_registrations,
    validate_registration,
)


def _short(value, length=12):
    value = str(value)
    return value[:length]


class Node:
    def __init__(
        self,
        transport,
        node_id,
        systems,
        system_id=None,
        wallet_priv=None,
        wallet_pub=None,
        services=None,
        max_msg_per_sec=MAX_MSG_PER_SEC,
        log=None,
        roots=None,
        activation_config=None,
        difficulty_config=None,
        prune_depth=SIDE_BRANCH_PRUNE_DEPTH,
    ):
        self.transport = transport
        self.node_id = node_id
        self.systems = list(systems)
        self.system_by_addr = {s["address"]: s for s in self.systems}
        self.roots = roots if roots is not None else TEST_ROOTS
        self.system_id = system_id
        self.wallet_priv = wallet_priv
        self.wallet_pub = wallet_pub
        self.services = services or ["relay"]
        self.max_msg_per_sec = max_msg_per_sec
        self.activation_config = activation_config
        self.activation_on = (
            activation_config is not None and getattr(activation_config, "enabled", False)
        )
        # v034: difficulty on by default. A missing config
        # resolves to the default enabled config; only an
        # explicit disabled config selects legacy fixed
        # difficulty. Chain receives the resolved config, so
        # node and chain modes can never disagree.
        self.difficulty_config = config_or_default(difficulty_config)
        self.difficulty_on = difficulty_on(self.difficulty_config)
        # Side-branch prune depth (v034): local storage policy
        # passed to the chain. None or 0 disables pruning.
        self.prune_depth = prune_depth
        self.chain = ChainState(
            self.systems, roots=self.roots, activation_config=activation_config,
            difficulty_config=self.difficulty_config,
            prune_depth=prune_depth,
        )
        self.mempool = Mempool()
        self.peers = PeerManager()
        self.last_pong_nonce = None
        self._dead_conns = set()
        # v028: dials in flight, addr -> (source, feeler). Transport
        # callbacks fire inside connect(), so direction marks land
        # before dialing. Unmarked connections count as inbound.
        self._pending_outbound = {}
        self._last_feeler_at = 0.0
        self._lock = threading.RLock()
        self._running = False
        self._stop_event = threading.Event()
        self._mine_thread = None
        self._ping_thread = None
        self._mine_interval = 5.0
        self._mine_enabled = False
        self.stratum_controller = None
        self.log = log or (lambda msg: print("[%s] %s" % (_time.strftime("%H:%M:%S"), msg), flush=True))

    # -- lifecycle -------------------------------------------------------------
    def start(self):
        self._running = True
        self.transport.start(
            on_message=self.handle_message,
            on_peer_connected=self.handle_peer_connected,
            on_peer_down=self.handle_peer_down,
        )
        self._ping_thread = threading.Thread(target=self._ping_loop, daemon=True)
        self._ping_thread.start()

    def stop(self):
        self._running = False
        self._stop_event.set()
        self.transport.stop()

    def connect(self, addr, source="configured", feeler=False):
        """Dial one peer address. Returns conn_id or None.

        v028 peer policy, proposal under founder trust
        instruction, veto stands: banned addresses refuse,
        duplicate addresses return the existing connection
        instead of wasting a slot, regular outbound dials cap
        at MAX_PEERS_OUT, feeler probes cap at MAX_FEELERS and
        hold no regular slot. Failed dials record failure for
        selection backoff.
        """
        with self._lock:
            if addr in self.peers.banned_addrs:
                return None
            existing = self.peers.by_addr(addr)
            if existing is not None:
                return existing.conn_id
            if feeler:
                if len(self.peers.feeler_peers()) >= MAX_FEELERS:
                    return None
            elif len(self.peers.outbound_peers()) >= MAX_PEERS_OUT:
                return None
            self._pending_outbound[addr] = (source, feeler)
        conn_id = self.transport.connect(addr)
        with self._lock:
            self._pending_outbound.pop(addr, None)
            if conn_id is None:
                self.peers.record_try_failure(addr)
        return conn_id

    def dial_preferred(self, target=MAX_PEERS_OUT, feeler=True):
        """Fill outbound slots from the address book. Returns dialed addrs.

        Selection order and diversity rules live in
        PeerManager.select_outbound: anchors first, then tried,
        then new round-robin across gossip sources, per-source
        cap across connected plus selected. One feeler probe
        runs when regular slots stand full, promoting a
        reachable new address into tried for later fills.
        """
        dialed = []
        with self._lock:
            slots = target - len(self.peers.outbound_peers())
            connected = {p.addr for p in self.peers.peers.values()}
            # Oversample candidates: a dead anchor or stale entry
            # must not consume a fill pass while reachable
            # entries wait behind selection order.
            picks = self.peers.select_outbound(connected, slots + 8)
            sources = {addr: self.peers.source_of(addr) for addr in picks}
        for addr in picks:
            if len(dialed) >= slots:
                break
            if self.connect(addr, source=sources[addr]) is not None:
                dialed.append(addr)
        if feeler and _time.time() - self._last_feeler_at >= FEELER_INTERVAL_SEC:
            with self._lock:
                full = len(self.peers.outbound_peers()) >= target
                connected = {p.addr for p in self.peers.peers.values()}
                probe = self.peers.select_feeler(connected) if full else None
                probe_source = self.peers.source_of(probe) if probe else None
            if probe is not None:
                self._last_feeler_at = _time.time()
                if self.connect(probe, source=probe_source, feeler=True) is not None:
                    dialed.append(probe)
        return dialed

    def start_mining(self, interval=5.0):
        self._mine_interval = interval
        self._mine_enabled = True
        self._mine_thread = threading.Thread(target=self._mine_loop, daemon=True)
        self._mine_thread.start()

    # -- transport callbacks ------------------------------------------------------
    def handle_peer_connected(self, conn_id, addr):
        disconnect = False
        send_version = False
        with self._lock:
            self._dead_conns.discard(conn_id)
            pending = self._pending_outbound.get(addr)
            existing = self.peers.get(conn_id)
            # A placeholder entry with addr "?" comes from message
            # dispatch racing ahead of the connected callback on
            # synchronous transports. Placeholder presence must
            # not bypass the inbound cap, and placeholders do not
            # count toward the cap total.
            established_inbound = [
                p for p in self.peers.inbound_peers()
                if p.conn_id != conn_id and p.addr != "?"
            ]
            if addr in self.peers.banned_addrs:
                disconnect = True
            elif (
                pending is None
                and (existing is None or existing.addr == "?")
                and len(established_inbound) >= MAX_PEERS_IN
            ):
                # v028: inbound cap enforced. MAX_PEERS_IN existed
                # as a parameter with no enforcement; the v027
                # baseline probe accepted 40 inbound peers.
                # Outbound dials and anchors stay unaffected, so
                # an inbound flood cannot block dialing honest
                # anchors.
                self.log("inbound peer limit reached, dropping: %s" % addr)
                disconnect = True
            if disconnect:
                self.peers.remove(conn_id)
                self._dead_conns.add(conn_id)
            else:
                peer = self.peers.get(conn_id)
                if peer is None:
                    peer = self.peers.add(conn_id, addr)
                    self.log("peer connected: %s" % addr)
                else:
                    peer.addr = addr
                if pending is not None:
                    peer.direction = "out"
                    peer.source, peer.feeler = pending
                if not peer.version_sent:
                    peer.version_sent = True
                    send_version = True
        if disconnect:
            self.transport.disconnect(conn_id)
            return
        if send_version:
            self._send(conn_id, "version", self._version_payload())

    def connected_peer_addrs(self):
        """Addresses of currently connected peers, for reconnect checks."""
        with self._lock:
            return {peer.addr for peer in self.peers.peers.values()}

    def handle_peer_down(self, conn_id):
        with self._lock:
            self._dead_conns.add(conn_id)
            peer = self.peers.remove(conn_id)
            if peer is not None:
                now = _time.time()
                age = now - peer.connected_at
                idle = now - peer.last_seen
                self.log(
                    "peer down: %s (after %.1fs, idle %.1fs)"
                    % (peer.addr, age, idle)
                )
                if peer.direction == "out" and peer.verack_received:
                    # v028: connected time feeds anchor ranking.
                    # Long-lived outbound peers become anchors and
                    # redial first after restart.
                    self.peers.record_connected(peer.addr, age)
                    self.peers.refresh_anchors()

    def handle_message(self, conn_id, msg_type, payload):
        with self._lock:
            if conn_id in self._dead_conns:
                return
            outbox, disconnects = self._dispatch(conn_id, msg_type, payload)
        for target, mtype, mpayload in outbox:
            self._send(target, mtype, mpayload)
        for target in disconnects:
            # Dead-mark before disconnect: a banned or dropped
            # connection must not resurrect as a fresh peer entry
            # when later messages arrive on the same conn id
            # (v030 fuzz find). handle_peer_connected clears the
            # mark for a genuine redial on a reused id.
            with self._lock:
                self._dead_conns.add(target)
                self.peers.remove(target)
            self.transport.disconnect(target)

    # -- message dispatch (called with the lock held) -------------------------------
    def _dispatch(self, conn_id, msg_type, payload):
        peer = self.peers.get(conn_id)
        if peer is None:
            peer = self.peers.add(conn_id, "?")
        if not isinstance(msg_type, str) or not isinstance(payload, dict):
            return self._ban_locked(conn_id, peer, "malformed message")
        if msg_type in ("block", "headers"):
            # v020 exempted sync payloads from the flood limit: a
            # peer syncing a long chain used to ban its own sync
            # peer mid-download, because getdata replies arrive as
            # one message per block. v030 keeps the burst allowance
            # and bounds sustained sync traffic with a token bucket
            # (peer.record_sync_message), so duplicate and orphan
            # floods ban while honest download bursts pass. Blocks
            # and headers still validate before acceptance; invalid
            # ones ban through their own path.
            if peer.record_sync_message():
                return self._ban_locked(conn_id, peer, "sync flooding")
        elif msg_type == "getdata":
            hashes = payload.get("hashes")
            cost = 1 + (min(len(hashes), 200) // 50 if isinstance(hashes, list) else 0)
            if peer.record_message(self.max_msg_per_sec, cost=cost):
                return self._ban_locked(conn_id, peer, "flooding")
        elif peer.record_message(self.max_msg_per_sec):
            return self._ban_locked(conn_id, peer, "flooding")
        handler = {
            "version": self._on_version,
            "verack": self._on_verack,
            "getheaders": self._on_getheaders,
            "headers": self._on_headers,
            "getdata": self._on_getdata,
            "block": self._on_block,
            "tx": self._on_tx,
            "addr": self._on_addr,
            "ping": self._on_ping,
            "pong": self._on_pong,
        }.get(msg_type)
        if handler is None:
            return [], []
        return handler(conn_id, peer, payload)

    def _ban_locked(self, conn_id, peer, reason):
        if peer.node_id:
            self.peers.banned_node_ids.add(peer.node_id)
        self.peers.banned_addrs.add(peer.addr)
        # v028: banned address leaves book and anchors, so
        # selection and gossip never offer a banned peer again.
        # Other entries, honest anchors included, stay untouched.
        self.peers.forget(peer.addr)
        self.peers.remove(conn_id)
        self.log("banned peer %s: %s" % (peer.addr, reason))
        return [], [conn_id]

    def _relay_except(self, sender_conn, msg_type, payload):
        return [
            (cid, msg_type, payload)
            for cid in self.peers.conn_ids()
            if cid != sender_conn
        ]

    def _sync_registry(self):
        """Refresh the node system list from the chain tip registry.

        The chain owns the registry: it advances through registration
        transactions on the active tip. Mining, status, and relay
        decisions read the synced list, never a stale startup list.
        Callers hold the node lock.
        """
        self.systems = list(self.chain.systems)
        self.system_by_addr = {s["address"]: s for s in self.systems}

    def _prune_pool_locked(self):
        """Prune pooled registrations and exits against the tip.

        Exit context travels with registration pruning, so a
        rejoin caught inside cooldown by a confirmed exit drops
        from the pool instead of poisoning a later template.
        Callers hold the node lock.
        """
        self.mempool.prune_registrations(
            self.chain.systems,
            self.chain.seen_nullifiers,
            self.chain.seen_txids,
            self.roots,
            activation=self.chain.activation if self.activation_on else None,
            height=self.chain.height + 1,
            activation_config=self.activation_config,
        )
        if self.activation_on:
            self.mempool.prune_exits(
                self.chain.systems,
                self.chain.activation,
                self.chain.seen_txids,
                self.activation_config,
            )

    def _version_payload(self):
        return version_msg(
            self.node_id,
            self.chain.height,
            self.chain.tip_hash,
            GENESIS_HASH,
            self.services,
        )

    def _on_version(self, conn_id, peer, payload):
        # Strict handshake shape (v030): an unhashable node id
        # raised inside dispatch, and unbounded height, tip, and
        # services values rode into peer state and status output.
        node_id_raw = payload.get("node_id")
        height_raw = payload.get("height", 0)
        tip_raw = payload.get("tip")
        services_raw = payload.get("services", [])
        if (
            not isinstance(node_id_raw, str)
            or not (1 <= len(node_id_raw) <= 128)
            or not isinstance(height_raw, int)
            or isinstance(height_raw, bool)
            or not (0 <= height_raw <= 2**31)
            or not (tip_raw is None or (isinstance(tip_raw, str) and len(tip_raw) <= 128))
            or not isinstance(services_raw, list)
            or len(services_raw) > 16
            or not all(isinstance(v, str) and len(v) <= 32 for v in services_raw)
        ):
            return [], [conn_id]
        if payload.get("version") != PROTOCOL_VERSION:
            return [], [conn_id]
        if payload.get("genesis") != GENESIS_HASH:
            self.log("peer on different network, dropping: %s" % peer.addr)
            return [], [conn_id]
        node_id = payload.get("node_id")
        if node_id == self.node_id:
            return [], [conn_id]
        if node_id in self.peers.banned_node_ids:
            return [], [conn_id]
        existing = self.peers.by_node_id(node_id)
        if existing is not None and existing.conn_id != conn_id:
            return [], [conn_id]
        peer.node_id = node_id
        if peer.direction == "out":
            entry = self.peers.tried_addrs.get(peer.addr)
            if entry is not None and node_id:
                entry["node_id"] = node_id
        peer.height = payload.get("height", 0)
        peer.tip = payload.get("tip")
        peer.services = payload.get("services", [])
        peer.version_received = True
        outbox = [(conn_id, "verack", {})]
        if not peer.version_sent:
            peer.version_sent = True
            outbox.append((conn_id, "version", self._version_payload()))
        self.log("handshake with %s (height %s)" % (_short(node_id), peer.height))
        return outbox, []

    def _on_verack(self, conn_id, peer, payload):
        peer.verack_received = True
        disconnects = []
        if peer.direction == "out":
            # v028: completed outbound handshake proves a dialable
            # address. Promotion into tried plus anchor refresh
            # records history an eclipse attempt must overcome.
            # Inbound addresses never promote: Tor inbound reads
            # as loopback with an ephemeral port, not a dialable
            # onion address.
            connected = {p.addr for p in self.peers.peers.values()}
            self.peers.promote_tried(
                peer.addr, source=peer.source, node_id=peer.node_id,
                protected=connected,
            )
            self.peers.refresh_anchors()
            if peer.feeler:
                # Feeler goal reached: reachability proven and
                # recorded. Regular slots stay with regular
                # peers; a later fill dials the promoted entry.
                disconnects = [conn_id]
        outbox = [
            (conn_id, "getheaders", {"from_height": self.chain.height, "max": MAX_HEADERS_PER_MSG}),
            (conn_id, "addr", addr_msg(self.peers.gossip_sample(peer.addr))),
        ]
        return outbox, disconnects

    def _on_getheaders(self, conn_id, peer, payload):
        from_height = payload.get("from_height", 0)
        max_n = payload.get("max", MAX_HEADERS_PER_MSG)
        if (
            not isinstance(from_height, int) or isinstance(from_height, bool)
            or not isinstance(max_n, int) or isinstance(max_n, bool)
        ):
            return [(conn_id, "headers", headers_msg([]))], []
        from_height = max(0, from_height)
        max_n = max(0, min(max_n, MAX_HEADERS_PER_MSG))
        headers = self.chain.get_headers(from_height, max_n)
        return [(conn_id, "headers", headers_msg(headers))], []

    def _orphan_gate(self, peer, orphan_hash, prev_hash):
        """Per-peer orphan cap check before orphan storage (v030).

        One peer filling the shared orphan pool evicted honest
        orphans first-in-first-out. A peer may hold at most
        MAX_ORPHANS_PER_PEER live orphans; entries that connected
        or evicted stop counting. Returns False when the cap is
        full and the new orphan must drop before storage.
        """
        live = set(self.chain.orphan_blocks) | set(self.chain.orphan_headers)
        peer.orphan_hashes &= live
        if prev_hash in self.chain.blocks or prev_hash in self.chain.headers:
            return True
        if orphan_hash in peer.orphan_hashes:
            return True
        if len(peer.orphan_hashes) >= MAX_ORPHANS_PER_PEER:
            return False
        peer.orphan_hashes.add(orphan_hash)
        return True

    def _on_headers(self, conn_id, peer, payload):
        headers = payload.get("headers", [])
        if not isinstance(headers, list):
            return self._ban_locked(conn_id, peer, "malformed headers")
        headers = headers[:MAX_HEADERS_PER_MSG]
        saw_invalid = False
        saw_orphan = False
        for header in headers:
            if isinstance(header, dict) and isinstance(
                header.get("prev_hash"), str
            ):
                from .block import hash_header as _hash_header
                try:
                    _hh = _hash_header(header)
                except (TypeError, ValueError, RecursionError):
                    _hh = None
                if _hh is not None and not self._orphan_gate(
                    peer, _hh, header["prev_hash"]
                ):
                    saw_orphan = True
                    continue
            status, _reason = self.chain.add_header(header)
            if status == "invalid":
                saw_invalid = True
            elif status == "orphan":
                saw_orphan = True
        if saw_invalid:
            return self._ban_locked(conn_id, peer, "invalid header")
        outbox = []
        best_tip, _work = self.chain.header_tip()
        chain_hashes = self.chain.header_chain_hashes_to(best_tip)
        missing = []
        for h in chain_hashes:
            # Every missing block on the most-work header chain,
            # not only blocks above current height. A victim on
            # an attacker fork needs divergent honest blocks at
            # and below fork height; height-only requests left
            # recovery stuck at the fork tip in the v028
            # cold-start test.
            if h not in self.chain.blocks:
                missing.append(h)
            if len(missing) >= MAX_HEADERS_PER_MSG:
                break
        if missing:
            outbox.append((conn_id, "getdata", {"hashes": missing}))
        elif saw_orphan and not peer.full_sync_requested:
            peer.full_sync_requested = True
            # Orphan headers prove a gap or a fork divergence.
            # Request from genesis so the full header chain can
            # connect. The earlier peer.height guard blocked
            # eclipse recovery: at verack time peer height is
            # still unknown (version arrives after verack), so a
            # victim on an attacker fork never requested the
            # honest header chain and stayed eclipsed after an
            # honest connection. Proven by the v028 cold-start
            # recovery test failing before this change.
            outbox.append((conn_id, "getheaders", {"from_height": 0, "max": MAX_HEADERS_PER_MSG}))
        if not saw_orphan:
            peer.full_sync_requested = False
        return outbox, []

    def _on_getdata(self, conn_id, peer, payload):
        hashes = payload.get("hashes", [])
        if not isinstance(hashes, list):
            return [], []
        outbox = []
        seen = set()
        for h in hashes[:MAX_HEADERS_PER_MSG]:
            if not isinstance(h, str) or len(h) != 64 or h in seen:
                continue
            seen.add(h)
            block = self.chain.get_block(h)
            if block is not None:
                outbox.append((conn_id, "block", block_msg(block)))
        return outbox, []

    def _on_block(self, conn_id, peer, payload):
        block = payload.get("block")
        if block is None:
            return [], []
        if not isinstance(block, dict) or not isinstance(block.get("header"), dict):
            return self._ban_locked(conn_id, peer, "invalid block")
        try:
            h = block_hash(block)
        except (TypeError, ValueError):
            return self._ban_locked(conn_id, peer, "invalid block")
        if h in self.chain.blocks:
            return [], []
        prev_hash = block["header"].get("prev_hash")
        if isinstance(prev_hash, str) and not self._orphan_gate(peer, h, prev_hash):
            # Excess orphans drop silently, never ban (v036).
            # A catching-up node receives live tip blocks far
            # ahead of its height while sync batches fill the
            # gap; those honest blocks are orphans here and
            # filled the per-peer cap, then the ban score
            # banned the only honest peer mid-sync. The cap
            # itself bounds memory; dropped blocks return
            # through normal sync requests once the gap
            # closes. Flooding gains nothing past the cap.
            return [], []
        status, reason = self.chain.add_block(block)
        if status == "invalid":
            self.log("invalid block from %s: %s" % (peer.addr, reason))
            return self._ban_locked(conn_id, peer, "invalid block")
        if status == "orphan":
            # Request the first missing ancestor body (v034):
            # the parent when its body is absent or pruned, or
            # a deeper pruned ancestor when the parent body is
            # present. Orphan status never bans; each restored
            # ancestor orphans in turn and requests the next,
            # cascading to the fork point, then drain adopts.
            parent = block["header"]["prev_hash"]
            target = self.chain.missing_body_ancestor(parent) or parent
            return [(conn_id, "getdata", {"hashes": [target]})], []
        # Only blocks that become the active tip settle mempool transactions.
        # Side-branch blocks leave the mempool untouched.
        if self.chain.tip_hash == h:
            self.mempool.apply_block(block)
        self._prune_pool_locked()
        self._sync_registry()
        self.log(
            "block accepted height %d tip %s"
            % (self.chain.height, _short(self.chain.tip_hash))
        )
        return self._relay_except(conn_id, "block", block_msg(block)), []

    def _activated_addrs(self):
        """Activated address set for UTXO validation at the tip.

        Matches submit_utxo_tx: activation records when activation
        is on, every UTXO address otherwise. Callers hold the lock.
        """
        if self.activation_on:
            return {
                a
                for a, r in self.chain.activation.items()
                if r.get("activated") or r.get("exited")
            }
        return {o["address"] for o in self.chain.utxo_set.outputs.values()}

    def _on_tx(self, conn_id, peer, payload):
        tx = payload.get("tx")
        if tx is None:
            return [], []
        if is_utxo_tx(tx):
            # v019: UTXO txs arriving over the peer wire use the UTXO
            # mempool path, not the legacy balance path. Routing a
            # UTXO tx through legacy validation rejects every valid
            # UTXO spend and bans the sender peer for it.
            ok, reason = self.mempool.add_utxo(
                tx, self.chain.utxo_set, self.chain.height,
                self._activated_addrs())
            if ok:
                return self._relay_except(conn_id, "tx", tx_msg(tx)), []
            if reason == "duplicate txid" or reason.startswith("mempool full"):
                return [], []
            peer.ban_score += 1
            if peer.ban_score >= 10:
                return self._ban_locked(conn_id, peer, "bad transactions")
            return [], []
        if is_registration(tx):
            ok, reason = self.mempool.add_registration(
                tx,
                self.chain.systems,
                self.chain.seen_nullifiers,
                self.chain.seen_txids,
                self.roots,
                activation=(
                    self.chain.activation if self.activation_on else None
                ),
                height=self.chain.height + 1,
                activation_config=self.activation_config,
            )
            if ok:
                return self._relay_except(conn_id, "tx", tx_msg(tx)), []
            if reason in ("duplicate txid", "duplicate nullifier") or reason.startswith("mempool full"):
                return [], []
            peer.ban_score += 1
            if peer.ban_score >= 10:
                return self._ban_locked(conn_id, peer, "bad transactions")
            return [], []
        if is_exit_tx(tx):
            # Exit notices relay like registrations: pool first,
            # relay only on admission, duplicates stay silent.
            ok, reason = self.mempool.add_exit(
                tx,
                self.chain.systems,
                self.chain.activation,
                self.chain.seen_txids,
                self.activation_config,
            )
            if ok:
                return self._relay_except(conn_id, "tx", tx_msg(tx)), []
            if reason in (
                "duplicate txid",
                "duplicate exit notice in mempool",
            ) or reason.startswith("mempool full"):
                return [], []
            peer.ban_score += 1
            if peer.ban_score >= 10:
                return self._ban_locked(conn_id, peer, "bad transactions")
            return [], []
        ok, reason = self.mempool.add(tx, self.chain.balances)
        if ok:
            return self._relay_except(conn_id, "tx", tx_msg(tx)), []
        if reason == "duplicate txid":
            return [], []
        peer.ban_score += 1
        if peer.ban_score >= 10:
            return self._ban_locked(conn_id, peer, "bad transactions")
        return [], []

    def _on_addr(self, conn_id, peer, payload):
        # v028 gossip acceptance bounds, proposal under founder
        # trust instruction, veto stands. Baseline accepted any
        # list from any peer, handshaked or not: one message
        # with 5000 entries evicted honest book entries in the
        # v027 probe. Bounds now: handshaked peers only, first
        # MAX_ADDRS_PER_MSG entries per message, per-connection
        # accepted cap, per-source new-table cap in the book.
        # Source groups by peer node id, falling back to peer
        # address before identification.
        if not peer.version_received:
            return [], []
        addrs = payload.get("addrs", [])
        if not isinstance(addrs, list):
            return [], []
        remaining = MAX_ADDR_ACCEPTED_PER_CONN - peer.addr_accepted
        if remaining <= 0:
            return [], []
        source = peer.node_id or peer.addr
        accepted = self.peers.add_known_addrs(
            addrs[:MAX_ADDRS_PER_MSG][:remaining], source=source
        )
        peer.addr_accepted += accepted
        return [], []

    def _on_ping(self, conn_id, peer, payload):
        nonce = payload.get("nonce")
        if not (
            (isinstance(nonce, str) and len(nonce) <= 64)
            or (isinstance(nonce, int) and not isinstance(nonce, bool)
                and abs(nonce) < 2**63)
        ):
            nonce = None
        return [(conn_id, "pong", {"nonce": nonce})], []

    def _on_pong(self, conn_id, peer, payload):
        self.last_pong_nonce = payload.get("nonce")
        return [], []

    # -- sending ---------------------------------------------------------------------
    def _send(self, conn_id, msg_type, payload):
        try:
            self.transport.send(conn_id, msg_type, payload)
        except Exception as exc:
            self.log("send failed to %s: %s" % (conn_id, exc))

    def _broadcast(self, msg_type, payload):
        for conn_id in self.peers.conn_ids():
            self._send(conn_id, msg_type, payload)

    # -- mining -------------------------------------------------------------------------
    def build_block_template(self, producer=None):
        """Build one unmined block template on the current tip.

        Returns (template, reason). Payouts compute over the effective
        registry: the tip registry plus registrations taken from the
        pool for this block, minus due-exit removals at this
        height, so a miner may register itself in the block it
        produces and a producer due to exit at this height cannot
        mine. Exit notices taken from the pool validate against
        tip state and pack beside registrations under the
        registration cap. Attestation is deferred and gates
        nothing: registered systems mine with or without attested
        status. With an enabled activation config, state prepares
        through prepare_block_state, the same path as validation
        and replay, and payouts gate producer shares on activation:
        a pre-activation producer still mines, but the producer
        share redirects into the work pool. The stratum controller
        builds one template per miner address through this same
        path, so stratum blocks pay exactly what a software-mined
        block would pay at the same tip.
        """
        if producer is None:
            producer = self.system_id
        with self._lock:
            self._sync_registry()
            if producer is None:
                return None, "no mining system configured"
            tip = self.chain.blocks[self.chain.tip_hash]
            height = tip["header"]["height"] + 1
            subsidy = subsidy_of_height(height)
            cap = cap_of_height(height)
            taken = self.mempool.take_for_block(MAX_TXS_PER_BLOCK)
            txs = []
            packed_registrations = 0
            from .validation import is_utxo_tx as _is_utxo_tx
            from .utxo import (
                LOCK_BOND as _LOCK_BOND,
                LOCK_ESCROW as _LOCK_ESCROW,
                LOCK_SPENDABLE as _LOCK_SPENDABLE,
                UTXOSet as _UTXOSet,
                validate_utxo_tx as _validate_utxo_tx,
            )
            _taken_spent = set()
            # Coin set view for this height: due-exit bond and
            # escrow locks convert at effect, so a pooled spend
            # of a released record packs into the effect block.
            _utxo_view = self.chain.utxo_set
            if self.activation_on:
                _due = due_exit_addresses(self.chain.activation, height)
                if _due:
                    _utxo_view = _UTXOSet()
                    _utxo_view.outputs = {
                        key: dict(out)
                        for key, out in self.chain.utxo_set.outputs.items()
                    }
                    for _out in _utxo_view.outputs.values():
                        if _out.get("address") in _due and _out.get(
                            "lock"
                        ) in (_LOCK_BOND, _LOCK_ESCROW):
                            _out["lock"] = _LOCK_SPENDABLE
            for tx in taken:
                if is_registration(tx):
                    # Registration cap (v034): template packs at
                    # most MAX_REGISTRATIONS_PER_BLOCK
                    # registrations. take_for_block already caps
                    # selection; this count stands as a second
                    # guard. Skipped registrations stay pooled
                    # for a later block, never dropped.
                    if packed_registrations >= MAX_REGISTRATIONS_PER_BLOCK:
                        continue
                    ok, _reason = validate_registration(
                        tx,
                        self.chain.systems,
                        self.chain.seen_nullifiers,
                        self.chain.seen_txids,
                        self.roots,
                        activation=(
                            self.chain.activation
                            if self.activation_on else None
                        ),
                        height=height,
                        activation_config=self.activation_config,
                        pending_exits=[
                            (t.get("address"), t.get("identity_pub"))
                            for t in taken
                            if is_exit_tx(t)
                        ],
                    )
                    if not ok:
                        self.mempool.remove(tx["txid"])
                        continue
                    packed_registrations += 1
                if is_exit_tx(tx):
                    ok, _reason = validate_exit_tx(
                        tx,
                        self.chain.systems,
                        self.chain.activation,
                        self.chain.seen_txids,
                        self.activation_config,
                    )
                    if not ok:
                        self.mempool.remove(tx["txid"])
                        continue
                if _is_utxo_tx(tx):
                    _act = self._activated_addrs()
                    _own = {(i["txid"], int(i["vout"])) for i in tx["inputs"]}
                    _spent = (set(self.mempool.pending_outpoints) - _own) | _taken_spent
                    _ok, _reason, _fee = _validate_utxo_tx(
                        tx, _utxo_view, height, _spent, _act)
                    if not _ok:
                        self.mempool.remove(tx["txid"])
                        continue
                    for _inp in tx["inputs"]:
                        _taken_spent.add((_inp["txid"], int(_inp["vout"])))
                txs.append(tx)
            due_exits = []
            if self.activation_on:
                state, ok, reason = prepare_block_state(
                    self.chain.systems,
                    self.chain.activation,
                    txs,
                    height,
                    self.activation_config,
                    self.chain.seen_txids,
                    self.chain.seen_nullifiers,
                    self.roots,
                )
                if not ok:
                    return None, "block state invalid: %s" % reason
                effective = state["effective_registry"]
                due_exits = state["due_exits"]
                activation_for_block = state["activation_for_block"]
            else:
                effective, _nullifiers, ok, reason = resolve_registrations(
                    self.chain.systems,
                    self.chain.seen_nullifiers,
                    self.chain.seen_txids,
                    txs,
                    self.roots,
                )
                if not ok:
                    return None, "registration invalid: %s" % reason
                activation_for_block = None
            if producer not in {s["address"] for s in effective}:
                record = self.chain.activation.get(producer, {})
                if producer in due_exits or record.get("exited"):
                    return None, "mining system exited"
                return None, "mining system not registered"
            if self.activation_on:
                payouts, claims = compute_activation_payouts(
                    subsidy, effective, activation_for_block, producer, cap
                )
            else:
                payouts, claims = compute_payouts(subsidy, effective, producer, cap)
            if self.difficulty_on:
                # Template carries required bits for the tip
                # ancestors, and timestamp clears median-time-past
                # rather than a possibly future-dated parent.
                # Stratum and AxeOS jobs build through this same
                # template, so miner templates carry bits too.
                ancestor_hashes = self.chain.chain_hashes_to(self.chain.tip_hash)
                ancestors = [
                    self.chain.blocks[ah]["header"] for ah in ancestor_hashes
                ]
                bits = required_bits(ancestors, self.difficulty_config)
                timestamp = max(
                    int(_time.time()),
                    median_time_past(ancestors, self.difficulty_config) + 1,
                )
                template = build_block(
                    tip, txs, payouts, claims, producer, timestamp, bits=bits
                )
            else:
                # Explicit legacy mode only: header carries no
                # bits field.
                timestamp = max(int(_time.time()), tip["header"]["timestamp"] + 1)
                template = build_block(
                    tip, txs, payouts, claims, producer, timestamp,
                    bits=None,
                )
            return template, ""

    def _finish_block(self, block):
        """Adopt an already-mined block: validate, apply, relay.

        Returns (ok, reason). Shared by software mining and stratum
        blocks, so both paths validate identically.
        """
        with self._lock:
            if self.chain.tip_hash != block["header"]["prev_hash"]:
                return False, "stale tip during mining"
            status, reason = self.chain.add_block(block)
            if status == "invalid":
                return False, "mined block invalid: %s" % reason
            if status == "duplicate":
                return False, "mined block already known"
            if self.chain.tip_hash == block_hash(block):
                self.mempool.apply_block(block)
            self._prune_pool_locked()
            _act = self._activated_addrs()
            self.mempool.prune_utxo(self.chain.utxo_set, self.chain.height, _act)
            self._sync_registry()
            outbox = self._relay_except(None, "block", block_msg(block))
        for target, mtype, mpayload in outbox:
            self._send(target, mtype, mpayload)
        return True, ""

    def mine_block(self):
        """Build and mine one block on the current tip. Returns (block, reason)."""
        template, reason = self.build_block_template()
        if template is None:
            return None, reason
        header = mine_header(
            template["header"],
            target_bits=template["header"].get("bits", TARGET_BITS),
        )
        block = dict(template)
        block["header"] = header
        ok, reason = self._finish_block(block)
        if not ok:
            return None, reason
        self.log(
            "mined height %d tip %s" % (self.chain.height, _short(self.chain.tip_hash))
        )
        return block, ""

    def submit_stratum_block(self, block):
        """Adopt one stratum-mined block. Returns (ok, reason)."""
        ok, reason = self._finish_block(block)
        if ok:
            self.log(
                "stratum block height %d tip %s"
                % (self.chain.height, _short(self.chain.tip_hash))
            )
        return ok, reason

    def _mine_loop(self):
        while not self._stop_event.is_set():
            if self._mine_enabled:
                block, reason = self.mine_block()
                if block is None and reason not in (
                    "stale tip during mining",
                    "mining system not registered",
                ):
                    self.log("mining paused: %s" % reason)
                    self._mine_enabled = False
            self._stop_event.wait(self._mine_interval)

    def _ping_loop(self):
        while not self._stop_event.is_set():
            if self._stop_event.wait(30.0):
                break
            for conn_id in self.peers.conn_ids():
                self._send(conn_id, "ping", {"nonce": secrets.token_hex(4)})

    # -- transactions ---------------------------------------------------------------------
    def broadcast_registration(self, tx):
        """Relay an already-pooled registration to current peers.

        Used at startup: a node pools its own registration before any
        peer connects, so the first-connection broadcast must relay
        without re-pooling (which would reject it as a duplicate).
        """
        with self._lock:
            outbox = self._relay_except(None, "tx", tx_msg(tx))
        for target, mtype, mpayload in outbox:
            self._send(target, mtype, mpayload)

    def submit_registration(self, tx):
        """Pool and relay one registration transaction.

        Returns (ok, reason). The caller builds the transaction on
        the software-identity path (v025 launch path) or through
        deferred attestation scaffolding; the node only validates,
        pools, and relays it, like any other transaction. Attestation
        is not a launch requirement and grants no advantage.
        """
        with self._lock:
            ok, reason = self.mempool.add_registration(
                tx,
                self.chain.systems,
                self.chain.seen_nullifiers,
                self.chain.seen_txids,
                self.roots,
                activation=(
                    self.chain.activation if self.activation_on else None
                ),
                height=self.chain.height + 1,
                activation_config=self.activation_config,
            )
            if not ok:
                return False, reason
            outbox = self._relay_except(None, "tx", tx_msg(tx))
        for target, mtype, mpayload in outbox:
            self._send(target, mtype, mpayload)
        return True, ""

    def submit_exit(self, tx):
        """Pool and relay one exit notice transaction.

        Returns (ok, reason). Admission validates against tip
        registry, activation, and seen history under an enabled
        activation config. Notice timing, bond release, and
        cooldown run through consensus state preparation at
        block heights; the node only validates, pools, and
        relays, like any other transaction.
        """
        with self._lock:
            ok, reason = self.mempool.add_exit(
                tx,
                self.chain.systems,
                self.chain.activation,
                self.chain.seen_txids,
                self.activation_config,
            )
            if not ok:
                return False, reason
            outbox = self._relay_except(None, "tx", tx_msg(tx))
        for target, mtype, mpayload in outbox:
            self._send(target, mtype, mpayload)
        return True, ""

    def create_and_broadcast_tx(self, recipient, amount, fee=None):
        """Sign, pool, and relay one transfer from the node wallet."""
        from .params import MIN_FEE

        if self.wallet_priv is None:
            # Locked node (v033): sync, relay, status, and mining
            # to the public producer address continue; spending
            # and signing wait for unlock.
            return None, "wallet locked"
        if self.wallet_pub is None:
            return None, "no wallet configured"
        if fee is None:
            fee = MIN_FEE
        sender = address_of_pub(self.wallet_pub)
        tx = create_tx(self.wallet_priv, self.wallet_pub, recipient, amount, fee)
        with self._lock:
            ok, reason = self.mempool.add(tx, self.chain.balances)
            if not ok:
                return None, reason
            outbox = self._relay_except(None, "tx", tx_msg(tx))
        for target, mtype, mpayload in outbox:
            self._send(target, mtype, mpayload)
        return tx, ""

    def submit_utxo_tx(self, tx):
        """Pool and relay one UTXO transaction.

        Returns (ok, reason). FIRST_SEEN policy applies: a tx
        spending an already-pooled outpoint is rejected, never
        replaces the first-seen tx.
        """
        with self._lock:
            ok, reason = self.mempool.add_utxo(
                tx, self.chain.utxo_set, self.chain.height,
                self._activated_addrs())
            if not ok:
                return False, reason
            outbox = self._relay_except(None, "tx", tx_msg(tx))
        for target, mtype, mpayload in outbox:
            self._send(target, mtype, mpayload)
        return True, ""

    # -- wallet lock (v033) ------------------------------------------------------------------
    def lock_wallet(self):
        """Drop wallet private key from memory. Public key stays.

        Sync, relay, status, and mining to the public producer
        address continue locked. Spending and signing stop.
        """
        with self._lock:
            self.wallet_priv = None

    def unlock_wallet(self, wallet_priv, wallet_pub):
        """Install unlocked wallet material in memory only."""
        with self._lock:
            self.wallet_priv = wallet_priv
            self.wallet_pub = wallet_pub

    # -- status ------------------------------------------------------------------------------
    def status(self):
        with self._lock:
            header_tip, _work = self.chain.header_tip()
            header_height = self.chain.headers[header_tip]["height"]
            own_balance = self.chain.balances.get(self.system_id, 0.0) if self.system_id else 0.0
            result = {
                "node": _short(self.node_id),
                "height": self.chain.height,
                "tip": _short(self.chain.tip_hash, 16),
                # v032: full tip plus live UTXO hash, so status
                # and explorer numbers verify against chain
                # records exactly; see mutu_p2p/snapshot.py.
                "tip_full": self.chain.tip_hash,
                "header_height": header_height,
                "peers": len(self.peers.peers),
                "peer_addrs": sorted(self.peers.known_addrs),
                "anchors": list(self.peers.anchors),
                "tried_addrs": len(self.peers.tried_addrs),
                "new_addrs": len(self.peers.new_addrs),
                "mempool": len(self.mempool),
                "banned": len(self.peers.banned_node_ids) + len(self.peers.banned_addrs),
                "registry": len(self.chain.systems),
                "own_balance": own_balance,
                "total_issued": self.chain.total_issued,
                "commons": self.chain.commons,
                "utxo_count": self.chain.utxo_set.totals(self.chain.height)[0],
                "spendable_total": self.chain.utxo_set.totals(self.chain.height)[1],
                "locked_total": self.chain.utxo_set.totals(self.chain.height)[2],
                "utxo_hash": self.chain.utxo_set.hash(),
            }
            result["wallet_locked"] = self.wallet_priv is None
            result["difficulty_enabled"] = self.difficulty_on
            result["bits"] = self.chain.tip_info()["bits"]
            if self.activation_on:
                result["activated"] = count_activated(
                    self.chain.activation, self.chain.systems
                )
                result["waiting"] = (
                    len(self.chain.systems) - result["activated"]
                )
                result["escrow_total"] = escrow_total(self.chain.activation)
            if self.stratum_controller is not None:
                result.update(self.stratum_controller.stats())
            return result
