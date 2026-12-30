"""Attestation deferral tests (v024).

Attestation is deferred to a possible future upgrade. Stock
hardware with a software identity must count work, escrow a bond,
qualify, and activate with no attested status. The attested flag
stays in registry records as deferred scaffolding only. The flag
grants no mining, payout, work-counting, or activation advantage
in the launch path.

Compressed scale matches v023: one 40-block window stands in for
28 days, two windows stand in for 56 days, block 80 is the
compressed day-56 point, and block 120 is the compressed
day-84 point. No real 56-day run happens here.
"""

import unittest

from mutu_p2p.activation import ActivationConfig, process_queue
from mutu_p2p.chain import ChainState
from mutu_p2p.stratum import StratumController
from mutu_p2p.utxo import LOCK_BOND, LOCK_ESCROW
from tests.helpers import make_node_pair, make_systems
from tests.test_activation import activated_system, mine_n, wallet
from tests.test_activation_queue_v023 import total_for

BOND_UNITS = 5 * 100_000_000
WINDOW_WORK_UNITS = 7_996_800_000


def waiting_system(seed, attested, device_th=1.2):
    _priv, _pub, addr = wallet(seed)
    return {
        "address": addr,
        "device_th": device_th,
        "attested": attested,
        "delegated": False,
        "activated": False,
    }


def run_lifecycle(attested):
    config = ActivationConfig(enabled=True)
    miner = activated_system("v024-miner")
    new_system = waiting_system("v024-new", attested)
    chain = ChainState([miner, new_system], activation_config=config)
    addr = new_system["address"]
    mine_n(chain, miner["address"], 80)
    at_80 = dict(chain.activation[addr])
    bond_at_80 = total_for(chain, addr, LOCK_BOND)
    escrow_at_80 = total_for(chain, addr, LOCK_ESCROW)
    mine_n(chain, miner["address"], 1)
    at_81 = dict(chain.activation[addr])
    mine_n(chain, miner["address"], 39)
    return chain, addr, at_80, bond_at_80, escrow_at_80, at_81


class TestNonAttestedLifecycle(unittest.TestCase):
    def test_non_attested_system_escrows_qualifies_and_activates(self):
        chain, addr, at_80, bond_at_80, escrow_at_80, at_81 = (
            run_lifecycle(attested=False)
        )
        self.assertEqual(at_80["work_blocks"], 80)
        self.assertTrue(at_80["bond_posted"])
        self.assertAlmostEqual(at_80["escrow"], 5.0)
        self.assertEqual(at_80["qualified_height"], 80)
        self.assertFalse(at_80["activated"])
        self.assertEqual(bond_at_80, BOND_UNITS)
        self.assertEqual(escrow_at_80, WINDOW_WORK_UNITS - BOND_UNITS)
        self.assertTrue(at_81["activated"])
        self.assertEqual(at_81["activated_height"], 81)
        self.assertEqual(chain.height, 120)
        self.assertEqual(total_for(chain, addr, LOCK_BOND), BOND_UNITS)
        self.assertEqual(
            total_for(chain, addr, LOCK_ESCROW),
            WINDOW_WORK_UNITS - BOND_UNITS,
        )
        self.assertEqual(total_for(chain, addr, "spendable"), WINDOW_WORK_UNITS)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_attested_and_non_attested_treatment_matches(self):
        results = []
        for attested in (True, False):
            chain, addr, at_80, bond_at_80, escrow_at_80, at_81 = (
                run_lifecycle(attested=attested)
            )
            outputs = sorted(
                (o["lock"], o["amount"])
                for o in chain.utxo_set.outputs.values()
                if o["address"] == addr
            )
            payouts = chain.blocks[chain.tip_hash]["payouts"]
            results.append(
                (
                    at_80,
                    bond_at_80,
                    escrow_at_80,
                    at_81,
                    chain.activation[addr],
                    chain.balances.get(addr, 0.0),
                    outputs,
                    sorted(payouts["producer"].values()),
                    sorted(payouts["work"].values()),
                    payouts["dividend"],
                )
            )
        self.assertEqual(results[0], results[1])

    def test_tiny_work_non_attested_never_activates(self):
        config = ActivationConfig(enabled=True)
        miner = activated_system("v024-miner")
        tiny = waiting_system("v024-tiny", False, device_th=0.01)
        chain = ChainState([miner, tiny], activation_config=config)
        mine_n(chain, miner["address"], 80)
        record = chain.activation[tiny["address"]]
        self.assertEqual(record["work_blocks"], 80)
        self.assertFalse(record["bond_posted"])
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])
        self.assertGreater(record["escrow"], 0.0)
        self.assertLess(record["escrow"], 5.0)
        self.assertAlmostEqual(chain.balances.get(tiny["address"], 0.0), 0.0)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)


class TestQueueAndMiningWithoutAttestation(unittest.TestCase):
    def test_queue_cap_unchanged_for_non_attested_pending(self):
        config = ActivationConfig(enabled=True)
        registry = []
        activation = {}
        for i in range(1000):
            addr = "active-%05d" % i
            registry.append(
                {
                    "address": addr,
                    "device_th": 1.2,
                    "attested": False,
                    "delegated": False,
                }
            )
            activation[addr] = {
                "activated": True,
                "bond_posted": True,
                "escrow": 0.0,
                "work_blocks": 0,
                "qualified_height": None,
                "activated_height": 0,
            }
        for i in range(250):
            addr = "pending-%05d" % i
            registry.append(
                {
                    "address": addr,
                    "device_th": 1.2,
                    "attested": False,
                    "delegated": False,
                }
            )
            activation[addr] = {
                "activated": False,
                "bond_posted": True,
                "escrow": 5.0,
                "work_blocks": 80,
                "qualified_height": 80,
                "activated_height": None,
            }
        result = process_queue(activation, registry, 81, config)
        admitted = [
            addr
            for addr in result
            if result[addr]["activated"] and not activation[addr]["activated"]
        ]
        self.assertEqual(len(admitted), 100)
        self.assertEqual(admitted[0], "pending-00000")
        self.assertEqual(admitted[-1], "pending-00099")
        off_boundary = process_queue(activation, registry, 82, config)
        self.assertEqual(
            sum(1 for rec in off_boundary.values() if rec["activated"]), 1000
        )

    def test_registered_non_attested_mines_and_authorizes(self):
        systems, keys = make_systems()
        for system in systems:
            system["attested"] = False
        node_a, _node_b = make_node_pair(systems=systems, keys=keys)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_a.chain.height, 1)
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        ok, reason, _activated = controller.authorize(node_a.system_id)
        self.assertTrue(ok, reason)
        job, reason = controller.build_job(node_a.system_id)
        self.assertIsNotNone(job, reason)
        self.assertEqual(job["header"]["producer"], node_a.system_id)

    def test_unregistered_address_still_rejected(self):
        systems, keys = make_systems()
        for system in systems:
            system["attested"] = False
        node_a, _node_b = make_node_pair(systems=systems, keys=keys)
        _priv, _pub, outsider = wallet("v024-outsider")
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        ok, reason, _activated = controller.authorize(outsider)
        self.assertFalse(ok)
        self.assertEqual(reason, "address not registered")
        job, reason = controller.build_job(outsider)
        self.assertIsNone(job)
        self.assertEqual(reason, "mining system not registered")


if __name__ == "__main__":
    unittest.main()
