"""Attack tests, v026: UTXO adversarial cases and crash safety.

Internal attack tests only. A pass is not a security audit.
Throwaway state only. No live chain state takes part.
"""

import copy
import json
import os
import tempfile
import unittest
from unittest import mock

from tests.helpers import make_node_pair, make_systems, mine_block_on
from mutu_p2p.block import canonical_json, hash_list, mine_header
from mutu_p2p.chain import ChainState
from mutu_p2p.mempool import Mempool
from mutu_p2p.messages import block_msg
from mutu_p2p.persist import apply_state, load_state, save_state, write_atomic
from mutu_p2p.signing import keypair_from_seed, sign_message
from mutu_p2p.utxo import (
    LOCK_BOND,
    LOCK_COMMONS,
    LOCK_ESCROW,
    LOCK_SPENDABLE,
    UTXOSet,
    compute_utxo_txid,
    create_utxo_tx,
    distribute_work,
    to_units,
    tx_content_for_signing,
    validate_utxo_tx,
)
from mutu_p2p.validation import validate_block


def no_sleep(_seconds):
    pass


class AttackBase(unittest.TestCase):
    def setUp(self):
        self.priv_a, self.pub_a, self.addr_a = keypair_from_seed("test-a")
        self.priv_b, self.pub_b, self.addr_b = keypair_from_seed("test-b")
        self.funding = "funding-attack-0123456789abcdef"

    def funded(self, amount=100_000):
        utxo_set = UTXOSet()
        utxo_set.add(self.funding, 0, {
            "amount": amount, "address": self.addr_a,
            "lock": LOCK_SPENDABLE, "maturity_height": 0})
        return utxo_set

    def spend(self, amount=50_000, outpoint=None, outputs=None):
        if outputs is None:
            outputs = [{"amount": amount, "address": self.addr_b}]
        return create_utxo_tx(
            self.priv_a, self.pub_a,
            [outpoint or (self.funding, 0)], outputs)

    def resign(self, tx):
        tx["txid"] = compute_utxo_txid(tx)
        message = canonical_json(tx_content_for_signing(tx)).encode()
        signature = sign_message(self.priv_a, message)
        for inp in tx["inputs"]:
            if isinstance(inp, dict):
                inp["signature"] = signature
        return tx

    def assert_rejected(self, tx, utxo_set=None, height=10, activated=None):
        result = validate_utxo_tx(
            tx, utxo_set or self.funded(), height, set(),
            {self.addr_a} if activated is None else activated)
        self.assertEqual(len(result), 3, result)
        ok, reason, fee = result
        self.assertFalse(ok, tx)
        self.assertTrue(reason)
        self.assertEqual(fee, 0)
        return reason


class TestTxidAndReplayAttacks(AttackBase):
    def test_malleated_txid_rejected(self):
        # Fake txid collision overwrites a victim output record in
        # the UTXO set. Txid must match transaction content.
        tx = self.spend()
        tx["txid"] = "victim-txid"
        reason = self.assert_rejected(tx)
        self.assertIn("txid", reason)

    def test_seen_txid_rejected_in_block_validation(self):
        systems, _keys = make_systems()
        chain = ChainState(systems)
        prev = chain.blocks[chain.tip_hash]
        tx = self.spend()
        block = mine_block_on(prev, systems, self.addr_a, txs=[tx])
        ok, reason = validate_block(
            block, prev, systems, {}, {tx["txid"]}, set(),
            utxo_set=self.funded())
        self.assertFalse(ok)
        self.assertIn("replay", reason)

    def test_duplicate_txid_two_inputs_same_block_rejected(self):
        utxo_set = self.funded()
        utxo_set.add("funding-two", 0, {
            "amount": 100_000, "address": self.addr_a,
            "lock": LOCK_SPENDABLE, "maturity_height": 0})
        first = self.spend()
        second = self.spend(outpoint=("funding-two", 0))
        second["txid"] = first["txid"]
        systems, _keys = make_systems()
        chain = ChainState(systems)
        prev = chain.blocks[chain.tip_hash]
        block = mine_block_on(
            prev, systems, self.addr_a, txs=[first, second])
        ok, _reason = validate_block(
            block, prev, systems, {}, set(), set(), utxo_set=utxo_set)
        self.assertFalse(ok)

    def test_mempool_race_second_spend_rejected(self):
        pool = Mempool()
        utxo_set = self.funded()
        ok, reason = pool.add_utxo(
            self.spend(50_000), utxo_set, 10, {self.addr_a})
        self.assertTrue(ok, reason)
        ok, _reason = pool.add_utxo(
            self.spend(60_000), utxo_set, 10, {self.addr_a})
        self.assertFalse(ok)


