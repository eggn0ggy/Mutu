"""Launch decisions 1, 2, 3, 4, 6, 7, 8 (v034).

Decision 1: difficulty adjustment on by default. ChainState and
Node without a difficulty config run the default enabled config
at prototype initial bits. Explicit disabled config stays legacy
fixed-difficulty mode. Stored state never flips mode silently:
stored enabled resumes, stored disabled resumes only under the
explicit legacy flag, fresh start ignores stored mode.

Decision 2: no emergency difficulty drop. A long timestamp gap
inside an interval changes nothing, and a slow interval moves
bits by the bounded retarget step only.

Decision 3: registration cap of 20 per block, consensus rule in
registration resolution, template packing takes at most 20 and
leaves the rest pooled.

Decision 8: 10 TH-days minimum credited work for activation
qualification, beside bond and work blocks. One window counts
28 days, so the default 80-block requirement spans 56 days at
0.7 days per block.

Decision 6: commons stays locked. Commons outputs reject every
spend, for activated, waiting, and exited systems alike, and
commons proposal evaluation carries zero consensus effect.

Decision 7: exit with notice, bond back, cooldown. Exit notice
in block H takes effect at H plus two windows, bond escrow
releases to spendable balance at effect, earnings forfeit is
zero, queue place drops at notice, cooldown runs two windows
past effect, and rejoin restarts the full path: fresh bond,
full credited-work wait including the TH-days bar, queue entry
at the back. Test chains use five-block windows, so notice
span and cooldown each span ten blocks.
"""

import time
import unittest

from tests.helpers import make_systems, mine_block_on
from mutu_p2p.activation import (
    ActivationConfig,
    new_pre_activation_record,
    process_queue,
    record_from_entry,
    update_after_block,
)
from mutu_p2p.block import GENESIS_BLOCK, build_block, mine_header
from mutu_p2p.chain import ChainState
from mutu_p2p.daa import TEST_ROOTS, is_registration
from mutu_p2p.difficulty import DifficultyConfig, required_bits
from mutu_p2p.guided_join import plain_status, status_lines
from mutu_p2p.node import Node
from mutu_p2p.params import (
    GENESIS_TIMESTAMP,
    TARGET_BITS,
    cap_of_height,
    subsidy_of_height,
)
from mutu_p2p.registration import build_software_registration
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.validation import (
    compute_payouts,
    header_structure_ok,
    resolve_registrations,
    validate_block,
)


def software_registrations(count, prefix="v034-reg"):
    regs = []
    for index in range(count):
        priv, pub, _addr = keypair_from_seed("%s-%d" % (prefix, index))
        regs.append(build_software_registration(priv, pub, 1.2))
    return regs


def make_node(systems, keys, **kwargs):
    hub = LocalHub()
    node = Node(
        LocalTransport("local://v034", hub),
        node_id="node-v034",
        systems=systems,
        system_id=systems[0]["address"],
        wallet_priv=keys["test-a"][0],
        wallet_pub=keys["test-a"][1],
        services=["relay", "mine"],
        log=lambda msg: None,
        **kwargs,
    )
    node.start()
    return node


class TestDifficultyDefaultOnV034(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]

    def test_config_enabled_by_default_at_prototype_bits(self):
        config = DifficultyConfig()
        self.assertTrue(config.enabled)
        self.assertEqual(config.initial_bits, TARGET_BITS)
        self.assertEqual(config.interval, 100)

    def test_launch_initial_bits_provisional_constant(self):
        from mutu_p2p.params import LAUNCH_INITIAL_BITS_PROVISIONAL

        # Provisional simulation value for one Gamma-scale miner.
        # Prototype initial bits stay at TARGET_BITS until real
        # hardware calibration.
        self.assertEqual(LAUNCH_INITIAL_BITS_PROVISIONAL, 49)
        self.assertEqual(TARGET_BITS, 8)

    def test_chain_default_difficulty_on_and_mines(self):
        chain = ChainState(self.systems)
        self.assertTrue(chain.difficulty_on)
        self.assertIsNotNone(chain.difficulty_config)
        self.assertTrue(chain.difficulty_config.enabled)
        self.assertEqual(chain.difficulty_config.initial_bits, TARGET_BITS)
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        self.assertEqual(block["header"]["bits"], TARGET_BITS)
        status, reason = chain.add_block(block)
        self.assertEqual(status, "accepted", reason)
        info = chain.tip_info()
        self.assertTrue(info["difficulty_enabled"])
        self.assertEqual(info["bits"], TARGET_BITS)

    def test_node_default_difficulty_on_template_and_mine(self):
        node = make_node(self.systems, self.keys)
        try:
            self.assertTrue(node.difficulty_on)
            self.assertTrue(node.chain.difficulty_on)
            template, reason = node.build_block_template()
            self.assertIsNotNone(template, reason)
            self.assertEqual(template["header"]["bits"], TARGET_BITS)
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
            self.assertEqual(block["header"]["bits"], TARGET_BITS)
            status = node.status()
            self.assertTrue(status["difficulty_enabled"])
            self.assertEqual(status["bits"], TARGET_BITS)
        finally:
            node.stop()

    def test_explicit_disabled_config_stays_legacy(self):
        legacy = DifficultyConfig(enabled=False)
        chain = ChainState(self.systems, difficulty_config=legacy)
        self.assertFalse(chain.difficulty_on)
        payouts, claims = compute_payouts(
            subsidy_of_height(1), self.systems, self.addr_a, cap_of_height(1)
        )
        block = build_block(
            GENESIS_BLOCK, [], payouts, claims, self.addr_a,
            GENESIS_TIMESTAMP + 600, bits=None,
        )
        self.assertNotIn("bits", block["header"])
        block["header"] = mine_header(block["header"], TARGET_BITS)
        status, reason = chain.add_block(block)
        self.assertEqual(status, "accepted", reason)
        # A bits-carrying header rejects in legacy mode, so a bits
        # claim cannot inflate legacy work accounting.
        chain2 = ChainState(
            self.systems, difficulty_config=DifficultyConfig(enabled=False)
        )
        bits_block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        self.assertIn("bits", bits_block["header"])
        status, _reason = chain2.add_block(bits_block)
        self.assertEqual(status, "invalid")

    def test_build_block_default_bits_and_genesis_exempt(self):
        payouts, claims = compute_payouts(
            subsidy_of_height(1), self.systems, self.addr_a, cap_of_height(1)
        )
        block = build_block(
            GENESIS_BLOCK, [], payouts, claims, self.addr_a,
            GENESIS_TIMESTAMP + 600,
        )
        self.assertEqual(block["header"]["bits"], TARGET_BITS)
        self.assertNotIn("bits", GENESIS_BLOCK["header"])
        ok, _reason = header_structure_ok(GENESIS_BLOCK["header"])
        self.assertTrue(ok)
        ok, _reason = header_structure_ok(block["header"])
        self.assertTrue(ok)
        missing = dict(block["header"])
        del missing["bits"]
        ok, _reason = header_structure_ok(missing)
        self.assertFalse(ok)
        ok, _reason = header_structure_ok(missing, difficulty_enabled=False)
        self.assertTrue(ok)

    def test_validate_block_default_config(self):
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        ok, reason = validate_block(
            block, GENESIS_BLOCK, self.systems, {}, set()
        )
        self.assertTrue(ok, reason)

    def test_stored_config_roundtrip_preserves_mode(self):
        disabled = DifficultyConfig(enabled=False, initial_bits=9)
        clone = DifficultyConfig.from_dict(disabled.to_dict())
        self.assertFalse(clone.enabled)
        self.assertEqual(clone.initial_bits, 9)
        enabled = DifficultyConfig(enabled=True, initial_bits=12)
        clone = DifficultyConfig.from_dict(enabled.to_dict())
        self.assertTrue(clone.enabled)
        self.assertEqual(clone.initial_bits, 12)

    def test_stratum_and_axeos_templates_carry_bits(self):
        from mutu_p2p.axeos import AxeOSController
        from mutu_p2p.stratum import StratumController, header_meets_bits

        node = make_node(self.systems, self.keys)
        try:
            controller = StratumController(
                node, share_bits=4, block_bits=TARGET_BITS
            )
            job, reason = controller.build_job(self.addr_a)
            self.assertIsNotNone(job, reason)
            self.assertEqual(job["header"]["bits"], TARGET_BITS)
            self.assertEqual(
                job["template"]["header"]["bits"], TARGET_BITS
            )
            self.assertEqual(job["bits"], TARGET_BITS)
            params = controller.notify_params(job)
            self.assertEqual(params[-1], TARGET_BITS)
            from mutu_p2p.stratum_client import (
                ScriptedMiner,
                parse_notify,
            )

            parsed = parse_notify(params)
            self.assertEqual(parsed["bits"], TARGET_BITS)
            self.assertEqual(
                ScriptedMiner.header_for_job(parsed, 7)["bits"],
                TARGET_BITS,
            )
            axeos = AxeOSController(controller)
            axeos_job, reason = axeos.build_job(self.addr_a, "00000001")
            self.assertIsNotNone(axeos_job, reason)
            self.assertEqual(
                axeos_job["template"]["header"]["bits"], TARGET_BITS
            )
            # A stratum block at the block target validates under
            # default difficulty and adopts.
            job2, reason = controller.build_job(self.addr_a)
            self.assertIsNotNone(job2, reason)
            nonce = 0
            while True:
                header = dict(job2["header"], nonce=nonce)
                if header_meets_bits(header, TARGET_BITS):
                    break
                nonce += 1
            accepted, is_block, reason = controller.submit(
                self.addr_a, job2["job_id"], nonce
            )
            self.assertTrue(accepted, reason)
            self.assertTrue(is_block)
            self.assertEqual(node.chain.height, 1)
        finally:
            node.stop()


