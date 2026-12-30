"""Header validation and difficulty adjustment tests (v029).

Simulation only. Difficulty parameters stand as proposals under
the founder trust instruction, veto stands: retarget interval,
step bound, median window, future limit, bits bounds. Target
spacing follows the spec at 600 seconds. Compressed simulations
shrink the interval and initial bits so retargets land inside a
test run; separate math simulations run the default interval and
spacing against Gamma-scale and 10,000-system hashrate.

Baseline holes proven before the fix: protocol version unchecked,
extra and oversized header fields accepted, malformed peer
headers and payloads raising exceptions inside node dispatch, a
forged height-0 block adopting as tip, future-dated blocks
forcing descendant timestamps forward under the after-parent
rule, and constant work per block regardless of difficulty.
"""

import os
import tempfile
import time
import unittest

from tests.helpers import make_systems, make_three_systems, mine_block_on
from mutu_p2p.block import (
    GENESIS_BLOCK,
    GENESIS_HASH,
    block_hash,
    build_block,
    hash_header,
    header_meets_target,
    mine_header,
)
from mutu_p2p.chain import ChainState
from mutu_p2p.difficulty import (
    DifficultyConfig,
    median_time_past,
    required_bits,
)
from mutu_p2p.node import Node
from mutu_p2p.params import GENESIS_TIMESTAMP, cap_of_height, subsidy_of_height
from mutu_p2p.persist import apply_state, load_state, node_state_to_dict, save_state
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.validation import compute_payouts, validate_header

GAMMA_TH = 1.1e12  # one Gamma-scale miner, hashes per second


def sim_config(**overrides):
    params = dict(enabled=True, initial_bits=4, interval=20, spacing_sec=600)
    params.update(overrides)
    return DifficultyConfig(**params)


class ChainBuilder:
    """Builds valid difficulty-mode blocks on a tracked ancestor list."""

    def __init__(self, systems, config, prefix=()):
        self.systems = systems
        self.config = config
        self.blocks = [GENESIS_BLOCK] + list(prefix)

    @property
    def tip(self):
        return self.blocks[-1]

    @property
    def height(self):
        return self.tip["header"]["height"]

    def ancestors(self):
        return [block["header"] for block in self.blocks]

    def required(self):
        return required_bits(self.ancestors(), self.config)

    def build(self, producer, timestamp, bits=None, mine_bits=None):
        height = self.height + 1
        payouts, claims = compute_payouts(
            subsidy_of_height(height), self.systems, producer,
            cap_of_height(height),
        )
        if bits is None:
            bits = self.required()
        block = build_block(
            self.tip, [], payouts, claims, producer, timestamp, bits=bits
        )
        block["header"] = mine_header(
            block["header"], target_bits=bits if mine_bits is None else mine_bits
        )
        return block

    def append(self, producer, timestamp):
        block = self.build(producer, timestamp)
        self.blocks.append(block)
        return block

    def append_n(self, producer, count, start_ts, spacing):
        blocks = []
        ts = start_ts
        for _ in range(count):
            ts += spacing
            blocks.append(self.append(producer, ts))
        return blocks

    def fork(self):
        return ChainBuilder(self.systems, self.config, prefix=self.blocks[1:])


def feed(chain, blocks):
    return [chain.add_block(block) for block in blocks]


class DifficultyCase(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]
        self.addr_b = self.systems[1]["address"]
        self.config = sim_config()
        self.chain = ChainState(self.systems, difficulty_config=self.config)
        self.builder = ChainBuilder(self.systems, self.config)
        self.t0 = GENESIS_TIMESTAMP


