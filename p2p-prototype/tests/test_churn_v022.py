"""Three-node churn tests, v022.

Simulated nodes on one local hub. Synchronous transport keeps
every step deterministic: connect, mine, drop, and rejoin all
complete before the next assertion, with no sleeps and no
timing thresholds.
"""

import unittest

from tests.helpers import make_node_triple, mine_block_on
from mutu_p2p.messages import block_msg


def connect_mesh(nodes):
    node_a, node_b, node_c = nodes
    assert node_a.connect("local://b") is not None
    assert node_a.connect("local://c") is not None
    assert node_b.connect("local://c") is not None


def drop_all_links(node):
    for conn_id in list(node.transport.links):
        node.transport.disconnect(conn_id)


def conn_to(node, addr):
    for conn_id, link_addr in node.transport.link_addr.items():
        if link_addr == addr:
            return conn_id
    return None


class TestThreeNodeChurn(unittest.TestCase):
    def make_triple(self):
        nodes = make_node_triple()
        for node in nodes:
            self.addCleanup(node.stop)
        return nodes

    def mine(self, node, count):
        for _ in range(count):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)

    def assert_converged(self, nodes, height):
        statuses = [node.status() for node in nodes]
        for node, status in zip(nodes, statuses):
            self.assertEqual(node.chain.height, height)
            self.assertEqual(status["height"], height)
            self.assertEqual(status["header_height"], height)
            self.assertEqual(status["registry"], 3)
            self.assertEqual(status["banned"], 0)
            # Epoch 0 subsidy is 8 per block at test heights.
            self.assertAlmostEqual(status["total_issued"], height * 8.0)
            self.assertAlmostEqual(status["commons"], height * 8.0 * 0.02)
            ok, held = node.chain.check_conservation()
            self.assertTrue(ok, held)
            self.assertAlmostEqual(held, status["total_issued"])
        tips = {node.chain.tip_hash for node in nodes}
        self.assertEqual(len(tips), 1, tips)
        self.assertEqual(len({status["tip"] for status in statuses}), 1)
        self.assertEqual(len({status["utxo_hash"] for status in statuses}), 1)
        self.assertTrue(statuses[0]["utxo_hash"])
        self.assertEqual(len({status["utxo_count"] for status in statuses}), 1)
        self.assertEqual(
            len({status["spendable_total"] for status in statuses}), 1
        )
        self.assertEqual(len({status["locked_total"] for status in statuses}), 1)
        balances = [node.chain.balances for node in nodes]
        self.assertEqual(balances[0], balances[1])
        self.assertEqual(balances[1], balances[2])
        own_total = sum(status["own_balance"] for status in statuses)
        self.assertAlmostEqual(
            own_total + statuses[0]["commons"], statuses[0]["total_issued"]
        )

    def test_three_nodes_sync_dropout_late_rejoin_reconverge(self):
        nodes = self.make_triple()
        node_a, node_b, node_c = nodes
        self.assertEqual(
            len({node.node_id for node in nodes}), 3
        )
        self.assertEqual(
            len({node.system_id for node in nodes}), 3
        )
        connect_mesh(nodes)
        for node in nodes:
            self.assertEqual(len(node.peers.peers), 2)

        # Common tip first, with each node producing blocks.
        self.mine(node_a, 3)
        self.mine(node_b, 2)
        self.mine(node_c, 1)
        self.assert_converged(nodes, 6)

        # Node C drops out. Nodes A and B keep advancing.
        drop_all_links(node_c)
        self.assertEqual(len(node_c.peers.peers), 0)
        self.assertEqual(len(node_a.peers.peers), 1)
        self.assertEqual(len(node_b.peers.peers), 1)
        self.mine(node_a, 4)
        self.mine(node_b, 3)
        self.assertEqual(node_a.chain.height, 13)
        self.assertEqual(node_b.chain.height, 13)
        self.assertEqual(node_a.chain.tip_hash, node_b.chain.tip_hash)
        self.assertEqual(node_c.chain.height, 6)
        self.assertNotEqual(node_c.chain.tip_hash, node_a.chain.tip_hash)

        # Late rejoin through one peer only. Header sync plus
        # block download must close a seven-block gap.
        self.assertIsNotNone(node_c.connect("local://a"))
        self.assert_converged(nodes, 13)

        # Mining after rejoin still relays across the rejoined link.
        self.mine(node_c, 2)
        self.assert_converged(nodes, 15)

    def test_repeated_churn_rotating_dropout_reconverges(self):
        nodes = self.make_triple()
        node_a, node_b, node_c = nodes
        connect_mesh(nodes)
        self.mine(node_a, 2)
        self.assert_converged(nodes, 2)

        # Cycle 1: node A drops, nodes B and C advance, node A
        # rejoins through node C only.
        drop_all_links(node_a)
        self.mine(node_b, 2)
        self.mine(node_c, 2)
        self.assertEqual(node_a.chain.height, 2)
        self.assertEqual(node_b.chain.height, 6)
        self.assertIsNotNone(node_a.connect("local://c"))
        self.assert_converged(nodes, 6)

        # Cycle 2: node B drops from the partial mesh, nodes A
        # and C advance, node B rejoins through node A only.
        drop_all_links(node_b)
        self.mine(node_a, 3)
        self.mine(node_c, 1)
        self.assertEqual(node_b.chain.height, 6)
        self.assertEqual(node_a.chain.height, 10)
        self.assertIsNotNone(node_b.connect("local://a"))
        self.assert_converged(nodes, 10)

    def test_bad_peer_ban_does_not_block_sync_via_other_peer(self):
        # Eclipse resistance as a peer-selection property stays
        # unproven: no anchor peers, no outbound diversity rule,
        # and no auto-connect to gossiped addresses exist in the
        # prototype. The narrower fact under test: one banned
        # bad peer does not stop sync through a remaining peer.
        nodes = self.make_triple()
        node_a, node_b, node_c = nodes
        connect_mesh(nodes)
        self.mine(node_a, 3)
        self.assert_converged(nodes, 3)

        tip_block = node_c.chain.blocks[node_c.chain.tip_hash]
        bad_block = mine_block_on(tip_block, node_b.systems, node_b.system_id)
        bad_block["payouts"]["producer"][node_b.system_id] += 5.0
        conn = conn_to(node_b, "local://c")
        self.assertIsNotNone(conn)
        node_b.transport.send(conn, "block", block_msg(bad_block))

        self.assertIn("node-b", node_c.peers.banned_node_ids)
        self.assertIsNone(node_c.peers.by_node_id("node-b"))
        self.assertEqual(node_c.chain.height, 3)

        # Node A remains linked to both nodes. New blocks reach
        # node C through node A despite the node B ban.
        self.mine(node_a, 3)
        self.assertEqual(node_a.chain.height, 6)
        self.assertEqual(node_b.chain.height, 6)
        self.assertEqual(node_c.chain.height, 6)
        self.assertEqual(node_c.chain.tip_hash, node_a.chain.tip_hash)
        self.assertEqual(
            node_c.status()["utxo_hash"], node_a.status()["utxo_hash"]
        )
        ok, held = node_c.chain.check_conservation()
        self.assertTrue(ok, held)


if __name__ == "__main__":
    unittest.main()
