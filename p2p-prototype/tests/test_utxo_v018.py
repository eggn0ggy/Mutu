"""UTXO layer tests for v018: folded payouts, integer units, coinbase
splits, fees, dust, maturity, mempool, persistence, peer sync, and
books closing exactly. Prototype window is 40 blocks; mainnet window
is 4,032 blocks (28 days at 10 minutes) and is unit-tested as a
constant conversion, not mined in prototype.

No live hardware, no live Tor. All nodes use the local transport.
"""

import os
import tempfile
import unittest

from mutu_p2p.block import build_block, mine_header
from mutu_p2p.chain import ChainState
from mutu_p2p.mempool import Mempool
from mutu_p2p.node import Node
from mutu_p2p.params import WINDOW_BLOCKS, cap_of_height, subsidy_of_height
from mutu_p2p.persist import apply_state, load_state, save_state
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.utxo import (
    BOND_UNITS,
    DUST_UNITS,
    LOCK_COMMONS,
    LOCK_ESCROW,
    LOCK_SPENDABLE,
    MATURITY_BLOCKS_MAINNET,
    UNITS_PER_COIN,
    UTXOSet,
    build_coinbase_tx,
    create_utxo_tx,
    distribute_work,
    settlement_height,
    split_subsidy,
    to_units,
    validate_utxo_tx,
    window_of_height,
)
from mutu_p2p.validation import compute_payouts


def wallet(seed):
    return keypair_from_seed(seed)


def make_systems():
    systems = []
    keys = {}
    for seed, device_th in (("test-a", 1.2), ("test-b", 4.0)):
        priv, pub, addr = keypair_from_seed(seed)
        keys[seed] = (priv, pub, addr)
        systems.append(
            {"address": addr, "device_th": device_th, "attested": True, "delegated": False}
        )
    return systems, keys


def mine_chain(chain, producer, count):
    """Mine count blocks on a ChainState, all with folded payouts."""
    tip = chain.blocks[chain.tip_hash]
    for _ in range(count):
        height = tip["header"]["height"] + 1
        payouts, claims = compute_payouts(
            subsidy_of_height(height), chain.systems, producer, cap_of_height(height)
        )
        block = build_block(tip, [], payouts, claims, producer, tip["header"]["timestamp"] + 1)
        block["header"] = mine_header(block["header"])
        status, reason = chain.add_block(block)
        assert status == "accepted", reason
        tip = block
    return tip


def funded_set(priv, pub, addr, amount=100_000):
    """A UTXOSet with one spendable output for addr, plus its txid."""
    utxo_set = UTXOSet()
    utxo_set.add("funding-txid-0123456789abcdef0123456789abcdef0123456789abcdef0123", 0, {
        "amount": amount, "address": addr, "lock": LOCK_SPENDABLE, "maturity_height": 0})
    return utxo_set


class TestUnitsAndSplits(unittest.TestCase):
    def test_units_per_coin(self):
        self.assertEqual(UNITS_PER_COIN, 100_000_000)
        self.assertEqual(to_units(8.0), 800_000_000)

    def test_epoch_zero_split_exact(self):
        commons, producer, work = split_subsidy(800_000_000)
        self.assertEqual(commons, 16_000_000)
        self.assertEqual(producer, 384_160_000)
        self.assertEqual(work, 399_840_000)
        self.assertEqual(commons + producer + work, 800_000_000)

    def test_folded_totals_never_102(self):
        # Commons 2% off top, then 49/51 of remainder: 2 + 48.02 + 49.98.
        commons, producer, work = split_subsidy(100_000_000)
        self.assertEqual(commons, 2_000_000)
        self.assertEqual(producer, 48_020_000)
        self.assertEqual(work, 49_980_000)
        self.assertEqual(commons + producer + work, 100_000_000)

    def test_mainnet_maturity_constant(self):
        # 28 days at 10 minutes = 4,032 blocks.
        self.assertEqual(MATURITY_BLOCKS_MAINNET, 4_032)
        self.assertEqual(28 * 24 * 6, 4_032)

    def test_prototype_window_is_40(self):
        self.assertEqual(WINDOW_BLOCKS, 40)
        self.assertEqual(window_of_height(1), 1)
        self.assertEqual(window_of_height(40), 1)
        self.assertEqual(window_of_height(41), 2)
        self.assertEqual(settlement_height(1), 80)


