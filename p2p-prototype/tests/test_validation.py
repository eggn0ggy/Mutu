import unittest

from tests.helpers import make_systems
from mutu_p2p.params import cap_of_height, subsidy_of_height
from mutu_p2p.signing import create_tx
from mutu_p2p.validation import (
    block_size_ok,
    compute_payouts,
    validate_tx,
)


class TestSchedule(unittest.TestCase):
    def test_subsidy_and_cap_by_height(self):
        cases = [
            (1, 8, 4.57),
            (400, 8, 4.57),
            (401, 12, 5.38),
            (4000, 2, 19.74),
            (4001, 1.0, 19.74),
        ]
        for height, subsidy, cap in cases:
            self.assertEqual(subsidy_of_height(height), subsidy)
            self.assertEqual(cap_of_height(height), cap)


class TestPayouts(unittest.TestCase):
    def test_split_fractions(self):
        systems, _keys = make_systems()
        payouts, claims = compute_payouts(8.0, systems, systems[0]["address"], 4.57)
        self.assertAlmostEqual(payouts["commons"], 0.16)
        self.assertAlmostEqual(sum(payouts["producer"].values()), 7.84 * 0.49)
        # Folded v018: work 51% of post-commons remainder, dividend removed.
        self.assertAlmostEqual(sum(payouts["work"].values()), 7.84 * 0.51)
        self.assertAlmostEqual(sum(payouts["dividend"].values()), 0.0)
        self.assertAlmostEqual(claims[systems[0]["address"]], 1.2)
        self.assertAlmostEqual(claims[systems[1]["address"]], 4.0)

    def test_dividend_fallback_without_qualifiers(self):
        systems, _keys = make_systems()
        delegated = [dict(s, delegated=True) for s in systems]
        payouts, _claims = compute_payouts(8.0, delegated, delegated[0]["address"], 4.57)
        self.assertEqual(payouts["dividend"], {})
        # Folded v018: delegated work is full pro-rata work pay.
        self.assertAlmostEqual(sum(payouts["work"].values()), 7.84 * 0.51)

    def test_cap_clamps_claim(self):
        systems, _keys = make_systems()
        _payouts, claims = compute_payouts(8.0, systems, systems[0]["address"], 4.57)
        big = dict(systems[1], device_th=104.0)
        _payouts, claims = compute_payouts(8.0, [systems[0], big], systems[0]["address"], 4.57)
        self.assertAlmostEqual(claims[big["address"]], 4.57)


class TestTransactions(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.priv_a, self.pub_a, self.addr_a = self.keys["test-a"]
        self.priv_b, self.pub_b, self.addr_b = self.keys["test-b"]
        self.balances = {self.addr_a: 10.0, self.addr_b: 0.0}

    def good_tx(self, amount=1.0, fee=0.05):
        return create_tx(self.priv_a, self.pub_a, self.addr_b, amount, fee)

    def test_good_tx_passes(self):
        ok, reason = validate_tx(self.good_tx(), self.balances, set())
        self.assertTrue(ok, reason)

    def test_tampered_signature_fails(self):
        tx = self.good_tx()
        tx["amount"] = 2.0
        ok, _reason = validate_tx(tx, self.balances, set())
        self.assertFalse(ok)

    def test_insufficient_balance_fails(self):
        ok, _reason = validate_tx(self.good_tx(amount=99.0), self.balances, set())
        self.assertFalse(ok)

    def test_self_send_fails(self):
        tx = create_tx(self.priv_a, self.pub_a, self.addr_a, 1.0, 0.05)
        ok, _reason = validate_tx(tx, self.balances, set())
        self.assertFalse(ok)

    def test_fee_below_minimum_fails(self):
        ok, _reason = validate_tx(self.good_tx(fee=0.01), self.balances, set())
        self.assertFalse(ok)

    def test_replay_fails(self):
        tx = self.good_tx()
        ok, _reason = validate_tx(tx, self.balances, {tx["txid"]})
        self.assertFalse(ok)

    def test_txid_mismatch_fails(self):
        tx = self.good_tx()
        tx["txid"] = "0" * 64
        ok, _reason = validate_tx(tx, self.balances, set())
        self.assertFalse(ok)


class TestBlockSize(unittest.TestCase):
    def test_size_gate(self):
        self.assertTrue(block_size_ok({"a": 1}))
        self.assertFalse(block_size_ok({"pad": "x" * (2 * 1024 * 1024 + 1)}))


if __name__ == "__main__":
    unittest.main()