class TestStoredDifficultyModeV034(unittest.TestCase):
    def resolve(self, argv, state_data):
        import run_node

        args = run_node.build_parser().parse_args(argv)
        return run_node.resolve_difficulty_config(args, state_data)

    def test_parser_flags(self):
        import run_node

        args = run_node.build_parser().parse_args([])
        self.assertFalse(args.difficulty)
        self.assertFalse(args.legacy_fixed_difficulty)
        args = run_node.build_parser().parse_args(["--difficulty"])
        self.assertTrue(args.difficulty)
        args = run_node.build_parser().parse_args(
            ["--legacy-fixed-difficulty"]
        )
        self.assertTrue(args.legacy_fixed_difficulty)

    def test_fresh_and_no_state_defaults(self):
        config, error = self.resolve([], None)
        self.assertIsNone(error)
        self.assertTrue(config.enabled)
        self.assertEqual(config.initial_bits, TARGET_BITS)
        config, error = self.resolve(["--difficulty"], None)
        self.assertIsNone(error)
        self.assertTrue(config.enabled)
        config, error = self.resolve(["--legacy-fixed-difficulty"], None)
        self.assertIsNone(error)
        self.assertFalse(config.enabled)
        config, error = self.resolve(
            ["--difficulty", "--legacy-fixed-difficulty"], None
        )
        self.assertIsNone(config)
        self.assertTrue(error)

    def test_stored_enabled_resumes_and_legacy_flag_conflicts(self):
        stored = {
            "difficulty_config": DifficultyConfig(
                enabled=True, initial_bits=12
            ).to_dict()
        }
        config, error = self.resolve([], stored)
        self.assertIsNone(error)
        self.assertTrue(config.enabled)
        self.assertEqual(config.initial_bits, 12)
        config, error = self.resolve(["--difficulty"], stored)
        self.assertIsNone(error)
        self.assertEqual(config.initial_bits, 12)
        config, error = self.resolve(["--legacy-fixed-difficulty"], stored)
        self.assertIsNone(config)
        self.assertTrue(error)

    def test_stored_disabled_needs_explicit_legacy_flag(self):
        stored = {
            "difficulty_config": DifficultyConfig(enabled=False).to_dict()
        }
        config, error = self.resolve([], stored)
        self.assertIsNone(config)
        self.assertIn("--legacy-fixed-difficulty", error)
        config, error = self.resolve(["--difficulty"], stored)
        self.assertIsNone(config)
        self.assertTrue(error)
        config, error = self.resolve(["--legacy-fixed-difficulty"], stored)
        self.assertIsNone(error)
        self.assertFalse(config.enabled)
        # Fresh start ignores stored mode entirely.
        config, error = self.resolve(["--fresh"], stored)
        self.assertIsNone(error)
        self.assertTrue(config.enabled)

    def test_legacy_era_state_without_config(self):
        legacy_block = {
            "header": {"height": 1},
            "txs": [],
            "payouts": {},
            "work_claims": {},
        }
        stored = {
            "blocks": {
                "genesis-hash": GENESIS_BLOCK,
                "legacy-hash": legacy_block,
            }
        }
        config, error = self.resolve([], stored)
        self.assertIsNone(config)
        self.assertIn("--legacy-fixed-difficulty", error)
        config, error = self.resolve(["--legacy-fixed-difficulty"], stored)
        self.assertIsNone(error)
        self.assertFalse(config.enabled)
        # Genesis-only stored state carries no blocks to flip, so
        # default difficulty applies.
        genesis_only = {"blocks": {"genesis-hash": GENESIS_BLOCK}}
        config, error = self.resolve([], genesis_only)
        self.assertIsNone(error)
        self.assertTrue(config.enabled)


class TestNoEmergencyDropV034(unittest.TestCase):
    def test_long_gap_inside_interval_keeps_bits(self):
        config = DifficultyConfig()
        year = 365 * 86400
        headers = [{"timestamp": GENESIS_TIMESTAMP}]
        for index in range(1, 50):
            headers.append(
                {
                    "timestamp": GENESIS_TIMESTAMP + index * year,
                    "bits": TARGET_BITS,
                }
            )
        self.assertEqual(required_bits(headers, config), TARGET_BITS)

    def test_slow_interval_moves_only_bounded_step(self):
        config = DifficultyConfig(enabled=True, initial_bits=10)
        year = 365 * 86400
        headers = [{"timestamp": GENESIS_TIMESTAMP}]
        for index in range(1, 100):
            headers.append(
                {"timestamp": GENESIS_TIMESTAMP + index * year, "bits": 10}
            )
        # Retarget at height 100: bounded step only, never a drop
        # to the floor after a long gap.
        self.assertEqual(required_bits(headers, config), 8)

    def test_gap_block_validates_at_same_bits(self):
        systems, _keys = make_systems()
        addr_a = systems[0]["address"]
        chain = ChainState(systems)
        prev = GENESIS_BLOCK
        timestamps = [
            GENESIS_TIMESTAMP + 600,
            GENESIS_TIMESTAMP + 1200,
            int(time.time()),
            int(time.time()) + 600,
        ]
        for timestamp in timestamps:
            height = prev["header"]["height"] + 1
            payouts, claims = compute_payouts(
                subsidy_of_height(height), systems, addr_a,
                cap_of_height(height),
            )
            block = build_block(
                prev, [], payouts, claims, addr_a, timestamp
            )
            self.assertEqual(block["header"]["bits"], TARGET_BITS)
            block["header"] = mine_header(block["header"], TARGET_BITS)
            status, reason = chain.add_block(block)
            self.assertEqual(status, "accepted", reason)
            prev = block
        self.assertEqual(chain.height, 4)


class TestRegistrationCapV034(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]

    def test_cap_constant(self):
        from mutu_p2p.params import (
            MAX_REGISTRATIONS_IN_MEMPOOL,
            MAX_REGISTRATIONS_PER_BLOCK,
        )

        self.assertEqual(MAX_REGISTRATIONS_PER_BLOCK, 20)
        self.assertEqual(MAX_REGISTRATIONS_IN_MEMPOOL, 100)

    def test_resolve_twenty_ok_twenty_one_invalid(self):
        regs = software_registrations(21)
        registry, _nulls, ok, reason = resolve_registrations(
            self.systems, set(), set(), regs[:20], TEST_ROOTS
        )
        self.assertTrue(ok, reason)
        self.assertEqual(len(registry), len(self.systems) + 20)
        _registry, _nulls, ok, reason = resolve_registrations(
            self.systems, set(), set(), regs, TEST_ROOTS
        )
        self.assertFalse(ok)
        self.assertIn("registration", reason)
        self.assertIn("20", reason)

    def _block_with_regs(self, regs):
        effective = list(self.systems)
        for reg in regs:
            effective.append(
                {
                    "address": reg["payout_address"],
                    "device_th": reg["device_th"],
                    "attested": False,
                    "delegated": False,
                    "identity_pub": reg["identity_pub"],
                }
            )
        payouts, claims = compute_payouts(
            subsidy_of_height(1), effective, self.addr_a, cap_of_height(1)
        )
        block = build_block(
            GENESIS_BLOCK, list(regs), payouts, claims, self.addr_a,
            GENESIS_TIMESTAMP + 600,
        )
        block["header"] = mine_header(block["header"], TARGET_BITS)
        return block

    def test_block_twenty_registrations_accepted(self):
        chain = ChainState(self.systems)
        block = self._block_with_regs(software_registrations(20, "v034-ok"))
        status, reason = chain.add_block(block)
        self.assertEqual(status, "accepted", reason)
        self.assertEqual(len(chain.systems), len(self.systems) + 20)

    def test_block_twenty_one_registrations_invalid(self):
        chain = ChainState(self.systems)
        block = self._block_with_regs(
            software_registrations(21, "v034-flood")
        )
        status, reason = chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertIn("registration", reason)
        self.assertEqual(chain.height, 0)

    def test_template_packs_twenty_of_twenty_five_pooled(self):
        node = make_node(self.systems, self.keys)
        try:
            regs = software_registrations(25, "v034-pool")
            for reg in regs:
                ok, reason = node.mempool.add_registration(
                    reg, node.chain.systems, node.chain.seen_nullifiers,
                    node.chain.seen_txids, node.roots,
                )
                self.assertTrue(ok, reason)
            self.assertEqual(len(node.mempool), 25)
            taken = node.mempool.take_for_block(10000)
            taken_regs = [tx for tx in taken if is_registration(tx)]
            self.assertEqual(len(taken_regs), 20)
            template, reason = node.build_block_template()
            self.assertIsNotNone(template, reason)
            packed = [
                tx for tx in template["txs"] if is_registration(tx)
            ]
            self.assertEqual(len(packed), 20)
            # Unpacked registrations stay pooled, never dropped.
            self.assertEqual(len(node.mempool), 25)
            block, reason = node.mine_block()
            self.assertIsNotNone(block, reason)
            self.assertEqual(
                len([tx for tx in block["txs"] if is_registration(tx)]), 20
            )
            self.assertEqual(len(node.mempool), 5)
        finally:
            node.stop()


