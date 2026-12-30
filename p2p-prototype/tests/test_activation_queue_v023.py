"""Activation and queue simulation, compressed scale (v023).

Scale mapping, stated plainly: one prototype window is 40 blocks
and stands in for a 28-day mainnet window. Two windows stand in for
56 days. Settlement of window one lands at block 80, the compressed
day-56 point. Settlement of window two lands at block 120, the
compressed day-84 point. No real 56-day run happens here.

Gate status, stated plainly: bond plus two work windows is the
implemented gate. The 10 TH-days bar is a design proposal pending
founder veto; a constant names the bar, and no activation code
enforces the bar yet. Work counting required attested status in
v023. Attestation deferral lands in v024, with separate tests.
"""

import math
import unittest

from mutu_p2p.activation import ActivationConfig, process_queue
from mutu_p2p.chain import ChainState
from mutu_p2p.utxo import ACTIVATION_WORK_BAR_TH_DAYS, LOCK_BOND, LOCK_ESCROW
from tests.test_activation import (
    activated_system,
    element,
    mine_n,
    registration_for,
    wallet,
)

BOND_UNITS = 5 * 100_000_000
WINDOW_WORK_UNITS = 7_996_800_000


def outputs_for(chain, addr):
    return [o for o in chain.utxo_set.outputs.values() if o["address"] == addr]


def total_for(chain, addr, lock):
    return sum(o["amount"] for o in outputs_for(chain, addr) if o["lock"] == lock)


class TestCompressedLifecycle(unittest.TestCase):
    def test_register_escrow_activate_and_settlement_timing(self):
        config = ActivationConfig(enabled=True)
        self.assertEqual(config.window_blocks, 40)
        self.assertEqual(config.work_blocks_required, 80)
        self.assertEqual(config.bond_amount, 5.0)
        miner = activated_system("v023-miner")
        chain = ChainState([miner], activation_config=config)
        miner_addr = miner["address"]
        _priv, _pub, addr = wallet("v023-new")
        reg = registration_for(element("v023-elem"), addr)

        mine_n(chain, miner_addr, 1, txs_by_height={1: [reg]})
        record = chain.activation[addr]
        self.assertFalse(record["activated"])
        self.assertFalse(record["bond_posted"])
        self.assertEqual(record["work_blocks"], 1)
        self.assertGreater(record["escrow"], 0.0)
        self.assertLess(record["escrow"], 5.0)

        # End of compressed window one. Bond full, work half done.
        mine_n(chain, miner_addr, 39)
        record = chain.activation[addr]
        self.assertEqual(chain.height, 40)
        self.assertTrue(record["bond_posted"])
        self.assertAlmostEqual(record["escrow"], 5.0)
        self.assertEqual(record["work_blocks"], 40)
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])
        # Implemented float-balance reading: overflow past a full
        # bond is spendable in the legacy balance view before
        # activation. UTXO work outputs stay escrow-locked until
        # activation, checked at settlement below.
        self.assertGreater(chain.balances.get(addr, 0.0), 0.0)

        # One block short of two full windows: still not qualified.
        mine_n(chain, miner_addr, 39)
        record = chain.activation[addr]
        self.assertEqual(chain.height, 79)
        self.assertEqual(record["work_blocks"], 79)
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])

        # Block 80 completes two windows and settles window one.
        # Qualification records at 80. Activation takes effect at
        # the next block, never the same block.
        mine_n(chain, miner_addr, 1)
        record = chain.activation[addr]
        self.assertEqual(record["work_blocks"], 80)
        self.assertEqual(record["qualified_height"], 80)
        self.assertFalse(record["activated"])
        self.assertEqual(total_for(chain, addr, LOCK_BOND), BOND_UNITS)
        self.assertEqual(
            total_for(chain, addr, LOCK_ESCROW),
            WINDOW_WORK_UNITS - BOND_UNITS,
        )
        # UTXO books: issued 640 coins, window-two work pool still
        # pending at 159.936 coins, remainder present as outputs.
        utxo_total = sum(o["amount"] for o in chain.utxo_set.outputs.values())
        self.assertEqual(utxo_total, 48_006_400_000)

        # Block 81 activates. Escrow lock stays on the output, and
        # activation status makes the output spendable under UTXO
        # validation rules. Bond output stays bond-locked.
        mine_n(chain, miner_addr, 1)
        record = chain.activation[addr]
        self.assertTrue(record["activated"])
        self.assertEqual(record["activated_height"], 81)
        self.assertEqual(total_for(chain, addr, LOCK_BOND), BOND_UNITS)
        self.assertEqual(
            total_for(chain, addr, LOCK_ESCROW),
            WINDOW_WORK_UNITS - BOND_UNITS,
        )

        # Block 120 settles window two, the compressed day-84
        # point. Activated status means spendable lock at issue.
        mine_n(chain, miner_addr, 39)
        self.assertEqual(chain.height, 120)
        self.assertEqual(total_for(chain, addr, "spendable"), WINDOW_WORK_UNITS)
        self.assertEqual(total_for(chain, addr, LOCK_BOND), BOND_UNITS)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)


