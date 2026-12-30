"""Software-identity registration tests (v025).

A new system joins with a software identity key only. No
attestation field, no vendor credential, no chip proof. The
registration transaction enters the mempool, relays to peers,
lands in a block, and appends a pre-activation registry entry.
Bond escrow, credited-work windows, queue rules, and activation
then apply exactly as in v023 and v024.

Compressed scale matches v023 and v024: one 40-block window
stands in for 28 days, two windows stand in for 56 days.
No real 56-day run happens here. Funded identity creation stays
open: bond, wait, and queue price extra identities. Registration
alone prevents no funded identity.
"""

import copy
import unittest

from mutu_p2p.activation import ActivationConfig
from mutu_p2p.chain import ChainState
from mutu_p2p.daa import TEST_ROOTS
from mutu_p2p.mempool import Mempool
from mutu_p2p.registration import build_software_registration
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.utxo import LOCK_BOND, LOCK_ESCROW
from mutu_p2p.validation import resolve_registrations, validate_registration
from tests.helpers import make_node_pair
from tests.test_activation import activated_system, mine_n
from tests.test_activation_queue_v023 import total_for

BOND_UNITS = 5 * 100_000_000
WINDOW_WORK_UNITS = 7_996_800_000


def software_registration(seed, device_th=1.2):
    priv, pub, addr = keypair_from_seed(seed)
    tx = build_software_registration(priv, pub, device_th)
    return tx, addr


def validate(tx, registry=(), nullifiers=(), seen=()):
    return validate_registration(
        tx, list(registry), set(nullifiers), set(seen), TEST_ROOTS
    )


class TestSoftwareRegistrationValidation(unittest.TestCase):
    def test_valid_registration_resolves_pre_activation(self):
        tx, addr = software_registration("v025-new")
        ok, reason = validate(tx)
        self.assertTrue(ok, reason)
        registry, nullifiers, ok, reason = resolve_registrations(
            [], set(), set(), [tx], TEST_ROOTS
        )
        self.assertTrue(ok, reason)
        self.assertEqual(nullifiers, set())
        self.assertEqual(len(registry), 1)
        entry = registry[0]
        self.assertEqual(entry["address"], addr)
        self.assertEqual(entry["device_th"], 1.2)
        self.assertFalse(entry["attested"])
        self.assertFalse(entry["delegated"])
        self.assertNotIn("activated", entry)
        self.assertEqual(entry["identity_pub"], tx["identity_pub"])

    def test_duplicate_and_replay_rejected(self):
        tx, _addr = software_registration("v025-new")
        registry, _nulls, ok, reason = resolve_registrations(
            [], set(), set(), [tx], TEST_ROOTS
        )
        self.assertTrue(ok, reason)
        # Exact replay against confirmed state.
        ok, _reason = validate(tx, registry, seen={tx["txid"]})
        self.assertFalse(ok)
        # Same identity, fresh transaction content, confirmed registry.
        again, _addr2 = software_registration("v025-new", device_th=2.0)
        self.assertNotEqual(again["txid"], tx["txid"])
        ok, reason = validate(again, registry)
        self.assertFalse(ok)
        self.assertEqual(reason, "address already registered")
        # Duplicate inside one block.
        _reg, _nulls, ok, _reason = resolve_registrations(
            [], set(), set(), [tx, again], TEST_ROOTS
        )
        self.assertFalse(ok)

    def test_bad_or_missing_signature_rejected(self):
        tx, _addr = software_registration("v025-new")
        bad = copy.deepcopy(tx)
        bad["identity_sig"] = "00" * 64
        ok, reason = validate(bad)
        self.assertFalse(ok)
        self.assertEqual(reason, "bad identity signature")
        missing = copy.deepcopy(tx)
        del missing["identity_sig"]
        ok, _reason = validate(missing)
        self.assertFalse(ok)
        empty = copy.deepcopy(tx)
        empty["identity_sig"] = ""
        ok, _reason = validate(empty)
        self.assertFalse(ok)

    def test_impersonation_rejected(self):
        victim_tx, victim_addr = software_registration("v025-victim")
        registry, _nulls, ok, reason = resolve_registrations(
            [], set(), set(), [victim_tx], TEST_ROOTS
        )
        self.assertTrue(ok, reason)
        # Attacker key, victim payout address.
        forged, _attacker_addr = software_registration("v025-attacker")
        forged["payout_address"] = victim_addr
        ok, _reason = validate(forged, registry)
        self.assertFalse(ok)
        # Victim identity, attacker signature.
        swapped, _addr = software_registration("v025-victim", device_th=2.0)
        attacker_tx, _a = software_registration("v025-attacker")
        swapped["identity_sig"] = attacker_tx["identity_sig"]
        ok, reason = validate(swapped, registry)
        self.assertFalse(ok)
        self.assertEqual(reason, "bad identity signature")

    def test_activated_or_attested_claim_rejected(self):
        for field, value in (
            ("activated", True),
            ("attested", True),
            ("bond_posted", True),
            ("escrow", 5.0),
            ("work_blocks", 80),
        ):
            tx, _addr = software_registration("v025-claim")
            tx[field] = value
            ok, reason = validate(tx)
            self.assertFalse(ok, field)
            self.assertEqual(reason, "registration unexpected field %s" % field)

    def test_malformed_and_oversized_rejected(self):
        cases = []
        tx, _addr = software_registration("v025-malformed")
        huge = copy.deepcopy(tx)
        huge["note"] = "x" * 5000
        cases.append(huge)
        for field, value in (
            ("device_th", "fast"),
            ("device_th", -1.0),
            ("device_th", 0),
            ("device_th", float("inf")),
            ("device_th", 10 ** 30),
            ("identity_pub", "abcd"),
            ("identity_pub", "zz" * 32),
            ("payout_address", "mutu-short"),
            ("fee", 1.0),
            ("kind", "unknown"),
        ):
            bad = copy.deepcopy(tx)
            bad[field] = value
            cases.append(bad)
        for bad in cases:
            ok, _reason = validate(bad)
            self.assertFalse(ok, bad)

    def test_two_identities_both_register(self):
        # Funded extra identities stay possible. Bond, wait, and
        # queue carry the cost. Registration carries no prevention.
        first, _a = software_registration("v025-one")
        second, _b = software_registration("v025-two")
        registry, _nulls, ok, reason = resolve_registrations(
            [], set(), set(), [first, second], TEST_ROOTS
        )
        self.assertTrue(ok, reason)
        self.assertEqual(len(registry), 2)
        self.assertTrue(all(not entry["attested"] for entry in registry))


