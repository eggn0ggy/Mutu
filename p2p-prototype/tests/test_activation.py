"""Activation: bond escrow, work windows, queue, payout gating.

All elements are software elements. No hardware, no live Tor.
Helpers here are local to this file. Activation is opt-in through
ActivationConfig: chains without an enabled config keep legacy
behavior, and activation tests always pass an enabled config.
"""

import json
import os
import tempfile
import unittest

from mutu_p2p.activation import (
    ActivationConfig,
    count_activated,
    ensure_records,
    initial_activation_for_registry,
    process_queue,
    split_work_earnings,
    update_after_block,
)
from mutu_p2p.block import GENESIS_BLOCK, build_block, mine_header
from mutu_p2p.chain import ChainState
from mutu_p2p.difficulty import required_bits
from mutu_p2p.daa import (
    TEST_ROOT_ID,
    SoftwareElement,
    build_registration,
    test_issuer,
)
from mutu_p2p.node import Node
from mutu_p2p.params import cap_of_height, subsidy_of_height
from mutu_p2p.persist import apply_state, load_state, save_state
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.validation import (
    compute_activation_payouts,
    resolve_registrations,
)


def wallet(seed):
    return keypair_from_seed(seed)


def element(seed):
    return SoftwareElement.from_seed(seed)


def registration_for(elem, payout_address, device_th=1.2):
    group_sig = test_issuer().issue(elem.identity_pub_hex())
    return build_registration(elem, TEST_ROOT_ID, group_sig, payout_address, device_th)


def small_config(bond=5.0, threshold=1000):
    return ActivationConfig(
        enabled=True,
        bond_amount=bond,
        work_windows=2,
        window_blocks=5,
        queue_threshold=threshold,
        queue_frac=0.10,
    )


def default_config():
    return ActivationConfig(enabled=True)


def mine_activation_block(chain, producer, txs, config):
    """Build an activation-aware block on the chain tip."""
    prev = chain.blocks[chain.tip_hash]
    height = prev["header"]["height"] + 1
    effective, _nulls, ok, reason = resolve_registrations(
        chain.systems, chain.seen_nullifiers, chain.seen_txids, list(txs), chain.roots
    )
    assert ok, reason
    ensured = ensure_records(chain.activation, effective)
    activation_for_block = process_queue(ensured, effective, height, config)
    payouts, claims = compute_activation_payouts(
        subsidy_of_height(height), effective, activation_for_block, producer, cap_of_height(height)
    )
    timestamp = prev["header"]["timestamp"] + 1
    # Difficulty default-on (v034): bits come from chain
    # ancestors, so helper chains past a retarget boundary
    # carry required bits. Legacy chains omit the field.
    if chain.difficulty_on:
        ancestors = [
            chain.blocks[h]["header"]
            for h in chain.chain_hashes_to(chain.tip_hash)
        ]
        bits = required_bits(ancestors, chain.difficulty_config)
    else:
        bits = None
    block = build_block(
        prev, list(txs), payouts, claims, producer, timestamp, bits=bits
    )
    block["header"] = mine_header(
        block["header"], bits if bits is not None else 8
    )
    return block


def mine_n(chain, producer, count, txs_by_height=None):
    """Mine count blocks, with optional txs keyed by target height."""
    tip = chain.blocks[chain.tip_hash]
    config = chain.activation_config
    for _ in range(count):
        height = tip["header"]["height"] + 1
        txs = []
        if txs_by_height is not None:
            txs = txs_by_height.get(height, [])
        block = mine_activation_block(chain, producer, txs, config)
        status, reason = chain.add_block(block)
        assert status == "accepted", reason
        tip = block
    return tip


def activated_system(seed, device_th=1.2):
    _priv, _pub, addr = wallet(seed)
    return {"address": addr, "device_th": device_th, "attested": True, "delegated": False}


class TestActivationConfigDefaults(unittest.TestCase):
    def test_mainnet_defaults(self):
        config = default_config()
        self.assertTrue(config.enabled)
        self.assertEqual(config.bond_amount, 5.0)
        self.assertEqual(config.work_windows, 2)
        self.assertEqual(config.window_blocks, 40)
        self.assertEqual(config.work_blocks_required, 80)
        self.assertEqual(config.queue_threshold, 1000)
        self.assertAlmostEqual(config.queue_frac, 0.10)

    def test_disabled_by_default(self):
        config = ActivationConfig()
        self.assertFalse(config.enabled)