class TestRetargetMath(unittest.TestCase):
    def ancestors(self, count, spacing, bits=10, start=GENESIS_TIMESTAMP):
        headers = [{"timestamp": start}]
        for i in range(1, count):
            headers.append({"timestamp": start + i * spacing, "bits": bits})
        return headers

    def test_exact_spacing_holds_bits(self):
        config = DifficultyConfig(enabled=True, initial_bits=10)
        headers = self.ancestors(100, 600)
        self.assertEqual(required_bits(headers, config), 10)

    def test_fast_and_slow_steps(self):
        config = DifficultyConfig(enabled=True, initial_bits=10)
        self.assertEqual(required_bits(self.ancestors(100, 300), config), 11)
        self.assertEqual(required_bits(self.ancestors(100, 1200), config), 9)

    def test_step_bounded_at_factor_four(self):
        config = DifficultyConfig(enabled=True, initial_bits=10)
        self.assertEqual(required_bits(self.ancestors(100, 1), config), 12)
        self.assertEqual(required_bits(self.ancestors(100, 100000), config), 8)

    def test_bits_floor_and_ceiling(self):
        config = DifficultyConfig(
            enabled=True, initial_bits=2, min_bits=1, max_bits=3
        )
        self.assertEqual(
            required_bits(self.ancestors(100, 100000, bits=2), config), 1
        )
        self.assertEqual(
            required_bits(self.ancestors(100, 1, bits=2), config), 3
        )

    def test_bits_constant_inside_interval(self):
        config = DifficultyConfig(enabled=True, initial_bits=10)
        for count in (1, 2, 50, 99, 101, 150, 199):
            headers = self.ancestors(count, 1)
            self.assertEqual(required_bits(headers, config), 10, count)

    def test_config_roundtrip_and_validation(self):
        config = DifficultyConfig(enabled=True, initial_bits=44)
        clone = DifficultyConfig.from_dict(config.to_dict())
        self.assertEqual(clone.to_dict(), config.to_dict())
        self.assertIsNone(DifficultyConfig.from_dict({"enabled": True}))
        self.assertIsNone(DifficultyConfig.from_dict("junk"))
        with self.assertRaises(ValueError):
            DifficultyConfig(enabled=True, interval=11, median_window=11)


