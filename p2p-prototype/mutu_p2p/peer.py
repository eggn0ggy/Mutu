"""Peer state and eclipse-resistant address management (v028).

Design status: proposal under founder trust instruction. Veto
stands. Peer policy only; no consensus, payout, queue, cap,
issuance, or registration rule changes.

Address book split, after the Bitcoin addrman pattern, adapted
to Tor-only addressing. Onion addresses carry no subnet, so
diversity groups by gossip source: the peer identity that first
supplied an address. New table holds gossiped addresses never
connected to. Tried table holds addresses with a completed
outbound handshake, meaning a dialable address proven reachable.
Gossip flood fills new table only, bounded per source, and
eviction takes the oldest entry from the largest source, so one
flooding source evicts entries from that same source first.
Tried entries never evict under gossip flood.

Anchors hold long-lived outbound peer addresses, refreshed from
tried entries by accumulated connected time with a per-source
cap, persisted in node state, and redialed first after restart.
Outbound selection fills slots anchors first, then tried, then
new round-robin across sources, with a per-source cap across
connected plus selected peers. A feeler probe tests one new
address for reachability without holding a regular slot.

Honest limits: source identity is a self-declared node id, so
source caps raise flooding cost without stopping identity
rotation. Cold start with every seed address attacker-controlled
stays eclipsed until one honest address arrives. Anchor and
tried history is the defence with memory; no history means no
anchor protection.
"""

import hashlib
import time

from .params import (
    ADDR_RETRY_BACKOFF_SEC,
    BAN_THRESHOLD,
    MAX_ADDR_LEN,
    MAX_ADDRS_PER_MSG,
    MAX_ANCHORS,
    MAX_ANCHORS_PER_SOURCE,
    MAX_MSG_PER_SEC,
    MAX_NEW_ADDRS,
    MAX_NEW_PER_SOURCE,
    MAX_OUTBOUND_PER_SOURCE,
    MAX_SYNC_MSG_PER_SEC,
    MAX_TRIED_ADDRS,
    SYNC_BURST,
)


def valid_addr(addr):
    """True for a plausible peer address string.

    Length and charset bound only: onion host plus port, loopback
    host plus port, and local simulation addresses all pass.
    Whitespace and control characters reject, so a gossiped entry
    cannot smuggle framing or log content.
    """
    if not isinstance(addr, str):
        return False
    if len(addr) < 3 or len(addr) > MAX_ADDR_LEN:
        return False
    for ch in addr:
        code = ord(ch)
        if code <= 32 or code == 127:
            return False
    return True


def _entry(addr, source, now):
    return {
        "addr": addr,
        "source": source,
        "first_seen": now,
        "last_seen": now,
        "last_try": 0.0,
        "last_success": 0.0,
        "successes": 0,
        "failures": 0,
        "connected_sec": 0.0,
        "node_id": None,
    }