class TestActivationRecords(unittest.TestCase):
    def test_genesis_attested_counts_activated(self):
        system = activated_system("test-a")
        activation = initial_activation_for_registry([system])
        record = activation[system["address"]]
        self.assertTrue(record["activated"])
        self.assertTrue(record["bond_posted"])
        self.assertEqual(record["escrow"], 0.0)

    def test_genesis_non_attested_counts_activated(self):
        # v024: genesis default ignores attested status. Explicit
        # activated=False still seeds a waiting system.
        _priv, _pub, addr = wallet("test-a")
        legacy = {"address": addr, "device_th": 1.2, "attested": False, "delegated": False}
        activation = initial_activation_for_registry([legacy])
        record = activation[addr]
        self.assertTrue(record["activated"])
        self.assertTrue(record["bond_posted"])

    def test_explicit_flag_overrides_genesis_default(self):
        system = activated_system("test-a")
        system["activated"] = False
        activation = initial_activation_for_registry([system])
        self.assertFalse(activation[system["address"]]["activated"])

    def test_ensure_adds_pre_activation_for_new_registration(self):
        _priv, _pub, addr = wallet("test-a")
        entry = {"address": addr, "device_th": 1.2, "attested": True, "delegated": False}
        activation = ensure_records({}, [entry])
        self.assertFalse(activation[addr]["activated"])
        self.assertEqual(activation[addr]["escrow"], 0.0)
        self.assertEqual(activation[addr]["work_blocks"], 0)


class TestSplitWorkEarnings(unittest.TestCase):
    def setUp(self):
        _priv, _pub, self.addr_a = wallet("test-a")
        _priv, _pub, self.addr_b = wallet("test-b")
        self.config = small_config()
        self.registry = [
            {"address": self.addr_a, "device_th": 1.2, "attested": True, "delegated": False},
            {"address": self.addr_b, "device_th": 1.2, "attested": True, "delegated": False},
        ]

    def test_pre_activation_escrows_up_to_bond(self):
        activation = {
            self.addr_a: {
                "activated": False, "bond_posted": False, "escrow": 4.0,
                "work_blocks": 0, "qualified_height": None, "activated_height": None,
            },
            self.addr_b: {
                "activated": True, "bond_posted": True, "escrow": 0.0,
                "work_blocks": 0, "qualified_height": None, "activated_height": 0,
            },
        }
        balance_adds, escrow_adds = split_work_earnings(
            {self.addr_a: 2.0, self.addr_b: 2.0}, self.registry, activation, self.config
        )
        self.assertAlmostEqual(escrow_adds[self.addr_a], 1.0)
        self.assertAlmostEqual(balance_adds[self.addr_a], 1.0)
        self.assertAlmostEqual(escrow_adds[self.addr_b], 0.0)
        self.assertAlmostEqual(balance_adds[self.addr_b], 2.0)

    def test_non_attested_escrows_like_attested(self):
        # v024: pre-activation escrow applies with or without
        # attested status. No launch-path advantage either way.
        legacy = {"address": self.addr_b, "device_th": 1.2, "attested": False, "delegated": False}
        activation = {
            self.addr_b: {
                "activated": False, "bond_posted": False, "escrow": 0.0,
                "work_blocks": 0, "qualified_height": None, "activated_height": None,
            },
        }
        balance_adds, escrow_adds = split_work_earnings(
            {self.addr_b: 1.5}, [legacy], activation, self.config
        )
        self.assertAlmostEqual(balance_adds[self.addr_b], 0.0)
        self.assertAlmostEqual(escrow_adds[self.addr_b], 1.5)


