"""Eclipse-resistance simulation tests, v028.

Deterministic local-hub simulation. Attacker nodes surround a
victim, feed a valid fork with less work, withhold the honest
chain, and flood address gossip. Defences under test: tried/new
address tables with per-source caps, anchor retention across
restart, outbound source diversity, feeler probes, enforced
inbound and outbound limits, auto-connect from the book.

Honest limit under test: cold start with every reachable seed
attacker-controlled stays eclipsed. No anchor history exists at
cold start, so no peer-selection rule distinguishes an attacker
fork from the honest chain until one honest address arrives.
Recovery after one honest connection is part of the same test.

Design status: proposal under founder trust instruction. Veto
stands. Simulation only; no real Tor network takes part.
"""

import os
import tempfile
import unittest

from tests.helpers import make_three_systems, mine_block_on
from mutu_p2p.messages import block_msg
from mutu_p2p.node import Node
from mutu_p2p.params import (
    MAX_ANCHORS,
    MAX_NEW_ADDRS,
    MAX_NEW_PER_SOURCE,
    MAX_OUTBOUND_PER_SOURCE,
    MAX_PEERS_IN,
    MAX_PEERS_OUT,
)
from mutu_p2p.peer import PeerManager
from mutu_p2p.persist import apply_state, load_state, node_state_to_dict, save_state
from mutu_p2p.transport import LocalHub, LocalTransport

SEEDS = ("test-a", "test-b", "test-c")


class EclipseSim(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_three_systems()
        self.hub = LocalHub()
        self.nodes = []

    def tearDown(self):
        for node in self.nodes:
            node.stop()

    def make(self, label, index):
        transport = LocalTransport("local://%s" % label, self.hub)
        node = Node(
            transport,
            node_id="node-%s" % label,
            systems=self.systems,
            system_id=self.systems[index]["address"],
            wallet_priv=self.keys[SEEDS[index]][0],
            wallet_pub=self.keys[SEEDS[index]][1],
            services=["relay", "mine"],
            max_msg_per_sec=100000,
            log=lambda msg: None,
        )
        node.start()
        self.nodes.append(node)
        return node

    def mine(self, node, count):
        for _ in range(count):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)

    def conn_to(self, node, addr):
        for conn_id, link_addr in node.transport.link_addr.items():
            if link_addr == addr:
                return conn_id
        return None

    def relay_chain(self, sender, victim_addr):
        """Send sender active-chain blocks to a connected victim."""
        conn = self.conn_to(sender, victim_addr)
        self.assertIsNotNone(conn)
        for block_hash in sender.chain.chain_hashes_to(sender.chain.tip_hash)[1:]:
            block = sender.chain.blocks[block_hash]
            sender.transport.send(conn, "block", block_msg(block))


