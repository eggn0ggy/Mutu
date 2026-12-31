"""Peer-wire UTXO tests for v019.

v018 proved UTXO spends in-process: a node pooled its own
transaction through submit_utxo_tx and mined it. The peer-wire
path was different: Node._on_tx routed every non-registration
transaction through the legacy balance mempool, so a valid UTXO
transaction arriving over the wire was rejected and the sender
peer gained ban score. v019 routes UTXO transactions arriving
over the wire through mempool.add_utxo, with the same activated
set logic as submit_utxo_tx, duplicate txids dropped silently,
and other failures incrementing ban score with a ban at 10,
matching the legacy path.

These tests send UTXO transactions as raw peer messages from
node B to node A over the local transport. No test calls
submit_utxo_tx on the sending node for the wire cases: pooling
on the receiving node must come from _on_tx alone.

Prototype window is 40 blocks; window 1 maturity is 80.
"""

import unittest

from tests.helpers import make_node_pair, make_systems
from mutu_p2p.messages import tx_msg
from mutu_p2p.utxo import (
    LOCK_SPENDABLE,
    create_utxo_tx,
    to_units,
)


def mature_output(node, addr):
    """First mature spendable output for addr, sorted by outpoint."""
    height = node.chain.height
    candidates = []
    for (txid, vout), out in node.chain.utxo_set.outputs.items():
        if out["address"] != addr:
            continue
        if out.get("lock") != LOCK_SPENDABLE:
            continue
        if int(out.get("maturity_height", 0)) > height:
            continue
        if int(out["amount"]) <= 100_000:
            continue
        candidates.append((txid, int(vout), int(out["amount"])))
    candidates.sort()
    if not candidates:
        return None
    return candidates[0]


def books_close(node):
    issued = to_units(node.chain.total_issued)
    total = node.chain.utxo_set.total()
    pending = sum(node.chain.utxo_pending_work.values())
    dust = sum(node.chain.utxo_pending_dust.values())
    return total + pending + dust == issued


def send_from_b(node_b, tx):
    """Send one tx message from B to A over the local transport."""
    conn_ids = node_b.peers.conn_ids()
    assert len(conn_ids) == 1, conn_ids
    sent = node_b.transport.send(conn_ids[0], "tx", tx_msg(tx))
    assert sent, "transport send failed"
    return conn_ids[0]