class TestQueuePure(unittest.TestCase):
    def _activation(self, activated_addrs, pending):
        activation = {}
        for addr in activated_addrs:
            activation[addr] = {
                "activated": True, "bond_posted": True, "escrow": 0.0,
                "work_blocks": 0, "qualified_height": None, "activated_height": 0,
            }
        for addr, qualified_height in pending:
            activation[addr] = {
                "activated": False, "bond_posted": True, "escrow": 5.0,
                "work_blocks": 10, "qualified_height": qualified_height,
                "activated_height": None,
            }
        return activation

    def _registry(self, addrs):
        return [
            {"address": addr, "device_th": 1.2, "attested": True, "delegated": False}
            for addr in addrs
        ]

    def test_queue_off_activates_all_mid_window(self):
        config = small_config(threshold=1000)
        addrs = ["a1", "a2", "p1", "p2", "p3"]
        activation = self._activation(["a1", "a2"], [("p1", 5), ("p2", 5), ("p3", 7)])
        result = process_queue(activation, self._registry(addrs), 12, config)
        for addr in ("p1", "p2", "p3"):
            self.assertTrue(result[addr]["activated"])
            self.assertEqual(result[addr]["activated_height"], 12)
        self.assertFalse(activation["p1"]["activated"])

    def test_queue_on_boundary_activates_cap_fifo(self):
        config = small_config(threshold=10)
        activated = ["g%d" % i for i in range(10)]
        pending_addrs = ["p1", "p2", "p3", "p4", "p5"]
        addrs = activated + pending_addrs
        activation = self._activation(
            activated,
            [("p1", 10), ("p2", 10), ("p3", 10), ("p4", 12), ("p5", 12)],
        )
        result = process_queue(activation, self._registry(addrs), 11, config)
        self.assertTrue(result["p1"]["activated"])
        self.assertEqual(result["p1"]["activated_height"], 11)
        for addr in ("p2", "p3", "p4", "p5"):
            self.assertFalse(result[addr]["activated"])

    def test_queue_on_non_boundary_activates_none(self):
        config = small_config(threshold=10)
        activated = ["g%d" % i for i in range(10)]
        addrs = activated + ["p1", "p2"]
        activation = self._activation(activated, [("p1", 10), ("p2", 10)])
        result = process_queue(activation, self._registry(addrs), 12, config)
        self.assertFalse(result["p1"]["activated"])
        self.assertFalse(result["p2"]["activated"])

    def test_queue_cap_minimum_one(self):
        config = small_config(threshold=3)
        addrs = ["g1", "g2", "g3", "p1", "p2"]
        activation = self._activation(["g1", "g2", "g3"], [("p1", 10), ("p2", 10)])
        result = process_queue(activation, self._registry(addrs), 11, config)
        self.assertTrue(result["p1"]["activated"])
        self.assertFalse(result["p2"]["activated"])

    def test_queue_fifo_prefers_earlier_qualification(self):
        config = small_config(threshold=10)
        activated = ["g%d" % i for i in range(10)]
        addrs = activated + ["early", "late"]
        activation = self._activation(activated, [("early", 12), ("late", 10)])
        result = process_queue(activation, self._registry(addrs), 16, config)
        self.assertTrue(result["late"]["activated"])
        self.assertFalse(result["early"]["activated"])


class TestActivationPayouts(unittest.TestCase):
    def test_pre_activation_producer_forfeits_to_work(self):
        _priv, _pub, addr_a = wallet("test-a")
        systems = [
            {"address": addr_a, "device_th": 1.2, "attested": True, "delegated": False},
        ]
        activation = {
            addr_a: {
                "activated": False, "bond_posted": False, "escrow": 0.0,
                "work_blocks": 0, "qualified_height": None, "activated_height": None,
            },
        }
        payouts, claims = compute_activation_payouts(8.0, systems, activation, addr_a, 4.57)
        self.assertEqual(payouts["producer"], {})
        self.assertEqual(payouts["dividend"], {})
        self.assertAlmostEqual(payouts["commons"], 0.16)
        self.assertAlmostEqual(payouts["work"][addr_a], 7.84)
        self.assertAlmostEqual(claims[addr_a], 1.2)

    def test_activated_producer_and_dividend_paid(self):
        _priv, _pub, addr_a = wallet("test-a")
        _priv, _pub, addr_b = wallet("test-b")
        systems = [
            {"address": addr_a, "device_th": 1.2, "attested": True, "delegated": False},
            {"address": addr_b, "device_th": 1.2, "attested": True, "delegated": False},
        ]
        activation = {
            addr_a: {
                "activated": True, "bond_posted": True, "escrow": 0.0,
                "work_blocks": 0, "qualified_height": None, "activated_height": 0,
            },
            addr_b: {
                "activated": False, "bond_posted": False, "escrow": 0.0,
                "work_blocks": 0, "qualified_height": None, "activated_height": None,
            },
        }
        payouts, _claims = compute_activation_payouts(8.0, systems, activation, addr_a, 4.57)
        self.assertAlmostEqual(payouts["producer"][addr_a], 7.84 * 0.49)
        # Folded v018: no dividend slice; both systems earn work pro-rata.
        self.assertEqual(payouts["dividend"], {})
        self.assertIn(addr_a, payouts["work"])
        self.assertIn(addr_b, payouts["work"])