class TestMalformedAttacks(AttackBase):
    def test_malformed_matrix_rejects_without_crash(self):
        cases = []

        tx = self.spend()
        tx["version"] = 2
        cases.append(("version", self.resign(tx)))

        tx = self.spend()
        tx["inputs"] = {"x": 1}
        cases.append(("inputs dict", tx))

        tx = self.spend()
        tx["outputs"] = {"x": 1}
        cases.append(("outputs dict", tx))

        tx = self.spend()
        tx["inputs"] = []
        cases.append(("no inputs", self.resign(tx)))

        tx = self.spend()
        tx["outputs"] = []
        cases.append(("no outputs", self.resign(tx)))

        tx = self.spend()
        tx["inputs"][0]["pub"] = 123
        cases.append(("pub int", self.resign(tx)))

        tx = self.spend()
        tx["inputs"][0]["vout"] = 0.9
        cases.append(("vout float", self.resign(tx)))

        tx = self.spend()
        tx["inputs"][0]["vout"] = True
        cases.append(("vout bool", self.resign(tx)))

        tx = self.spend()
        tx["locktime"] = True
        cases.append(("locktime bool", self.resign(tx)))

        tx = self.spend()
        tx["extra"] = 1
        cases.append(("extra field", self.resign(tx)))

        tx = self.spend()
        tx["outputs"][0]["maturity_height"] = 0
        cases.append(("output extra field", self.resign(tx)))

        tx = self.spend()
        tx["outputs"][0]["address"] = "not-an-address"
        cases.append(("bad address", self.resign(tx)))

        for name, tx in cases:
            with self.subTest(name=name):
                self.assert_rejected(tx)

    def test_amount_type_attacks_rejected(self):
        for amount in (50_000.9, "50000", True, -5, 0, 10 ** 30):
            with self.subTest(amount=repr(amount)):
                tx = self.spend()
                tx["outputs"][0]["amount"] = amount
                self.assert_rejected(self.resign(tx))

    def test_locked_output_creation_rejected(self):
        # Normal transactions create spendable outputs only. Bond,
        # escrow, and commons records come from settlement and
        # coinbase derivation, never from a user transaction.
        for lock in (LOCK_BOND, LOCK_ESCROW, LOCK_COMMONS):
            with self.subTest(lock=lock):
                tx = self.spend(outputs=[
                    {"amount": 50_000, "address": self.addr_b, "lock": lock}])
                self.assert_rejected(tx)

    def test_spending_another_system_output_rejected(self):
        tx = create_utxo_tx(
            self.priv_b, self.pub_b, [(self.funding, 0)],
            [{"amount": 50_000, "address": self.addr_b}])
        self.assert_rejected(tx)
        forged = self.spend()
        forged["inputs"][0]["signature"] = sign_message(
            self.priv_b,
            canonical_json(tx_content_for_signing(forged)).encode())
        self.assert_rejected(forged)