class TestAddressBookBounds(EclipseSim):
    def test_addr_flood_bounded_per_source_honest_survives(self):
        victim = self.make("victim", 2)
        attacker = self.make("atk", 1)
        victim.peers.add_known_addrs(
            ["honest1.example:18001", "honest2.example:18001"],
            source="node-honest",
        )
        attacker.connect("local://victim")
        conn = self.conn_to(attacker, "local://victim")
        for batch in range(50):
            addrs = [
                "aaa%03d-%d.example:18001" % (batch, i) for i in range(10)
            ]
            attacker.transport.send(conn, "addr", {"addrs": addrs})
        book = victim.peers
        self.assertIn("honest1.example:18001", book.known_addrs)
        self.assertIn("honest2.example:18001", book.known_addrs)
        from_attacker = [
            e for e in book.new_addrs.values() if e["source"] == "node-atk"
        ]
        self.assertLessEqual(len(from_attacker), MAX_NEW_PER_SOURCE)
        self.assertLessEqual(len(book.new_addrs), MAX_NEW_PER_SOURCE + 2)

    def test_oversized_addr_msg_truncated_prehandshake_ignored(self):
        victim = self.make("victim", 2)
        attacker = self.make("atk", 1)
        # Pre-handshake gossip from an unknown connection: ignored.
        victim.handle_message(
            "fake-conn", "addr", {"addrs": ["prehandshake.example:18001"]}
        )
        self.assertNotIn("prehandshake.example:18001", victim.peers.known_addrs)
        attacker.connect("local://victim")
        conn = self.conn_to(attacker, "local://victim")
        before = len(victim.peers.known_addrs)
        attacker.transport.send(
            conn,
            "addr",
            {"addrs": ["flood%05d.example:18001" % i for i in range(5000)]},
        )
        # One message contributes at most MAX_ADDRS_PER_MSG entries.
        self.assertLessEqual(len(victim.peers.known_addrs) - before, 10)

    def test_gossip_sample_carries_tried_not_sorted_attacker_fill(self):
        book = PeerManager()
        honest = ["honest%d.example:18001" % i for i in range(4)]
        for addr in honest:
            book.promote_tried(addr, source="node-honest", now=100.0)
        book.add_known_addrs(
            ["aaa%03d.example:18001" % i for i in range(64)],
            source="node-atk",
            now=100.0,
        )
        sample = book.gossip_sample("local://elsewhere", limit=10)
        self.assertEqual(len(sample), 10)
        for addr in honest:
            self.assertIn(addr, sample)
        attacker_in_sample = [a for a in sample if a.startswith("aaa")]
        self.assertLessEqual(len(attacker_in_sample), 6)
        self.assertNotEqual(sample, sorted(book.known_addrs)[:10])

    def test_tried_survives_new_flood_from_many_sources(self):
        book = PeerManager()
        book.promote_tried("honest.example:18001", source="node-honest", now=1.0)
        book.record_connected("honest.example:18001", 3600.0)
        book.refresh_anchors()
        for source_idx in range(40):
            book.add_known_addrs(
                [
                    "flood%d-%d.example:18001" % (source_idx, i)
                    for i in range(50)
                ],
                source="node-flood%d" % source_idx,
                now=2.0,
            )
        self.assertIn("honest.example:18001", book.tried_addrs)
        self.assertLessEqual(len(book.new_addrs), MAX_NEW_ADDRS)
        picks = book.select_outbound(set(), 8, now=3.0)
        self.assertEqual(picks[0], "honest.example:18001")

    def test_selection_skips_banned_and_recent_failure(self):
        book = PeerManager()
        book.add_known_addrs(["dead.example:18001"], source="s1", now=0.0)
        book.add_known_addrs(["live.example:18001"], source="s2", now=0.0)
        book.record_try_failure("dead.example:18001", now=1000.0)
        picks = book.select_outbound(set(), 8, now=1030.0)
        self.assertNotIn("dead.example:18001", picks)
        self.assertIn("live.example:18001", picks)
        picks = book.select_outbound(set(), 8, now=2000.0)
        self.assertIn("dead.example:18001", picks)
        book.banned_addrs.add("live.example:18001")
        picks = book.select_outbound(set(), 8, now=2000.0)
        self.assertNotIn("live.example:18001", picks)

    def test_peer_book_import_poisoned_bounded(self):
        book = PeerManager()
        poisoned = {
            "anchors": ["ghost.example:18001", "tried.example:18001"],
            "tried": [
                {"addr": "tried.example:18001", "source": "s1",
                 "connected_sec": 10.0},
                {"addr": "bad addr with spaces", "source": "s1"},
                "not-a-dict",
            ],
            "new": [
                {"addr": "flood%05d.example:18001" % i, "source": "node-atk"}
                for i in range(5000)
            ],
        }
        self.assertTrue(book.import_book(poisoned))
        self.assertLessEqual(len(book.new_addrs), MAX_NEW_PER_SOURCE)
        self.assertEqual(book.anchors, ["tried.example:18001"])
        self.assertFalse(book.import_book("junk"))
        self.assertFalse(book.import_book(None))


class TestSelectionDiversity(EclipseSim):
    def test_outbound_selection_per_source_cap(self):
        book = PeerManager()
        book.add_known_addrs(
            ["atk%02d.example:18001" % i for i in range(20)],
            source="node-atk", now=0.0,
        )
        book.add_known_addrs(
            ["h1-%d.example:18001" % i for i in range(3)],
            source="node-h1", now=0.0,
        )
        book.add_known_addrs(
            ["h2-%d.example:18001" % i for i in range(3)],
            source="node-h2", now=0.0,
        )
        picks = book.select_outbound(set(), MAX_PEERS_OUT, now=1.0)
        per_source = {}
        for addr in picks:
            source = book.source_of(addr)
            per_source[source] = per_source.get(source, 0) + 1
        for count in per_source.values():
            self.assertLessEqual(count, MAX_OUTBOUND_PER_SOURCE)
        self.assertIn("node-h1", per_source)
        self.assertIn("node-h2", per_source)
        # One source holds 20 of 26 entries and still takes at
        # most the per-source cap of outbound slots.
        self.assertLessEqual(per_source["node-atk"], MAX_OUTBOUND_PER_SOURCE)

    def test_anchor_ranking_long_lived_diverse(self):
        book = PeerManager()
        plan = [
            ("a1.example:18001", "s1", 900.0),
            ("a2.example:18001", "s1", 800.0),
            ("a3.example:18001", "s1", 700.0),
            ("b1.example:18001", "s2", 600.0),
            ("c1.example:18001", "s3", 500.0),
            ("d1.example:18001", "s4", 100.0),
        ]
        for addr, source, seconds in plan:
            book.promote_tried(addr, source=source, now=10.0)
            book.record_connected(addr, seconds)
        anchors = book.refresh_anchors()
        self.assertLessEqual(len(anchors), MAX_ANCHORS)
        self.assertEqual(anchors[0], "a1.example:18001")
        # Per-source anchor cap: third s1 entry yields to b1/c1.
        self.assertNotIn("a3.example:18001", anchors)
        self.assertIn("b1.example:18001", anchors)
        self.assertIn("c1.example:18001", anchors)