class TestChainActivation(unittest.TestCase):
    def _miner_chain(self, config):
        miner = activated_system("test-miner")
        chain = ChainState([miner], activation_config=config)
        return chain, miner["address"]

    def test_bond_escrow_fill_and_overflow(self):
        config = small_config(bond=5.0)
        chain, miner_addr = self._miner_chain(config)
        _priv, _pub, addr_a = wallet("test-a")
        reg = registration_for(element("elem-a"), addr_a)
        mine_n(chain, miner_addr, 1, txs_by_height={1: [reg]})
        record = chain.activation[addr_a]
        self.assertFalse(record["activated"])
        self.assertFalse(record["bond_posted"])
        self.assertAlmostEqual(record["escrow"], 1.9992, places=4)
        self.assertEqual(record["work_blocks"], 1)
        self.assertAlmostEqual(chain.balances.get(addr_a, 0.0), 0.0)
        mine_n(chain, miner_addr, 2)
        record = chain.activation[addr_a]
        self.assertAlmostEqual(record["escrow"], 5.0)
        self.assertTrue(record["bond_posted"])
        self.assertAlmostEqual(chain.balances.get(addr_a, 0.0), 0.9976, places=3)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_work_accumulation_and_activation_after_bond_and_work(self):
        config = small_config(bond=5.0)
        chain, miner_addr = self._miner_chain(config)
        _priv, _pub, addr_a = wallet("test-a")
        reg = registration_for(element("elem-a"), addr_a)
        mine_n(chain, miner_addr, 1, txs_by_height={1: [reg]})
        mine_n(chain, miner_addr, 8)
        record = chain.activation[addr_a]
        self.assertEqual(record["work_blocks"], 9)
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])
        mine_n(chain, miner_addr, 1)
        record = chain.activation[addr_a]
        self.assertEqual(record["work_blocks"], 10)
        self.assertEqual(record["qualified_height"], 10)
        self.assertFalse(record["activated"])
        mine_n(chain, miner_addr, 1)
        record = chain.activation[addr_a]
        self.assertTrue(record["activated"])
        self.assertEqual(record["activated_height"], 11)
        # Folded v018: no dividend; activated system earns work pay.
        self.assertEqual(chain.blocks[chain.tip_hash]["payouts"]["dividend"], {})
        self.assertIn(addr_a, chain.blocks[chain.tip_hash]["payouts"]["work"])
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_bond_without_work_does_not_activate(self):
        config = small_config(bond=1.0)
        chain, miner_addr = self._miner_chain(config)
        _priv, _pub, addr_a = wallet("test-a")
        reg = registration_for(element("elem-a"), addr_a)
        mine_n(chain, miner_addr, 1, txs_by_height={1: [reg]})
        record = chain.activation[addr_a]
        self.assertTrue(record["bond_posted"])
        self.assertEqual(record["work_blocks"], 1)
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])

    def test_pre_activation_producer_mines_without_producer_pay(self):
        config = small_config(bond=5.0)
        chain = ChainState([], activation_config=config)
        _priv, _pub, addr_a = wallet("test-a")
        reg = registration_for(element("elem-a"), addr_a)
        mine_n(chain, addr_a, 1, txs_by_height={1: [reg]})
        block = chain.blocks[chain.tip_hash]
        self.assertEqual(block["payouts"]["producer"], {})
        self.assertEqual(block["payouts"]["dividend"], {})
        self.assertAlmostEqual(block["payouts"]["work"][addr_a], 7.84)
        record = chain.activation[addr_a]
        self.assertAlmostEqual(record["escrow"], 5.0)
        self.assertAlmostEqual(chain.balances.get(addr_a, 0.0), 2.84)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_pre_activation_earns_work_not_dividend(self):
        config = small_config(bond=5.0)
        chain, miner_addr = self._miner_chain(config)
        _priv, _pub, addr_a = wallet("test-a")
        reg = registration_for(element("elem-a"), addr_a)
        mine_n(chain, miner_addr, 1, txs_by_height={1: [reg]})
        block = chain.blocks[chain.tip_hash]
        self.assertIn(addr_a, block["payouts"]["work"])
        self.assertNotIn(addr_a, block["payouts"]["dividend"])
        # Folded v018: dividend slice removed for all systems.
        self.assertEqual(block["payouts"]["dividend"], {})

    def test_non_attested_qualifies_and_activates(self):
        # v024: explicit waiting entry, no attested status. Work
        # counts, bond escrows, qualification and activation follow
        # the same timing as an attested entry.
        config = small_config(bond=5.0)
        miner = activated_system("test-miner")
        _priv, _pub, addr_l = wallet("test-legacy")
        legacy = {
            "address": addr_l, "device_th": 1.2, "attested": False,
            "delegated": False, "activated": False,
        }
        chain = ChainState([miner, legacy], activation_config=config)
        mine_n(chain, miner["address"], 15)
        record = chain.activation[addr_l]
        self.assertTrue(record["activated"])
        self.assertEqual(record["qualified_height"], 10)
        self.assertEqual(record["activated_height"], 11)
        self.assertAlmostEqual(record["escrow"], 5.0)
        self.assertGreater(chain.balances.get(addr_l, 0.0), 0.0)

    def test_genesis_activated_earns_producer_and_dividend(self):
        config = small_config(bond=5.0)
        chain, miner_addr = self._miner_chain(config)
        mine_n(chain, miner_addr, 1)
        block = chain.blocks[chain.tip_hash]
        self.assertIn(miner_addr, block["payouts"]["producer"])
        self.assertIn(miner_addr, block["payouts"]["work"])
        self.assertEqual(block["payouts"]["dividend"], {})