class TestBelowBarStaysEscrowed(unittest.TestCase):
    def test_tiny_work_never_qualifies_and_escrow_is_kept(self):
        config = ActivationConfig(enabled=True)
        miner = activated_system("v023-miner")
        chain = ChainState([miner], activation_config=config)
        miner_addr = miner["address"]
        _priv, _pub, addr = wallet("v023-tiny")
        reg = registration_for(element("v023-tiny-elem"), addr, device_th=0.01)
        mine_n(chain, miner_addr, 1, txs_by_height={1: [reg]})
        mine_n(chain, miner_addr, 79)
        record = chain.activation[addr]
        self.assertEqual(record["work_blocks"], 80)
        self.assertFalse(record["bond_posted"])
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])
        # Escrow kept, not forfeited. No spendable float balance.
        self.assertGreater(record["escrow"], 0.0)
        self.assertLess(record["escrow"], 5.0)
        self.assertAlmostEqual(chain.balances.get(addr, 0.0), 0.0)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_proposed_th_days_bar_arithmetic(self):
        # Proposal only, pending founder veto. Constant exists;
        # activation code does not enforce the bar yet.
        self.assertEqual(ACTIVATION_WORK_BAR_TH_DAYS, 10.0)
        gamma_th_days_56 = 1.2 * 56
        tiny_th_days_56 = 0.1 * 56
        self.assertAlmostEqual(gamma_th_days_56, 67.2)
        self.assertGreater(gamma_th_days_56, ACTIVATION_WORK_BAR_TH_DAYS)
        self.assertAlmostEqual(tiny_th_days_56, 5.6)
        self.assertLess(tiny_th_days_56, ACTIVATION_WORK_BAR_TH_DAYS)
        # A Gamma-rate system crosses the proposed bar in days,
        # well inside the 56-day gate. The gate still waits the
        # full two windows.
        self.assertAlmostEqual(ACTIVATION_WORK_BAR_TH_DAYS / 1.2, 8.3333333, places=6)


def queue_state(activated_count, pending_count, qualified_height=80):
    registry = []
    activation = {}
    for i in range(activated_count):
        addr = "active-%05d" % i
        registry.append(
            {"address": addr, "device_th": 1.2, "attested": True, "delegated": False}
        )
        activation[addr] = {
            "activated": True, "bond_posted": True, "escrow": 0.0,
            "work_blocks": 0, "qualified_height": None, "activated_height": 0,
        }
    for i in range(pending_count):
        addr = "pending-%05d" % i
        registry.append(
            {"address": addr, "device_th": 1.2, "attested": True, "delegated": False}
        )
        activation[addr] = {
            "activated": False, "bond_posted": True, "escrow": 5.0,
            "work_blocks": 80, "qualified_height": qualified_height,
            "activated_height": None,
        }
    return registry, activation


def newly_activated(before, after):
    return [
        addr for addr in after
        if after[addr]["activated"] and not before[addr]["activated"]
    ]