class TestHashrateSimulation(unittest.TestCase):
    """Expected-value block production: interval = 2**bits / hashrate."""

    def simulate(self, config, hashrate_at, blocks):
        headers = [{"timestamp": float(GENESIS_TIMESTAMP)}]
        bits = config.initial_bits
        spacings = []
        for height in range(1, blocks + 1):
            bits = required_bits(headers, config)
            spacing = (1 << bits) / hashrate_at(height)
            spacings.append(spacing)
            headers.append(
                {"timestamp": headers[-1]["timestamp"] + spacing, "bits": bits}
            )
        return bits, spacings, headers

    def test_single_gamma_converges_from_minimum(self):
        # Spec shape: difficulty starts at a minimum, one small rig
        # carries the chain, spacing converges to 10 minutes.
        config = DifficultyConfig(enabled=True, initial_bits=44)
        bits, spacings, _headers = self.simulate(
            config, lambda height: GAMMA_TH, 400
        )
        self.assertEqual(bits, 49)
        self.assertGreater(spacings[-1], 400)
        self.assertLess(spacings[-1], 900)

    def test_shock_up_to_10000_systems_converges(self):
        config = DifficultyConfig(enabled=True, initial_bits=49)

        def hashrate(height):
            return GAMMA_TH if height <= 200 else GAMMA_TH * 10000

        bits, spacings, _headers = self.simulate(config, hashrate, 1200)
        self.assertIn(bits, (62, 63))
        self.assertGreater(spacings[-1], 400)
        self.assertLess(spacings[-1], 900)

    def test_shock_down_64x_converges(self):
        config = DifficultyConfig(enabled=True, initial_bits=49)

        def hashrate(height):
            return GAMMA_TH * 64 if height <= 200 else GAMMA_TH

        bits, spacings, _headers = self.simulate(config, hashrate, 800)
        self.assertIn(bits, (48, 49, 50))
        self.assertGreater(spacings[-1], 300)
        self.assertLess(spacings[-1], 1200)

    def test_extreme_collapse_stalls_interval_honest_limit(self):
        # A 10,000x collapse stretches the closing interval for
        # years of wall-clock time before a downward retarget can
        # land. No emergency drop exists; the trade-off stands as
        # a founder decision, recorded in the README.
        config = DifficultyConfig(enabled=True, initial_bits=62)
        _bits, spacings, _headers = self.simulate(
            config, lambda height: GAMMA_TH, 100
        )
        self.assertGreater(sum(spacings) / (365.25 * 86400), 10)

    def test_miners_joining_and_leaving_tracked(self):
        config = DifficultyConfig(enabled=True, initial_bits=49)

        def hashrate(height):
            wave = (height // 100) % 2
            return GAMMA_TH * (4 if wave else 1)

        bits, spacings, _headers = self.simulate(config, hashrate, 1000)
        for spacing in spacings[300:]:
            self.assertGreater(spacing, 100)
            self.assertLess(spacing, 2400)


class TestTimestampManipulation(unittest.TestCase):
    def window(self, mutate):
        config = DifficultyConfig(enabled=True, initial_bits=10)
        headers = [{"timestamp": GENESIS_TIMESTAMP}]
        for i in range(1, 100):
            headers.append(
                {"timestamp": GENESIS_TIMESTAMP + i * 600, "bits": 10}
            )
        mutate(headers)
        return required_bits(headers, config)

    def test_single_boundary_future_block_cannot_move_retarget(self):
        honest = self.window(lambda headers: None)
        stuffed = self.window(
            lambda headers: headers[-1].update(
                timestamp=headers[-1]["timestamp"] + 7200
            )
        )
        self.assertEqual(stuffed, honest)

    def test_minority_backdating_cannot_ease_difficulty(self):
        honest = self.window(lambda headers: None)

        def backdate_five(headers):
            base = headers[-12]["timestamp"]
            for offset, header in enumerate(headers[-5:]):
                header["timestamp"] = base + offset + 1

        self.assertEqual(self.window(backdate_five), honest)

    def test_majority_endpoint_backdating_bounded(self):
        # Backdating the full end window to just after the prior
        # header removes at most one median window of span from a
        # 100-block interval, far short of the 2.83x span inflation
        # a 2-bit easing requires. Sustained majority lying across
        # a whole interval stays bounded by the step clamp, proven
        # in the retarget math tests.
        def backdate_eleven(headers):
            base = headers[-12]["timestamp"]
            for offset, header in enumerate(headers[-11:]):
                header["timestamp"] = base + offset + 1

        eased = self.window(backdate_eleven)
        self.assertGreaterEqual(eased, 8)  # at most 2 bits easier
        self.assertLessEqual(eased, 10)

    def test_start_window_future_stuffing_blunted(self):
        honest = self.window(lambda headers: None)

        def stuff_start(headers):
            for header in headers[1:6]:
                header["timestamp"] += 7200

        self.assertEqual(self.window(stuff_start), honest)


class TestHeaderValidation(DifficultyCase):
    def test_valid_difficulty_chain_accepted(self):
        blocks = self.builder.append_n(self.addr_a, 25, self.t0, 600)
        for status, reason in feed(self.chain, blocks):
            self.assertEqual(status, "accepted", reason)
        self.assertEqual(self.chain.height, 25)
        self.assertTrue(all("bits" in b["header"] for b in blocks))

    def test_bits_too_low_and_too_high_rejected(self):
        low = self.builder.build(self.addr_a, self.t0 + 600, bits=3)
        self.assertEqual(self.chain.add_block(low)[0], "invalid")
        high = self.builder.build(self.addr_a, self.t0 + 600, bits=5)
        self.assertEqual(self.chain.add_block(high)[0], "invalid")
        exact = self.builder.build(self.addr_a, self.t0 + 600, bits=4)
        self.assertEqual(self.chain.add_block(exact)[0], "accepted")

    def test_insufficient_proof_of_work_rejected(self):
        block = self.builder.build(self.addr_a, self.t0 + 600)
        header = dict(block["header"])
        nonce = header["nonce"] + 1
        while True:
            header["nonce"] = nonce
            if not header_meets_target(header, header["bits"]):
                break
            nonce += 1
        block["header"] = header
        self.assertEqual(self.chain.add_block(block)[0], "invalid")
        self.assertEqual(self.chain.add_header(header)[0], "invalid")

    def test_broken_prev_hash_link_rejected(self):
        block = self.builder.build(self.addr_a, self.t0 + 600)
        header = dict(block["header"])
        header["prev_hash"] = "f" * 64
        header = mine_header(header, target_bits=header["bits"])
        # Unknown parent: orphan storage, never adoption.
        self.assertEqual(self.chain.add_header(header)[0], "orphan")
        self.assertEqual(self.chain.height, 0)
        # Direct validation against the real parent rejects.
        ok, _reason = validate_header(
            header, GENESIS_BLOCK["header"],
            ancestors=[GENESIS_BLOCK["header"]],
            difficulty_config=self.config,
        )
        self.assertFalse(ok)
        # Height skipping over a known parent rejects outright.
        skip = dict(block["header"])
        skip["height"] = 5
        skip = mine_header(skip, target_bits=skip["bits"])
        self.assertEqual(self.chain.add_header(skip)[0], "invalid")

    def test_retarget_boundary_bits_enforced(self):
        blocks = self.builder.append_n(self.addr_a, 19, self.t0, 60)
        for status, reason in feed(self.chain, blocks):
            self.assertEqual(status, "accepted", reason)
        self.assertEqual(self.builder.required(), 6)
        stale = self.builder.build(
            self.addr_a, self.t0 + 20 * 60, bits=4
        )
        self.assertEqual(self.chain.add_block(stale)[0], "invalid")
        boundary = self.builder.append(self.addr_a, self.t0 + 20 * 60)
        self.assertEqual(boundary["header"]["bits"], 6)
        self.assertEqual(self.chain.add_block(boundary)[0], "accepted")
        follow = self.builder.append(self.addr_a, self.t0 + 21 * 60)
        self.assertEqual(follow["header"]["bits"], 6)
        self.assertEqual(self.chain.add_block(follow)[0], "accepted")

    def test_median_time_past_rule(self):
        now = int(time.time())
        blocks = []
        for i in range(1, 12):
            blocks.append(
                self.builder.append(self.addr_a, now - 6600 + i * 600)
            )
        for status, reason in feed(self.chain, blocks):
            self.assertEqual(status, "accepted", reason)
        mtp = median_time_past(self.builder.ancestors(), self.config)
        at_median = self.builder.build(self.addr_a, mtp)
        self.assertEqual(self.chain.add_block(at_median)[0], "invalid")
        after_median = self.builder.build(self.addr_a, mtp + 1)
        self.assertEqual(self.chain.add_block(after_median)[0], "accepted")

    def test_future_limit_boundary(self):
        now = int(time.time())
        far = self.builder.build(self.addr_a, now + 7201)
        self.assertEqual(self.chain.add_block(far)[0], "invalid")
        edge = self.builder.build(self.addr_a, now + 7200)
        self.assertEqual(self.chain.add_block(edge)[0], "accepted")

    def test_future_poisoned_parent_does_not_force_descendants(self):
        now = int(time.time())
        blocks = []
        for i in range(1, 12):
            blocks.append(
                self.builder.append(self.addr_a, now - 6600 + i * 600)
            )
        poison = self.builder.append(self.addr_a, now + 7000)
        honest = self.builder.append(self.addr_a, now + 60)
        for status, reason in feed(self.chain, blocks + [poison, honest]):
            self.assertEqual(status, "accepted", reason)
        self.assertEqual(self.chain.height, 13)


class TestForkChoice(DifficultyCase):
    def build_forks(self):
        prefix = self.builder.append_n(self.addr_a, 20, self.t0, 600)
        fork_a = self.builder.fork()
        fork_b = self.builder.fork()
        # Long low-work fork: slow timestamps ease bits to the floor.
        a_blocks = fork_a.append_n(
            self.addr_a, 60, self.t0 + 20 * 600, 100000
        )
        # Short high-work fork: fast timestamps raise bits.
        b_blocks = fork_b.append_n(self.addr_b, 45, self.t0 + 20 * 600, 10)
        return prefix, a_blocks, b_blocks

    def test_low_work_longer_fork_loses(self):
        prefix, a_blocks, b_blocks = self.build_forks()
        feed(self.chain, prefix)
        feed(self.chain, a_blocks)
        self.assertEqual(self.chain.height, 80)
        self.assertEqual(self.chain.tip_hash, block_hash(a_blocks[-1]))
        feed(self.chain, b_blocks)
        self.assertLess(len(b_blocks), len(a_blocks))
        self.assertGreater(
            self.chain.block_work(block_hash(b_blocks[-1])),
            self.chain.block_work(block_hash(a_blocks[-1])),
        )
        self.assertEqual(self.chain.tip_hash, block_hash(b_blocks[-1]))
        self.assertEqual(self.chain.height, 65)
        ok, _held = self.chain.check_conservation()
        self.assertTrue(ok)

    def test_header_tip_follows_most_work(self):
        prefix, a_blocks, b_blocks = self.build_forks()
        feed(self.chain, prefix + a_blocks)
        for block in b_blocks:
            status, _reason = self.chain.add_header(block["header"])
            self.assertIn(status, ("new", "known"))
        tip, _work = self.chain.header_tip()
        self.assertEqual(tip, block_hash(b_blocks[-1]))

    def test_three_chains_reconverge_identical_state(self):
        prefix, a_blocks, b_blocks = self.build_forks()
        chains = [
            ChainState(self.systems, difficulty_config=self.config)
            for _ in range(3)
        ]
        feed(chains[0], prefix + a_blocks + b_blocks)
        feed(chains[1], prefix + b_blocks + a_blocks)
        # Third chain receives forks interleaved and reversed.
        feed(chains[2], prefix)
        for block in reversed(a_blocks + b_blocks):
            chains[2].add_block(block)
        tips = {chain.tip_hash for chain in chains}
        self.assertEqual(len(tips), 1)
        self.assertEqual(tips.pop(), block_hash(b_blocks[-1]))
        utxo_hashes = {chain.utxo_set.hash() for chain in chains}
        self.assertEqual(len(utxo_hashes), 1)
        balances = [chain.balances for chain in chains]
        self.assertEqual(balances[0], balances[1])
        self.assertEqual(balances[0], balances[2])
        for chain in chains:
            ok, _held = chain.check_conservation()
            self.assertTrue(ok)


class TestMalformedHeaders(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]
        self.chain = ChainState(self.systems)
        self.good = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)

    def variant(self, **changes):
        header = dict(self.good["header"])
        header.update(changes)
        return mine_header(header)

    def test_strict_structure_rejects(self):
        cases = [
            self.variant(version=999),
            self.variant(version="1"),
            self.variant(extra_field="x"),
            self.variant(bits=1),
            self.variant(producer="p" * 100000),
            self.variant(producer=""),
            self.variant(tx_root="not-hex"),
            self.variant(payout_root="Z" * 64),
            self.variant(timestamp=float(int(time.time())) + 0.5),
            self.variant(timestamp="soon"),
            self.variant(height=True),
            self.variant(height=-1),
        ]
        # Structure rejects before proof of work, so no mining here:
        # mining would overwrite the malformed nonce.
        bad_nonce = dict(self.good["header"], nonce="7")
        cases.append(bad_nonce)
        negative = dict(self.good["header"])
        now = int(time.time())
        for ts in range(now, now + 100000):
            negative["timestamp"] = ts
            negative["nonce"] = -5
            if header_meets_target(negative):
                break
        cases.append(negative)
        for header in cases:
            status, _reason = self.chain.add_header(header)
            self.assertEqual(status, "invalid", header)
        self.assertEqual(len(self.chain.orphan_headers), 0)
        self.assertEqual(self.chain.height, 0)

    def test_malformed_never_crashes(self):
        bad_values = [
            None, 7, "x", [1, 2], {}, {"height": 1},
            {"height": "1", "prev_hash": "0" * 64},
            {"height": 1, "prev_hash": [1]},
            {"height": True, "prev_hash": "0" * 64},
        ]
        for bad in bad_values:
            status, _reason = self.chain.add_header(bad)
            self.assertEqual(status, "invalid", bad)
            ok, _reason = validate_header(bad, GENESIS_BLOCK["header"])
            self.assertFalse(ok, bad)
        for bad_block in (None, [1], "x", {"header": "x"}, {"header": {}}):
            status, _reason = self.chain.add_block(bad_block)
            self.assertEqual(status, "invalid", bad_block)
        # Honest sync continues after the malformed flood.
        status, reason = self.chain.add_block(self.good)
        self.assertEqual(status, "accepted", reason)
        self.assertEqual(self.chain.height, 1)

    def test_forged_genesis_block_rejected(self):
        forged = {
            "header": dict(
                GENESIS_BLOCK["header"],
                prev_hash=GENESIS_HASH, producer=self.addr_a, nonce=7,
            ),
            "txs": [],
            "payouts": {"commons": 0.0, "producer": {}, "work": {}, "dividend": {}},
            "work_claims": {},
        }
        status, _reason = self.chain.add_block(forged)
        self.assertEqual(status, "invalid")
        self.assertEqual(self.chain.tip_hash, GENESIS_HASH)
        status, _reason = self.chain.add_block(GENESIS_BLOCK)
        self.assertEqual(status, "duplicate")

    def test_orphan_header_drains_on_parent_arrival(self):
        first = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        second = mine_block_on(first, self.systems, self.addr_a)
        self.assertEqual(self.chain.add_header(second["header"])[0], "orphan")
        self.assertEqual(self.chain.add_header(first["header"])[0], "new")
        tip, _work = self.chain.header_tip()
        self.assertEqual(tip, block_hash(second))
        self.assertEqual(len(self.chain.orphan_headers), 0)


