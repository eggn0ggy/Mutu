"""Deferred DAA attestation and registration tests.

Attestation grants no launch-path advantage in v024. Registered
systems mine and earn with or without attested status.

All elements are software elements. No hardware, no live Tor.
Helpers here are local to this file.
"""

import time
import unittest

from mutu_p2p.block import GENESIS_BLOCK, build_block, mine_header
from mutu_p2p.chain import ChainState
from mutu_p2p.daa import (
    TEST_ROOT_ID,
    TEST_ROOTS,
    SoftwareElement,
    attestation_message,
    build_registration,
    compute_registration_txid,
    test_issuer,
    verify_attestation,
)
from mutu_p2p.mempool import Mempool
from mutu_p2p.node import Node
from mutu_p2p.params import cap_of_height, subsidy_of_height
from mutu_p2p.signing import create_tx, keypair_from_seed
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.validation import (
    compute_payouts,
    resolve_registrations,
    validate_registration,
)


def wallet(seed):
    priv, pub, addr = keypair_from_seed(seed)
    return priv, pub, addr


def element(seed):
    return SoftwareElement.from_seed(seed)


def registration_for(elem, payout_address, device_th=1.2):
    group_sig = test_issuer().issue(elem.identity_pub_hex())
    return build_registration(elem, TEST_ROOT_ID, group_sig, payout_address, device_th)


def attestation_of(reg):
    return {
        "identity_pub": reg["identity_pub"],
        "root_id": reg["root_id"],
        "nullifier": reg["nullifier"],
        "group_sig": reg["group_sig"],
        "identity_sig": reg["identity_sig"],
    }


def mine_on(prev_block, systems, producer, txs=()):
    height = prev_block["header"]["height"] + 1
    subsidy = subsidy_of_height(height)
    cap = cap_of_height(height)
    payouts, claims = compute_payouts(subsidy, systems, producer, cap)
    timestamp = max(int(time.time()), prev_block["header"]["timestamp"] + 1)
    block = build_block(prev_block, list(txs), payouts, claims, producer, timestamp)
    block["header"] = mine_header(block["header"])
    return block


def make_daa_pair(systems=None):
    """Two local-hub nodes. systems is the shared genesis registry."""
    if systems is None:
        systems = []
    _pa, _pua, addr_a = wallet("test-a")
    priv_b, pub_b, addr_b = wallet("test-b")
    priv_a, pub_a, _aa = wallet("test-a")
    hub = LocalHub()
    node_a = Node(
        LocalTransport("local://a", hub),
        node_id="node-a",
        systems=systems,
        system_id=addr_a,
        wallet_priv=priv_a,
        wallet_pub=pub_a,
        services=["relay", "mine"],
        log=lambda msg: None,
    )
    node_b = Node(
        LocalTransport("local://b", hub),
        node_id="node-b",
        systems=systems,
        system_id=addr_b,
        wallet_priv=priv_b,
        wallet_pub=pub_b,
        services=["relay", "mine"],
        log=lambda msg: None,
    )
    node_a.start()
    node_b.start()
    return node_a, node_b, addr_a, addr_b


class TestSoftwareElement(unittest.TestCase):
    def test_same_seed_same_identity_and_nullifier(self):
        a = element("seed-x")
        b = element("seed-x")
        self.assertEqual(a.identity_pub_hex(), b.identity_pub_hex())
        self.assertEqual(a.nullifier(), b.nullifier())

    def test_different_seed_different_identity_and_nullifier(self):
        a = element("seed-x")
        b = element("seed-y")
        self.assertNotEqual(a.identity_pub_hex(), b.identity_pub_hex())
        self.assertNotEqual(a.nullifier(), b.nullifier())

    def test_secret_never_exported(self):
        elem = element("seed-x")
        with self.assertRaises(AttributeError):
            elem.secret
        with self.assertRaises(AttributeError):
            elem.private_key
        self.assertEqual(len(elem.identity_pub_hex()), 2690)
        self.assertNotEqual(elem.identity_pub_hex(), elem.nullifier())
        sig = elem.sign(b"hello")
        self.assertEqual(len(sig), 4970)

    def test_nullifier_stable_across_attests(self):
        elem = element("seed-x")
        first = elem.attest(TEST_ROOT_ID, "00" * 64)
        second = elem.attest(TEST_ROOT_ID, "00" * 64)
        self.assertEqual(first["nullifier"], second["nullifier"])

    def test_nullifier_format_64_hex(self):
        nullifier = element("seed-x").nullifier()
        self.assertEqual(len(nullifier), 64)
        int(nullifier, 16)

    def test_generate_random_elements_distinct(self):
        a = SoftwareElement.generate()
        b = SoftwareElement.generate()
        self.assertNotEqual(a.identity_pub_hex(), b.identity_pub_hex())
        self.assertNotEqual(a.nullifier(), b.nullifier())