class TestPayoutAttacks(AttackBase):
    def tampered_block(self, mutate):
        systems, _keys = make_systems()
        chain = ChainState(systems)
        prev = chain.blocks[chain.tip_hash]
        block = mine_block_on(prev, systems, self.addr_a)
        mutate(block)
        block["header"]["payout_root"] = hash_list([block["payouts"]])
        block["header"]["tx_root"] = hash_list(block["txs"])
        block["header"] = mine_header(block["header"])
        return chain, block

    def test_producer_overclaim_block_rejected_chain_unchanged(self):
        def mutate(block):
            block["payouts"]["producer"][self.addr_a] += 1.0
        chain, block = self.tampered_block(mutate)
        status, _reason = chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(chain.height, 0)
        self.assertEqual(chain.total_issued, 0.0)

    def test_commons_underpaid_block_rejected(self):
        def mutate(block):
            block["payouts"]["commons"] = 0.0
            block["payouts"]["producer"][self.addr_a] += 0.16
        chain, block = self.tampered_block(mutate)
        status, _reason = chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(chain.height, 0)

    def test_work_to_unregistered_system_rejected(self):
        outsider = "mutu" + "f" * 36

        def mutate(block):
            block["work_claims"][outsider] = 1.0
            block["payouts"]["work"][outsider] = 0.5
        chain, block = self.tampered_block(mutate)
        status, _reason = chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(chain.height, 0)

    def test_nonfinite_work_claim_rejected(self):
        def mutate(block):
            block["work_claims"][self.addr_a] = float("nan")
        chain, block = self.tampered_block(mutate)
        status, _reason = chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(chain.height, 0)

    def test_distribute_work_nonfinite_claim_conserves(self):
        for claim in (float("nan"), float("inf"), -1.0):
            with self.subTest(claim=claim):
                outputs, pending, remainder = distribute_work(
                    1_000_000, {self.addr_a: claim, self.addr_b: 1.0}, {})
                total = (
                    sum(amount for _addr, amount in outputs)
                    + sum(pending.values()) + remainder)
                self.assertEqual(total, 1_000_000)
                self.assertEqual(outputs, [(self.addr_b, 1_000_000)])


class TestConservationLifecycle(AttackBase):
    def test_integer_conservation_across_spends_and_fees(self):
        utxo_set = self.funded(1_000_000)
        total_before = utxo_set.total()
        fees = 0
        # Spend, then spend the change record, then spend again.
        current = (self.funding, 0)
        amount = 1_000_000
        for _step in range(3):
            tx = create_utxo_tx(
                self.priv_a, self.pub_a, [current],
                [{"amount": amount - 10_000, "address": self.addr_a}])
            ok, reason, fee = validate_utxo_tx(
                tx, utxo_set, 10, set(), {self.addr_a})
            self.assertTrue(ok, reason)
            fees += fee
            utxo_set.spend(current)
            for vout, out in enumerate(tx["outputs"]):
                utxo_set.add(tx["txid"], vout, {
                    "amount": out["amount"], "address": out["address"],
                    "lock": LOCK_SPENDABLE, "maturity_height": 0})
            current = (tx["txid"], 0)
            amount -= 10_000
            self.assertEqual(utxo_set.total() + fees, total_before)