class TestThDaysV034(unittest.TestCase):
    def setUp(self):
        _priv, _pub, self.addr = keypair_from_seed("v034-th")
        self.entry = {
            "address": self.addr,
            "device_th": 1.2,
            "attested": False,
            "delegated": False,
        }
        self.config = ActivationConfig(enabled=True)

    def run_blocks(self, claim, count, config=None, record=None):
        config = config or self.config
        if record is None:
            record = new_pre_activation_record()
            record["escrow"] = config.bond_amount
            record["bond_posted"] = True
        activation = {self.addr: record}
        for height in range(1, count + 1):
            activation = update_after_block(
                activation, [self.entry], {self.addr: claim}, {},
                height, config,
            )
        return activation[self.addr]

    def test_config_defaults(self):
        self.assertEqual(self.config.min_th_days, 10.0)
        self.assertEqual(self.config.window_days, 28.0)
        self.assertEqual(self.config.window_blocks, 40)
        self.assertEqual(self.config.work_blocks_required, 80)

    def test_gamma_claim_qualifies_at_eighty_blocks(self):
        record = self.run_blocks(1.2, 80)
        self.assertEqual(record["work_blocks"], 80)
        self.assertAlmostEqual(record["th_days"], 67.2, places=9)
        self.assertEqual(record["qualified_height"], 80)

    def test_trickle_claim_does_not_qualify_at_eighty_blocks(self):
        record = self.run_blocks(0.1, 80)
        self.assertEqual(record["work_blocks"], 80)
        self.assertTrue(record["bond_posted"])
        self.assertAlmostEqual(record["th_days"], 5.6, places=9)
        self.assertIsNone(record["qualified_height"])
        # Continued credited work crosses the bar later: the rule
        # prices total credited work, never bans a small system.
        record = self.run_blocks(0.1, 63, record=record)
        self.assertAlmostEqual(record["th_days"], 10.01, places=9)
        self.assertIsNotNone(record["qualified_height"])

    def test_exact_boundary_and_just_below(self):
        boundary_claim = 10.0 / (80 * 0.7)
        record = self.run_blocks(boundary_claim, 80)
        self.assertAlmostEqual(record["th_days"], 10.0, places=9)
        self.assertEqual(record["qualified_height"], 80)
        below = self.run_blocks(boundary_claim * 0.999, 80)
        self.assertLess(below["th_days"], 10.0)
        self.assertIsNone(below["qualified_height"])

    def test_small_window_scales_days_per_block(self):
        config = ActivationConfig(
            enabled=True, window_blocks=5, work_windows=2
        )
        record = self.run_blocks(1.2, 10, config=config)
        self.assertEqual(record["work_blocks"], 10)
        self.assertAlmostEqual(record["th_days"], 67.2, places=9)
        self.assertEqual(record["qualified_height"], 10)
        trickle = self.run_blocks(0.1, 10, config=config)
        self.assertAlmostEqual(trickle["th_days"], 5.6, places=9)
        self.assertIsNone(trickle["qualified_height"])

    def test_record_from_entry_honors_th_days_seed(self):
        entry = dict(
            self.entry,
            activated=False,
            escrow=5.0,
            bond_posted=True,
            work_blocks=79,
            th_days=9.9,
        )
        record = record_from_entry(entry, genesis=True)
        self.assertAlmostEqual(record["th_days"], 9.9)
        record = self.run_blocks(1.2, 1, record=record)
        self.assertEqual(record["work_blocks"], 80)
        self.assertAlmostEqual(record["th_days"], 10.74, places=9)
        self.assertIsNotNone(record["qualified_height"])
        bad = record_from_entry(
            dict(self.entry, activated=False, th_days="junk"), genesis=True
        )
        self.assertEqual(bad["th_days"], 0.0)

    def test_seeded_qualified_height_bypasses_th_days(self):
        entry = dict(
            self.entry,
            activated=False,
            escrow=5.0,
            bond_posted=True,
            work_blocks=0,
            th_days=0.0,
            qualified_height=3,
        )
        record = record_from_entry(entry, genesis=True)
        self.assertEqual(record["qualified_height"], 3)
        result = process_queue(
            {self.addr: record}, [self.entry], 4, self.config
        )
        self.assertTrue(result[self.addr]["activated"])
        self.assertEqual(result[self.addr]["activated_height"], 4)

    def test_guided_join_status_reports_th_days(self):
        miner_priv, miner_pub, miner_addr = keypair_from_seed("v034-miner")
        miner = {
            "address": miner_addr,
            "device_th": 1.2,
            "attested": False,
            "delegated": False,
        }
        chain = ChainState([miner], activation_config=self.config)
        chain.systems = [miner, self.entry]
        record = new_pre_activation_record()
        record["escrow"] = 5.0
        record["bond_posted"] = True
        record["work_blocks"] = 80
        record["th_days"] = 5.6
        chain.activation[self.addr] = record
        status = plain_status(chain, self.addr)
        self.assertAlmostEqual(status["th_days"], 5.6)
        self.assertEqual(status["min_th_days"], 10.0)
        lines = "\n".join(status_lines(status))
        self.assertIn("5.60 of 10.0 TH-days", lines)



# -- Decisions 6 and 7: exit consensus, commons locked ----------------------
#
# Harness notes: five-block windows, so notice span and cooldown
# each span ten blocks and the credited-work wait spans ten
# blocks. Producer system A starts genesis-activated. System B
# starts seeded per test. Blocks build through prepare_block_state,
# the same state preparation block validation and chain replay
# use, so payout records match consensus expectation exactly.
# Invalid-block tests pass an explicit registry and activation
# view, so rejection lands on the targeted rule, never on a
# payout mismatch side effect.

import os
import tempfile

from mutu_p2p.activation import ensure_records as _ensure_records
from mutu_p2p.activation import process_queue as _process_queue
from mutu_p2p.commons_exit_proposal import (
    CommonsExitProposalConfig,
    evaluate_commons_spend,
)
from mutu_p2p.exit_tx import build_exit_tx, is_exit_tx, validate_exit_tx
from mutu_p2p.mempool import Mempool
from mutu_p2p.persist import apply_state, load_state, save_state
from mutu_p2p.signing import create_tx
from mutu_p2p.utxo import (
    LOCK_BOND,
    LOCK_COMMONS,
    LOCK_ESCROW,
    LOCK_SPENDABLE,
    UTXOSet,
    create_utxo_tx,
    validate_utxo_tx,
)
from mutu_p2p.validation import (
    compute_activation_payouts,
    prepare_block_state,
    validate_registration,
)


def exit_config(**kwargs):
    kwargs.setdefault("window_blocks", 5)
    return ActivationConfig(enabled=True, **kwargs)


def exit_system(seed, device_th=1.2, **extra):
    priv, pub, addr = keypair_from_seed(seed)
    entry = {
        "address": addr,
        "device_th": device_th,
        "attested": False,
        "delegated": False,
        "identity_pub": pub,
    }
    entry.update(extra)
    return (priv, pub, addr), entry


class ExitHarness:
    """Chain plus block builder for exit tests."""

    def __init__(self, systems, config=None):
        self.config = config or exit_config()
        self.chain = ChainState(systems, activation_config=self.config)
        self.producer = systems[0]["address"]

    def build(self, txs=(), producer=None, registry=None, activation=None):
        chain = self.chain
        prev = chain.blocks[chain.tip_hash]
        height = prev["header"]["height"] + 1
        producer = producer or self.producer
        txs = list(txs)
        if registry is None:
            state, ok, reason = prepare_block_state(
                chain.systems,
                chain.activation,
                txs,
                height,
                self.config,
                chain.seen_txids,
                chain.seen_nullifiers,
                chain.roots,
            )
            assert ok, reason
            registry = state["effective_registry"]
            activation = state["activation_for_block"]
        elif activation is None:
            ensured = _ensure_records(chain.activation, registry)
            activation = _process_queue(
                ensured, registry, height, self.config
            )
        payouts, claims = compute_activation_payouts(
            subsidy_of_height(height),
            registry,
            activation,
            producer,
            cap_of_height(height),
        )
        timestamp = max(
            prev["header"]["timestamp"] + 1,
            GENESIS_TIMESTAMP + height * 600,
        )
        block = build_block(
            prev, txs, payouts, claims, producer, timestamp
        )
        block["header"] = mine_header(
            block["header"], block["header"].get("bits", TARGET_BITS)
        )
        return block

    def mine(self, txs=(), producer=None):
        block = self.build(txs, producer=producer)
        status, reason = self.chain.add_block(block)
        assert status == "accepted", reason
        ok, _held = self.chain.check_conservation()
        assert ok, "conservation failed at height %d" % self.chain.height
        return block

    def mine_n(self, count, producer=None):
        block = None
        for _ in range(count):
            block = self.mine(producer=producer)
        return block

    def mine_to(self, height, producer=None):
        while self.chain.height < height:
            self.mine(producer=producer)

    def record(self, addr):
        return self.chain.activation[addr]

    def balance(self, addr):
        return self.chain.balances.get(addr, 0.0)

    def registered(self, addr):
        return any(
            entry["address"] == addr for entry in self.chain.systems
        )


def activated_pair():
    """Producer A genesis-activated; B waiting with empty escrow.

    Bond escrow earns through mined blocks, never through seeded
    entry fields, so conservation balances plus commons plus
    escrow equals issued holds from genesis. B qualifies at
    height 10 and activates at height 11 under five-block
    windows. activate_b drives that path.
    """
    keys_a, entry_a = exit_system("v034-exit-a")
    keys_b, entry_b = exit_system("v034-exit-b", activated=False)
    return keys_a, entry_a, keys_b, entry_b


def activate_b(harness, addr_b):
    harness.mine_to(11)
    record = harness.record(addr_b)
    assert record["activated"], record
    assert abs(record["escrow"] - 5.0) < 1e-9, record


class TestExitTxShapeV034(unittest.TestCase):
    def setUp(self):
        self.keys_a, self.entry_a, self.keys_b, self.entry_b = (
            activated_pair()
        )
        self.harness = ExitHarness([self.entry_a, self.entry_b])
        activate_b(self.harness, self.keys_b[2])

    def validate(self, tx, seen=None):
        return validate_exit_tx(
            tx,
            self.harness.chain.systems,
            self.harness.chain.activation,
            seen if seen is not None else self.harness.chain.seen_txids,
            self.harness.config,
        )

    def test_build_shape_and_deterministic_txid(self):
        priv, pub, addr = self.keys_b
        tx = build_exit_tx(priv, pub)
        self.assertTrue(is_exit_tx(tx))
        self.assertEqual(
            set(tx),
            {"type", "version", "txid", "address", "identity_pub",
             "fee", "signature"},
        )
        self.assertEqual(tx["type"], "exit")
        self.assertEqual(tx["address"], addr)
        self.assertEqual(tx["fee"], 0.0)
        self.assertEqual(build_exit_tx(priv, pub)["txid"], tx["txid"])
        ok, reason = self.validate(tx)
        self.assertTrue(ok, reason)
        # Optional nonce distinguishes a later exit after rejoin.
        later = build_exit_tx(priv, pub, exit_nonce="second-exit")
        self.assertNotEqual(later["txid"], tx["txid"])
        ok, reason = self.validate(later)
        self.assertTrue(ok, reason)

    def test_forged_and_mismatched_exit_rejected(self):
        priv_a, pub_a, _addr_a = self.keys_a
        priv_b, pub_b, addr_b = self.keys_b
        # Signature from a different key over B content.
        forged = build_exit_tx(priv_a, pub_b)
        self.assertEqual(forged["address"], addr_b)
        ok, _reason = self.validate(forged)
        self.assertFalse(ok)
        # Tampered address after signing.
        tampered = build_exit_tx(priv_b, pub_b)
        tampered["address"] = self.keys_a[2]
        ok, _reason = self.validate(tampered)
        self.assertFalse(ok)
        # Registry identity mismatch: entry carries another key.
        registry = [dict(self.entry_a), dict(self.entry_b)]
        registry[1]["identity_pub"] = pub_a
        ok, _reason = validate_exit_tx(
            build_exit_tx(priv_b, pub_b),
            registry,
            self.harness.chain.activation,
            set(),
            self.harness.config,
        )
        self.assertFalse(ok)

    def test_unknown_extra_field_fee_and_replay_rejected(self):
        priv, pub, _addr = self.keys_b
        stranger_priv, stranger_pub, _s = keypair_from_seed(
            "v034-exit-stranger"
        )
        ok, _reason = self.validate(
            build_exit_tx(stranger_priv, stranger_pub)
        )
        self.assertFalse(ok)
        tx = build_exit_tx(priv, pub)
        extra = dict(tx, activated=True)
        ok, _reason = self.validate(extra)
        self.assertFalse(ok)
        nonzero_fee = dict(tx, fee=0.05)
        ok, _reason = self.validate(nonzero_fee)
        self.assertFalse(ok)
        ok, _reason = self.validate(tx, seen={tx["txid"]})
        self.assertFalse(ok)
        for junk in (None, [], "exit", {"type": "exit"}, 7):
            ok, _reason = self.validate(junk)
            self.assertFalse(ok)

    def test_exit_requires_activation_enabled(self):
        priv, pub, _addr = self.keys_b
        tx = build_exit_tx(priv, pub)
        ok, _reason = validate_exit_tx(
            tx,
            self.harness.chain.systems,
            self.harness.chain.activation,
            set(),
            ActivationConfig(enabled=False),
        )
        self.assertFalse(ok)
        ok, _reason = validate_exit_tx(
            tx,
            self.harness.chain.systems,
            self.harness.chain.activation,
            set(),
            None,
        )
        self.assertFalse(ok)
        # Legacy chain: an exit transaction in a block is invalid.
        systems, keys = make_systems()
        chain = ChainState(systems)
        addr_a = systems[0]["address"]
        exit_tx = build_exit_tx(keys["test-b"][0], keys["test-b"][1])
        payouts, claims = compute_payouts(
            subsidy_of_height(1), systems, addr_a, cap_of_height(1)
        )
        block = build_block(
            GENESIS_BLOCK, [exit_tx], payouts, claims, addr_a,
            GENESIS_TIMESTAMP + 600,
        )
        block["header"] = mine_header(block["header"], TARGET_BITS)
        status, _reason = chain.add_block(block)
        self.assertEqual(status, "invalid")