class TestQueueBoundaryRealThreshold(unittest.TestCase):
    def setUp(self):
        # Real defaults: threshold 1000, frac 0.10, window 40.
        # Block 81 opens window three, a boundary block.
        # Block 82 sits inside a window, not a boundary.
        self.config = ActivationConfig(enabled=True)

    def test_999_activated_queue_off_all_admitted_mid_window(self):
        registry, activation = queue_state(999, 25)
        result = process_queue(activation, registry, 82, self.config)
        self.assertEqual(len(newly_activated(activation, result)), 25)

    def test_1000_activated_queue_on_cap_100_at_boundary(self):
        registry, activation = queue_state(1000, 250)
        result = process_queue(activation, registry, 81, self.config)
        admitted = newly_activated(activation, result)
        self.assertEqual(len(admitted), 100)
        self.assertEqual(admitted[0], "pending-00000")
        self.assertEqual(admitted[-1], "pending-00099")
        self.assertFalse(result["pending-00100"]["activated"])

    def test_1000_activated_no_admission_off_boundary(self):
        registry, activation = queue_state(1000, 250)
        result = process_queue(activation, registry, 82, self.config)
        self.assertEqual(len(newly_activated(activation, result)), 0)

    def test_1001_and_10000_cap_floor_maths(self):
        registry, activation = queue_state(1001, 250)
        result = process_queue(activation, registry, 81, self.config)
        self.assertEqual(len(newly_activated(activation, result)), 100)

        registry, activation = queue_state(10000, 1500)
        result = process_queue(activation, registry, 81, self.config)
        self.assertEqual(len(newly_activated(activation, result)), 1000)

    def test_waiting_systems_admitted_over_later_boundaries(self):
        registry, activation = queue_state(1000, 250)
        # Boundary blocks: 81, 121, 161 under a 40-block window.
        # Caps grow with activated count: 100, then 110, then 40
        # remaining. No admission between boundaries.
        activation = process_queue(activation, registry, 81, self.config)
        self.assertEqual(
            sum(1 for r in activation.values() if r["activated"]), 1100
        )
        between = process_queue(activation, registry, 100, self.config)
        self.assertEqual(
            sum(1 for r in between.values() if r["activated"]), 1100
        )
        activation = process_queue(activation, registry, 121, self.config)
        self.assertEqual(
            sum(1 for r in activation.values() if r["activated"]), 1210
        )
        activation = process_queue(activation, registry, 161, self.config)
        self.assertEqual(
            sum(1 for r in activation.values() if r["activated"]), 1250
        )
        self.assertTrue(
            all(r["activated"] for r in activation.values())
        )


def queue_windows_to_admit(start_activated, admit_count, frac=0.10):
    """Window boundaries needed under a per-window admission cap."""
    activated = start_activated
    admitted = 0
    windows = 0
    while admitted < admit_count:
        cap = max(1, int(math.floor(frac * activated)))
        take = min(cap, admit_count - admitted)
        admitted += take
        activated += take
        windows += 1
    return windows


class TestSybilCostModel(unittest.TestCase):
    """Priced, not prevented. Funded identity creation stays open."""

    def test_one_identity_cost(self):
        self.assertEqual(1 * 5, 5)  # bond coins locked per identity
        self.assertEqual(2 * 28, 56)  # days of credited work minimum
        self.assertAlmostEqual(1.2 * 56, 67.2)  # Gamma-rate TH-days

    def test_outvote_1000_cost_and_queue_time(self):
        identities = 1001
        self.assertEqual(identities * 5, 5005)  # bond coins locked
        self.assertEqual(identities * 10, 10010)  # proposed TH-days bar total
        windows = queue_windows_to_admit(1000, identities)
        self.assertEqual(windows, 8)
        self.assertEqual(windows * 28, 224)  # queue days after qualification
        self.assertEqual(56 + windows * 28, 280)  # minimum total days
        # One Gamma-rate device supplying every identity bar alone:
        self.assertAlmostEqual(10010 / 1.2, 8341.6667, places=3)

    def test_majority_against_10000_cost_and_queue_time(self):
        identities = 10001
        self.assertEqual(identities * 5, 50005)
        windows = queue_windows_to_admit(10000, identities)
        self.assertEqual(windows, 8)
        self.assertEqual(56 + windows * 28, 280)

    def test_seed_half_cap_comparison_not_adopted(self):
        # Comparison only. A 50 percent seed cap is a design
        # option, not an adopted rule, and no code implements it.
        self.assertEqual(queue_windows_to_admit(1000, 1001, frac=0.50), 2)
        self.assertEqual(queue_windows_to_admit(1000, 1001, frac=0.10), 8)


if __name__ == "__main__":
    unittest.main()