class TestQueueChain(unittest.TestCase):
    def test_queue_cap_binds_at_boundaries(self):
        config = small_config(bond=1.0, threshold=10)
        genesis = [activated_system("queue-g%d" % i) for i in range(10)]
        miner_addr = genesis[0]["address"]
        chain = ChainState(genesis, activation_config=config)
        regs = []
        new_addrs = []
        for i in range(5):
            _priv, _pub, addr = wallet("queue-q%d" % i)
            new_addrs.append(addr)
            regs.append(registration_for(element("queue-elem-%d" % i), addr))
        mine_n(chain, miner_addr, 1, txs_by_height={1: regs})
        mine_n(chain, miner_addr, 9)
        for addr in new_addrs:
            record = chain.activation[addr]
            self.assertEqual(record["qualified_height"], 10)
            self.assertFalse(record["activated"])
        mine_n(chain, miner_addr, 1)
        activated = [a for a in new_addrs if chain.activation[a]["activated"]]
        self.assertEqual(len(activated), 1)
        self.assertEqual(activated[0], new_addrs[0])
        self.assertEqual(chain.activation[new_addrs[0]]["activated_height"], 11)
        mine_n(chain, miner_addr, 4)
        activated = [a for a in new_addrs if chain.activation[a]["activated"]]
        self.assertEqual(len(activated), 1)
        mine_n(chain, miner_addr, 1)
        activated = [a for a in new_addrs if chain.activation[a]["activated"]]
        self.assertEqual(len(activated), 2)
        self.assertEqual(chain.activation[new_addrs[1]]["activated_height"], 16)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_queue_off_activates_mid_window(self):
        config = small_config(bond=1.0, threshold=1000)
        miner = activated_system("test-miner")
        chain = ChainState([miner], activation_config=config)
        miner_addr = miner["address"]
        _priv, _pub, addr_a = wallet("test-a")
        reg = registration_for(element("elem-a"), addr_a)
        mine_n(chain, miner_addr, 2)
        mine_n(chain, miner_addr, 1, txs_by_height={3: [reg]})
        mine_n(chain, miner_addr, 9)
        record = chain.activation[addr_a]
        self.assertEqual(record["work_blocks"], 10)
        self.assertEqual(record["qualified_height"], 12)
        self.assertFalse(record["activated"])
        mine_n(chain, miner_addr, 1)
        record = chain.activation[addr_a]
        self.assertTrue(record["activated"])
        self.assertEqual(record["activated_height"], 13)