class PeerState:
    def __init__(self, conn_id, addr):
        self.conn_id = conn_id
        self.addr = addr
        self.node_id = None
        self.height = 0
        self.tip = None
        self.services = []
        self.version_sent = False
        self.version_received = False
        self.verack_received = False
        self.ban_score = 0
        self.msg_times = []
        self.connected_at = time.time()
        self.last_seen = time.time()
        # v028: direction, feeler mark, gossip source, and the
        # per-connection accepted-address counter.
        self.direction = "in"
        self.feeler = False
        self.source = "inbound"
        self.addr_accepted = 0
        self.full_sync_requested = False
        # v030: sync token bucket and orphan accounting.
        self.sync_tokens = float(SYNC_BURST)
        self.sync_last = time.time()
        self.orphan_hashes = set()

    def record_message(self, max_per_sec=MAX_MSG_PER_SEC, now=None, cost=1):
        """True if the peer is flooding and must be banned.

        Cost weights expensive requests (v030): one getdata asking
        for many blocks charges more than one ping, so reply
        amplification stays bounded by the same per-second budget.
        """
        if now is None:
            now = time.time()
        self.msg_times.extend([now] * max(1, int(cost)))
        cutoff = now - 1.0
        self.msg_times = [t for t in self.msg_times if t > cutoff]
        self.last_seen = now
        return len(self.msg_times) > max_per_sec

    def record_sync_message(self, now=None,
                            rate=MAX_SYNC_MSG_PER_SEC, burst=SYNC_BURST):
        """True if block or headers traffic exceeds the sync budget.

        Token bucket (v030): a large burst allowance covers honest
        initial download, which arrives as one block message per
        block, while a sustained duplicate or orphan flood drains
        the bucket and bans. Baseline exempted sync payloads from
        every limit, so duplicate block spam ran at line rate
        forever with no ban.
        """
        if now is None:
            now = time.time()
        elapsed = max(0.0, now - self.sync_last)
        self.sync_last = now
        self.sync_tokens = min(float(burst), self.sync_tokens + elapsed * rate)
        self.last_seen = now
        if self.sync_tokens < 1.0:
            return True
        self.sync_tokens -= 1.0
        return False

    def touch(self, now=None):
        """Update last-seen without counting toward the flood limit.

        Sync payloads (block and headers messages) use the sync
        token bucket, not record_message: initial block download
        is a solicited burst, expected to exceed the general
        per-second message rate, and each block is still validated
        before acceptance, with invalid blocks banning through the
        invalid-block path. touch remains for last-seen updates.
        """
        if now is None:
            now = time.time()
        self.last_seen = now

    def add_ban(self, points):
        self.ban_score += points
        return self.ban_score >= BAN_THRESHOLD