class TestAttestationVerification(unittest.TestCase):
    def setUp(self):
        _priv, _pub, self.addr = wallet("test-a")
        self.elem = element("elem-a")
        self.reg = registration_for(self.elem, self.addr)

    def test_valid_attestation_passes(self):
        ok, reason = verify_attestation(attestation_of(self.reg), TEST_ROOTS)
        self.assertTrue(ok, reason)

    def test_tampered_identity_pub_fails(self):
        att = attestation_of(self.reg)
        att["identity_pub"] = element("other").identity_pub_hex()
        ok, _reason = verify_attestation(att, TEST_ROOTS)
        self.assertFalse(ok)

    def test_tampered_group_sig_fails(self):
        att = attestation_of(self.reg)
        att["group_sig"] = "00" * 64
        ok, _reason = verify_attestation(att, TEST_ROOTS)
        self.assertFalse(ok)

    def test_tampered_nullifier_fails(self):
        att = attestation_of(self.reg)
        att["nullifier"] = "ff" * 32
        ok, _reason = verify_attestation(att, TEST_ROOTS)
        self.assertFalse(ok)

    def test_unknown_root_fails(self):
        att = attestation_of(self.reg)
        att["root_id"] = "no-such-root"
        ok, _reason = verify_attestation(att, TEST_ROOTS)
        self.assertFalse(ok)

    def test_wrong_root_signature_fails(self):
        from mutu_p2p.daa import TestIssuer

        other = TestIssuer.from_seed("other-root", "other-seed")
        group_sig = other.issue(self.elem.identity_pub_hex())
        reg = build_registration(self.elem, TEST_ROOT_ID, group_sig, self.addr, 1.2)
        ok, _reason = verify_attestation(attestation_of(reg), TEST_ROOTS)
        self.assertFalse(ok)

    def test_test_roots_deterministic(self):
        self.assertEqual(TEST_ROOTS[TEST_ROOT_ID], test_issuer().group_pub)