class TestRealThreshold(unittest.TestCase):
    def test_two_windows_require_80_blocks(self):
        config = default_config()
        miner = activated_system("test-miner")
        chain = ChainState([miner], activation_config=config)
        miner_addr = miner["address"]
        _priv, _pub, addr_a = wallet("test-a")
        reg = registration_for(element("elem-a"), addr_a)
        mine_n(chain, miner_addr, 1, txs_by_height={1: [reg]})
        mine_n(chain, miner_addr, 78)
        record = chain.activation[addr_a]
        self.assertEqual(record["work_blocks"], 79)
        self.assertIsNone(record["qualified_height"])
        self.assertFalse(record["activated"])
        mine_n(chain, miner_addr, 1)
        record = chain.activation[addr_a]
        self.assertEqual(record["work_blocks"], 80)
        self.assertEqual(record["qualified_height"], 80)
        self.assertFalse(record["activated"])
        mine_n(chain, miner_addr, 1)
        record = chain.activation[addr_a]
        self.assertTrue(record["activated"])
        self.assertEqual(record["activated_height"], 81)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)


class TestActivationPersistence(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "state.json")
        self.config = small_config(bond=1.0, threshold=1000)

    def tearDown(self):
        self.dir.cleanup()

    def _make_node(self, addr_a, priv_a, pub_a, node_id):
        hub = LocalHub()
        node = Node(
            LocalTransport("local://x", hub),
            node_id=node_id,
            systems=[],
            system_id=addr_a,
            wallet_priv=priv_a,
            wallet_pub=pub_a,
            services=["relay", "mine"],
            log=lambda msg: None,
            activation_config=self.config,
        )
        node.start()
        return node

    def test_activation_state_survives_restart(self):
        priv_a, pub_a, addr_a = wallet("test-a")
        elem = SoftwareElement.from_seed("persist-act-elem")
        node = self._make_node(addr_a, priv_a, pub_a, "node-x")
        reg = registration_for(elem, addr_a)
        ok, reason = node.submit_registration(reg)
        self.assertTrue(ok, reason)
        for _ in range(5):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
        record = node.chain.activation[addr_a]
        self.assertFalse(record["activated"])
        self.assertEqual(record["work_blocks"], 5)
        self.assertAlmostEqual(record["escrow"], 1.0)
        self.assertTrue(record["bond_posted"])
        self.assertIsNone(record["qualified_height"])
        ok, _warned, _message = save_state(
            self.path, node, priv_a.hex(), pub_a, elem.secret_hex(),
            False, sleep=lambda _s: None,
        )
        self.assertTrue(ok)
        with open(self.path) as fh:
            stored = json.load(fh)
        self.assertTrue(stored.get("activation_enabled"))
        data, warning = load_state(self.path)
        self.assertIsNone(warning)
        node2 = self._make_node(addr_a, priv_a, pub_a, "node-y")
        self.assertIsNone(apply_state(node2, data))
        self.assertEqual(node2.chain.height, node.chain.height)
        self.assertEqual(node2.chain.tip_hash, node.chain.tip_hash)
        self.assertEqual(node2.chain.balances, node.chain.balances)
        record2 = node2.chain.activation[addr_a]
        self.assertEqual(record2["work_blocks"], 5)
        self.assertAlmostEqual(record2["escrow"], 1.0)
        self.assertTrue(record2["bond_posted"])
        self.assertFalse(record2["activated"])
        self.assertIsNone(record2["qualified_height"])
        for _ in range(6):
            block, reason = node2.mine_block()
            self.assertIsNotNone(block, reason)
        record2 = node2.chain.activation[addr_a]
        self.assertTrue(record2["activated"])
        self.assertEqual(record2["activated_height"], 11)
        ok, _held = node2.chain.check_conservation()
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