class TestPeerUTXOSubmission(unittest.TestCase):
    """Two-node loopback: B sends a UTXO tx over the wire to A."""

    def setUp(self):
        self.systems, self.keys = make_systems()
        self.node_a, self.node_b = make_node_pair(self.systems, self.keys)
        self.node_a.connect("local://b")
        for _ in range(80):
            block, reason = self.node_a.mine_block()
            self.assertIsNotNone(block, reason)
        self.assertEqual(self.node_a.chain.height, 80)
        self.assertEqual(self.node_b.chain.height, 80)
        self.assertEqual(self.node_b.chain.tip_hash, self.node_a.chain.tip_hash)

    def tearDown(self):
        self.node_a.stop()
        self.node_b.stop()

    def test_peer_tx_pools_confirms_and_converges(self):
        priv_a, pub_a, addr_a = self.keys["test-a"]
        _priv_b, _pub_b, addr_b = self.keys["test-b"]
        outpoint = mature_output(self.node_a, addr_a)
        self.assertIsNotNone(outpoint)
        txid, vout, amount = outpoint
        payment = 50_000
        fee = 10_000
        tx = create_utxo_tx(
            priv_a, pub_a, [(txid, vout)],
            [{"amount": payment, "address": addr_b},
             {"amount": amount - payment - fee, "address": addr_a}])
        send_from_b(self.node_b, tx)
        self.assertIn(tx["txid"], self.node_a.mempool)
        self.assertNotIn(tx["txid"], self.node_b.mempool)
        block, reason = self.node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(self.node_a.chain.height, 81)
        self.assertEqual(self.node_b.chain.height, 81)
        self.assertEqual(self.node_b.chain.tip_hash, self.node_a.chain.tip_hash)
        self.assertEqual(
            self.node_b.chain.utxo_hashes[81], self.node_a.chain.utxo_hashes[81])
        for node in (self.node_a, self.node_b):
            self.assertIsNone(node.chain.utxo_set.get((txid, vout)))
            self.assertIsNotNone(node.chain.utxo_set.get((tx["txid"], 0)))
            self.assertIsNotNone(node.chain.utxo_set.get((tx["txid"], 1)))
            self.assertIn(tx["txid"], node.chain.seen_txids)
            self.assertTrue(books_close(node))

    def test_peer_double_spend_first_seen_and_no_ban(self):
        priv_a, pub_a, addr_a = self.keys["test-a"]
        _priv_b, _pub_b, addr_b = self.keys["test-b"]
        outpoint = mature_output(self.node_a, addr_a)
        self.assertIsNotNone(outpoint)
        txid, vout, amount = outpoint
        first = create_utxo_tx(
            priv_a, pub_a, [(txid, vout)],
            [{"amount": 50_000, "address": addr_b},
             {"amount": amount - 50_000 - 10_000, "address": addr_a}])
        send_from_b(self.node_b, first)
        self.assertIn(first["txid"], self.node_a.mempool)
        second = create_utxo_tx(
            priv_a, pub_a, [(txid, vout)],
            [{"amount": 60_000, "address": addr_b},
             {"amount": amount - 60_000 - 10_000, "address": addr_a}])
        send_from_b(self.node_b, second)
        self.assertNotIn(second["txid"], self.node_a.mempool)
        self.assertIn(first["txid"], self.node_a.mempool)
        peer = self.node_a.peers.by_node_id("node-b")
        self.assertIsNotNone(peer)
        self.assertEqual(peer.ban_score, 1)
        self.assertNotIn("node-b", self.node_a.peers.banned_node_ids)
        self.assertEqual(len(self.node_a.peers.peers), 1)

    def test_peer_duplicate_txid_dropped_without_ban(self):
        priv_a, pub_a, addr_a = self.keys["test-a"]
        _priv_b, _pub_b, addr_b = self.keys["test-b"]
        outpoint = mature_output(self.node_a, addr_a)
        self.assertIsNotNone(outpoint)
        txid, vout, amount = outpoint
        tx = create_utxo_tx(
            priv_a, pub_a, [(txid, vout)],
            [{"amount": 50_000, "address": addr_b},
             {"amount": amount - 50_000 - 10_000, "address": addr_a}])
        send_from_b(self.node_b, tx)
        self.assertIn(tx["txid"], self.node_a.mempool)
        send_from_b(self.node_b, tx)
        self.assertIn(tx["txid"], self.node_a.mempool)
        peer = self.node_a.peers.by_node_id("node-b")
        self.assertIsNotNone(peer)
        self.assertEqual(peer.ban_score, 0)
        self.assertNotIn("node-b", self.node_a.peers.banned_node_ids)


class TestPeerUTXOImmature(unittest.TestCase):
    """An immature UTXO tx over the wire is rejected, no ban on first failure."""

    def setUp(self):
        self.systems, self.keys = make_systems()
        self.node_a, self.node_b = make_node_pair(self.systems, self.keys)
        self.node_a.connect("local://b")
        for _ in range(10):
            block, reason = self.node_a.mine_block()
            self.assertIsNotNone(block, reason)
        self.assertEqual(self.node_a.chain.height, 10)
        self.assertEqual(self.node_b.chain.height, 10)

    def tearDown(self):
        self.node_a.stop()
        self.node_b.stop()

    def test_immature_peer_tx_rejected_without_ban(self):
        priv_a, pub_a, addr_a = self.keys["test-a"]
        _priv_b, _pub_b, addr_b = self.keys["test-b"]
        # A window 1 producer output exists at height 10, with
        # maturity 80. Spending it at height 10 must fail maturity.
        candidates = []
        for (txid, vout), out in self.node_a.chain.utxo_set.outputs.items():
            if out["address"] != addr_a:
                continue
            if out.get("lock") != LOCK_SPENDABLE:
                continue
            if int(out.get("maturity_height", 0)) != 80:
                continue
            candidates.append((txid, int(vout), int(out["amount"])))
        candidates.sort()
        self.assertGreater(len(candidates), 0)
        txid, vout, amount = candidates[0]
        tx = create_utxo_tx(
            priv_a, pub_a, [(txid, vout)],
            [{"amount": 50_000, "address": addr_b},
             {"amount": amount - 50_000 - 10_000, "address": addr_a}])
        send_from_b(self.node_b, tx)
        self.assertNotIn(tx["txid"], self.node_a.mempool)
        peer = self.node_a.peers.by_node_id("node-b")
        self.assertIsNotNone(peer)
        self.assertEqual(peer.ban_score, 1)
        self.assertNotIn("node-b", self.node_a.peers.banned_node_ids)
        self.assertEqual(len(self.node_a.peers.peers), 1)


if __name__ == "__main__":
    unittest.main()