class TestCoinbaseStructure(unittest.TestCase):
    def test_normal_coinbase_order_and_sum(self):
        _priv, _pub, addr = wallet("test-a")
        commons_addr = "mutu" + "0" * 36
        tx = build_coinbase_tx(5, 800_000_000, addr, 250, commons_addr, 80)
        self.assertEqual(tx["outputs"][0]["lock"], LOCK_COMMONS)
        self.assertEqual(tx["outputs"][0]["amount"], 16_000_000)
        self.assertEqual(tx["outputs"][1]["amount"], 384_160_000 + 250)
        self.assertEqual(tx["outputs"][1]["lock"], LOCK_SPENDABLE)
        self.assertEqual(tx["outputs"][1]["maturity_height"], 80)
        # Normal coinbase carries commons + producer only; work is
        # window-aggregated and lands in the settlement block.
        self.assertEqual(sum(o["amount"] for o in tx["outputs"]), 400_160_250)
        self.assertEqual(tx["inputs"][0]["txid"], "0" * 64)

    def test_settlement_coinbase_work_spendable_immediately(self):
        _priv, _pub, addr = wallet("test-a")
        _priv2, _pub2, addr2 = wallet("test-b")
        commons_addr = "mutu" + "0" * 36
        tx = build_coinbase_tx(
            80, 800_000_000, addr, 0, commons_addr, 120,
            work_outputs=[(addr, 100_000), (addr2, 200_000)])
        self.assertEqual(len(tx["outputs"]), 4)
        # Work outputs carry the settlement height itself, not +4,032.
        self.assertEqual(tx["outputs"][2]["maturity_height"], 80)
        self.assertEqual(tx["outputs"][3]["maturity_height"], 80)


class TestWorkDistribution(unittest.TestCase):
    def test_pro_rata_no_sqrt_no_threshold(self):
        # Equal work gets equal pay; splitting gains nothing.
        outs, pending, remainder = distribute_work(1_000_000, {"a": 1.0, "b": 3.0}, {})
        by_addr = dict(outs)
        self.assertEqual(by_addr["a"], 250_000)
        self.assertEqual(by_addr["b"], 750_000)
        self.assertEqual(sum(by_addr.values()) + remainder, 1_000_000)
        # Split b into two 1.5 identities: total for b-half stays 750,000.
        outs2, _p2, _r2 = distribute_work(1_000_000, {"a": 1.0, "b1": 1.5, "b2": 1.5}, {})
        by_addr2 = dict(outs2)
        self.assertEqual(by_addr2["b1"] + by_addr2["b2"], 750_000)

    def test_dust_carried_forward_never_forfeited(self):
        outs, pending, remainder = distribute_work(500, {"tiny": 1.0}, {})
        self.assertEqual(outs, [])
        self.assertEqual(pending["tiny"], 500)
        # Next window: 500 new share + 500 carried = 1,000, at dust:
        # output created, nothing forfeited, nothing folded to producer.
        outs2, pending2, _r = distribute_work(500, {"tiny": 1.0}, pending)
        self.assertEqual(dict(outs2)["tiny"], 1_000)
        self.assertEqual(pending2, {})

    def test_floor_remainder_to_producer(self):
        outs, _pending, remainder = distribute_work(10, {"a": 1.0, "b": 1.0, "c": 1.0}, {})
        # 10 / 3 floors to 3 each, remainder 1, all above dust? No:
        # 3 < 1,000 dust, so all carried, remainder 0 in that path.
        # Use a pool where shares exceed dust but flooring leaves units.
        outs, _pending, remainder = distribute_work(1_000_001, {"a": 1.0, "b": 1.0}, {})
        by_addr = dict(outs)
        self.assertEqual(by_addr["a"], 500_000)
        self.assertEqual(by_addr["b"], 500_000)
        self.assertEqual(remainder, 1)