class TestExitConsensusV034(unittest.TestCase):
    def test_activated_exit_bond_back_exact_zero_forfeit(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        addr_b = keys_b[2]
        activate_b(harness, addr_b)  # B activates h11, bond escrow 5
        balance_before_notice = harness.balance(addr_b)
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h12
        record = harness.record(addr_b)
        self.assertEqual(record["exit_notice_height"], 12)
        self.assertEqual(record["exit_effect_height"], 22)
        self.assertEqual(record["cooldown_until_height"], 32)
        self.assertFalse(record["exited"])
        self.assertTrue(harness.registered(addr_b))
        # Earnings continue during notice, spendable for activated.
        self.assertGreater(harness.balance(addr_b), balance_before_notice)
        harness.mine_to(21)
        self.assertTrue(harness.registered(addr_b))
        balance_at_11 = harness.balance(addr_b)
        escrow_at_11 = harness.record(addr_b)["escrow"]
        self.assertAlmostEqual(escrow_at_11, 5.0)
        harness.mine()  # height 22: effect at block start
        record = harness.record(addr_b)
        self.assertTrue(record["exited"])
        self.assertFalse(record["activated"])
        self.assertFalse(record["bond_posted"])
        self.assertEqual(record["escrow"], 0.0)
        self.assertFalse(harness.registered(addr_b))
        # Bond back exact, zero forfeit: balance grows by the full
        # escrow and nothing else at effect height, since B earns
        # nothing in the effect block.
        self.assertAlmostEqual(
            harness.balance(addr_b), balance_at_11 + 5.0, places=9
        )
        # No earnings after exit.
        harness.mine_n(3)
        self.assertAlmostEqual(
            harness.balance(addr_b), balance_at_11 + 5.0, places=9
        )
        ok, _held = harness.chain.check_conservation()
        self.assertTrue(ok)

    def test_waiting_exit_partial_escrow_releases(self):
        keys_a, entry_a = exit_system("v034-exit-a")
        keys_b, entry_b = exit_system(
            "v034-exit-wait", activated=False
        )
        harness = ExitHarness([entry_a, entry_b])
        addr_b = keys_b[2]
        harness.mine()  # h1: partial escrow from first work earnings
        partial = harness.record(addr_b)["escrow"]
        self.assertGreater(partial, 0.0)
        self.assertLess(partial, 5.0)
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h2
        record = harness.record(addr_b)
        self.assertEqual(record["exit_effect_height"], 12)
        self.assertEqual(record["cooldown_until_height"], 22)
        # Work earnings escrow during notice while waiting.
        harness.mine_to(11)
        escrow_at_10 = harness.record(addr_b)["escrow"]
        self.assertGreater(escrow_at_10, partial)
        balance_at_10 = harness.balance(addr_b)
        harness.mine()  # effect h12
        self.assertTrue(harness.record(addr_b)["exited"])
        self.assertFalse(harness.registered(addr_b))
        self.assertAlmostEqual(
            harness.balance(addr_b),
            balance_at_10 + escrow_at_10,
            places=9,
        )

    def test_queue_place_lost_at_notice(self):
        keys_a, entry_a = exit_system("v034-exit-a")
        keys_b, entry_b = exit_system(
            "v034-exit-queue", activated=False
        )
        # Queue on from the start: one activated, cap one per
        # boundary, boundaries at heights 6, 11, 16, ... B
        # qualifies at h10, so boundary h11 would activate.
        harness = ExitHarness(
            [entry_a, entry_b], config=exit_config(queue_threshold=1)
        )
        addr_b = keys_b[2]
        harness.mine_to(10)
        self.assertEqual(harness.record(addr_b)["qualified_height"], 10)
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h11
        self.assertIsNone(harness.record(addr_b)["qualified_height"])
        self.assertFalse(harness.record(addr_b)["activated"])
        harness.mine_to(16)  # next boundary passes with no activation
        self.assertFalse(harness.record(addr_b)["activated"])
        harness.mine_to(21)  # effect
        self.assertTrue(harness.record(addr_b)["exited"])
        self.assertFalse(harness.record(addr_b)["activated"])

    def test_producer_due_exit_cannot_mine_effect_block(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        addr_b = keys_b[2]
        activate_b(harness, addr_b)
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h12
        harness.mine_to(21)
        # Block at effect height produced by B, payouts computed
        # as though B stayed registered: invalid either way.
        registry = list(harness.chain.systems)
        block = harness.build(producer=addr_b, registry=registry)
        status, _reason = harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(harness.chain.height, 21)
        # Producer A mines the effect block normally.
        harness.mine()
        self.assertTrue(harness.record(addr_b)["exited"])

    def test_guided_status_surfaces_exit_and_cooldown(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        addr_b = keys_b[2]
        activate_b(harness, addr_b)
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h12
        status = plain_status(harness.chain, addr_b)
        self.assertEqual(status["exit_notice_height"], 12)
        self.assertEqual(status["exit_effect_height"], 22)
        self.assertFalse(status["exited"])
        lines = "\n".join(status_lines(status))
        self.assertIn("Exit notice", lines)
        self.assertIn("22", lines)
        harness.mine_to(22)
        status = plain_status(harness.chain, addr_b)
        self.assertTrue(status["exited"])
        self.assertEqual(status["cooldown_until_height"], 32)
        self.assertFalse(status["registered"])
        lines = "\n".join(status_lines(status))
        self.assertIn("cooldown", lines.lower())
        self.assertIn("32", lines)


class TestExitAdversarialV034(unittest.TestCase):
    def setUp(self):
        self.keys_a, self.entry_a, self.keys_b, self.entry_b = (
            activated_pair()
        )
        self.harness = ExitHarness([self.entry_a, self.entry_b])
        self.addr_b = self.keys_b[2]
        activate_b(self.harness, self.addr_b)  # B activates h11

    def test_double_exit_same_block_invalid(self):
        tx = build_exit_tx(self.keys_b[0], self.keys_b[1])
        again = build_exit_tx(
            self.keys_b[0], self.keys_b[1], exit_nonce="again"
        )
        block = self.harness.build(
            [tx, again], registry=list(self.harness.chain.systems)
        )
        status, _reason = self.harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(self.harness.chain.height, 11)
        self.assertIsNone(
            self.harness.record(self.addr_b)["exit_notice_height"]
        )

    def test_double_notice_and_replay_invalid(self):
        tx = build_exit_tx(self.keys_b[0], self.keys_b[1])
        self.harness.mine([tx])  # notice h12, effect h22
        second = build_exit_tx(
            self.keys_b[0], self.keys_b[1], exit_nonce="second"
        )
        block = self.harness.build(
            [second], registry=list(self.harness.chain.systems)
        )
        status, _reason = self.harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.harness.mine_to(22)  # effect
        self.assertTrue(self.harness.record(self.addr_b)["exited"])
        # Replay of the original notice after effect: invalid.
        block = self.harness.build(
            [tx], registry=list(self.harness.chain.systems)
        )
        status, _reason = self.harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        # Fresh notice after exited, before any rejoin: invalid.
        fresh = build_exit_tx(
            self.keys_b[0], self.keys_b[1], exit_nonce="fresh"
        )
        block = self.harness.build(
            [fresh], registry=list(self.harness.chain.systems)
        )
        status, _reason = self.harness.chain.add_block(block)
        self.assertEqual(status, "invalid")

    def test_forged_and_unknown_exit_in_block_invalid(self):
        forged = build_exit_tx(self.keys_a[0], self.keys_b[1])
        block = self.harness.build(
            [forged], registry=list(self.harness.chain.systems)
        )
        status, _reason = self.harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        stranger_priv, stranger_pub, _s = keypair_from_seed(
            "v034-exit-stranger"
        )
        unknown = build_exit_tx(stranger_priv, stranger_pub)
        block = self.harness.build(
            [unknown], registry=list(self.harness.chain.systems)
        )
        status, _reason = self.harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(self.harness.chain.height, 11)

    def test_spend_bond_before_effect_invalid_at_effect_valid(self):
        harness = self.harness
        addr_b = self.addr_b
        addr_a = self.keys_a[2]
        balance = harness.balance(addr_b)
        escrow = harness.record(addr_b)["escrow"]
        self.assertAlmostEqual(escrow, 5.0)
        # Amount above spendable balance, below balance plus bond.
        amount = balance + 2.0
        spend = create_tx(
            self.keys_b[0], self.keys_b[1], addr_a, amount, 0.05
        )
        # Notice plus bond spend in one block: invalid.
        notice = build_exit_tx(self.keys_b[0], self.keys_b[1])
        block = harness.build(
            [notice, spend], registry=list(harness.chain.systems)
        )
        status, _reason = harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        harness.mine([notice])  # notice h12, effect h22
        # Spend during notice, before effect: still invalid. The
        # balance grew during notice blocks, so size the spend
        # against the balance at attempt height.
        harness.mine_to(21)
        amount = harness.balance(addr_b) + 2.0
        spend = create_tx(
            self.keys_b[0], self.keys_b[1], addr_a, amount, 0.05
        )
        block = harness.build(
            [spend], registry=list(harness.chain.systems)
        )
        status, _reason = harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(harness.chain.height, 21)
        # Same spend in the effect block: bond released at block
        # start, so the transfer validates.
        harness.mine([spend])  # effect h22 with spend
        self.assertTrue(harness.record(addr_b)["exited"])
        self.assertAlmostEqual(
            harness.balance(addr_b),
            amount - 2.0 + 5.0 - amount - 0.05,
            places=9,
        )


class TestRejoinCooldownV034(unittest.TestCase):
    def exited_harness(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        activate_b(harness, keys_b[2])
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h12
        harness.mine_to(22)  # effect h22, cooldown until h32
        assert harness.record(keys_b[2])["exited"]
        return keys_a, keys_b, harness

    def test_rejoin_during_cooldown_block_invalid(self):
        _keys_a, keys_b, harness = self.exited_harness()
        reg = build_software_registration(
            keys_b[0], keys_b[1], 1.2, rejoin_nonce="rejoin-1"
        )
        # Payouts computed as though rejoin stood: rejection must
        # land on cooldown, never on payout mismatch.
        registry = list(harness.chain.systems) + [
            {
                "address": keys_b[2],
                "device_th": 1.2,
                "attested": False,
                "delegated": False,
                "identity_pub": keys_b[1],
            }
        ]
        block = harness.build([reg], registry=registry)
        status, reason = harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertIn("cooldown", reason)
        self.assertFalse(harness.registered(keys_b[2]))
        # Registration validation with context agrees.
        ok, reason = validate_registration(
            reg,
            harness.chain.systems,
            harness.chain.seen_nullifiers,
            harness.chain.seen_txids,
            harness.chain.roots,
            activation=harness.chain.activation,
            height=harness.chain.height + 1,
            activation_config=harness.config,
        )
        self.assertFalse(ok)
        self.assertIn("cooldown", reason)

    def test_registration_same_block_as_notice_invalid(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        activate_b(harness, keys_b[2])
        notice = build_exit_tx(keys_b[0], keys_b[1])
        reg = build_software_registration(
            keys_b[0], keys_b[1], 1.2, rejoin_nonce="same-block"
        )
        block = harness.build(
            [notice, reg], registry=list(harness.chain.systems)
        )
        status, _reason = harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(harness.chain.height, 11)
        self.assertIsNone(
            harness.record(keys_b[2])["exit_notice_height"]
        )

    def test_rejoin_after_cooldown_full_path(self):
        _keys_a, keys_b, harness = self.exited_harness()
        addr_b = keys_b[2]
        harness.mine_to(31)
        reg = build_software_registration(
            keys_b[0], keys_b[1], 1.2, rejoin_nonce="rejoin-1"
        )
        harness.mine([reg])  # rejoin h32, cooldown boundary
        self.assertTrue(harness.registered(addr_b))
        record = harness.record(addr_b)
        self.assertFalse(record["exited"])
        self.assertIsNone(record["exit_notice_height"])
        self.assertFalse(record["activated"])
        self.assertFalse(record["bond_posted"])
        self.assertIsNone(record["qualified_height"])
        # Fresh path: escrow and work restart from the rejoin
        # block only, never from the prior life.
        self.assertLess(record["escrow"], 5.0)
        self.assertEqual(record["work_blocks"], 1)
        self.assertLess(record["th_days"], 10.0)
        # Full wait: ten credited blocks qualify at h41, queue
        # activation lands h42, never sooner.
        harness.mine_to(40)
        self.assertFalse(harness.record(addr_b)["activated"])
        harness.mine()  # h41: tenth credited block, qualifies
        self.assertEqual(harness.record(addr_b)["qualified_height"], 41)
        self.assertFalse(harness.record(addr_b)["activated"])
        self.assertTrue(harness.record(addr_b)["bond_posted"])
        self.assertGreaterEqual(harness.record(addr_b)["th_days"], 10.0)
        harness.mine()  # h42: activation
        self.assertTrue(harness.record(addr_b)["activated"])
        self.assertEqual(harness.record(addr_b)["activated_height"], 42)
        # Second exit after rejoin needs a fresh nonce: replay of
        # the first notice stays invalid, nonce exit validates.
        replay = build_exit_tx(keys_b[0], keys_b[1])
        block = harness.build(
            [replay], registry=list(harness.chain.systems)
        )
        status, _reason = harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        harness.mine(
            [build_exit_tx(keys_b[0], keys_b[1], exit_nonce="second")]
        )
        self.assertEqual(
            harness.record(addr_b)["exit_notice_height"], 43
        )

    def test_bond_cycling_cannot_beat_full_path(self):
        _keys_a, keys_b, harness = self.exited_harness()
        addr_b = keys_b[2]
        balance_after_exit = harness.balance(addr_b)
        # Immediate rejoin attempt in the pool rejects on cooldown.
        pool = Mempool()
        reg = build_software_registration(
            keys_b[0], keys_b[1], 1.2, rejoin_nonce="cycle"
        )
        ok, reason = pool.add_registration(
            reg,
            harness.chain.systems,
            harness.chain.seen_nullifiers,
            harness.chain.seen_txids,
            harness.chain.roots,
            activation=harness.chain.activation,
            height=harness.chain.height + 1,
            activation_config=harness.config,
        )
        self.assertFalse(ok)
        self.assertIn("cooldown", reason)
        # After cooldown the released bond still buys no shortcut:
        # escrow restarts empty and activation waits the full path,
        # even though spendable balance covers the bond many times.
        harness.mine_to(31)
        self.assertGreater(balance_after_exit, 5.0)
        harness.mine([reg])  # h32
        record = harness.record(addr_b)
        self.assertFalse(record["activated"])
        self.assertFalse(record["bond_posted"])
        harness.mine_n(5)
        self.assertFalse(harness.record(addr_b)["activated"])

    def test_queue_dodge_cannot_beat_full_path(self):
        keys_a, entry_a = exit_system("v034-exit-a")
        keys_b, entry_b = exit_system(
            "v034-exit-dodge", activated=False
        )
        harness = ExitHarness(
            [entry_a, entry_b], config=exit_config(queue_threshold=1)
        )
        addr_b = keys_b[2]
        # Without exit, activation would land at boundary h11.
        harness.mine_to(10)
        self.assertEqual(harness.record(addr_b)["qualified_height"], 10)
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h11
        harness.mine_to(21)  # effect h21, cooldown until h31
        self.assertTrue(harness.record(addr_b)["exited"])
        harness.mine_to(30)
        reg = build_software_registration(
            keys_b[0], keys_b[1], 1.2, rejoin_nonce="dodge"
        )
        harness.mine([reg])  # rejoin h31
        self.assertFalse(harness.record(addr_b)["activated"])
        # Ten credited blocks qualify at h40; queue boundary h41
        # activates. Exit plus rejoin lands far behind h11.
        harness.mine_to(40)
        self.assertFalse(harness.record(addr_b)["activated"])
        harness.mine()  # h41 boundary
        self.assertTrue(harness.record(addr_b)["activated"])
        self.assertEqual(harness.record(addr_b)["activated_height"], 41)

    def test_rejoin_nonce_txid_and_signature(self):
        priv, pub, _addr = keypair_from_seed("v034-rejoin-nonce")
        plain = build_software_registration(priv, pub, 1.2)
        nonce_reg = build_software_registration(
            priv, pub, 1.2, rejoin_nonce="r1"
        )
        self.assertNotIn("rejoin_nonce", plain)
        self.assertEqual(nonce_reg["rejoin_nonce"], "r1")
        self.assertNotEqual(plain["txid"], nonce_reg["txid"])
        for reg in (plain, nonce_reg):
            ok, reason = validate_registration(
                reg, [], set(), set(), TEST_ROOTS
            )
            self.assertTrue(ok, reason)
        tampered = dict(nonce_reg, rejoin_nonce="r2")
        ok, _reason = validate_registration(
            tampered, [], set(), set(), TEST_ROOTS
        )
        self.assertFalse(ok)
        junk = dict(nonce_reg, rejoin_nonce=7)
        ok, _reason = validate_registration(
            junk, [], set(), set(), TEST_ROOTS
        )
        self.assertFalse(ok)


class TestExitUtxoV034(unittest.TestCase):
    def test_bond_escrow_lock_conversion_and_settlement_after_exit(self):
        keys_a, entry_a = exit_system("v034-exit-a")
        # TH-days bar set out of reach keeps B waiting through
        # settlement, so settlement emits bond and escrow locks.
        keys_b, entry_b = exit_system(
            "v034-exit-utxo", activated=False
        )
        harness = ExitHarness(
            [entry_a, entry_b],
            config=exit_config(min_th_days=100000.0),
        )
        addr_a, addr_b = keys_a[2], keys_b[2]
        # Window 1 work settles at height 80 (40-block window
        # plus one window delay in coin records).
        harness.mine_to(80)
        outputs = harness.chain.utxo_set.outputs
        bond_out = [
            (key, out)
            for key, out in outputs.items()
            if out["address"] == addr_b and out["lock"] == LOCK_BOND
        ]
        escrow_out = [
            (key, out)
            for key, out in outputs.items()
            if out["address"] == addr_b and out["lock"] == LOCK_ESCROW
        ]
        self.assertEqual(len(bond_out), 1)
        self.assertEqual(bond_out[0][1]["amount"], 5 * 100_000_000)
        self.assertEqual(len(escrow_out), 1)
        bond_key, bond_record = bond_out[0]
        escrow_key, escrow_record = escrow_out[0]

        def spend_tx(key, record, keys, dest):
            amount = record["amount"] - 10000
            return create_utxo_tx(
                keys[0],
                keys[1],
                [key],
                [{"amount": amount, "address": dest,
                  "lock": LOCK_SPENDABLE}],
            )

        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h81
        self.assertEqual(
            harness.record(addr_b)["exit_effect_height"], 91
        )
        # Bond and escrow spends before effect: invalid blocks.
        for key, record in ((bond_key, bond_record),
                            (escrow_key, escrow_record)):
            tx = spend_tx(key, record, keys_b, addr_a)
            block = harness.build(
                [tx], registry=list(harness.chain.systems)
            )
            status, _reason = harness.chain.add_block(block)
            self.assertEqual(status, "invalid")
        self.assertEqual(harness.chain.height, 81)
        # validate_block mirror: same spend against the coin set
        # rejects before effect height.
        tx = spend_tx(bond_key, bond_record, keys_b, addr_a)
        block = harness.build(
            [tx], registry=list(harness.chain.systems)
        )
        ok, _reason = validate_block(
            block,
            harness.chain.blocks[harness.chain.tip_hash],
            harness.chain.systems,
            harness.chain.balances,
            harness.chain.seen_txids,
            harness.chain.seen_nullifiers,
            harness.chain.roots,
            activation=harness.chain.activation,
            activation_config=harness.config,
            utxo_set=harness.chain.utxo_set,
            ancestors=[
                harness.chain.blocks[h]["header"]
                for h in harness.chain.chain_hashes_to(
                    harness.chain.tip_hash
                )
            ],
        )
        self.assertFalse(ok)
        harness.mine_to(90)
        # Bond spend in the effect block: lock converts at block
        # start, spend validates in replay and in validate_block.
        bond_spend = spend_tx(bond_key, bond_record, keys_b, addr_a)
        effect_block = harness.build([bond_spend])
        ok, reason = validate_block(
            effect_block,
            harness.chain.blocks[harness.chain.tip_hash],
            harness.chain.systems,
            harness.chain.balances,
            harness.chain.seen_txids,
            harness.chain.seen_nullifiers,
            harness.chain.roots,
            activation=harness.chain.activation,
            activation_config=harness.config,
            utxo_set=harness.chain.utxo_set,
            ancestors=[
                harness.chain.blocks[h]["header"]
                for h in harness.chain.chain_hashes_to(
                    harness.chain.tip_hash
                )
            ],
        )
        self.assertTrue(ok, reason)
        status, reason = harness.chain.add_block(effect_block)
        self.assertEqual(status, "accepted", reason)
        self.assertTrue(harness.record(addr_b)["exited"])
        self.assertNotIn(bond_key, harness.chain.utxo_set.outputs)
        # Escrow output converted to spendable at effect.
        converted = harness.chain.utxo_set.outputs[escrow_key]
        self.assertEqual(converted["lock"], LOCK_SPENDABLE)
        harness.mine([spend_tx(escrow_key, escrow_record, keys_b, addr_a)])
        self.assertNotIn(escrow_key, harness.chain.utxo_set.outputs)
        # Window 2 work (heights 41-80) settles at height 120.
        # B exited at 91, so settlement outputs for prior work
        # land spendable, never escrow-locked.
        harness.mine_to(120)
        settled = [
            (key, out)
            for key, out in harness.chain.utxo_set.outputs.items()
            if out["address"] == addr_b
            and key[0].startswith("settle-120-")
        ]
        self.assertEqual(len(settled), 1)
        self.assertEqual(settled[0][1]["lock"], LOCK_SPENDABLE)
        harness.mine(
            [spend_tx(settled[0][0], settled[0][1], keys_b, addr_a)]
        )
        ok, _held = harness.chain.check_conservation()
        self.assertTrue(ok)


class TestCommonsLockedV034(unittest.TestCase):
    def test_commons_spend_rejects_activated_waiting_exited(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        addr_a, addr_b = keys_a[2], keys_b[2]
        activate_b(harness, addr_b)
        commons_out = [
            (key, out)
            for key, out in harness.chain.utxo_set.outputs.items()
            if out["lock"] == LOCK_COMMONS
        ]
        self.assertTrue(commons_out)
        key, record = commons_out[0]
        for keys, dest in ((keys_a, addr_b), (keys_b, addr_a)):
            tx = create_utxo_tx(
                keys[0],
                keys[1],
                [key],
                [{"amount": record["amount"] - 10000,
                  "address": dest, "lock": LOCK_SPENDABLE}],
            )
            ok, reason, _fee = validate_utxo_tx(
                tx,
                harness.chain.utxo_set,
                harness.chain.height + 100,
                set(),
                {addr_a, addr_b},
            )
            self.assertFalse(ok)
            self.assertIn("commons", reason)
        # Exit B, then a commons spend attempt in a block still
        # rejects, and commons balance only grows.
        commons_before = harness.chain.commons
        harness.mine([build_exit_tx(keys_b[0], keys_b[1])])  # notice h12
        harness.mine_to(22)  # effect h22
        self.assertTrue(harness.record(addr_b)["exited"])
        key, record = [
            (k, out)
            for k, out in harness.chain.utxo_set.outputs.items()
            if out["lock"] == LOCK_COMMONS
        ][0]
        tx = create_utxo_tx(
            keys_b[0],
            keys_b[1],
            [key],
            [{"amount": record["amount"] - 10000,
              "address": addr_a, "lock": LOCK_SPENDABLE}],
        )
        block = harness.build(
            [tx], registry=list(harness.chain.systems)
        )
        status, _reason = harness.chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertGreater(harness.chain.commons, commons_before)

    def test_commons_proposal_zero_consensus_effect(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        harness.mine_n(2)
        config = CommonsExitProposalConfig(enabled=True)
        ok, reason, tally = evaluate_commons_spend(
            config,
            {"recipient": keys_b[2], "amount_units": 1000,
             "created_window": 1},
            {keys_a[2]: True, keys_b[2]: True},
            {keys_a[2], keys_b[2]},
            10_000_000,
            10_000_000,
            0,
            3,
        )
        self.assertTrue(ok, reason)
        self.assertEqual(tally["yes"], 2)
        # Proposal approval moves nothing: commons balance, coin
        # locks, and balances stand exactly as before evaluation,
        # and the next block still pays commons under consensus.
        commons_before = harness.chain.commons
        balances_before = dict(harness.chain.balances)
        harness.mine()
        self.assertGreater(harness.chain.commons, commons_before)
        self.assertNotEqual(harness.chain.balances, balances_before)
        locks = {
            out["lock"]
            for out in harness.chain.utxo_set.outputs.values()
            if out["address"] == "mutu2" + "0" * 64
        }
        self.assertEqual(locks, {LOCK_COMMONS})


class TestExitMempoolNodeV034(unittest.TestCase):
    def make_exit_node(self, systems, keys_a, label="exit"):
        hub = LocalHub()
        node = Node(
            LocalTransport("local://%s" % label, hub),
            node_id="node-%s" % label,
            systems=systems,
            system_id=systems[0]["address"],
            wallet_priv=keys_a[0],
            wallet_pub=keys_a[1],
            services=["relay", "mine"],
            log=lambda msg: None,
            activation_config=exit_config(),
        )
        node.start()
        return node

    def test_mempool_add_exit_duplicate_prune_order_remove(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        harness = ExitHarness([entry_a, entry_b])
        activate_b(harness, keys_b[2])
        chain = harness.chain
        pool = Mempool()
        tx = build_exit_tx(keys_b[0], keys_b[1])
        ok, reason = pool.add_exit(
            tx, chain.systems, chain.activation, chain.seen_txids,
            harness.config,
        )
        self.assertTrue(ok, reason)
        duplicate = build_exit_tx(
            keys_b[0], keys_b[1], exit_nonce="duplicate"
        )
        ok, _reason = pool.add_exit(
            duplicate, chain.systems, chain.activation,
            chain.seen_txids, harness.config,
        )
        self.assertFalse(ok)
        # Exit packs before transfers, beside registrations.
        transfer = create_tx(
            keys_a[0], keys_a[1], keys_b[2], 0.5, 0.05
        )
        # Fund A through mined blocks first.
        harness.mine_n(2)
        ok, reason = pool.add(transfer, chain.balances)
        self.assertTrue(ok, reason)
        taken = pool.take_for_block(10)
        self.assertTrue(is_exit_tx(taken[0]))
        # Remove handling.
        pool.remove(tx["txid"])
        self.assertNotIn(tx["txid"], pool)
        ok, reason = pool.add_exit(
            tx, chain.systems, chain.activation, chain.seen_txids,
            harness.config,
        )
        self.assertTrue(ok, reason)
        # Tip change confirming the notice prunes the pooled exit.
        harness.mine([tx])
        pruned = pool.prune_exits(
            chain.systems, chain.activation, chain.seen_txids,
            harness.config,
        )
        self.assertEqual(pruned, 1)
        self.assertNotIn(tx["txid"], pool)
        # Admission after notice confirmed rejects.
        ok, _reason = pool.add_exit(
            duplicate, chain.systems, chain.activation,
            chain.seen_txids, harness.config,
        )
        self.assertFalse(ok)

    def test_node_submit_exit_template_and_due_producer(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        node = self.make_exit_node([entry_a, entry_b], keys_a)
        try:
            addr_b = keys_b[2]
            for _ in range(11):
                block, reason = node.mine_block()  # B activates h11
                self.assertIsNotNone(block, reason)
            tx = build_exit_tx(keys_b[0], keys_b[1])
            ok, reason = node.submit_exit(tx)
            self.assertTrue(ok, reason)
            self.assertIn(tx["txid"], node.mempool)
            template, reason = node.build_block_template()
            self.assertIsNotNone(template, reason)
            self.assertIn(tx["txid"], [t["txid"] for t in template["txs"]])
            block, reason = node.mine_block()  # notice h12, effect h22
            self.assertIsNotNone(block, reason)
            self.assertEqual(
                node.chain.activation[addr_b]["exit_effect_height"], 22
            )
            for _ in range(9):
                block, reason = node.mine_block()
                self.assertIsNotNone(block, reason)
            self.assertEqual(node.chain.height, 21)
            # Due-exit producer cannot build the effect template.
            template, reason = node.build_block_template(producer=addr_b)
            self.assertIsNone(template)
            self.assertIn("exit", reason)
            # Effect template payouts exclude B.
            template, reason = node.build_block_template()
            self.assertIsNotNone(template, reason)
            self.assertNotIn(addr_b, template["work_claims"])
            self.assertNotIn(addr_b, template["payouts"]["work"])
            block, reason = node.mine_block()  # effect h22
            self.assertIsNotNone(block, reason)
            self.assertTrue(node.chain.activation[addr_b]["exited"])
            self.assertNotIn(
                addr_b, [s["address"] for s in node.chain.systems]
            )
            # Rejoin registration during cooldown rejects at node.
            reg = build_software_registration(
                keys_b[0], keys_b[1], 1.2, rejoin_nonce="node-rejoin"
            )
            ok, reason = node.submit_registration(reg)
            self.assertFalse(ok)
            self.assertIn("cooldown", reason)
        finally:
            node.stop()

    def test_node_relay_exit_between_peers(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        hub = LocalHub()
        nodes = []
        for label, keys, entry in (
            ("exit-a", keys_a, entry_a),
            ("exit-b", keys_b, entry_b),
        ):
            node = Node(
                LocalTransport("local://%s" % label, hub),
                node_id="node-%s" % label,
                systems=[entry_a, entry_b],
                system_id=entry["address"],
                wallet_priv=keys[0],
                wallet_pub=keys[1],
                services=["relay", "mine"],
                log=lambda msg: None,
                activation_config=exit_config(),
            )
            node.start()
            nodes.append(node)
        node_a, node_b = nodes
        try:
            node_a.connect("local://exit-b")
            for _ in range(11):
                block, reason = node_a.mine_block()  # B activates h11
                self.assertIsNotNone(block, reason)
            self.assertEqual(node_b.chain.height, 11)
            tx = build_exit_tx(keys_b[0], keys_b[1])
            ok, reason = node_b.submit_exit(tx)
            self.assertTrue(ok, reason)
            self.assertIn(tx["txid"], node_a.mempool)
            block, reason = node_a.mine_block()  # notice h12
            self.assertIsNotNone(block, reason)
            self.assertEqual(node_b.chain.height, 12)
            self.assertEqual(
                node_b.chain.activation[keys_b[2]]["exit_notice_height"],
                12,
            )
            self.assertNotIn(tx["txid"], node_a.mempool)
            self.assertNotIn(tx["txid"], node_b.mempool)
        finally:
            for node in nodes:
                node.stop()


class TestExitPersistenceV034(unittest.TestCase):
    def test_save_load_after_notice_and_after_effect(self):
        keys_a, entry_a, keys_b, entry_b = activated_pair()
        addr_b = keys_b[2]
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, "state.json")

        def make_node(label):
            hub = LocalHub()
            node = Node(
                LocalTransport("local://%s" % label, hub),
                node_id="node-%s" % label,
                systems=[entry_a, entry_b],
                system_id=entry_a["address"],
                wallet_priv=keys_a[0],
                wallet_pub=keys_a[1],
                services=["relay", "mine"],
                log=lambda msg: None,
                activation_config=exit_config(),
            )
            node.start()
            return node

        def save(node):
            ok, _warned, _message = save_state(
                path, node, keys_a[0].hex(), keys_a[1], None, False,
                sleep=lambda _s: None,
            )
            assert ok

        def restore(label):
            data, warning = load_state(path)
            assert warning is None, warning
            node = make_node(label)
            assert apply_state(node, data) is None
            return node

        node = make_node("persist-exit-1")
        try:
            for _ in range(11):
                block, reason = node.mine_block()  # B activates h11
                self.assertIsNotNone(block, reason)
            tx = build_exit_tx(keys_b[0], keys_b[1])
            ok, reason = node.submit_exit(tx)
            self.assertTrue(ok, reason)
            # Pooled exit survives save and load before mining.
            save(node)
        finally:
            node.stop()
        node = restore("persist-exit-2")
        try:
            self.assertIn(tx["txid"], node.mempool)
            block, reason = node.mine_block()  # notice h12, effect h22
            self.assertIsNotNone(block, reason)
            save(node)
        finally:
            node.stop()
        node = restore("persist-exit-3")
        try:
            record = node.chain.activation[addr_b]
            self.assertEqual(record["exit_notice_height"], 12)
            self.assertEqual(record["exit_effect_height"], 22)
            self.assertEqual(record["cooldown_until_height"], 32)
            self.assertTrue(
                any(
                    s["address"] == addr_b for s in node.chain.systems
                )
            )
            for _ in range(10):
                block, reason = node.mine_block()
                self.assertIsNotNone(block, reason)
            self.assertEqual(node.chain.height, 22)
            self.assertTrue(node.chain.activation[addr_b]["exited"])
            balance_after_effect = node.chain.balances[addr_b]
            save(node)
        finally:
            node.stop()
        node = restore("persist-exit-4")
        try:
            record = node.chain.activation[addr_b]
            self.assertTrue(record["exited"])
            self.assertEqual(record["escrow"], 0.0)
            self.assertFalse(
                any(
                    s["address"] == addr_b for s in node.chain.systems
                )
            )
            self.assertAlmostEqual(
                node.chain.balances[addr_b], balance_after_effect
            )
            ok, _held = node.chain.check_conservation()
            self.assertTrue(ok)
        finally:
            node.stop()


# -- Decision 4: side-branch pruning ---------------------------------------
#
# Node storage policy, not consensus. Side-branch block bodies at
# height <= tip height minus prune depth delete from the block
# store; headers stay, so header work, fork choice, and missing
# body requests keep working. Active-chain bodies and genesis
# never prune. A pruned body re-delivered through add_block
# restores after normal validation, orphan children drain, and a
# branch that then wins adopts; a branch still side and deep
# prunes again. Depth 100 stands as a proposal parameter; tests
# run small depths. None or 0 disables pruning for development.

import copy
import json

from mutu_p2p.block import GENESIS_HASH, block_hash
from mutu_p2p.peer import PeerState


class TestSideBranchPruningV034(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]
        self.addr_b = self.systems[1]["address"]

    def branch(self, producer, count, prev=GENESIS_BLOCK):
        blocks = []
        for _ in range(count):
            block = mine_block_on(prev, self.systems, producer)
            blocks.append(block)
            prev = block
        return blocks

    def add(self, chain, block, expect="accepted"):
        status, reason = chain.add_block(block)
        self.assertEqual(status, expect, reason)
        return status

    def hashes(self, blocks):
        return [block_hash(block) for block in blocks]

    def pruned_setup(self, depth=3):
        """Active A1..A6, side S1..S3 pruned at depth 3."""
        chain = ChainState(self.systems, prune_depth=depth)
        active = self.branch(self.addr_a, 6)
        side = self.branch(self.addr_b, 7)
        for block in active[:3]:
            self.add(chain, block)
        for block in side[:3]:
            self.add(chain, block)
        for block in active[3:]:
            self.add(chain, block)
        return chain, active, side

    def test_param_default_and_disabled_values(self):
        from mutu_p2p.params import SIDE_BRANCH_PRUNE_DEPTH

        self.assertEqual(SIDE_BRANCH_PRUNE_DEPTH, 100)
        chain = ChainState(self.systems)
        self.assertEqual(chain.prune_depth, 100)
        self.assertEqual(chain.pruned_blocks, set())
        for disabled in (None, 0):
            chain = ChainState(self.systems, prune_depth=disabled)
            self.assertEqual(chain.prune_depth, disabled)
            self.assertEqual(chain.prune_side_branches(), 0)

    def test_boundary_exact_and_headers_retained(self):
        chain = ChainState(self.systems, prune_depth=3)
        active = self.branch(self.addr_a, 6)
        side = self.branch(self.addr_b, 3)
        for block in active[:3] + side:
            self.add(chain, block)
        self.assertEqual(chain.height, 3)
        self.add(chain, active[3])  # tip 4, cutoff 1
        self.assertIsNone(chain.get_block(block_hash(side[0])))
        self.assertIsNotNone(chain.get_block(block_hash(side[1])))
        self.add(chain, active[4])  # tip 5, cutoff 2
        self.assertIsNone(chain.get_block(block_hash(side[1])))
        # Height 3 equals tip - depth + 1: body stays.
        self.assertIsNotNone(chain.get_block(block_hash(side[2])))
        self.add(chain, active[5])  # tip 6, cutoff 3
        # Height 3 equals tip - depth: body prunes.
        self.assertIsNone(chain.get_block(block_hash(side[2])))
        for block in side:
            h = block_hash(block)
            self.assertIn(h, chain.headers)
            self.assertIn(h, chain.pruned_blocks)
        for block in active:
            self.assertIsNotNone(chain.get_block(block_hash(block)))
        self.assertIsNotNone(chain.get_block(GENESIS_HASH))
        self.assertEqual(chain.prune_side_branches(), 0)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_side_branch_becoming_active_never_pruned(self):
        chain = ChainState(self.systems, prune_depth=3)
        active = self.branch(self.addr_a, 3)
        side = self.branch(self.addr_b, 7)
        for block in active + side[:3]:
            self.add(chain, block)
        for block in side[3:]:
            self.add(chain, block)
        self.assertEqual(chain.height, 7)
        self.assertEqual(chain.tip_hash, block_hash(side[-1]))
        # Every side body sits on the active chain: all stay,
        # including heights far below the cutoff.
        for block in side:
            self.assertIsNotNone(chain.get_block(block_hash(block)))
        # The displaced branch prunes instead.
        for block in active:
            h = block_hash(block)
            self.assertIsNone(chain.get_block(h))
            self.assertIn(h, chain.headers)
            self.assertIn(h, chain.pruned_blocks)
        self.assertIsNotNone(chain.get_block(GENESIS_HASH))

    def test_disabled_and_small_depth(self):
        for disabled in (None, 0):
            chain = ChainState(self.systems, prune_depth=disabled)
            active = self.branch(self.addr_a, 8)
            side = self.branch(self.addr_b, 3)
            for block in active[:3] + side + active[3:]:
                self.add(chain, block)
            for block in side:
                self.assertIsNotNone(chain.get_block(block_hash(block)))
            self.assertEqual(chain.pruned_blocks, set())
        chain = ChainState(self.systems, prune_depth=1)
        active = self.branch(self.addr_a, 2)
        side = self.branch(self.addr_b, 1)
        self.add(chain, active[0])
        self.add(chain, side[0])  # height equals tip: body stays
        self.assertIsNotNone(chain.get_block(block_hash(side[0])))
        self.add(chain, active[1])  # tip 2, cutoff 1
        self.assertIsNone(chain.get_block(block_hash(side[0])))
        self.assertIn(block_hash(side[0]), chain.headers)

    def test_flood_of_cheap_side_blocks_bounded(self):
        chain = ChainState(self.systems, prune_depth=5)
        active = self.branch(self.addr_a, 8)
        for block in active[:3]:
            self.add(chain, block)
        payouts, claims = compute_payouts(
            subsidy_of_height(1), self.systems, self.addr_b,
            cap_of_height(1),
        )
        flood = []
        for index in range(30):
            block = build_block(
                GENESIS_BLOCK, [], payouts, claims, self.addr_b,
                GENESIS_TIMESTAMP + 600 + index,
            )
            block["header"] = mine_header(block["header"], TARGET_BITS)
            flood.append(block)
            self.add(chain, block)
        self.assertEqual(len(chain.blocks), 1 + 3 + 30)
        for block in active[3:]:
            self.add(chain, block)
        self.assertEqual(chain.height, 8)
        # Bounded: genesis plus active bodies only.
        self.assertEqual(len(chain.blocks), 1 + 8)
        self.assertEqual(len(chain.headers), 1 + 8 + 30)
        for block in flood:
            h = block_hash(block)
            self.assertIsNone(chain.get_block(h))
            self.assertIn(h, chain.headers)
            # Work for a pruned tip reads from headers.
            self.assertEqual(chain.block_work(h), chain.header_work(h))
            self.assertGreater(chain.block_work(h), 0)
        for block in active:
            self.assertIsNotNone(chain.get_block(block_hash(block)))
        tip, work = chain.header_tip()
        self.assertEqual(tip, chain.tip_hash)
        self.assertEqual(work, chain.block_work(chain.tip_hash))

    def test_redelivered_deep_side_body_prunes_again(self):
        chain, active, side = self.pruned_setup()
        h = block_hash(side[0])
        self.assertIsNone(chain.get_block(h))
        # Re-delivery validates and restores, never duplicate,
        # then prunes again while still side and deep.
        self.add(chain, side[0])
        self.assertIsNone(chain.get_block(h))
        self.assertIn(h, chain.pruned_blocks)
        self.assertIn(h, chain.headers)
        self.assertEqual(chain.tip_hash, block_hash(active[-1]))
        # Tampered body under a known header rejects as invalid
        # and leaves the pruned marker and header intact.
        tampered = copy.deepcopy(side[0])
        tampered["payouts"]["commons"] = 99.0
        status, _reason = chain.add_block(tampered)
        self.assertEqual(status, "invalid")
        self.assertIsNone(chain.get_block(h))
        self.assertIn(h, chain.pruned_blocks)
        # Active duplicate handling stays unchanged.
        status, _reason = chain.add_block(active[-1])
        self.assertEqual(status, "duplicate")

    def test_child_of_pruned_parent_orphans_not_invalid(self):
        chain, active, side = self.pruned_setup()
        status, reason = chain.add_block(side[3])
        self.assertEqual(status, "orphan", reason)
        self.assertIn(block_hash(side[3]), chain.orphan_blocks)
        self.assertEqual(chain.tip_hash, block_hash(active[-1]))
        # Header chain and work stay computable across the gap.
        self.assertEqual(
            chain.header_chain_hashes_to(block_hash(side[3])),
            [GENESIS_HASH] + self.hashes(side[:4]),
        )
        self.assertEqual(
            chain.block_work(block_hash(side[3])),
            chain.header_work(block_hash(side[3])),
        )
        # Restore the branch so the height-4 body lands inside
        # the depth window while ancestors prune again. A child
        # of that kept body still passes through pruned
        # ancestors: orphan, never invalid, and the orphan body
        # stays stored for drain after re-delivery.
        for block in (side[2], side[1]):
            status, reason = chain.add_block(block)
            self.assertEqual(status, "orphan", reason)
        self.add(chain, side[0])
        self.assertIsNotNone(chain.get_block(block_hash(side[3])))
        self.assertIsNone(chain.get_block(block_hash(side[2])))
        status, reason = chain.add_block(side[4])
        self.assertEqual(status, "orphan", reason)
        self.assertIn(block_hash(side[4]), chain.orphan_blocks)
        for block in (side[2], side[1]):
            status, reason = chain.add_block(block)
            self.assertEqual(status, "orphan", reason)
        self.add(chain, side[0])
        self.assertEqual(chain.orphan_blocks, {})
        self.assertIsNotNone(chain.get_block(block_hash(side[4])))
        self.assertEqual(chain.tip_hash, block_hash(active[-1]))

    def test_node_requests_pruned_parent_and_drains(self):
        node = make_node(self.systems, self.keys, prune_depth=3)
        try:
            chain = node.chain
            active = self.branch(self.addr_a, 6)
            side = self.branch(self.addr_b, 4)
            for block in active[:3] + side[:3] + active[3:]:
                self.add(chain, block)
            self.assertIsNone(chain.get_block(block_hash(side[2])))
            peer = PeerState("conn-1", "local://peer")
            peer.node_id = "peer-node"
            # getdata serves known bodies only, never pruned ones.
            outbox, drops = node._on_getdata(
                "conn-1", peer,
                {"hashes": [block_hash(side[2]),
                            block_hash(active[-1])]},
            )
            self.assertEqual(drops, [])
            self.assertEqual(len(outbox), 1)
            self.assertEqual(
                block_hash(outbox[0][2]["block"]),
                block_hash(active[-1]),
            )
            # Child arrival orphans and requests the pruned
            # parent body. No ban, no ban score.
            outbox, drops = node._on_block(
                "conn-1", peer, {"block": side[3]})
            self.assertEqual(drops, [])
            self.assertEqual(peer.ban_score, 0)
            self.assertNotIn("peer-node", node.peers.banned_node_ids)
            self.assertEqual(
                outbox,
                [("conn-1", "getdata",
                  {"hashes": [block_hash(side[2])]})],
            )
            # Parent re-delivery cascades: each orphan requests
            # the next missing ancestor, the fork-point body
            # lands, and orphan drain retries the whole branch.
            outbox, drops = node._on_block(
                "conn-1", peer, {"block": side[2]})
            self.assertEqual(drops, [])
            self.assertEqual(
                outbox[0][2], {"hashes": [block_hash(side[1])]})
            outbox, drops = node._on_block(
                "conn-1", peer, {"block": side[1]})
            self.assertEqual(drops, [])
            self.assertEqual(
                outbox[0][2], {"hashes": [block_hash(side[0])]})
            outbox, drops = node._on_block(
                "conn-1", peer, {"block": side[0]})
            self.assertEqual(drops, [])
            self.assertEqual(peer.ban_score, 0)
            self.assertEqual(chain.orphan_blocks, {})
            # Branch still side: deep bodies prune again, the
            # height-4 child body stays inside the depth window.
            for block in side[:3]:
                self.assertIsNone(chain.get_block(block_hash(block)))
            self.assertIsNotNone(chain.get_block(block_hash(side[3])))
            self.assertEqual(chain.tip_hash, block_hash(active[-1]))
        finally:
            node.stop()

    def test_deep_reorg_recovery_with_redelivered_bodies(self):
        chain, active, side = self.pruned_setup()
        # Heavier extension arrives first: every block orphans
        # on a missing ancestor body, none rejects as invalid.
        for block in side[3:]:
            status, reason = chain.add_block(block)
            self.assertEqual(status, "orphan", reason)
        self.assertEqual(chain.tip_hash, block_hash(active[-1]))
        # Missing bodies re-deliver in request order: tip-side
        # ancestors orphan until the fork-point body lands,
        # then drain adopts the heavier branch.
        for block in (side[2], side[1]):
            status, reason = chain.add_block(block)
            self.assertEqual(status, "orphan", reason)
        self.add(chain, side[0])
        self.assertEqual(chain.height, 7)
        self.assertEqual(chain.tip_hash, block_hash(side[-1]))
        self.assertEqual(chain.orphan_blocks, {})
        for block in side:
            self.assertIsNotNone(chain.get_block(block_hash(block)))
        for block in active[:3]:
            self.assertIsNone(chain.get_block(block_hash(block)))
            self.assertIn(block_hash(block), chain.headers)
        # State matches a reference chain fed the winning
        # branch with pruning disabled.
        reference = ChainState(self.systems, prune_depth=None)
        for block in side:
            self.add(reference, block)
        self.assertEqual(chain.balances, reference.balances)
        self.assertEqual(chain.total_issued, reference.total_issued)
        self.assertEqual(chain.commons, reference.commons)
        self.assertEqual(chain.seen_txids, reference.seen_txids)
        ok, _held = chain.check_conservation()
        self.assertTrue(ok)

    def test_persistence_pruned_bodies_stay_pruned(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, "state.json")
        node = make_node(self.systems, self.keys, prune_depth=3)
        try:
            chain = node.chain
            active = self.branch(self.addr_a, 6)
            side = self.branch(self.addr_b, 3)
            for block in active[:3] + side + active[3:]:
                self.add(chain, block)
            balances = dict(chain.balances)
            ok, _warned, _message = save_state(
                path, node, self.keys["test-a"][0].hex(),
                self.keys["test-a"][1], None, False,
                sleep=lambda _s: None,
            )
            self.assertTrue(ok)
        finally:
            node.stop()
        with open(path) as fh:
            stored = json.load(fh)
        for block in side:
            h = block_hash(block)
            self.assertNotIn(h, stored["blocks"])
            self.assertIn(h, stored["headers"])
            self.assertIn(h, stored["pruned_blocks"])
        for block in active:
            self.assertIn(block_hash(block), stored["blocks"])

        def restore(data):
            fresh = make_node(self.systems, self.keys, prune_depth=3)
            try:
                self.assertIsNone(apply_state(fresh, data))
                restored = fresh.chain
                self.assertEqual(restored.height, 6)
                self.assertEqual(
                    restored.tip_hash, block_hash(active[-1]))
                self.assertEqual(restored.balances, balances)
                self.assertEqual(restored.prune_depth, 3)
                for block in side:
                    h = block_hash(block)
                    self.assertIsNone(restored.get_block(h))
                    self.assertIn(h, restored.headers)
                    self.assertIn(h, restored.pruned_blocks)
                for block in active:
                    self.assertIsNotNone(
                        restored.get_block(block_hash(block)))
                ok, _held = restored.check_conservation()
                self.assertTrue(ok)
            finally:
                fresh.stop()

        data, warning = load_state(path)
        self.assertIsNone(warning)
        restore(data)
        # State written before the pruned list existed still
        # restores: pruned markers derive from headers without
        # bodies, and no pruned body resurrects.
        legacy = copy.deepcopy(data)
        del legacy["pruned_blocks"]
        restore(legacy)


if __name__ == "__main__":
    unittest.main()