class TestRegistrationValidation(unittest.TestCase):
    def setUp(self):
        _priv, _pub, self.addr_a = wallet("test-a")
        _priv, _pub, self.addr_b = wallet("test-b")
        self.elem = element("elem-a")
        self.reg = registration_for(self.elem, self.addr_a)

    def test_registration_validates_fresh(self):
        ok, reason = validate_registration(self.reg, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok, reason)

    def test_registration_txid_deterministic(self):
        again = registration_for(self.elem, self.addr_a)
        self.assertEqual(again["txid"], self.reg["txid"])
        self.assertEqual(
            compute_registration_txid(
                self.reg["identity_pub"],
                self.reg["root_id"],
                self.reg["nullifier"],
                self.reg["payout_address"],
                self.reg["device_th"],
            ),
            self.reg["txid"],
        )

    def test_duplicate_nullifier_rejected(self):
        _registry, _nulls, ok, _reason = resolve_registrations(
            [], set(), set(), [self.reg], TEST_ROOTS
        )
        self.assertTrue(ok)
        second = registration_for(self.elem, self.addr_b)
        ok, reason = validate_registration(
            second, [], {self.reg["nullifier"]}, set(), TEST_ROOTS
        )
        self.assertFalse(ok)
        self.assertIn("nullifier", reason)

    def test_duplicate_address_rejected(self):
        registry, _nulls, ok, _reason = resolve_registrations(
            [], set(), set(), [self.reg], TEST_ROOTS
        )
        self.assertTrue(ok)
        other_elem = element("elem-b")
        second = registration_for(other_elem, self.addr_a)
        ok, reason = validate_registration(
            second, registry, set(), set(), TEST_ROOTS
        )
        self.assertFalse(ok)
        self.assertIn("already registered", reason)

    def test_identity_under_new_address_rejected(self):
        # Defense in depth: a registry entry already carrying this
        # identity key under another address rejects a second address,
        # even with a fresh nullifier.
        registry = [
            {
                "address": self.addr_b,
                "device_th": 1.2,
                "attested": True,
                "delegated": False,
                "identity_pub": self.reg["identity_pub"],
            }
        ]
        other_nullifier = element("elem-b").nullifier()
        group_sig = test_issuer().issue(self.reg["identity_pub"])
        # Sign with the element identity key through the element API.
        # attestation_message already returns canonical bytes.
        identity_sig = self.elem.sign(
            attestation_message(
                self.reg["identity_pub"],
                TEST_ROOT_ID,
                other_nullifier,
                group_sig,
            )
        )
        forged = {
            "type": "registration",
            "identity_pub": self.reg["identity_pub"],
            "root_id": TEST_ROOT_ID,
            "nullifier": other_nullifier,
            "group_sig": group_sig,
            "identity_sig": identity_sig,
            "payout_address": self.addr_a,
            "device_th": 1.2,
            "fee": 0.0,
        }
        forged["txid"] = compute_registration_txid(
            forged["identity_pub"],
            forged["root_id"],
            forged["nullifier"],
            forged["payout_address"],
            forged["device_th"],
        )
        ok, reason = validate_registration(
            forged, registry, set(), set(), TEST_ROOTS
        )
        self.assertFalse(ok)
        self.assertIn("identity already registered", reason)

    def test_legacy_upgrade_passes(self):
        legacy = {
            "address": self.addr_a,
            "device_th": 1.2,
            "attested": False,
            "delegated": False,
        }
        ok, reason = validate_registration(
            self.reg, [legacy], set(), set(), TEST_ROOTS
        )
        self.assertTrue(ok, reason)
        registry, _nulls, ok, _reason = resolve_registrations(
            [legacy], set(), set(), [self.reg], TEST_ROOTS
        )
        self.assertTrue(ok)
        self.assertEqual(len(registry), 1)
        self.assertTrue(registry[0]["attested"])
        self.assertEqual(registry[0]["identity_pub"], self.reg["identity_pub"])

    def test_bad_device_th_rejected(self):
        for bad in (0, -1.0, float("nan"), float("inf")):
            reg = registration_for(self.elem, self.addr_a, device_th=bad)
            ok, _reason = validate_registration(reg, [], set(), set(), TEST_ROOTS)
            self.assertFalse(ok, "device_th %r accepted" % bad)

    def test_bad_payout_address_rejected(self):
        for bad in ("short", "mutu" + "ab" * 10, "other" + "ab" * 17 + "c"):
            reg = registration_for(self.elem, bad)
            ok, _reason = validate_registration(reg, [], set(), set(), TEST_ROOTS)
            self.assertFalse(ok, "address %r accepted" % bad)

    def test_txid_mismatch_rejected(self):
        reg = dict(self.reg)
        reg["device_th"] = 9.9
        ok, reason = validate_registration(reg, [], set(), set(), TEST_ROOTS)
        self.assertFalse(ok)
        self.assertIn("txid mismatch", reason)