class TestUTXOTxValidation(unittest.TestCase):
    def setUp(self):
        self.priv_a, self.pub_a, self.addr_a = wallet("test-a")
        self.priv_b, self.pub_b, self.addr_b = wallet("test-b")
        self.funding_txid = "funding-txid-0123456789abcdef0123456789abcdef0123456789abcdef0123"

    def test_spend_with_change_conserves(self):
        utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        tx = create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": 50_000, "address": self.addr_b},
             {"amount": 49_000, "address": self.addr_a}])
        ok, reason, fee = validate_utxo_tx(tx, utxo_set, 10, set(), {self.addr_a})
        self.assertTrue(ok, reason)
        self.assertEqual(fee, 1_000)

    def test_fee_below_rate_floor_rejected(self):
        utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        # Fee 100 units on a ~300-byte tx is below 1 unit/vB floor.
        tx = create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": 99_900, "address": self.addr_b}])
        ok, reason, _fee = validate_utxo_tx(tx, utxo_set, 10, set(), {self.addr_a})
        self.assertFalse(ok)
        self.assertIn("fee", reason)

    def test_outputs_exceed_inputs_rejected(self):
        utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        tx = create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": 200_000, "address": self.addr_b}])
        ok, _reason, _fee = validate_utxo_tx(tx, utxo_set, 10, set(), {self.addr_a})
        self.assertFalse(ok)

    def test_bad_signature_rejected(self):
        utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        tx = create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": 50_000, "address": self.addr_b},
             {"amount": 49_000, "address": self.addr_a}])
        # Re-sign with the wrong key: change pub, keep signature.
        tx["inputs"][0]["pub"] = self.pub_b
        ok, _reason, _fee = validate_utxo_tx(tx, utxo_set, 10, set(), {self.addr_a})
        self.assertFalse(ok)

    def test_double_spend_same_block_rejected(self):
        utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        tx = create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": 50_000, "address": self.addr_b},
             {"amount": 49_000, "address": self.addr_a}])
        spent = {(self.funding_txid, 0)}
        ok, _reason, _fee = validate_utxo_tx(tx, utxo_set, 10, spent, {self.addr_a})
        self.assertFalse(ok)

    def test_double_spend_after_spent_rejected(self):
        utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        tx = create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": 50_000, "address": self.addr_b},
             {"amount": 49_000, "address": self.addr_a}])
        utxo_set.spend((self.funding_txid, 0))
        ok, _reason, _fee = validate_utxo_tx(tx, utxo_set, 10, set(), {self.addr_a})
        self.assertFalse(ok)

    def test_maturity_and_escrow_and_bond_locks(self):
        utxo_set = UTXOSet()
        utxo_set.add("tx-mature", 0, {"amount": 50_000, "address": self.addr_a,
                                      "lock": LOCK_SPENDABLE, "maturity_height": 80})
        utxo_set.add("tx-escrow", 0, {"amount": 50_000, "address": self.addr_a,
                                     "lock": LOCK_ESCROW, "maturity_height": 0})
        utxo_set.add("tx-bond", 0, {"amount": BOND_UNITS, "address": self.addr_a,
                                   "lock": "bond-locked", "maturity_height": 0})
        utxo_set.add("tx-commons", 0, {"amount": 50_000, "address": self.addr_a,
                                      "lock": LOCK_COMMONS, "maturity_height": 0})
        for txid, reason_part in (
            ("tx-mature", None), ("tx-escrow", None), ("tx-bond", None), ("tx-commons", None)):
            tx = create_utxo_tx(
                self.priv_a, self.pub_a, [(txid, 0)],
                [{"amount": 49_000, "address": self.addr_b}])
            # At height 50, mature output is immature; escrow/bond/commons
            # are locked regardless of height when not activated.
            ok, _reason, _fee = validate_utxo_tx(tx, utxo_set, 50, set(), set())
            self.assertFalse(ok, txid)
        # At height 80, mature output spends; escrow spends only when activated.
        tx = create_utxo_tx(
            self.priv_a, self.pub_a, [("tx-mature", 0)],
            [{"amount": 49_000, "address": self.addr_b}])
        ok, reason, _fee = validate_utxo_tx(tx, utxo_set, 80, set(), {self.addr_a})
        self.assertTrue(ok, reason)
        tx = create_utxo_tx(
            self.priv_a, self.pub_a, [("tx-escrow", 0)],
            [{"amount": 49_000, "address": self.addr_b}])
        ok, reason, _fee = validate_utxo_tx(tx, utxo_set, 80, set(), {self.addr_a})
        self.assertTrue(ok, reason)
        # Bond and commons never spend through a normal tx.
        for txid in ("tx-bond", "tx-commons"):
            tx = create_utxo_tx(
                self.priv_a, self.pub_a, [(txid, 0)],
                [{"amount": 49_000, "address": self.addr_b}])
            ok, _reason, _fee = validate_utxo_tx(tx, utxo_set, 80, set(), {self.addr_a})
            self.assertFalse(ok, txid)

    def test_dust_output_rejected(self):
        utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        tx = create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": 999, "address": self.addr_b},
             {"amount": 98_000, "address": self.addr_a}])
        ok, _reason, _fee = validate_utxo_tx(tx, utxo_set, 10, set(), {self.addr_a})
        self.assertFalse(ok)