class TestEclipseSimulation(EclipseSim):
    def test_victim_with_honest_anchor_resists_surround(self):
        honest = self.make("honest", 0)
        victim = self.make("victim", 2)
        lead = self.make("atk0", 1)
        self.mine(lead, 3)  # attacker fork, less work, isolated
        fork_tip = lead.chain.tip_hash
        fork_blocks = [
            lead.chain.blocks[h]
            for h in lead.chain.chain_hashes_to(fork_tip)[1:]
        ]
        victim.connect("local://honest")
        self.mine(honest, 4)
        self.assertEqual(victim.chain.height, 4)
        self.assertIn("local://honest", victim.peers.anchors)
        # Surround: five attacker peers connect inbound.
        attackers = [lead] + [self.make("atk%d" % i, 1) for i in range(1, 5)]
        for attacker in attackers:
            attacker.connect("local://victim")
        self.assertEqual(len(victim.peers.inbound_peers()), 5)
        # Fork delivery plus honest progress. Captured fork
        # blocks relay directly: a lead node running stock code
        # resyncs to the honest chain on connect, so the active
        # chain at relay time no longer holds the fork.
        conn = self.conn_to(lead, "local://victim")
        for block in fork_blocks:
            lead.transport.send(conn, "block", block_msg(block))
        self.mine(honest, 2)
        self.assertEqual(victim.chain.height, 6)
        self.assertEqual(victim.chain.tip_hash, honest.chain.tip_hash)
        self.assertNotEqual(victim.chain.tip_hash, fork_tip)
        self.assertIn(fork_tip, victim.chain.blocks)

    def test_cold_start_surrounded_limit_then_recovery(self):
        honest = self.make("honest", 0)
        victim = self.make("victim", 2)
        lead = self.make("atk0", 1)
        self.mine(honest, 5)
        self.mine(lead, 3)
        # Cold start: every dial goes to attacker peers. Eclipse
        # holds. Stated honestly: no peer-selection rule fixes
        # poisoned seeds with zero honest history.
        victim.connect("local://atk0")
        for i in range(1, 4):
            self.make("atk%d" % i, 1).connect("local://victim")
        self.assertEqual(victim.chain.height, 3)
        self.assertEqual(victim.chain.tip_hash, lead.chain.tip_hash)
        self.assertNotEqual(victim.chain.tip_hash, honest.chain.tip_hash)
        # One honest address breaks the eclipse: most-work reorg.
        victim.connect("local://honest")
        self.assertEqual(victim.chain.height, 5)
        self.assertEqual(victim.chain.tip_hash, honest.chain.tip_hash)

    def test_attacker_fork_less_work_rejected_no_ban(self):
        honest = self.make("honest", 0)
        victim = self.make("victim", 2)
        attacker = self.make("atk", 1)
        self.mine(attacker, 3)
        fork_tip = attacker.chain.tip_hash
        fork_blocks = [
            attacker.chain.blocks[h]
            for h in attacker.chain.chain_hashes_to(fork_tip)[1:]
        ]
        victim.connect("local://honest")
        self.mine(honest, 5)
        attacker.connect("local://victim")
        conn = self.conn_to(attacker, "local://victim")
        for block in fork_blocks:
            attacker.transport.send(conn, "block", block_msg(block))
        self.assertIn(fork_tip, victim.chain.blocks)
        self.assertEqual(victim.chain.height, 5)
        self.assertEqual(victim.chain.tip_hash, honest.chain.tip_hash)
        # A valid fork is not a ban offence.
        self.assertNotIn("node-atk", victim.peers.banned_node_ids)

    def test_withheld_blocks_anchor_reconnect_syncs(self):
        honest = self.make("honest", 0)
        victim = self.make("victim", 2)
        attacker = self.make("atk", 1)
        victim.connect("local://honest")
        self.mine(honest, 2)
        self.assertEqual(victim.chain.height, 2)
        # Anchor link drops. Honest chain advances unseen while
        # an attacker peer feeds a stale-height fork.
        conn = self.conn_to(victim, "local://honest")
        victim.transport.disconnect(conn)
        self.mine(honest, 4)
        self.mine(attacker, 2)
        attacker.connect("local://victim")
        self.relay_chain(attacker, "local://victim")
        self.assertEqual(victim.chain.height, 2)
        self.assertNotEqual(victim.chain.tip_hash, honest.chain.tip_hash)
        # Book-driven redial reaches the anchor first and syncs.
        dialed = victim.dial_preferred()
        self.assertEqual(dialed[0], "local://honest")
        self.assertEqual(victim.chain.height, 6)
        self.assertEqual(victim.chain.tip_hash, honest.chain.tip_hash)

    def test_auto_connect_gossiped_honest_addr(self):
        honest = self.make("honest", 0)
        relay = self.make("relay", 1)
        victim = self.make("victim", 2)
        self.mine(honest, 3)
        victim.connect("local://relay")
        self.assertEqual(victim.chain.height, 0)
        conn = self.conn_to(relay, "local://victim")
        relay.transport.send(conn, "addr", {"addrs": ["local://honest"]})
        self.assertIn("local://honest", victim.peers.new_addrs)
        dialed = victim.dial_preferred()
        self.assertIn("local://honest", dialed)
        self.assertEqual(victim.chain.height, 3)
        self.assertEqual(victim.chain.tip_hash, honest.chain.tip_hash)
        self.assertIn("local://honest", victim.peers.tried_addrs)

    def test_inbound_limit_enforced_anchor_dial_still_works(self):
        honest = self.make("honest", 0)
        victim = self.make("victim", 2)
        for i in range(MAX_PEERS_IN + 8):
            self.make("atk%d" % i, 1).connect("local://victim")
        self.assertEqual(len(victim.peers.inbound_peers()), MAX_PEERS_IN)
        # Inbound flood cannot block an outbound anchor dial.
        self.assertIsNotNone(victim.connect("local://honest"))
        self.mine(honest, 2)
        self.assertEqual(victim.chain.height, 2)
        self.assertEqual(victim.chain.tip_hash, honest.chain.tip_hash)

    def test_duplicate_dial_and_outbound_cap(self):
        victim = self.make("victim", 2)
        peers = [self.make("p%d" % i, i % 2) for i in range(MAX_PEERS_OUT + 1)]
        first = victim.connect("local://p0")
        again = victim.connect("local://p0")
        self.assertEqual(first, again)
        self.assertEqual(len(victim.peers.outbound_peers()), 1)
        for peer in peers[1:MAX_PEERS_OUT]:
            label = peer.node_id.replace("node-", "")
            self.assertIsNotNone(victim.connect("local://%s" % label))
        self.assertEqual(len(victim.peers.outbound_peers()), MAX_PEERS_OUT)
        extra = peers[MAX_PEERS_OUT]
        self.assertIsNone(victim.connect("local://p%d" % MAX_PEERS_OUT))
        # Inbound from the extra peer still accepts.
        extra.connect("local://victim")
        self.assertEqual(len(victim.peers.inbound_peers()), 1)

    def test_feeler_promotes_new_then_regular_fill_uses_tried(self):
        honest = self.make("honest", 0)
        candidate = self.make("cand", 1)
        victim = self.make("victim", 2)
        self.mine(candidate, 2)
        victim.connect("local://honest")
        victim.peers.add_known_addrs(["local://cand"], source="node-relay")
        dialed = victim.dial_preferred(target=1)
        self.assertIn("local://cand", dialed)
        # Probe promoted the address and released the connection.
        self.assertIn("local://cand", victim.peers.tried_addrs)
        self.assertEqual(
            {p.addr for p in victim.peers.peers.values()}, {"local://honest"}
        )
        # Regular slot frees and the anchor goes offline; fill
        # fails over past the dead anchor to the proven entry.
        conn = self.conn_to(victim, "local://honest")
        victim.transport.disconnect(conn)
        honest.stop()
        self.nodes.remove(honest)
        dialed = victim.dial_preferred(target=1, feeler=False)
        self.assertEqual(dialed, ["local://cand"])
        self.assertEqual(victim.chain.height, 2)
        self.assertEqual(victim.chain.tip_hash, candidate.chain.tip_hash)

    def test_banned_attacker_forgotten_honest_anchor_kept(self):
        honest = self.make("honest", 0)
        attacker = self.make("atk", 1)
        victim = self.make("victim", 2)
        victim.connect("local://honest")
        victim.connect("local://atk")
        self.mine(honest, 2)
        self.assertIn("local://atk", victim.peers.tried_addrs)
        tip = attacker.chain.blocks[attacker.chain.tip_hash]
        bad = mine_block_on(tip, self.systems, attacker.system_id)
        bad["payouts"]["producer"][attacker.system_id] += 5.0
        conn = self.conn_to(attacker, "local://victim")
        attacker.transport.send(conn, "block", block_msg(bad))
        self.assertIn("node-atk", victim.peers.banned_node_ids)
        self.assertNotIn("local://atk", victim.peers.known_addrs)
        self.assertNotIn("local://atk", victim.peers.anchors)
        self.assertIn("local://honest", victim.peers.anchors)
        self.assertIsNone(victim.connect("local://atk"))
        # Honest peer untouched and still syncing.
        self.assertNotIn("node-honest", victim.peers.banned_node_ids)
        self.mine(honest, 1)
        self.assertEqual(victim.chain.height, 3)
        self.assertEqual(victim.chain.tip_hash, honest.chain.tip_hash)

    def test_restart_retains_anchors_and_book(self):
        honest = self.make("honest", 0)
        victim = self.make("victim", 2)
        victim.connect("local://honest")
        self.mine(honest, 3)
        self.assertEqual(victim.chain.height, 3)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            ok, _warned, _msg = save_state(
                path, victim,
                self.keys["test-c"][0].hex(), self.keys["test-c"][1],
                None, False,
            )
            self.assertTrue(ok)
            victim.stop()
            self.nodes.remove(victim)
            data, warning = load_state(path)
            self.assertIsNone(warning)
            resumed = self.make("victim", 2)
            self.assertIsNone(apply_state(resumed, data))
            self.assertEqual(resumed.chain.height, 3)
            self.assertEqual(resumed.peers.anchors, ["local://honest"])
            self.assertIn("local://honest", resumed.peers.tried_addrs)
            self.mine(honest, 1)
            dialed = resumed.dial_preferred()
            self.assertEqual(dialed[0], "local://honest")
            self.assertEqual(resumed.chain.height, 4)
            self.assertEqual(resumed.chain.tip_hash, honest.chain.tip_hash)

    def test_malformed_peer_book_never_blocks_chain_restore(self):
        honest = self.make("honest", 0)
        victim = self.make("victim", 2)
        victim.connect("local://honest")
        self.mine(honest, 2)
        state = node_state_to_dict(victim, None, None, None)
        state["peer_book"] = "junk"
        fresh = self.make("fresh", 2)
        self.assertIsNone(apply_state(fresh, state))
        self.assertEqual(fresh.chain.height, 2)
        self.assertEqual(fresh.peers.anchors, [])
        # Pre-v028 state shape: no peer_book field at all.
        del state["peer_book"]
        fresh2 = self.make("fresh2", 2)
        self.assertIsNone(apply_state(fresh2, state))
        self.assertEqual(fresh2.chain.height, 2)

    def test_honest_churn_rejoin_via_book_reconverges(self):
        node_a = self.make("a", 0)
        node_b = self.make("b", 1)
        node_c = self.make("c", 2)
        node_c.connect("local://a")
        node_c.connect("local://b")
        node_a.connect("local://b")
        self.mine(node_a, 2)
        self.mine(node_b, 1)
        self.assertEqual(node_c.chain.height, 3)
        # Node C drops every link; A and B advance.
        for conn_id in list(node_c.transport.links):
            node_c.transport.disconnect(conn_id)
        self.mine(node_a, 3)
        self.mine(node_b, 2)
        self.assertEqual(node_c.chain.height, 3)
        self.assertEqual(node_a.chain.height, 8)
        # Book-driven rejoin, no manual address: anchors/tried
        # entries from before the dropout drive the redial.
        node_c.dial_preferred()
        self.assertEqual(node_c.chain.height, 8)
        self.assertEqual(node_c.chain.tip_hash, node_a.chain.tip_hash)
        self.assertEqual(
            node_c.status()["utxo_hash"], node_a.status()["utxo_hash"]
        )
        self.mine(node_c, 1)
        self.assertEqual(node_a.chain.height, 9)
        self.assertEqual(node_a.chain.tip_hash, node_c.chain.tip_hash)


if __name__ == "__main__":
    unittest.main()