class NodeCase(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_three_systems()
        self.hub = LocalHub()
        self.nodes = []
        self.config = sim_config()

    def tearDown(self):
        for node in self.nodes:
            node.stop()

    def make(self, label, index):
        seeds = ("test-a", "test-b", "test-c")
        node = Node(
            LocalTransport("local://%s" % label, self.hub),
            node_id="node-%s" % label,
            systems=self.systems,
            system_id=self.systems[index]["address"],
            wallet_priv=self.keys[seeds[index]][0],
            wallet_pub=self.keys[seeds[index]][1],
            services=["relay", "mine"],
            max_msg_per_sec=100000,
            log=lambda msg: None,
            difficulty_config=self.config,
        )
        node.start()
        self.nodes.append(node)
        return node


class TestNodeDifficulty(NodeCase):
    def test_node_mines_bits_headers_and_status_reports(self):
        node = self.make("a", 0)
        for _ in range(3):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
            self.assertEqual(block["header"]["bits"], 4)
        status = node.status()
        self.assertTrue(status["difficulty_enabled"])
        self.assertEqual(status["bits"], 4)
        self.assertEqual(status["height"], 3)

    def test_three_nodes_sync_difficulty_chain(self):
        node_a = self.make("a", 0)
        node_b = self.make("b", 1)
        node_c = self.make("c", 2)
        node_b.connect("local://a")
        node_c.connect("local://b")
        for _ in range(5):
            block, reason = node_a.mine_block()
            self.assertIsNotNone(block, reason)
        for node in (node_b, node_c):
            self.assertEqual(node.chain.height, 5)
            self.assertEqual(node.chain.tip_hash, node_a.chain.tip_hash)
            self.assertEqual(
                node.chain.utxo_set.hash(), node_a.chain.utxo_set.hash()
            )

    def test_malformed_peer_payloads_rejected_honest_sync_continues(self):
        node_a = self.make("a", 0)
        node_b = self.make("b", 1)
        node_b.connect("local://a")
        payloads = [
            ("block", {"block": [1]}),
            ("block", {"block": {"header": "x"}}),
            ("headers", {"headers": {"a": 1}}),
            ("headers", {"headers": "abc"}),
            ("headers", {"headers": ["x", None, 7]}),
            ("getheaders", {"from_height": 0, "max": "lots"}),
            ("getheaders", {"from_height": "x", "max": None}),
            ("getdata", {"hashes": {"a": 1}}),
            ("getdata", {"hashes": [1, None, "f" * 64]}),
        ]
        for index, (msg_type, payload) in enumerate(payloads):
            node_b.handle_message("fake-%d" % index, msg_type, payload)
        self.assertEqual(node_b.chain.height, 0)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_b.chain.height, 1)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)

    def test_bad_headers_from_peer_ban_and_honest_chain_wins(self):
        node_a = self.make("a", 0)
        node_b = self.make("b", 1)
        node_b.connect("local://a")
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        bad = dict(block["header"])
        bad["bits"] = 1
        bad = mine_header(bad, target_bits=1)
        node_b.handle_message("fake", "headers", {"headers": [bad]})
        self.assertEqual(node_b.chain.height, 1)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        self.assertEqual(node_b.chain.height, 2)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)