class TestChainRegistration(unittest.TestCase):
    def test_empty_genesis_registers_and_mines(self):
        _priv, _pub, addr = wallet("test-a")
        reg = registration_for(element("elem-a"), addr)
        chain = ChainState([])
        effective, _nulls, ok, _reason = resolve_registrations(
            [], set(), set(), [reg], TEST_ROOTS
        )
        self.assertTrue(ok)
        block = mine_on(GENESIS_BLOCK, effective, addr, txs=[reg])
        status, reason = chain.add_block(block)
        self.assertEqual(status, "accepted", reason)
        self.assertEqual(len(chain.systems), 1)
        self.assertEqual(chain.systems[0]["address"], addr)
        self.assertTrue(chain.systems[0]["attested"])
        self.assertIn(reg["nullifier"], chain.seen_nullifiers)
        self.assertGreater(chain.balances.get(addr, 0.0), 0.0)

    def test_second_registration_grows_registry(self):
        _priv, _pub, addr_a = wallet("test-a")
        _priv, _pub, addr_b = wallet("test-b")
        reg_a = registration_for(element("elem-a"), addr_a)
        reg_b = registration_for(element("elem-b"), addr_b, device_th=4.0)
        chain = ChainState([])
        block1 = mine_on(GENESIS_BLOCK, _effective([reg_a]), addr_a, txs=[reg_a])
        status, reason = chain.add_block(block1)
        self.assertEqual(status, "accepted", reason)
        self.assertEqual(len(chain.systems), 1)
        effective, _nulls, ok, _reason = resolve_registrations(
            chain.systems, chain.seen_nullifiers, chain.seen_txids, [reg_b], TEST_ROOTS
        )
        self.assertTrue(ok)
        block2 = mine_on(block1, effective, addr_a, txs=[reg_b])
        status, reason = chain.add_block(block2)
        self.assertEqual(status, "accepted", reason)
        self.assertEqual(len(chain.systems), 2)
        self.assertEqual(
            {s["address"] for s in chain.systems}, {addr_a, addr_b}
        )
        self.assertGreater(chain.balances.get(addr_b, 0.0), 0.0)

    def test_duplicate_nullifier_block_invalid(self):
        _priv, _pub, addr_a = wallet("test-a")
        _priv, _pub, addr_b = wallet("test-b")
        reg_a = registration_for(element("elem-a"), addr_a)
        chain = ChainState([])
        block1 = mine_on(GENESIS_BLOCK, _effective([reg_a]), addr_a, txs=[reg_a])
        status, reason = chain.add_block(block1)
        self.assertEqual(status, "accepted", reason)
        second = registration_for(element("elem-a"), addr_b)
        effective, _nulls, ok, _reason = resolve_registrations(
            chain.systems, chain.seen_nullifiers, chain.seen_txids, [second], TEST_ROOTS
        )
        self.assertFalse(ok)
        # A block built on a stale effective registry still fails replay.
        block2 = mine_on(block1, chain.systems, addr_a, txs=[second])
        status, reason = chain.add_block(block2)
        self.assertEqual(status, "invalid", reason)

    def test_non_attested_producer_block_valid(self):
        _priv, _pub, addr = wallet("test-a")
        legacy = {
            "address": addr,
            "device_th": 1.2,
            "attested": False,
            "delegated": False,
        }
        chain = ChainState([legacy])
        block = mine_on(GENESIS_BLOCK, [legacy], addr)
        status, reason = chain.add_block(block)
        self.assertEqual(status, "accepted", reason)
        self.assertIn(addr, block["payouts"]["producer"])
        self.assertIn(addr, block["payouts"]["work"])
        self.assertEqual(block["payouts"]["dividend"], {})

    def test_non_attested_earns_folded_work_no_dividend(self):
        _priv, _pub, addr_a = wallet("test-a")
        _priv, _pub, addr_l = wallet("test-b")
        attested = {
            "address": addr_a,
            "device_th": 1.2,
            "attested": True,
            "delegated": False,
        }
        legacy = {
            "address": addr_l,
            "device_th": 4.0,
            "attested": False,
            "delegated": False,
        }
        chain = ChainState([attested, legacy])
        block = mine_on(GENESIS_BLOCK, [attested, legacy], addr_a)
        status, reason = chain.add_block(block)
        self.assertEqual(status, "accepted", reason)
        self.assertNotIn(addr_l, block["payouts"]["dividend"])
        self.assertIn(addr_l, block["payouts"]["work"])
        self.assertGreater(chain.balances.get(addr_l, 0.0), 0.0)


def _effective(regs):
    registry, _nulls, ok, reason = resolve_registrations(
        [], set(), set(), regs, TEST_ROOTS
    )
    assert ok, reason
    return registry


