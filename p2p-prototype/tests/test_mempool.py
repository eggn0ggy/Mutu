import unittest

from tests.helpers import make_systems
from mutu_p2p.mempool import Mempool
from mutu_p2p.signing import create_tx


class TestMempool(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.priv_a, self.pub_a, self.addr_a = self.keys["test-a"]
        self.priv_b, self.pub_b, self.addr_b = self.keys["test-b"]
        self.balances = {self.addr_a: 100.0, self.addr_b: 100.0}
        self.pool = Mempool()

    def tx(self, priv, pub, recipient, amount, fee):
        return create_tx(priv, pub, recipient, amount, fee)

    def test_add_and_duplicate(self):
        tx = self.tx(self.priv_a, self.pub_a, self.addr_b, 1.0, 0.05)
        ok, reason = self.pool.add(tx, self.balances)
        self.assertTrue(ok, reason)
        self.assertEqual(len(self.pool), 1)
        ok, _reason = self.pool.add(tx, self.balances)
        self.assertFalse(ok)

    def test_pending_spends_block_double_spend(self):
        first = self.tx(self.priv_a, self.pub_a, self.addr_b, 6.0, 0.05)
        ok, reason = self.pool.add(first, {self.addr_a: 10.0, self.addr_b: 0.0})
        self.assertTrue(ok, reason)
        second = self.tx(self.priv_a, self.pub_a, self.addr_b, 5.0, 0.05)
        ok, _reason = self.pool.add(second, {self.addr_a: 10.0, self.addr_b: 0.0})
        self.assertFalse(ok)

    def test_eviction_drops_lowest_fee(self):
        pool = Mempool(max_txs=3)
        for fee in (0.05, 0.06, 0.07, 0.08):
            tx = self.tx(self.priv_a, self.pub_a, self.addr_b, 1.0, fee)
            ok, reason = pool.add(tx, self.balances)
            self.assertTrue(ok, reason)
        self.assertEqual(len(pool), 3)
        fees = sorted(t["fee"] for t in pool.txs.values())
        self.assertEqual(fees, [0.06, 0.07, 0.08])

    def test_take_for_block_fee_order(self):
        for fee in (0.05, 0.09, 0.06):
            tx = self.tx(self.priv_a, self.pub_a, self.addr_b, 1.0, fee)
            self.pool.add(tx, self.balances)
        taken = self.pool.take_for_block(2)
        self.assertEqual([t["fee"] for t in taken], [0.09, 0.06])

    def test_apply_block_removes_and_marks_seen(self):
        tx = self.tx(self.priv_a, self.pub_a, self.addr_b, 1.0, 0.05)
        self.pool.add(tx, self.balances)
        block = {"txs": [tx]}
        self.pool.apply_block(block)
        self.assertEqual(len(self.pool), 0)
        ok, _reason = self.pool.add(tx, self.balances)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
