import unittest

from tests.helpers import make_node_pair, make_systems, mine_block_on
from mutu_p2p.block import GENESIS_BLOCK, block_hash
from mutu_p2p.messages import block_msg


class TestNodeSync(unittest.TestCase):
    def tearDown(self):
        # Nodes hold daemon threads only; nothing to join.
        pass

    def test_handshake_registers_peers(self):
        node_a, node_b = make_node_pair()
        conn = node_a.connect("local://b")
        self.assertIsNotNone(conn)
        self.assertEqual(len(node_a.peers.peers), 1)
        self.assertEqual(len(node_b.peers.peers), 1)
        peer_b = node_b.peers.by_node_id("node-a")
        self.assertIsNotNone(peer_b)
        self.assertTrue(peer_b.verack_received)

    def test_block_sync_five_blocks(self):
        node_a, node_b = make_node_pair()
        tip = GENESIS_BLOCK
        for _ in range(5):
            block = mine_block_on(tip, node_a.systems, node_a.system_id)
            status, reason = node_a.chain.add_block(block)
            self.assertEqual(status, "accepted", reason)
            tip = block
        node_a.connect("local://b")
        self.assertEqual(node_b.chain.height, 5)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        self.assertEqual(node_b.chain.balances, node_a.chain.balances)

    def test_tx_relay_and_inclusion(self):
        node_a, node_b = make_node_pair()
        tip = GENESIS_BLOCK
        for _ in range(3):
            block = mine_block_on(tip, node_a.systems, node_a.system_id)
            node_a.chain.add_block(block)
            tip = block
        node_a.connect("local://b")
        self.assertEqual(node_b.chain.height, 3)
        addr_a = node_a.system_id
        tx, reason = node_b.create_and_broadcast_tx(addr_a, 1.0)
        self.assertIsNotNone(tx, reason)
        self.assertIn(tx["txid"], node_a.mempool)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_b.chain.height, 4)
        self.assertNotIn(tx["txid"], node_b.mempool)
        self.assertIn(tx["txid"], node_b.chain.seen_txids)

    def test_gossip_populates_address_book(self):
        node_a, node_b = make_node_pair()
        node_a.peers.add_known_addrs(["peer-x", "peer-y"])
        node_a.connect("local://b")
        self.assertIn("peer-x", node_b.peers.known_addrs)
        self.assertIn("peer-y", node_b.peers.known_addrs)

    def test_ping_pong_round_trip(self):
        node_a, node_b = make_node_pair()
        conn = node_a.connect("local://b")
        node_a._send(conn, "ping", {"nonce": "abc123"})
        self.assertEqual(node_a.last_pong_nonce, "abc123")

    def test_invalid_block_bans_peer(self):
        node_a, node_b = make_node_pair()
        conn = node_a.connect("local://b")
        block = mine_block_on(GENESIS_BLOCK, node_a.systems, node_a.system_id)
        block["payouts"]["producer"][node_a.system_id] += 5.0
        node_a.transport.send(conn, "block", block_msg(block))
        self.assertIn("node-a", node_b.peers.banned_node_ids)
        self.assertEqual(len(node_b.peers.peers), 0)
        self.assertEqual(node_b.chain.height, 0)

    def test_rate_limit_bans_flooder(self):
        node_a, node_b = make_node_pair(max_msg_per_sec=10)
        conn = node_a.connect("local://b")
        for _ in range(15):
            node_a.transport.send(conn, "ping", {"nonce": "x"})
        self.assertIn("node-a", node_b.peers.banned_node_ids)

    def test_burst_block_sync_not_flood_banned(self):
        # v020: a chain longer than the per-second message limit
        # must sync without banning the sync peer. Block and
        # headers messages are solicited sync payloads, not
        # flooding; the live v019 submit runs froze at height
        # 95 on chains of 147 and 184 under the old rule, where
        # getdata replies arrive as one message per block.
        # A low limit makes the burst case fail fast if the
        # exemption regresses, while ping flooding still bans
        # (see test_rate_limit_bans_flooder).
        node_a, node_b = make_node_pair(max_msg_per_sec=10)
        tip = GENESIS_BLOCK
        for _ in range(150):
            block = mine_block_on(tip, node_a.systems, node_a.system_id)
            status, reason = node_a.chain.add_block(block)
            self.assertEqual(status, "accepted", reason)
            tip = block
        node_a.connect("local://b")
        self.assertEqual(node_b.chain.height, 150)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        self.assertNotIn("node-a", node_b.peers.banned_node_ids)
        self.assertEqual(len(node_b.peers.peers), 1)

    def test_genesis_mismatch_drops_peer(self):
        node_a, node_b = make_node_pair()
        conn = node_a.connect("local://b")
        node_a._send(
            conn,
            "version",
            {
                "node_id": "node-a",
                "version": 1,
                "height": 0,
                "tip": block_hash(GENESIS_BLOCK),
                "genesis": "f" * 64,
                "services": ["relay"],
            },
        )
        self.assertEqual(len(node_b.peers.peers), 0)

    def test_duplicate_connection_dropped(self):
        node_a, node_b = make_node_pair()
        node_a.connect("local://b")
        node_a.connect("local://b")
        self.assertEqual(len([p for p in node_b.peers.peers.values() if p.node_id == "node-a"]), 1)
        self.assertEqual(len([p for p in node_a.peers.peers.values() if p.node_id == "node-b"]), 1)


if __name__ == "__main__":
    unittest.main()