class TestNodeDaa(unittest.TestCase):
    def test_mine_refused_when_unregistered(self):
        node_a, _node_b, addr_a, _addr_b = make_daa_pair()
        block, reason = node_a.mine_block()
        self.assertIsNone(block)
        self.assertEqual(reason, "mining system not registered")
        reg = registration_for(element("elem-a"), addr_a)
        ok, reason = node_a.submit_registration(reg)
        self.assertTrue(ok, reason)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_a.chain.height, 1)

    def test_mine_allowed_for_non_attested_system(self):
        _priv, _pub, addr_a = wallet("test-a")
        legacy = {
            "address": addr_a,
            "device_th": 1.2,
            "attested": False,
            "delegated": False,
        }
        node_a, _node_b, _aa, _ab = make_daa_pair(systems=[legacy])
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_a.chain.height, 1)

    def test_pair_registers_syncs_and_transfers(self):
        node_a, node_b, addr_a, addr_b = make_daa_pair()
        node_a.connect("local://b")
        reg_a = registration_for(element("elem-a"), addr_a, device_th=1.2)
        ok, reason = node_a.submit_registration(reg_a)
        self.assertTrue(ok, reason)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_b.chain.height, 1)
        self.assertEqual(
            [s["address"] for s in node_b.chain.systems], [addr_a]
        )
        reg_b = registration_for(element("elem-b"), addr_b, device_th=4.0)
        ok, reason = node_b.submit_registration(reg_b)
        self.assertTrue(ok, reason)
        self.assertIn(reg_b["txid"], node_a.mempool)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_b.chain.height, 2)
        self.assertEqual(
            {s["address"] for s in node_a.chain.systems}, {addr_a, addr_b}
        )
        self.assertEqual(
            {s["address"] for s in node_b.chain.systems}, {addr_a, addr_b}
        )
        self.assertGreater(node_b.chain.balances.get(addr_b, 0.0), 1.05)
        before_a = node_a.chain.balances.get(addr_a, 0.0)
        before_b = node_b.chain.balances.get(addr_b, 0.0)
        tx, reason = node_b.create_and_broadcast_tx(addr_a, 1.0)
        self.assertIsNotNone(tx, reason)
        self.assertIn(tx["txid"], node_a.mempool)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertIn(tx["txid"], node_a.chain.seen_txids)
        self.assertIn(tx["txid"], node_b.chain.seen_txids)
        payouts = block["payouts"]
        expected_a = (
            before_a
            + 1.0
            + payouts["producer"].get(addr_a, 0.0)
            + payouts["work"].get(addr_a, 0.0)
            + payouts["dividend"].get(addr_a, 0.0)
            + 0.05  # v018: tx fee goes to block producer, not a fee-sink
        )
        expected_b = (
            before_b
            - 1.05
            + payouts["work"].get(addr_b, 0.0)
            + payouts["dividend"].get(addr_b, 0.0)
        )
        self.assertAlmostEqual(node_a.chain.balances[addr_a], expected_a)
        self.assertAlmostEqual(node_b.chain.balances[addr_b], expected_b)


class TestMempoolRegistration(unittest.TestCase):
    def setUp(self):
        _priv, _pub, self.addr_a = wallet("test-a")
        _priv, _pub, self.addr_b = wallet("test-b")
        self.reg = registration_for(element("elem-a"), self.addr_a)

    def test_add_registration_pools(self):
        pool = Mempool()
        ok, reason = pool.add_registration(self.reg, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok, reason)
        self.assertIn(self.reg["txid"], pool)

    def test_duplicate_nullifier_rejected_in_pool(self):
        pool = Mempool()
        ok, _reason = pool.add_registration(self.reg, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok)
        second = registration_for(element("elem-a"), self.addr_b)
        ok, reason = pool.add_registration(second, [], set(), set(), TEST_ROOTS)
        self.assertFalse(ok)
        self.assertIn("nullifier", reason)

    def test_registrations_pack_first(self):
        pool = Mempool()
        priv_a, pub_a, _aa = wallet("test-a")
        tx = create_tx(priv_a, pub_a, self.addr_b, 1.0, 0.05)
        # Transfer needs a balance for pool validation; give the
        # sender a balance through a direct add with balances.
        ok, reason = pool.add(tx, {self.addr_a: 10.0})
        self.assertTrue(ok, reason)
        ok, reason = pool.add_registration(self.reg, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok, reason)
        taken = pool.take_for_block(10)
        self.assertEqual(taken[0]["txid"], self.reg["txid"])
        self.assertEqual(taken[1]["txid"], tx["txid"])

    def test_prune_after_confirm(self):
        pool = Mempool()
        ok, _reason = pool.add_registration(self.reg, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok)
        registry, _nulls, ok, _reason = resolve_registrations(
            [], set(), set(), [self.reg], TEST_ROOTS
        )
        self.assertTrue(ok)
        pruned = pool.prune_registrations(
            registry, {self.reg["nullifier"]}, {self.reg["txid"]}, TEST_ROOTS
        )
        self.assertEqual(pruned, 1)
        self.assertNotIn(self.reg["txid"], pool)

    def test_evict_transfers_before_registrations(self):
        pool = Mempool(max_txs=2)
        priv_a, pub_a, _aa = wallet("test-a")
        low = create_tx(priv_a, pub_a, self.addr_b, 1.0, 0.05)
        high = create_tx(priv_a, pub_a, self.addr_b, 1.0, 0.06)
        ok, _reason = pool.add(low, {self.addr_a: 10.0})
        self.assertTrue(ok)
        ok, _reason = pool.add(high, {self.addr_a: 10.0})
        self.assertTrue(ok)
        ok, reason = pool.add_registration(self.reg, [], set(), set(), TEST_ROOTS)
        self.assertTrue(ok, reason)
        self.assertNotIn(low["txid"], pool)
        self.assertIn(high["txid"], pool)
        self.assertIn(self.reg["txid"], pool)


if __name__ == "__main__":
    unittest.main()