class TestCrashSafety(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "state.json")
        self.systems, self.keys = make_systems()
        self.priv_a, self.pub_a, self.addr_a = self.keys["test-a"]

    def tearDown(self):
        self.dir.cleanup()

    def make_node(self, node_id="node-x"):
        from mutu_p2p.node import Node
        from mutu_p2p.transport import LocalHub, LocalTransport
        node = Node(
            LocalTransport("local://%s" % node_id, LocalHub()),
            node_id=node_id, systems=self.systems,
            system_id=self.addr_a, wallet_priv=self.priv_a,
            wallet_pub=self.pub_a, services=["relay", "mine"],
            log=lambda msg: None)
        node.start()
        self.addCleanup(node.stop)
        return node

    def save(self, node):
        ok, _warned, _message = save_state(
            self.path, node, self.priv_a.hex(), self.pub_a, None,
            False, sleep=no_sleep)
        self.assertTrue(ok)

    def test_truncated_main_recovers_last_good_backup(self):
        node = self.make_node()
        node.mine_block()
        self.save(node)
        node.mine_block()
        self.save(node)
        self.assertEqual(node.chain.height, 2)
        # Crash mid-write tears the main file. Backup holds height 1.
        with open(self.path, "r+b") as fh:
            fh.truncate(40)
        data, warning = load_state(self.path)
        self.assertIsNotNone(data)
        self.assertIsNotNone(warning)
        node2 = self.make_node("node-y")
        self.assertIsNone(apply_state(node2, data))
        self.assertEqual(node2.chain.height, 1)
        ok, held = node2.chain.check_conservation()
        self.assertTrue(ok, held)
        self.assertEqual(to_units(node2.chain.total_issued), 800_000_000)

    def test_garbage_main_and_backup_fails_loudly(self):
        with open(self.path, "wb") as fh:
            fh.write(b"\x00\xff not json")
        with open(self.path + ".bak", "wb") as fh:
            fh.write(b"also not json")
        data, warning = load_state(self.path)
        self.assertIsNone(data)
        self.assertIsNotNone(warning)

    def test_partial_tmp_leftover_ignored(self):
        node = self.make_node()
        node.mine_block()
        self.save(node)
        with open(self.path + ".tmp", "wb") as fh:
            fh.write(b'{"version": 1, "tip": "torn')
        data, warning = load_state(self.path)
        self.assertIsNone(warning)
        node2 = self.make_node("node-y")
        self.assertIsNone(apply_state(node2, data))
        self.assertEqual(node2.chain.height, 1)
        self.assertEqual(node2.chain.tip_hash, node.chain.tip_hash)
        self.assertEqual(
            node2.chain.utxo_set.hash(), node.chain.utxo_set.hash())

    def test_replace_failure_keeps_previous_state(self):
        ok, _warned, _message = write_atomic(
            self.path, b'{"height": 1}', False, sleep=no_sleep)
        self.assertTrue(ok)
        with mock.patch(
                "mutu_p2p.persist.os.replace",
                side_effect=PermissionError("locked")):
            ok, _warned, _message = write_atomic(
                self.path, b'{"height": 2}', False, sleep=no_sleep)
        self.assertFalse(ok)
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), b'{"height": 1}')

    def test_restart_mid_window_and_at_settlement_matches(self):
        node = self.make_node()
        for _ in range(45):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
        self.save(node)
        data, warning = load_state(self.path)
        self.assertIsNone(warning)
        node2 = self.make_node("node-y")
        self.assertIsNone(apply_state(node2, data))
        self.assertEqual(node2.chain.height, 45)
        self.assertEqual(node2.chain.utxo_set.hash(), node.chain.utxo_set.hash())
        self.assertEqual(node2.chain.utxo_set.total(), node.chain.utxo_set.total())
        for _ in range(35):
            block, reason = node2.mine_block()
            self.assertIsNotNone(block, reason)
        self.assertEqual(node2.chain.height, 80)
        issued = to_units(node2.chain.total_issued)
        pending = sum(node2.chain.utxo_pending_work.values())
        dust = sum(node2.chain.utxo_pending_dust.values())
        self.assertEqual(node2.chain.utxo_set.total() + pending + dust, issued)


class TestPeerAttacks(unittest.TestCase):
    def test_invalid_block_from_peer_bans_and_valid_sync_continues(self):
        systems, keys = make_systems()
        node_a, node_b = make_node_pair(systems, keys)
        self.addCleanup(node_a.stop)
        self.addCleanup(node_b.stop)
        self.assertIsNotNone(node_a.connect("local://b"))
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_b.chain.height, 1)
        tip_before = node_b.chain.tip_hash
        # Peer-delivered payout theft: producer overclaim, roots and
        # proof of work repaired so payout validation must catch it.
        evil = mine_block_on(
            node_b.chain.blocks[tip_before], systems,
            systems[1]["address"])
        evil["payouts"]["producer"][systems[1]["address"]] += 5.0
        evil["header"]["payout_root"] = hash_list([evil["payouts"]])
        evil["header"] = mine_header(evil["header"])
        conn_id = None
        for cid, link_addr in node_a.transport.link_addr.items():
            if link_addr == "local://b":
                conn_id = cid
        self.assertIsNotNone(conn_id)
        node_a.transport.send(conn_id, "block", block_msg(evil))
        self.assertEqual(node_b.chain.height, 1)
        self.assertEqual(node_b.chain.tip_hash, tip_before)
        self.assertGreaterEqual(node_b.status()["banned"], 1)
        ok, held = node_b.chain.check_conservation()
        self.assertTrue(ok, held)
        # Valid local production still advances the chain after ban.
        block, reason = node_b.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_b.chain.height, 2)


    def test_malformed_block_from_peer_rejected_without_crash(self):
        systems, _keys = make_systems()
        chain = ChainState(systems)
        for bad in (None, [], {"header": {}}, {"header": {"height": 1}}):
            with self.subTest(bad=repr(bad)):
                status, _reason = chain.add_block(bad)
                self.assertEqual(status, "invalid")
                self.assertEqual(chain.height, 0)


if __name__ == "__main__":
    unittest.main()