class TestSoftwareRegistrationMempoolAndPeers(unittest.TestCase):
    def test_mempool_holds_two_identities_and_rejects_duplicate(self):
        pool = Mempool()
        first, _a = software_registration("v025-pool-one")
        second, _b = software_registration("v025-pool-two")
        ok, reason = pool.add_registration(first, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok, reason)
        ok, reason = pool.add_registration(second, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok, reason)
        self.assertEqual(len(pool), 2)
        ok, _reason = pool.add_registration(first, [], set(), set(), TEST_ROOTS)
        self.assertFalse(ok)
        again, _c = software_registration("v025-pool-one", device_th=2.0)
        ok, _reason = pool.add_registration(again, [], set(), set(), TEST_ROOTS)
        self.assertFalse(ok)

    def test_registration_syncs_between_peers(self):
        node_a, node_b = make_node_pair()
        self.assertIsNotNone(node_a.connect("local://b"))
        tx, addr = software_registration("v025-peer-new")
        ok, reason = node_a.submit_registration(tx)
        self.assertTrue(ok, reason)
        self.assertIn(tx["txid"], node_b.mempool)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_a.chain.height, 1)
        self.assertEqual(node_b.chain.height, 1)
        self.assertEqual(node_a.chain.systems, node_b.chain.systems)
        addresses = [entry["address"] for entry in node_b.chain.systems]
        self.assertIn(addr, addresses)
        entry = [e for e in node_b.chain.systems if e["address"] == addr][0]
        self.assertFalse(entry["attested"])


class TestSoftwareRegistrationLifecycle(unittest.TestCase):
    def test_registered_system_escrows_qualifies_and_activates(self):
        config = ActivationConfig(enabled=True)
        miner = activated_system("v025-miner")
        chain = ChainState([miner], activation_config=config)
        tx, addr = software_registration("v025-lifecycle")
        mine_n(chain, miner["address"], 1, txs_by_height={1: [tx]})
        record = chain.activation[addr]
        self.assertFalse(record["activated"])
        self.assertEqual(record["work_blocks"], 1)
        mine_n(chain, miner["address"], 79)
        at_80 = dict(chain.activation[addr])
        self.assertEqual(chain.height, 80)
        self.assertEqual(at_80["work_blocks"], 80)
        self.assertTrue(at_80["bond_posted"])
        self.assertAlmostEqual(at_80["escrow"], 5.0)
        self.assertEqual(at_80["qualified_height"], 80)
        self.assertFalse(at_80["activated"])
        self.assertEqual(total_for(chain, addr, LOCK_BOND), BOND_UNITS)
        self.assertEqual(
            total_for(chain, addr, LOCK_ESCROW),
            WINDOW_WORK_UNITS - BOND_UNITS,
        )
        mine_n(chain, miner["address"], 1)
        self.assertTrue(chain.activation[addr]["activated"])
        self.assertEqual(chain.activation[addr]["activated_height"], 81)
        mine_n(chain, miner["address"], 39)
        self.assertEqual(chain.height, 120)
        self.assertEqual(total_for(chain, addr, LOCK_BOND), BOND_UNITS)
        self.assertEqual(total_for(chain, addr, "spendable"), WINDOW_WORK_UNITS)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_tiny_work_registrant_never_activates(self):
        config = ActivationConfig(enabled=True)
        miner = activated_system("v025-miner")
        chain = ChainState([miner], activation_config=config)
        tx, addr = software_registration("v025-tiny", device_th=0.01)
        mine_n(chain, miner["address"], 1, txs_by_height={1: [tx]})
        mine_n(chain, miner["address"], 79)
        record = chain.activation[addr]
        self.assertEqual(record["work_blocks"], 80)
        self.assertFalse(record["bond_posted"])
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])
        self.assertGreater(record["escrow"], 0.0)
        self.assertLess(record["escrow"], 5.0)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