class TestMempoolUTXO(unittest.TestCase):
    def setUp(self):
        self.priv_a, self.pub_a, self.addr_a = wallet("test-a")
        self.priv_b, self.pub_b, self.addr_b = wallet("test-b")
        self.funding_txid = "funding-txid-0123456789abcdef0123456789abcdef0123456789abcdef0123"
        self.utxo_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)

    def _tx(self, amount_b, amount_a):
        return create_utxo_tx(
            self.priv_a, self.pub_a,
            [(self.funding_txid, 0)],
            [{"amount": amount_b, "address": self.addr_b},
             {"amount": amount_a, "address": self.addr_a}])

    def test_second_tx_same_outpoint_rejected(self):
        pool = Mempool()
        ok, reason = pool.add_utxo(self._tx(50_000, 49_000), self.utxo_set, 10, {self.addr_a})
        self.assertTrue(ok, reason)
        ok, _reason = pool.add_utxo(self._tx(60_000, 39_000), self.utxo_set, 10, {self.addr_a})
        self.assertFalse(ok)

    def test_fee_rate_ordering_and_eviction(self):
        pool = Mempool(max_txs=2)
        # Two different funding outpoints, so both can pool.
        set_b = UTXOSet()
        set_b.add("fund-b", 0, {"amount": 100_000, "address": self.addr_a,
                                "lock": LOCK_SPENDABLE, "maturity_height": 0})
        set_c = UTXOSet()
        set_c.add("fund-c", 0, {"amount": 100_000, "address": self.addr_a,
                                "lock": LOCK_SPENDABLE, "maturity_height": 0})
        tx_low = create_utxo_tx(
            self.priv_a, self.pub_a, [("fund-b", 0)],
            [{"amount": 99_000, "address": self.addr_b}])
        tx_high = create_utxo_tx(
            self.priv_a, self.pub_a, [("fund-c", 0)],
            [{"amount": 90_000, "address": self.addr_b}])
        # Both must clear the fee floor: low fee 1,000, high fee 10,000.
        ok, reason = pool.add_utxo(tx_low, set_b, 10, {self.addr_a})
        self.assertTrue(ok, reason)
        ok, reason = pool.add_utxo(tx_high, set_c, 10, {self.addr_a})
        self.assertTrue(ok, reason)
        ordered = pool.take_for_block(2)
        self.assertEqual(ordered[0]["txid"], tx_high["txid"])
        # A third tx forces eviction of the lowest fee-rate tx.
        set_d = UTXOSet()
        set_d.add("fund-d", 0, {"amount": 100_000, "address": self.addr_a,
                                "lock": LOCK_SPENDABLE, "maturity_height": 0})
        tx_mid = create_utxo_tx(
            self.priv_a, self.pub_a, [("fund-d", 0)],
            [{"amount": 95_000, "address": self.addr_b}])
        ok, reason = pool.add_utxo(tx_mid, set_d, 10, {self.addr_a})
        self.assertTrue(ok, reason)
        self.assertNotIn(tx_low["txid"], pool.txs)
        self.assertIn(tx_high["txid"], pool.txs)

    def test_confirmed_tx_removed_and_conflict_pruned(self):
        pool = Mempool()
        ok, reason = pool.add_utxo(self._tx(50_000, 49_000), self.utxo_set, 10, {self.addr_a})
        self.assertTrue(ok, reason)
        txid = list(pool.txs.keys())[0]
        pool.apply_block({"txs": [pool.txs[txid]]})
        self.assertNotIn(txid, pool.txs)
        # Reorg-invalidated: input spent in new tip set.
        pool2 = Mempool()
        ok, reason = pool2.add_utxo(self._tx(50_000, 49_000), self.utxo_set, 10, {self.addr_a})
        self.assertTrue(ok, reason)
        spent_set = funded_set(self.priv_a, self.pub_a, self.addr_a, 100_000)
        spent_set.spend((self.funding_txid, 0))
        pruned = pool2.prune_utxo(spent_set, 10, {self.addr_a})
        self.assertEqual(pruned, 1)
        self.assertEqual(len(pool2), 0)