class TestPersistDifficulty(NodeCase):
    def test_config_persists_and_fake_header_drops_on_load(self):
        node = self.make("a", 0)
        for _ in range(3):
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
        stored = node_state_to_dict(
            node, self.keys["test-a"][0].hex(), self.keys["test-a"][1], None
        )
        clone = DifficultyConfig.from_dict(stored["difficulty_config"])
        self.assertEqual(clone.to_dict(), self.config.to_dict())
        # Tamper: forged high-bits header entry in the state file.
        fake = dict(node.chain.blocks[node.chain.tip_hash]["header"])
        fake["height"] = 99
        fake["bits"] = 200
        fake["prev_hash"] = node.chain.tip_hash
        stored["headers"][hash_header(fake)] = fake
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            save_state(
                path, node, self.keys["test-a"][0].hex(),
                self.keys["test-a"][1], None, False, sleep=lambda s: None,
            )
            # Write the tampered dict over the saved state.
            import json
            with open(path, "w") as handle:
                json.dump(stored, handle)
            data, warning = load_state(path)
            self.assertIsNone(warning)
            node2 = self.make("b", 1)
            self.assertIsNone(apply_state(node2, data))
            self.assertEqual(node2.chain.height, 3)
            self.assertEqual(node2.chain.tip_hash, node.chain.tip_hash)
            tip, _work = node2.chain.header_tip()
            self.assertEqual(tip, node.chain.tip_hash)
            self.assertNotIn(hash_header(fake), node2.chain.headers)


if __name__ == "__main__":
    unittest.main()
