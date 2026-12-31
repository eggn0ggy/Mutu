"""Launch package tests, v032.

Coverage: seed list parsing bounds, signing, merge priority,
operator override, rotation, staleness, address-book entry
without privilege, anchor persistence after handshake,
commons and exit proposal rules under a disabled-by-default
flag, verified snapshot agreement across chain records,
status output, and explorer rendering, malformed state
failure, launch gate and repo-sync manifest presence.

Design status: proposals under founder trust instruction.
Veto stands. Simulation only. Commons and exit logic holds
no consensus effect; commons outputs stay unspendable and
bond escrow stays locked in chain behaviour.
"""

import json
import os
import tempfile
import unittest

import explorer
import run_node
from tests.helpers import make_node_pair, make_systems, mine_block_on
from mutu_p2p.activation import (
    ActivationConfig,
    ensure_records,
    process_queue,
)
from mutu_p2p.block import build_block, mine_header
from mutu_p2p.chain import ChainState
from mutu_p2p.commons_exit_proposal import (
    CommonsExitProposalConfig,
    evaluate_commons_spend,
    plan_exit,
    rejoin_allowed,
)
from mutu_p2p.params import cap_of_height, subsidy_of_height
from mutu_p2p.peer import PeerManager
from mutu_p2p.seed_list import (
    SeedListError,
    apply_seeds_to_book,
    load_seed_file,
    merge_seed_sources,
    parse_seed_list,
    rotate_seeds,
    seed_age_status,
    sign_seed_list,
    verify_seed_list,
)
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.snapshot import (
    SnapshotError,
    check_status_against_snapshot,
    verified_snapshot,
)
from mutu_p2p.validation import (
    compute_activation_payouts,
    resolve_registrations,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def seed_doc(seeds, **extra):
    doc = {
        "format": "mutu-seed-list-1",
        "network": "testnet-prototype",
        "generated_at": 1767225600,
        "example": False,
        "seeds": seeds,
    }
    doc.update(extra)
    return doc


class TestSeedParsing(unittest.TestCase):
    def test_parse_mixed_entries_dedupe_and_reject(self):
        parsed = parse_seed_list(seed_doc([
            "seed-a.invalid:18001",
            {"addr": "seed-b.invalid:18001", "note": "simulated"},
            "seed-a.invalid:18001",
            "bad addr with spaces",
            42,
            {"addr": "seed-c.invalid:18001", "extra": 1},
        ]))
        self.assertEqual(
            parsed["seeds"],
            ["seed-a.invalid:18001", "seed-b.invalid:18001"],
        )
        self.assertEqual(len(parsed["rejected"]), 4)
        self.assertFalse(parsed["signed"])
        self.assertFalse(parsed["example"])

    def test_malformed_top_level_fails_loudly(self):
        for raw in (
            "not json",
            json.dumps(["list"]),
            json.dumps({"format": "other", "seeds": []}),
            json.dumps(seed_doc("not-a-list")),
            json.dumps(seed_doc(["a.invalid:1"] * 257)),
            b"x" * (256 * 1024 + 1),
            json.dumps(seed_doc([], generated_at=-5)),
            json.dumps(seed_doc([], example="yes")),
        ):
            with self.assertRaises(SeedListError):
                parse_seed_list(raw)

    def test_entry_bounds_reject_without_crash(self):
        parsed = parse_seed_list(seed_doc([
            "x" * 200,
            {"addr": "ok.invalid:18001", "note": "n" * 200},
            {"note": "missing addr"},
            "ok.invalid:18001",
        ]))
        self.assertEqual(parsed["seeds"], ["ok.invalid:18001"])
        self.assertEqual(len(parsed["rejected"]), 3)

    def test_shipped_and_example_seed_files(self):
        shipped = load_seed_file(os.path.join(ROOT, "seeds.json"))
        self.assertEqual(shipped["seeds"], [])
        with self.assertRaises(SeedListError):
            load_seed_file(os.path.join(ROOT, "seeds.example.json"))
        example = load_seed_file(
            os.path.join(ROOT, "seeds.example.json"),
            allow_example=True,
        )
        self.assertTrue(example["example"])
        self.assertTrue(
            all(".invalid" in addr for addr in example["seeds"]))
        for name in ("seeds.json", "seeds.example.json"):
            with open(os.path.join(ROOT, name)) as handle:
                self.assertNotIn(".onion", handle.read())

    def test_sign_verify_tamper_and_trusted_signer(self):
        priv, pub, _addr = keypair_from_seed("seed-signer-test")
        signed = sign_seed_list(
            seed_doc(["seed-a.invalid:18001"]), priv, pub)
        parsed = parse_seed_list(signed)
        self.assertTrue(parsed["signed"])
        self.assertTrue(verify_seed_list(parsed))
        self.assertTrue(verify_seed_list(parsed, pub))
        _p2, other_pub, _a2 = keypair_from_seed("seed-signer-other")
        self.assertFalse(verify_seed_list(parsed, other_pub))
        tampered = json.loads(json.dumps(signed))
        tampered["seeds"] = ["attacker.invalid:18001"]
        self.assertFalse(verify_seed_list(parse_seed_list(tampered)))
        unsigned = parse_seed_list(seed_doc(["seed-a.invalid:18001"]))
        self.assertFalse(verify_seed_list(unsigned))


class TestSeedMergeRotation(unittest.TestCase):
    def test_merge_priority_and_dedupe(self):
        merged = merge_seed_sources([
            ("user", ["shared.invalid:1", "user.invalid:1"]),
            ("shipped", ["shared.invalid:1", "shipped.invalid:1"]),
        ])
        self.assertEqual(merged, [
            ("shared.invalid:1", "user"),
            ("user.invalid:1", "user"),
            ("shipped.invalid:1", "shipped"),
        ])

    def test_operator_override_and_none_mode(self):
        sources = [
            ("user", ["user.invalid:1"]),
            ("shipped", ["shipped.invalid:1"]),
        ]
        self.assertEqual(
            merge_seed_sources(sources, mode="first-only"),
            [("user.invalid:1", "user")],
        )
        self.assertEqual(merge_seed_sources(sources, mode="none"), [])
        with self.assertRaises(SeedListError):
            merge_seed_sources(sources, mode="bogus")
        with self.assertRaises(SeedListError):
            merge_seed_sources([("s%d" % i, []) for i in range(9)])

    def test_rotation_deterministic_and_spreads(self):
        entries = [("seed-%d.invalid:1" % i, "shipped")
                   for i in range(12)]
        first = rotate_seeds(entries, round_index=0, node_salt="node-a")
        again = rotate_seeds(entries, round_index=0, node_salt="node-a")
        self.assertEqual(first, again)
        self.assertEqual(sorted(first), sorted(entries))
        orders = {
            tuple(rotate_seeds(entries, round_index=r, node_salt="node-a"))
            for r in range(6)
        }
        orders.add(tuple(rotate_seeds(
            entries, round_index=0, node_salt="node-b")))
        self.assertGreater(len(orders), 1)
        with self.assertRaises(SeedListError):
            rotate_seeds(entries, round_index=-1)

    def test_age_status(self):
        now = 1767225600 + 1000
        self.assertEqual(seed_age_status(1767225600, now), "fresh")
        self.assertEqual(
            seed_age_status(1767225600 - 91 * 24 * 3600, now), "stale")
        self.assertEqual(seed_age_status(None, now), "unknown")
        self.assertEqual(seed_age_status(now + 5000, now), "unknown")

    def test_book_entry_without_privilege_then_anchor_persists(self):
        manager = PeerManager()
        entries = [
            ("seed-a.invalid:1", "shipped"),
            ("seed-b.invalid:1", "user"),
        ]
        accepted = apply_seeds_to_book(manager, entries, now=1000.0)
        self.assertEqual(accepted, 2)
        self.assertEqual(manager.anchors, [])
        self.assertEqual(manager.tried_addrs, {})
        self.assertEqual(
            manager.source_of("seed-a.invalid:1"), "seed:shipped")
        # Handshake promotion plus connected time earns anchor
        # status; export and import keep anchor across restart.
        manager.promote_tried(
            "seed-a.invalid:1", source="seed:shipped", now=1001.0)
        manager.record_connected("seed-a.invalid:1", 3600.0)
        manager.refresh_anchors()
        self.assertEqual(manager.anchors, ["seed-a.invalid:1"])
        restored = PeerManager()
        self.assertTrue(restored.import_book(manager.export_book()))
        self.assertEqual(restored.anchors, ["seed-a.invalid:1"])
        self.assertIn("seed-a.invalid:1", restored.tried_addrs)
        self.assertIn("seed-b.invalid:1", restored.new_addrs)


class TestSeedRunNodeWiring(unittest.TestCase):
    def _write(self, directory, name, doc):
        path = os.path.join(directory, name)
        with open(path, "w") as handle:
            json.dump(doc, handle)
        return path

    def test_collect_merge_first_only_none(self):
        with tempfile.TemporaryDirectory() as directory:
            shipped = self._write(directory, "seeds.json", seed_doc(
                ["shipped.invalid:1"]))
            user = self._write(directory, "user.json", seed_doc(
                ["user.invalid:1"]))
            base = ["--seed-file", shipped, "--user-seed-file", user]
            args = run_node.build_parser().parse_args(base)
            entries = run_node.collect_seed_entries(
                args, node_salt="n", round_index=0, log=lambda m: None)
            self.assertEqual(
                sorted(entries),
                [("shipped.invalid:1", "shipped"),
                 ("user.invalid:1", "user")],
            )
            args = run_node.build_parser().parse_args(
                base + ["--seed-mode", "first-only"])
            entries = run_node.collect_seed_entries(
                args, node_salt="n", round_index=0, log=lambda m: None)
            self.assertEqual(entries, [("user.invalid:1", "user")])
            args = run_node.build_parser().parse_args(
                base + ["--seed-mode", "none"])
            self.assertEqual(run_node.collect_seed_entries(
                args, log=lambda m: None), [])

    def test_collect_missing_operator_and_signed_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = os.path.join(directory, "missing.json")
            args = run_node.build_parser().parse_args(
                ["--seed-file", missing, "--user-seed-file", missing])
            with self.assertRaises(SeedListError):
                run_node.collect_seed_entries(args, log=lambda m: None)
            unsigned = self._write(directory, "seeds.json", seed_doc(
                ["shipped.invalid:1"]))
            args = run_node.build_parser().parse_args(
                ["--seed-file", unsigned, "--require-signed-seeds"])
            with self.assertRaises(SeedListError):
                run_node.collect_seed_entries(args, log=lambda m: None)
            # Missing shipped file alone stays quiet and empty.
            args = run_node.build_parser().parse_args(
                ["--seed-file", missing])
            self.assertEqual(run_node.collect_seed_entries(
                args, log=lambda m: None), [])


class TestCommonsExitProposal(unittest.TestCase):
    def setUp(self):
        self.config = CommonsExitProposalConfig(enabled=True)
        self.activated = {"addr-%d" % i for i in range(10)}
        self.proposal = {
            "recipient": "mutu" + "1" * 36,
            "amount_units": 100,
            "created_window": 5,
        }
        self.votes = {"addr-%d" % i: True for i in range(6)}

    def _evaluate(self, **overrides):
        kwargs = {
            "config": self.config,
            "proposal": self.proposal,
            "votes": self.votes,
            "activated_addrs": self.activated,
            "commons_balance_units": 10000,
            "window_start_balance_units": 10000,
            "spent_this_window_units": 0,
            "current_window": 6,
        }
        kwargs.update(overrides)
        return evaluate_commons_spend(**kwargs)

    def test_disabled_by_default(self):
        ok, reason, _tally = self._evaluate(
            config=CommonsExitProposalConfig())
        self.assertFalse(ok)
        self.assertIn("disabled", reason)
        ok, reason, _plan = plan_exit(
            CommonsExitProposalConfig(), {"activated": True},
            5, 500, 100, 0)
        self.assertFalse(ok)
        ok, _reason = rejoin_allowed(
            CommonsExitProposalConfig(), 5, 99, True)
        self.assertFalse(ok)

    def test_commons_happy_path(self):
        ok, reason, tally = self._evaluate()
        self.assertTrue(ok, reason)
        self.assertEqual(tally["yes"], 6)
        self.assertEqual(tally["cap_units"], 2500)

    def test_vote_delay_blocks_early_execution(self):
        ok, reason, _tally = self._evaluate(current_window=5)
        self.assertFalse(ok)
        self.assertIn("delay", reason)

    def test_window_cap_includes_prior_spending(self):
        ok, reason, _tally = self._evaluate(
            proposal=dict(self.proposal, amount_units=2501))
        self.assertFalse(ok)
        self.assertIn("cap", reason)
        ok, reason, _tally = self._evaluate(
            proposal=dict(self.proposal, amount_units=2000),
            spent_this_window_units=501)
        self.assertFalse(ok)
        self.assertIn("cap", reason)
        ok, reason, _tally = self._evaluate(
            proposal=dict(self.proposal, amount_units=2500))
        self.assertTrue(ok, reason)

    def test_quorum_majority_and_voter_set(self):
        ok, reason, _t = self._evaluate(
            votes={"addr-%d" % i: True for i in range(4)})
        self.assertFalse(ok)
        self.assertIn("quorum", reason)
        split = {"addr-%d" % i: i < 3 for i in range(6)}
        ok, reason, _t = self._evaluate(votes=split)
        self.assertFalse(ok)
        self.assertIn("majority", reason)
        outsiders = {"outsider-%d" % i: True for i in range(20)}
        ok, reason, tally = self._evaluate(votes=outsiders)
        self.assertFalse(ok)
        self.assertEqual(tally["yes"], 0)

    def test_malformed_proposal_rejects_without_crash(self):
        for proposal in (
            None,
            {},
            dict(self.proposal, amount_units=-1),
            dict(self.proposal, amount_units=1.5),
            dict(self.proposal, created_window="soon"),
            dict(self.proposal, recipient=""),
        ):
            ok, _reason, _tally = self._evaluate(proposal=proposal)
            self.assertFalse(ok)

    def test_exit_plan_bond_timing_and_no_forfeit(self):
        ok, reason, plan = plan_exit(
            self.config, {"activated": True}, notice_window=10,
            bond_units=500_000_000, spendable_units=123,
            escrow_overflow_units=45)
        self.assertTrue(ok, reason)
        self.assertEqual(plan["exit_window"], 12)
        self.assertEqual(plan["bond_release_window"], 12)
        self.assertEqual(plan["bond_release_units"], 500_000_000)
        self.assertEqual(plan["earnings_kept_units"], 168)
        self.assertEqual(plan["earnings_forfeit_units"], 0)
        self.assertFalse(plan["queue_place_kept"])
        self.assertTrue(plan["rejoin_restarts_full_path"])
        self.assertEqual(plan["rejoin_earliest_window"], 14)

    def test_exit_cannot_dodge_queue_or_skip_path(self):
        waiting = {"activated": False, "qualified_height": 99}
        ok, reason, plan = plan_exit(
            self.config, waiting, notice_window=10,
            bond_units=500, spendable_units=0, escrow_overflow_units=0)
        self.assertTrue(ok, reason)
        self.assertTrue(plan["was_waiting"])
        self.assertFalse(plan["queue_place_kept"])
        # Cooldown alone never reactivates.
        ok, reason = rejoin_allowed(self.config, 12, 13, True)
        self.assertFalse(ok)
        self.assertIn("cooldown", reason)
        ok, reason = rejoin_allowed(self.config, 12, 99, False)
        self.assertFalse(ok)
        self.assertIn("full activation path", reason)
        ok, reason = rejoin_allowed(self.config, 12, 14, True)
        self.assertTrue(ok, reason)


def mine_activation_block(chain, producer, config):
    prev = chain.blocks[chain.tip_hash]
    height = prev["header"]["height"] + 1
    effective, _nulls, ok, reason = resolve_registrations(
        chain.systems, chain.seen_nullifiers, chain.seen_txids,
        [], chain.roots)
    assert ok, reason
    ensured = ensure_records(chain.activation, effective)
    activation_for_block = process_queue(
        ensured, effective, height, config)
    payouts, claims = compute_activation_payouts(
        subsidy_of_height(height), effective, activation_for_block,
        producer, cap_of_height(height))
    block = build_block(
        prev, [], payouts, claims, producer,
        prev["header"]["timestamp"] + 1)
    block["header"] = mine_header(block["header"])
    return block


class TestVerifiedSnapshot(unittest.TestCase):
    def test_legacy_chain_status_explorer_agree(self):
        systems, _keys = make_systems()
        node_a, node_b = make_node_pair(systems, _keys)
        try:
            for _ in range(5):
                block, reason = node_a.mine_block()
                self.assertIsNotNone(block, reason)
            snapshot = verified_snapshot(node_a.chain)
            # Independent recomputation from schedule constants.
            expected_issued = sum(
                subsidy_of_height(h) for h in range(1, 6))
            self.assertEqual(snapshot["height"], 5)
            self.assertEqual(snapshot["tip"], node_a.chain.tip_hash)
            self.assertAlmostEqual(
                snapshot["total_issued"], expected_issued)
            self.assertAlmostEqual(
                snapshot["commons"], expected_issued * 0.02)
            self.assertEqual(
                snapshot["commons_units"],
                int(round(expected_issued * 0.02 * 100_000_000)))
            self.assertEqual(snapshot["registry"], 2)
            self.assertEqual(snapshot["activated"], 2)
            self.assertEqual(snapshot["waiting"], 0)
            self.assertEqual(
                snapshot["utxo_count"], len(node_a.chain.utxo_set.outputs))
            self.assertEqual(
                snapshot["utxo_hash"], node_a.chain.utxo_set.hash())
            status = node_a.status()
            self.assertTrue(
                check_status_against_snapshot(status, snapshot))
            self.assertEqual(status["tip_full"], snapshot["tip"])
            entry = {
                "label": "Node A", "filename": "status-a.json",
                "data": status, "problem": None, "age": 0,
            }
            card = explorer.render_card(entry)
            self.assertIn("<th>Height</th><td>5</td>", card)
            self.assertIn(
                "<th>Commons</th><td>%.2f</td>" % snapshot["commons"],
                card)
            self.assertIn(
                "<th>UTXO count</th><td>%d</td>" % snapshot["utxo_count"],
                card)
            self.assertIn(snapshot["utxo_hash"], card)
        finally:
            node_a.stop()
            node_b.stop()

    def test_activation_waiting_counts_agree(self):
        systems, _keys = make_systems()
        systems[1] = dict(systems[1], activated=False)
        config = ActivationConfig(
            enabled=True, window_blocks=5, work_windows=2)
        chain = ChainState(systems, activation_config=config)
        producer = systems[0]["address"]
        for _ in range(3):
            block = mine_activation_block(chain, producer, config)
            status, reason = chain.add_block(block)
            self.assertEqual(status, "accepted", reason)
        snapshot = verified_snapshot(chain)
        self.assertEqual(snapshot["registry"], 2)
        self.assertEqual(snapshot["activated"], 1)
        self.assertEqual(snapshot["waiting"], 1)
        self.assertGreater(snapshot["escrow_total"], 0)

    def test_genesis_snapshot(self):
        systems, _keys = make_systems()
        chain = ChainState(systems)
        snapshot = verified_snapshot(chain)
        self.assertEqual(snapshot["height"], 0)
        self.assertEqual(snapshot["total_issued"], 0.0)
        self.assertEqual(snapshot["commons"], 0.0)
        self.assertEqual(snapshot["utxo_count"], 0)
        self.assertEqual(snapshot["utxo_hash"], chain.utxo_set.hash())

    def test_malformed_state_fails_loudly(self):
        systems, _keys = make_systems()
        chain = ChainState(systems)
        producer = systems[0]["address"]
        prev = chain.blocks[chain.tip_hash]
        for _ in range(3):
            block = mine_block_on(prev, systems, producer)
            status, reason = chain.add_block(block)
            self.assertEqual(status, "accepted", reason)
            prev = block
        verified_snapshot(chain)
        chain.commons += 1.0
        with self.assertRaises(SnapshotError):
            verified_snapshot(chain)
        chain.commons -= 1.0
        chain.total_issued += 8.0
        with self.assertRaises(SnapshotError):
            verified_snapshot(chain)
        chain.total_issued -= 8.0
        tip_block = chain.blocks[chain.tip_hash]
        tip_block["payouts"]["commons"] += 1.0
        with self.assertRaises(SnapshotError):
            verified_snapshot(chain)
        tip_block["payouts"]["commons"] -= 1.0
        snapshot = verified_snapshot(chain)
        bad_status = {
            "height": snapshot["height"] + 1,
            "tip": snapshot["tip"][:16],
        }
        with self.assertRaises(SnapshotError):
            check_status_against_snapshot(bad_status, snapshot)


class TestLaunchDocs(unittest.TestCase):
    def test_launch_gates_document(self):
        path = os.path.join(ROOT, "LAUNCH_GATES.md")
        with open(path) as handle:
            text = handle.read()
        for marker in (
            "PASS", "FAIL", "BLOCKED",
            "Difficulty default",
            "Emergency drop",
            "Registration cap",
            "Side-branch pruning",
            "Seed list trust",
            "Commons rules",
            "Exit rules",
            "10 TH-days",
            "Node wallet encryption",
            "Tor plus Gamma",
            "Three real machines",
            "56-day",
            "Public testnet soak",
            "Repo sync",
            "P16s",
        ):
            self.assertIn(marker, text)
        self.assertIn("not launch-ready", text)

    def test_repo_sync_manifest_document(self):
        path = os.path.join(ROOT, "REPO_SYNC_MANIFEST.md")
        with open(path) as handle:
            text = handle.read()
        for marker in (
            "p2p-prototype/",
            "spec-v0.5.2.md",
            "__pycache__",
            "state",
            "onion",
            "old testnet",
            "de65944",
        ):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