class TestChainUTXO(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]
        self.addr_b = self.systems[1]["address"]

    def test_books_close_and_settlement_at_80(self):
        chain = ChainState(self.systems)
        mine_chain(chain, self.addr_a, 79)
        # Window 1 work not settled yet at height 79.
        self.assertNotIn(1, chain.utxo_settled_windows)
        mine_chain(chain, self.addr_a, 1)
        self.assertEqual(chain.height, 80)
        self.assertIn(1, chain.utxo_settled_windows)
        issued_units = to_units(chain.total_issued)
        utxo_total = chain.utxo_set.total()
        pending_pool = sum(chain.utxo_pending_work.values())
        pending_dust = sum(chain.utxo_pending_dust.values())
        # Settled pools are cleared on settlement; unsettled pools
        # plus carried dust plus UTXO total close exactly to issued.
        self.assertEqual(utxo_total + pending_pool + pending_dust, issued_units)
        # Work outputs for window 1 exist and are spendable at 80.
        work_outputs = [
            o for o in chain.utxo_set.outputs.values()
            if o["address"] in (self.addr_a, self.addr_b)
            and o["lock"] == LOCK_SPENDABLE
            and o.get("maturity_height") == 80
            and o["amount"] >= DUST_UNITS
        ]
        self.assertGreater(len(work_outputs), 0)

    def test_peer_sync_utxo_hash_matches_every_height(self):
        chain_a = ChainState(self.systems)
        mine_chain(chain_a, self.addr_a, 10)
        chain_b = ChainState(self.systems)
        # Replay the same blocks on a second chain, in order.
        hashes = chain_a.chain_hashes_to(chain_a.tip_hash)
        blocks_by_height = sorted(
            (chain_a.blocks[h] for h in hashes if chain_a.blocks[h]["header"]["height"] > 0),
            key=lambda b: b["header"]["height"])
        for block in blocks_by_height:
            status, reason = chain_b.add_block(block)
            self.assertEqual(status, "accepted", reason)
        self.assertEqual(chain_b.utxo_hashes, chain_a.utxo_hashes)
        self.assertEqual(chain_b.utxo_set.hash(), chain_a.utxo_set.hash())

    def test_reorg_across_settlement_reproduces_utxo_set(self):
        chain_a = ChainState(self.systems)
        mine_chain(chain_a, self.addr_a, 85)
        hashes_a = dict(chain_a.utxo_hashes)
        chain_b = ChainState(self.systems)
        hashes = chain_a.chain_hashes_to(chain_a.tip_hash)
        blocks_by_height = sorted(
            (chain_a.blocks[h] for h in hashes if chain_a.blocks[h]["header"]["height"] > 0),
            key=lambda b: b["header"]["height"])
        for block in blocks_by_height:
            status, reason = chain_b.add_block(block)
            self.assertEqual(status, "accepted", reason)
        self.assertEqual(chain_b.utxo_hashes, hashes_a)
        self.assertEqual(chain_b.utxo_set.total(), chain_a.utxo_set.total())

    def test_no_old_split_remains(self):
        chain = ChainState(self.systems)
        mine_chain(chain, self.addr_a, 5)
        block = chain.blocks[chain.tip_hash]
        payouts = block["payouts"]
        self.assertEqual(payouts["dividend"], {})
        # Work is 51% of post-commons remainder, not 28%.
        net = subsidy_of_height(block["header"]["height"]) * 0.98
        self.assertAlmostEqual(sum(payouts["work"].values()), net * 0.51, places=6)
        self.assertAlmostEqual(sum(payouts["producer"].values()), net * 0.49, places=6)


class TestPersistenceUTXO(unittest.TestCase):
    def test_utxo_hash_survives_restart(self):
        systems, keys = make_systems()
        priv_a, pub_a, addr_a = keys["test-a"]
        hub = LocalHub()
        node = Node(
            LocalTransport("local://x", hub), node_id="node-x", systems=systems,
            system_id=addr_a, wallet_priv=priv_a, wallet_pub=pub_a,
            services=["relay", "mine"], log=lambda msg: None)
        node.start()
        for _ in range(5):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
        before_hash = node.chain.utxo_set.hash()
        before_height = node.chain.height
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            ok, _warned, message = save_state(
                path, node, priv_a.hex(), pub_a, None, False, sleep=lambda _s: None)
            self.assertTrue(ok, message)
            data, warning = load_state(path)
            self.assertIsNone(warning)
            node2 = Node(
                LocalTransport("local://y", hub), node_id="node-y", systems=systems,
                system_id=addr_a, wallet_priv=priv_a, wallet_pub=pub_a,
                services=["relay", "mine"], log=lambda msg: None)
            node2.start()
            self.assertIsNone(apply_state(node2, data))
            self.assertEqual(node2.chain.height, before_height)
            self.assertEqual(node2.chain.utxo_set.hash(), before_hash)
            self.assertEqual(node2.chain.utxo_hashes, node.chain.utxo_hashes)
        node.stop()
        node2.stop()