class PeerManager:
    def __init__(self):
        self.peers = {}  # conn_id -> PeerState
        self.banned_node_ids = set()
        self.banned_addrs = set()
        self.new_addrs = {}  # addr -> entry, gossiped, never dialed ok
        self.tried_addrs = {}  # addr -> entry, outbound handshake done
        self.anchors = []  # long-lived outbound addrs, redial first
        self._gossip_round = 0

    @property
    def known_addrs(self):
        """All book addresses, new plus tried. Status and gossip read."""
        return set(self.new_addrs) | set(self.tried_addrs)

    # -- connection table ---------------------------------------------------
    def add(self, conn_id, addr):
        peer = PeerState(conn_id, addr)
        self.peers[conn_id] = peer
        return peer

    def remove(self, conn_id):
        return self.peers.pop(conn_id, None)

    def get(self, conn_id):
        return self.peers.get(conn_id)

    def by_node_id(self, node_id):
        for peer in self.peers.values():
            if peer.node_id == node_id:
                return peer
        return None

    def by_addr(self, addr):
        for peer in self.peers.values():
            if peer.addr == addr:
                return peer
        return None

    def conn_ids(self):
        return list(self.peers.keys())

    def outbound_peers(self):
        return [p for p in self.peers.values() if p.direction == "out" and not p.feeler]

    def inbound_peers(self):
        return [p for p in self.peers.values() if p.direction == "in"]

    def feeler_peers(self):
        return [p for p in self.peers.values() if p.feeler]

    # -- address book ---------------------------------------------------------
    def _source_counts(self, table):
        counts = {}
        for entry in table.values():
            counts[entry["source"]] = counts.get(entry["source"], 0) + 1
        return counts

    def add_known_addrs(self, addrs, source="unknown", now=None):
        """Add gossiped addresses to the new table. Returns accepted count.

        Per-source cap bounds one gossip source. Full-table
        eviction takes the oldest entry from the largest source,
        so a flooding source displaces entries from that source,
        not entries from quiet sources. Tried entries only get a
        last-seen refresh; gossip never demotes or evicts tried.
        Banned and malformed addresses reject.
        """
        if now is None:
            now = time.time()
        if not isinstance(source, str) or not source:
            source = "unknown"
        accepted = 0
        for addr in addrs:
            if not valid_addr(addr) or addr in self.banned_addrs:
                continue
            tried = self.tried_addrs.get(addr)
            if tried is not None:
                tried["last_seen"] = now
                continue
            existing = self.new_addrs.get(addr)
            if existing is not None:
                # First source wins. Later gossip cannot launder
                # an address into a different diversity group.
                existing["last_seen"] = now
                continue
            counts = self._source_counts(self.new_addrs)
            if counts.get(source, 0) >= MAX_NEW_PER_SOURCE:
                continue
            if len(self.new_addrs) >= MAX_NEW_ADDRS:
                largest = max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]
                victim = min(
                    (e for e in self.new_addrs.values() if e["source"] == largest),
                    key=lambda e: (e["first_seen"], e["addr"]),
                )
                del self.new_addrs[victim["addr"]]
            self.new_addrs[addr] = _entry(addr, source, now)
            accepted += 1
        return accepted

    def promote_tried(self, addr, source="direct", node_id=None, now=None,
                      protected=()):
        """Record a completed outbound handshake for addr.

        Moves the entry from new to tried, or creates a tried
        entry for a directly configured address. Tried cap
        eviction takes the least recently successful entry that
        is neither an anchor nor in protected (connected addrs).
        Returns the tried entry, or None for a banned or malformed
        address.
        """
        if now is None:
            now = time.time()
        if not valid_addr(addr) or addr in self.banned_addrs:
            return None
        entry = self.new_addrs.pop(addr, None)
        if entry is None:
            entry = self.tried_addrs.get(addr)
        if entry is None:
            entry = _entry(addr, source, now)
        entry["last_seen"] = now
        entry["last_try"] = now
        entry["last_success"] = now
        entry["successes"] += 1
        entry["failures"] = 0
        if node_id:
            entry["node_id"] = node_id
        self.tried_addrs[addr] = entry
        protected = set(protected) | set(self.anchors) | {addr}
        while len(self.tried_addrs) > MAX_TRIED_ADDRS:
            candidates = [
                e for e in self.tried_addrs.values()
                if e["addr"] not in protected
            ]
            if not candidates:
                break
            victim = min(
                candidates,
                key=lambda e: (e["last_success"], e["connected_sec"], e["addr"]),
            )
            del self.tried_addrs[victim["addr"]]
        return entry

    def record_try_failure(self, addr, now=None):
        """Record a failed dial. Backoff applies in selection."""
        if now is None:
            now = time.time()
        entry = self.tried_addrs.get(addr) or self.new_addrs.get(addr)
        if entry is None:
            return
        entry["last_try"] = now
        entry["failures"] += 1

    def record_connected(self, addr, seconds):
        """Accumulate connected time for anchor ranking."""
        entry = self.tried_addrs.get(addr)
        if entry is not None and seconds > 0:
            entry["connected_sec"] += float(seconds)

    def forget(self, addr):
        """Drop an address from book and anchors. Ban path."""
        self.new_addrs.pop(addr, None)
        self.tried_addrs.pop(addr, None)
        if addr in self.anchors:
            self.anchors = [a for a in self.anchors if a != addr]

    def source_of(self, addr):
        entry = self.tried_addrs.get(addr) or self.new_addrs.get(addr)
        if entry is not None:
            return entry["source"]
        return "direct:%s" % addr

    # -- anchors ----------------------------------------------------------------
    def refresh_anchors(self):
        """Re-rank anchors from tried entries by connected time.

        Longest accumulated connected time first, recent success
        as tiebreak, per-source cap for diversity. Existing
        anchors keep a place only by ranking; a banned or
        forgotten address drops out through forget(). Returns
        the anchor list.
        """
        ranked = sorted(
            self.tried_addrs.values(),
            key=lambda e: (-e["connected_sec"], -e["last_success"], e["addr"]),
        )
        anchors = []
        per_source = {}
        for entry in ranked:
            if len(anchors) >= MAX_ANCHORS:
                break
            source = entry["source"]
            if per_source.get(source, 0) >= MAX_ANCHORS_PER_SOURCE:
                continue
            anchors.append(entry["addr"])
            per_source[source] = per_source.get(source, 0) + 1
        self.anchors = anchors
        return list(self.anchors)

    # -- selection ----------------------------------------------------------------
    def _dialable(self, entry, connected, now):
        addr = entry["addr"]
        if addr in connected or addr in self.banned_addrs:
            return False
        if entry["node_id"] and entry["node_id"] in self.banned_node_ids:
            return False
        # Recent failure without a later success backs off, so a
        # dead address cannot consume every redial pass.
        if (
            entry["last_try"] > entry["last_success"]
            and now - entry["last_try"] < ADDR_RETRY_BACKOFF_SEC
        ):
            return False
        return True

    def select_outbound(self, connected_addrs, slots, now=None):
        """Pick up to slots addresses to dial, diverse by source.

        Order: anchors, then tried by connected time, then new
        round-robin across sources. Per-source cap counts
        already-connected outbound peers plus picks, so one
        source cannot fill the outbound set even through a mix
        of tried and new entries. Deterministic for a given
        book state and clock.
        """
        if now is None:
            now = time.time()
        if slots <= 0:
            return []
        connected = set(connected_addrs)
        per_source = {}
        for addr in connected:
            source = self.source_of(addr)
            per_source[source] = per_source.get(source, 0) + 1
        picks = []

        def take(entry):
            if len(picks) >= slots:
                return False
            if not self._dialable(entry, connected | set(picks), now):
                return False
            source = entry["source"]
            if per_source.get(source, 0) >= MAX_OUTBOUND_PER_SOURCE:
                return False
            picks.append(entry["addr"])
            per_source[source] = per_source.get(source, 0) + 1
            return True

        for addr in self.anchors:
            entry = self.tried_addrs.get(addr)
            if entry is not None:
                take(entry)
        ranked_tried = sorted(
            self.tried_addrs.values(),
            key=lambda e: (-e["connected_sec"], -e["last_success"], e["addr"]),
        )
        for entry in ranked_tried:
            if len(picks) >= slots:
                break
            take(entry)
        # New table round-robin: one pick per source per round,
        # sources in name order, entries oldest first. A source
        # with many entries gets no more picks per round than a
        # source with one entry.
        by_source = {}
        for entry in self.new_addrs.values():
            by_source.setdefault(entry["source"], []).append(entry)
        for entries in by_source.values():
            entries.sort(key=lambda e: (e["first_seen"], e["addr"]))
        sources = sorted(by_source)
        round_idx = 0
        while len(picks) < slots:
            progressed = False
            for source in sources:
                entries = by_source[source]
                if round_idx >= len(entries):
                    continue
                progressed = True
                take(entries[round_idx])
                if len(picks) >= slots:
                    break
            if not progressed:
                break
            round_idx += 1
        return picks

    def select_feeler(self, connected_addrs, now=None):
        """Pick one new-table address to probe, or None.

        Source with the fewest connected outbound peers first,
        oldest entry in that source. Probing promotes reachable
        addresses into tried before a regular slot needs filling.
        """
        if now is None:
            now = time.time()
        connected = set(connected_addrs)
        per_source = {}
        for addr in connected:
            source = self.source_of(addr)
            per_source[source] = per_source.get(source, 0) + 1
        candidates = [
            e for e in self.new_addrs.values()
            if self._dialable(e, connected, now)
        ]
        if not candidates:
            return None
        candidates.sort(
            key=lambda e: (
                per_source.get(e["source"], 0),
                e["first_seen"],
                e["addr"],
            )
        )
        return candidates[0]["addr"]

    def gossip_sample(self, exclude_addr, limit=MAX_ADDRS_PER_MSG):
        """Sample book addresses for an addr message.

        Half tried, half new, hash-ordered by round and recipient,
        so ordering rotates and a flooding source cannot occupy
        the sample through address spelling. Sorted-first sampling
        handed the whole sample to lexicographically early
        attacker addresses in the v027 baseline probe.
        """
        self._gossip_round += 1
        seed = "%d:%s:" % (self._gossip_round, exclude_addr)

        def order(entry):
            digest = hashlib.sha256((seed + entry["addr"]).encode()).hexdigest()
            return digest

        tried = sorted(
            (e for e in self.tried_addrs.values() if e["addr"] != exclude_addr),
            key=order,
        )
        new = sorted(
            (e for e in self.new_addrs.values() if e["addr"] != exclude_addr),
            key=order,
        )
        sample = []
        half = (limit + 1) // 2
        sample.extend(e["addr"] for e in tried[:half])
        sample.extend(e["addr"] for e in new[: limit - len(sample)])
        if len(sample) < limit:
            rest = [e["addr"] for e in tried[half:] + new]
            for addr in rest:
                if addr not in sample and len(sample) < limit:
                    sample.append(addr)
        return sample[:limit]

    # -- persistence ---------------------------------------------------------------
    def export_book(self):
        """Serializable address book: anchors, tried, new."""
        return {
            "anchors": list(self.anchors),
            "tried": [dict(e) for e in self.tried_addrs.values()],
            "new": [dict(e) for e in self.new_addrs.values()],
        }

    def import_book(self, book):
        """Restore an exported book. Malformed input restores nothing.

        Every entry validates and caps re-apply, so a poisoned or
        hand-edited state file cannot restore an unbounded book.
        Anchors restore only for addresses present in tried.
        Returns True when a book shape was accepted.
        """
        if not isinstance(book, dict):
            return False
        self.new_addrs = {}
        self.tried_addrs = {}
        self.anchors = []

        def clean(raw):
            if not isinstance(raw, dict):
                return None
            addr = raw.get("addr")
            source = raw.get("source")
            if not valid_addr(addr) or addr in self.banned_addrs:
                return None
            if not isinstance(source, str) or not source or len(source) > 128:
                source = "unknown"
            entry = _entry(addr, source, 0.0)
            for field in ("first_seen", "last_seen", "last_try",
                          "last_success", "connected_sec"):
                value = raw.get(field)
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and 0 <= value <= 1e12
                ):
                    entry[field] = float(value)
            for field in ("successes", "failures"):
                value = raw.get(field)
                if (
                    isinstance(value, int)
                    and not isinstance(value, bool)
                    and 0 <= value <= 10**9
                ):
                    entry[field] = value
            node_id = raw.get("node_id")
            if isinstance(node_id, str) and len(node_id) <= 128:
                entry["node_id"] = node_id
            return entry

        raw_new = book.get("new")
        if isinstance(raw_new, list):
            per_source = {}
            for raw in raw_new:
                entry = clean(raw)
                if entry is None or entry["addr"] in self.new_addrs:
                    continue
                if per_source.get(entry["source"], 0) >= MAX_NEW_PER_SOURCE:
                    continue
                if len(self.new_addrs) >= MAX_NEW_ADDRS:
                    break
                self.new_addrs[entry["addr"]] = entry
                per_source[entry["source"]] = per_source.get(entry["source"], 0) + 1
        raw_tried = book.get("tried")
        if isinstance(raw_tried, list):
            for raw in raw_tried:
                entry = clean(raw)
                if entry is None:
                    continue
                self.new_addrs.pop(entry["addr"], None)
                self.tried_addrs[entry["addr"]] = entry
                if len(self.tried_addrs) >= MAX_TRIED_ADDRS:
                    break
        raw_anchors = book.get("anchors")
        if isinstance(raw_anchors, list):
            for addr in raw_anchors:
                if (
                    valid_addr(addr)
                    and addr in self.tried_addrs
                    and addr not in self.anchors
                    and len(self.anchors) < MAX_ANCHORS
                ):
                    self.anchors.append(addr)
        return True
