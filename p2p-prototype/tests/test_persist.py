"""Disk persistence tests: round-trip, fresh flag, corrupt files,
identity continuity, and nullifier survival across restarts.

No live hardware, no live Tor. All nodes use the local transport.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from mutu_p2p.daa import (
    TEST_ROOT_ID,
    SoftwareElement,
    build_registration,
    test_issuer,
)
from mutu_p2p.node import Node
from mutu_p2p.persist import (
    apply_state,
    load_keys,
    load_state,
    save_state,
    wallet_pub_from_priv,
    write_atomic,
)
from mutu_p2p.signing import address_of_pub, keypair_from_seed
from mutu_p2p.transport import LocalHub, LocalTransport


def no_sleep(_seconds):
    pass


def wallet(seed):
    return keypair_from_seed(seed)


def make_node(system_id, priv, pub, systems, node_id="node-x"):
    hub = LocalHub()
    node = Node(
        LocalTransport("local://x", hub),
        node_id=node_id,
        systems=systems,
        system_id=system_id,
        wallet_priv=priv,
        wallet_pub=pub,
        services=["relay", "mine"],
        log=lambda msg: None,
    )
    node.start()
    return node


def demo_systems_and_keys():
    systems = []
    keys = {}
    for seed, device_th in (("test-a", 1.2), ("test-b", 4.0)):
        priv, pub, addr = keypair_from_seed(seed)
        keys[seed] = (priv, pub, addr)
        systems.append(
            {"address": addr, "device_th": device_th, "attested": True, "delegated": False}
        )
    return systems, keys


def registration_for(elem, payout_address, device_th=1.2):
    group_sig = test_issuer().issue(elem.identity_pub_hex())
    return build_registration(elem, TEST_ROOT_ID, group_sig, payout_address, device_th)


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "state.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_chain_and_balances_round_trip_via_disk(self):
        systems, keys = demo_systems_and_keys()
        priv_a, pub_a, addr_a = keys["test-a"]
        node = make_node(addr_a, priv_a, pub_a, systems)
        for _ in range(3):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
        ok, _warned, message = save_state(
            self.path, node, priv_a.hex(), pub_a, None, False, sleep=no_sleep
        )
        self.assertTrue(ok)
        self.assertIsNone(message)
        with open(self.path) as fh:
            stored = json.load(fh)
        for key in ("version", "tip", "registry", "seen_nullifiers", "mempool"):
            self.assertIn(key, stored)
        data, warning = load_state(self.path)
        self.assertIsNone(warning)
        node2 = make_node(addr_a, priv_a, pub_a, systems, node_id="node-y")
        self.assertIsNone(apply_state(node2, data))
        self.assertEqual(node2.chain.height, node.chain.height)
        self.assertEqual(node2.chain.tip_hash, node.chain.tip_hash)
        self.assertEqual(node2.chain.balances, node.chain.balances)
        self.assertEqual(node2.chain.total_issued, node.chain.total_issued)
        self.assertEqual(node2.chain.commons, node.chain.commons)
        self.assertEqual(node2.chain.systems, node.chain.systems)
        self.assertEqual(node2.chain.seen_txids, node.chain.seen_txids)

    def test_pooled_transfer_survives_and_pending_spend_tracked(self):
        systems, keys = demo_systems_and_keys()
        priv_a, pub_a, addr_a = keys["test-a"]
        _priv_b, _pub_b, addr_b = keys["test-b"]
        node = make_node(addr_a, priv_a, pub_a, systems)
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        balance = node.chain.balances[addr_a]
        self.assertGreater(balance, 1.05)
        tx, reason = node.create_and_broadcast_tx(addr_b, balance - 0.10)
        self.assertIsNotNone(tx, reason)
        save_state(self.path, node, priv_a.hex(), pub_a, None, False, sleep=no_sleep)
        data, _warning = load_state(self.path)
        node2 = make_node(addr_a, priv_a, pub_a, systems, node_id="node-y")
        self.assertIsNone(apply_state(node2, data))
        self.assertEqual(len(node2.mempool), 1)
        self.assertIn(tx["txid"], node2.mempool.txs)
        tx2, reason2 = node2.create_and_broadcast_tx(addr_b, 1.0)
        self.assertIsNone(tx2)
        self.assertIn("balance", reason2)

    def test_daa_registry_and_nullifiers_round_trip(self):
        priv_a, pub_a, addr_a = wallet("test-a")
        elem = SoftwareElement.from_seed("persist-elem")
        node = make_node(addr_a, priv_a, pub_a, [])
        reg = registration_for(elem, addr_a)
        ok, reason = node.submit_registration(reg)
        self.assertTrue(ok, reason)
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(len(node.chain.systems), 1)
        nullifier = reg["nullifier"]
        self.assertIn(nullifier, node.chain.seen_nullifiers)
        save_state(
            self.path, node, priv_a.hex(), pub_a, elem.secret_hex(),
            False, sleep=no_sleep,
        )
        data, _warning = load_state(self.path)
        node2 = make_node(addr_a, priv_a, pub_a, [], node_id="node-y")
        self.assertIsNone(apply_state(node2, data))
        self.assertEqual(len(node2.chain.systems), 1)
        self.assertIn(nullifier, node2.chain.seen_nullifiers)
        self.assertEqual(node2.chain.tip_hash, node.chain.tip_hash)

    def test_nullifier_double_detection_survives_restart(self):
        priv_a, pub_a, addr_a = wallet("test-a")
        _priv_b, _pub_b, addr_b = wallet("test-b")
        elem = SoftwareElement.from_seed("persist-elem")
        node = make_node(addr_a, priv_a, pub_a, [])
        reg = registration_for(elem, addr_a)
        self.assertTrue(node.submit_registration(reg)[0])
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        save_state(
            self.path, node, priv_a.hex(), pub_a, elem.secret_hex(),
            False, sleep=no_sleep,
        )
        data, _warning = load_state(self.path)
        node2 = make_node(addr_a, priv_a, pub_a, [], node_id="node-y")
        self.assertIsNone(apply_state(node2, data))
        # Same element, new payout address: new txid, same nullifier.
        reg2 = registration_for(elem, addr_b)
        self.assertNotEqual(reg2["txid"], reg["txid"])
        self.assertEqual(reg2["nullifier"], reg["nullifier"])
        ok, reason = node2.submit_registration(reg2)
        self.assertFalse(ok)
        self.assertEqual(reason, "duplicate nullifier")

    def test_random_element_identity_survives_restart(self):
        priv_a, pub_a, addr_a = wallet("test-a")
        elem = SoftwareElement.generate()
        node = make_node(addr_a, priv_a, pub_a, [])
        save_state(
            self.path, node, priv_a.hex(), pub_a, elem.secret_hex(),
            False, sleep=no_sleep,
        )
        data, _warning = load_state(self.path)
        saved_priv, saved_pub, saved_secret = load_keys(data)
        self.assertEqual(saved_priv, priv_a.hex())
        self.assertEqual(saved_pub, pub_a)
        restored = SoftwareElement(bytes.fromhex(saved_secret))
        self.assertEqual(restored.identity_pub_hex(), elem.identity_pub_hex())
        self.assertEqual(restored.nullifier(), elem.nullifier())

    def test_wallet_pub_mismatch_rejected(self):
        data = {
            "wallet_priv": wallet("test-a")[0].hex(),
            "wallet_pub": wallet("test-b")[1],
            "element_secret": None,
        }
        saved_priv, saved_pub, _secret = load_keys(data)
        self.assertIsNone(saved_priv)
        self.assertIsNone(saved_pub)

    def test_fresh_flag_ignores_disk_state(self):
        systems, keys = demo_systems_and_keys()
        priv_a, pub_a, addr_a = keys["test-a"]
        node = make_node(addr_a, priv_a, pub_a, systems)
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        save_state(self.path, node, priv_a.hex(), pub_a, None, False, sleep=no_sleep)
        data, warning = load_state(self.path, fresh=True)
        self.assertIsNone(data)
        self.assertIsNone(warning)

    def test_missing_file_is_clean_first_run(self):
        data, warning = load_state(os.path.join(self.dir.name, "absent.json"))
        self.assertIsNone(data)
        self.assertIsNone(warning)


class CorruptStateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "state.json")

    def tearDown(self):
        self.dir.cleanup()

    def _write_raw(self, payload):
        with open(self.path, "wb") as fh:
            fh.write(payload)

    def test_garbage_bytes_warn(self):
        self._write_raw(b"\x00\xff not json")
        data, warning = load_state(self.path)
        self.assertIsNone(data)
        self.assertIsNotNone(warning)

    def test_wrong_version_warns(self):
        self._write_raw(json.dumps({"version": 99}).encode())
        data, warning = load_state(self.path)
        self.assertIsNone(data)
        self.assertIsNotNone(warning)

    def test_non_object_warns(self):
        self._write_raw(json.dumps([1, 2, 3]).encode())
        data, warning = load_state(self.path)
        self.assertIsNone(data)
        self.assertIsNotNone(warning)

    def test_missing_blocks_field_warns(self):
        self._write_raw(
            json.dumps(
                {"version": 1, "genesis_systems": [], "headers": {},
                 "tip": "x", "mempool": {}}
            ).encode()
        )
        data, warning = load_state(self.path)
        self.assertIsNone(data)
        self.assertIsNotNone(warning)

    def test_tampered_block_falls_back_without_crash(self):
        systems, keys = demo_systems_and_keys()
        priv_a, pub_a, addr_a = keys["test-a"]
        node = make_node(addr_a, priv_a, pub_a, systems)
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        save_state(self.path, node, priv_a.hex(), pub_a, None, False, sleep=no_sleep)
        with open(self.path) as fh:
            stored = json.load(fh)
        tip_block = stored["blocks"][stored["tip"]]
        producer = tip_block["payouts"]["producer"]
        first_addr = next(iter(producer))
        producer[first_addr] = producer[first_addr] + 1.0
        with open(self.path, "w") as fh:
            json.dump(stored, fh)
        data, warning = load_state(self.path)
        self.assertIsNone(warning)
        node2 = make_node(addr_a, priv_a, pub_a, systems, node_id="node-y")
        fallback = apply_state(node2, data)
        self.assertIsNotNone(fallback)
        self.assertEqual(node2.chain.height, 0)
        self.assertEqual(len(node2.mempool), 0)
        # Keys survive chain fallback: identity is independent of chain.
        saved_priv, saved_pub, _secret = load_keys(data)
        self.assertEqual(saved_priv, priv_a.hex())
        self.assertEqual(saved_pub, pub_a)

    def test_registry_mismatch_falls_back(self):
        systems, keys = demo_systems_and_keys()
        priv_a, pub_a, addr_a = keys["test-a"]
        node = make_node(addr_a, priv_a, pub_a, systems)
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        save_state(self.path, node, priv_a.hex(), pub_a, None, False, sleep=no_sleep)
        with open(self.path) as fh:
            stored = json.load(fh)
        stored["registry"] = []
        with open(self.path, "w") as fh:
            json.dump(stored, fh)
        data, _warning = load_state(self.path)
        node2 = make_node(addr_a, priv_a, pub_a, systems, node_id="node-y")
        self.assertIsNotNone(apply_state(node2, data))
        self.assertEqual(node2.chain.height, 0)


class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "state.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_success_first_try(self):
        ok, warned, message = write_atomic(self.path, b"{}", False, sleep=no_sleep)
        self.assertTrue(ok)
        self.assertFalse(warned)
        self.assertIsNone(message)
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), b"{}")

    def test_transient_failure_absorbed_by_retries(self):
        calls = {"n": 0}
        real_replace = os.replace

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError("locked")
            return real_replace(src, dst)

        with mock.patch("mutu_p2p.persist.os.replace", side_effect=flaky_replace):
            ok, warned, message = write_atomic(self.path, b"{}", False, sleep=no_sleep)
        self.assertTrue(ok)
        self.assertFalse(warned)
        self.assertIsNone(message)

    def test_persistent_lock_warns_once_then_resumes(self):
        with mock.patch(
            "mutu_p2p.persist.os.replace", side_effect=PermissionError("locked")
        ):
            ok, warned, message = write_atomic(self.path, b"{}", False, sleep=no_sleep)
            self.assertFalse(ok)
            self.assertTrue(warned)
            self.assertEqual(
                message, "state write skipped: file locked; retrying silently"
            )
            ok, warned, message = write_atomic(self.path, b"{}", True, sleep=no_sleep)
            self.assertFalse(ok)
            self.assertTrue(warned)
            self.assertIsNone(message)
        ok, warned, message = write_atomic(self.path, b"{}", True, sleep=no_sleep)
        self.assertTrue(ok)
        self.assertFalse(warned)
        self.assertEqual(message, "state write resumed")


class KeyHelperTests(unittest.TestCase):
    def test_wallet_pub_from_priv_round_trip(self):
        priv, pub, addr = wallet("test-a")
        self.assertEqual(wallet_pub_from_priv(priv.hex()), pub)
        self.assertEqual(address_of_pub(pub), addr)

    def test_wallet_pub_from_priv_rejects_garbage(self):
        self.assertIsNone(wallet_pub_from_priv("zz"))
        self.assertIsNone(wallet_pub_from_priv("00"))


if __name__ == "__main__":
    unittest.main()