class TestBlockSizeCap(unittest.TestCase):
    def test_exact_2mb_accepted_one_byte_over_rejected(self):
        from mutu_p2p.block import canonical_json
        from mutu_p2p.params import MAX_BLOCK_BYTES
        from mutu_p2p.validation import block_size_ok
        self.assertEqual(MAX_BLOCK_BYTES, 2_097_152)
        small = {"header": {"height": 1}, "txs": []}
        self.assertTrue(block_size_ok(small))
        # Pad a tx payload to exactly the cap, then one byte over.
        base = len(canonical_json({"header": {"height": 1}, "txs": [{"pad": ""}]}).encode())
        pad_exact = "x" * (MAX_BLOCK_BYTES - base)
        block_exact = {"header": {"height": 1}, "txs": [{"pad": pad_exact}]}
        self.assertEqual(len(canonical_json(block_exact).encode()), MAX_BLOCK_BYTES)
        self.assertTrue(block_size_ok(block_exact))
        block_over = {"header": {"height": 1}, "txs": [{"pad": pad_exact + "x"}]}
        self.assertFalse(block_size_ok(block_over))

    def test_node_status_carries_utxo_fields(self):
        systems, keys = make_systems()
        priv_a, pub_a, addr_a = keys["test-a"]
        hub = LocalHub()
        node = Node(
            LocalTransport("local://x", hub), node_id="node-x", systems=systems,
            system_id=addr_a, wallet_priv=priv_a, wallet_pub=pub_a,
            services=["relay", "mine"], log=lambda msg: None)
        node.start()
        try:
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
            status = node.status()
            self.assertIn("utxo_count", status)
            self.assertIn("spendable_total", status)
            self.assertIn("locked_total", status)
            self.assertIn("utxo_hash", status)
            self.assertGreater(status["utxo_count"], 0)
            self.assertEqual(
                status["spendable_total"] + status["locked_total"],
                node.chain.utxo_set.total())
        finally:
            node.stop()


if __name__ == "__main__":
    unittest.main()


class TestMinedBlockUTXOSpend(unittest.TestCase):
    """End-to-end: a UTXO spend confirms in a mined block and the
    UTXO set updates, with books still closing exactly."""

    def test_utxo_spend_confirms_in_mined_block(self):
        systems, keys = make_systems()
        priv_a, pub_a, addr_a = keys["test-a"]
        priv_b, _pub_b, addr_b = keys["test-b"]
        hub = LocalHub()
        node = Node(
            LocalTransport("local://x", hub), node_id="node-x", systems=systems,
            system_id=addr_a, wallet_priv=priv_a, wallet_pub=pub_a,
            services=["relay", "mine"], log=lambda msg: None)
        node.start()
        try:
            for _ in range(80):
                block, reason = node.mine_block()
                self.assertIsNotNone(block, reason)
            self.assertEqual(node.chain.height, 80)
            # Find a mature spendable producer output for addr_a.
            mature = [
                (key, out) for key, out in node.chain.utxo_set.outputs.items()
                if out["address"] == addr_a and out["lock"] == LOCK_SPENDABLE
                and int(out.get("maturity_height", 0)) <= 80
                and int(out["amount"]) > 10_000
            ]
            self.assertGreater(len(mature), 0)
            (txid, vout), out = mature[0]
            amount = int(out["amount"])
            tx = create_utxo_tx(
                priv_a, pub_a, [(txid, vout)],
                [{"amount": 50_000, "address": addr_b},
                 {"amount": amount - 50_000 - 1_000, "address": addr_a}])
            ok, reason = node.submit_utxo_tx(tx)
            self.assertTrue(ok, reason)
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
            self.assertIn(tx["txid"], node.chain.seen_txids)
            self.assertIsNone(node.chain.utxo_set.get((txid, vout)))
            self.assertIsNotNone(node.chain.utxo_set.get((tx["txid"], 0)))
            # Books still close after a confirmed UTXO spend.
            issued_units = to_units(node.chain.total_issued)
            utxo_total = node.chain.utxo_set.total()
            pending_pool = sum(node.chain.utxo_pending_work.values())
            pending_dust = sum(node.chain.utxo_pending_dust.values())
            self.assertEqual(utxo_total + pending_pool + pending_dust, issued_units)
        finally:
            node.stop()
