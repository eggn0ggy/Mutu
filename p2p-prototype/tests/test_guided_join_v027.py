"""Guided join flow tests (v027).

Simulation only. No hardware, no live network, no real keys.
Test seeds are fixed throwaway values. Recovery words in tests
derive from those seeds and hold no value.

Compressed scale matches v023 to v025: 80 credited blocks stand
in for 56 days. No real 56-day run happens here.
"""

import json
import os
import tempfile
import types
import unittest

import guided_join as guided_cli
from mutu_p2p.activation import ActivationConfig
from mutu_p2p.chain import ChainState
from mutu_p2p.guided_join import (
    BACKUP_WARNING_LINES,
    ENCODING_LABEL,
    STEP_ADDRESS_CONFIRMED,
    STEP_BACKUP_PENDING,
    STEP_BACKUP_VERIFIED,
    STEP_REGISTERED,
    WORDLIST,
    GuidedJoin,
    GuidedJoinError,
    decode_recovery_words,
    encode_recovery_words,
    identity_from_seed,
    plain_status,
)
from mutu_p2p.mempool import Mempool
from mutu_p2p.persist import save_state
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.utxo import LOCK_BOND, LOCK_ESCROW, LOCK_SPENDABLE
from tests.helpers import make_node_pair
from tests.test_activation import activated_system, mine_n

TEST_SEED = bytes(range(16))
PASS = "v027 throwaway passphrase"
FAST_KDF = {"n": 16384, "r": 8, "p": 1}
OTHER_SEED = bytes(range(16, 32))


def fixed_random(seed):
    def _random(count):
        assert count == len(seed)
        return seed

    return _random


def make_flow(path=None, seed=TEST_SEED, positions=(3, 11)):
    flow = GuidedJoin(path, device_th=1.2, passphrase=PASS,
                      kdf_params=FAST_KDF)
    words = flow.create_system(
        random_bytes=fixed_random(seed), challenge_positions=positions
    )
    return flow, words


def verified_flow(path=None, seed=TEST_SEED):
    flow, words = make_flow(path, seed)
    first, second = flow.backup_challenge_positions()
    flow.verify_backup(words[first - 1], words[second - 1])
    return flow, words


def confirmed_flow(path=None, seed=TEST_SEED):
    flow, words = verified_flow(path, seed)
    flow.confirm_address(flow.payout_address)
    return flow, words


class TestRecoveryEncoding(unittest.TestCase):
    def test_wordlist_shape_and_label(self):
        self.assertEqual(len(WORDLIST), 256)
        self.assertEqual(len(set(WORDLIST)), 256)
        self.assertTrue(all(word.isalpha() and word.islower() for word in WORDLIST))
        self.assertIn("prototype", ENCODING_LABEL)
        self.assertIn("not BIP39", ENCODING_LABEL)

    def test_encode_decode_roundtrip(self):
        words = encode_recovery_words(TEST_SEED)
        self.assertEqual(len(words), 18)
        self.assertEqual(decode_recovery_words(words), TEST_SEED)
        self.assertEqual(decode_recovery_words("  ".join(words).upper()), TEST_SEED)
        self.assertNotEqual(encode_recovery_words(OTHER_SEED), words)

    def test_wrong_missing_extra_unknown_swapped_words_fail(self):
        words = encode_recovery_words(TEST_SEED)
        wrong = list(words)
        wrong[0] = WORDLIST[(WORDLIST.index(words[0]) + 1) % 256]
        swapped = list(words)
        swapped[0], swapped[1] = swapped[1], swapped[0]
        unknown = list(words)
        unknown[0] = "notaword"
        cases = [
            wrong,
            words[:-1],
            words + [words[0]],
            unknown,
            swapped,
            [],
            "",
            None,
            12345,
        ]
        for case in cases:
            with self.assertRaises(GuidedJoinError):
                decode_recovery_words(case)

    def test_restore_gives_identical_identity(self):
        flow, words = confirmed_flow()
        restored = GuidedJoin(None, device_th=1.2)
        restored.restore_from_words(words)
        self.assertEqual(restored.step, STEP_BACKUP_VERIFIED)
        self.assertEqual(restored.identity_pub, flow.identity_pub)
        self.assertEqual(restored.payout_address, flow.payout_address)
        restored.confirm_address(restored.payout_address)
        # ML-DSA signing is randomized (v035): identity and txid
        # match exactly, signature bytes legitimately differ.
        self.assertEqual(
            restored.registration_tx()["txid"],
            flow.registration_tx()["txid"],
        )
        priv, pub, addr = identity_from_seed(TEST_SEED)
        self.assertEqual((pub, addr), (flow.identity_pub, flow.payout_address))
        self.assertEqual(len(priv), 32)


class TestFlowStateMachine(unittest.TestCase):
    def test_backup_cannot_be_skipped(self):
        flow, words = make_flow()
        self.assertEqual(flow.step, STEP_BACKUP_PENDING)
        with self.assertRaises(GuidedJoinError):
            flow.confirm_address(flow.payout_address)
        with self.assertRaises(GuidedJoinError):
            flow.registration_tx()
        with self.assertRaises(GuidedJoinError):
            flow.submit_registration(lambda tx: (True, ""))
        self.assertEqual(flow.step, STEP_BACKUP_PENDING)
        self.assertFalse(hasattr(flow, "skip_backup"))

    def test_wrong_typed_words_stay_on_backup_step(self):
        flow, words = make_flow()
        first, second = flow.backup_challenge_positions()
        self.assertNotEqual(first, second)
        with self.assertRaises(GuidedJoinError):
            flow.verify_backup(words[first - 1], "notaword")
        self.assertEqual(flow.step, STEP_BACKUP_PENDING)
        flow.verify_backup(words[first - 1].upper(), " %s " % words[second - 1])
        self.assertEqual(flow.step, STEP_BACKUP_VERIFIED)

    def test_words_hidden_after_backup_verified(self):
        flow, _words = verified_flow()
        with self.assertRaises(GuidedJoinError):
            flow.recovery_words()

    def test_address_confirmation_must_match(self):
        flow, _words = verified_flow()
        with self.assertRaises(GuidedJoinError):
            flow.confirm_address("mutu" + "0" * 36)
        self.assertEqual(flow.step, STEP_BACKUP_VERIFIED)
        with self.assertRaises(GuidedJoinError):
            flow.registration_tx()
        flow.confirm_address(flow.payout_address)
        self.assertEqual(flow.step, STEP_ADDRESS_CONFIRMED)
        tx = flow.registration_tx()
        self.assertEqual(tx["payout_address"], flow.payout_address)
        self.assertEqual(tx["identity_pub"], flow.identity_pub)
        self.assertNotIn("attested", tx)
        self.assertNotIn("activated", tx)

    def test_create_twice_and_restore_over_existing_reject(self):
        flow, words = make_flow()
        with self.assertRaises(GuidedJoinError):
            flow.create_system(random_bytes=fixed_random(OTHER_SEED))
        with self.assertRaises(GuidedJoinError):
            flow.restore_from_words(words)

    def test_warning_text_covers_loss_and_theft(self):
        text = "\n".join(BACKUP_WARNING_LINES).lower()
        for phrase in (
            "paper",
            "no photo",
            "no cloud",
            "no email",
            "stolen paper",
            "stolen identity",
            "cash",
            "no recovery",
            "no admin key",
        ):
            self.assertIn(phrase, text)


class TestPersistenceAndAudit(unittest.TestCase):
    def test_kill_mid_setup_resumes_at_right_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            flow, words = make_flow(path)
            resumed = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(resumed.step, STEP_BACKUP_PENDING)
            self.assertEqual(resumed.payout_address, flow.payout_address)
            self.assertEqual(resumed.recovery_words(), words)
            self.assertEqual(
                resumed.backup_challenge_positions(),
                flow.backup_challenge_positions(),
            )
            first, second = resumed.backup_challenge_positions()
            resumed.verify_backup(words[first - 1], words[second - 1])
            resumed = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(resumed.step, STEP_BACKUP_VERIFIED)
            resumed.confirm_address(resumed.payout_address)
            resumed = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(resumed.step, STEP_ADDRESS_CONFIRMED)
            reference, _ref_words = confirmed_flow()
            self.assertEqual(
                resumed.registration_tx()["txid"],
                reference.registration_tx()["txid"],
            )
            ok, reason = resumed.submit_registration(lambda tx: (True, ""))
            self.assertTrue(ok, reason)
            resumed = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(resumed.step, STEP_REGISTERED)
            self.assertIsNotNone(resumed.registration_txid)

    def test_corrupt_main_state_recovers_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            flow, words = make_flow(path)
            first, second = flow.backup_challenge_positions()
            flow.verify_backup(words[first - 1], words[second - 1])
            with open(path, "wb") as fh:
                fh.write(b"{torn")
            resumed = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(resumed.step, STEP_BACKUP_PENDING)
            self.assertEqual(resumed.payout_address, flow.payout_address)

    def test_state_file_and_outputs_hold_no_recovery_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            flow, words = confirmed_flow(path)
            with open(path, "r", encoding="utf-8") as fh:
                state_text = fh.read()
            state = json.loads(state_text)
            lowered = state_text.lower()
            for word in set(words):
                self.assertNotIn(word, lowered)
            self.assertNotIn(" ".join(words), lowered)
            # Seed storage since v031: encrypted vault record only.
            # Plaintext seed and passphrase never persist.
            self.assertEqual(state["version"], 2)
            self.assertIn("seed_vault", state)
            self.assertNotIn(TEST_SEED.hex(), lowered)
            self.assertNotIn(PASS, state_text)
            priv, _pub, _addr = identity_from_seed(TEST_SEED)
            tx_text = json.dumps(flow.registration_tx()).lower()
            self.assertNotIn(TEST_SEED.hex(), tx_text)
            self.assertNotIn(priv.hex(), tx_text)
            for word in set(words):
                self.assertNotIn(word, tx_text)


class TestRegistrationAndStatus(unittest.TestCase):
    def test_double_registration_same_key_rejects(self):
        node_a, _node_b = make_node_pair()
        flow, words = confirmed_flow()
        ok, reason = flow.submit_registration(node_a)
        self.assertTrue(ok, reason)
        with self.assertRaises(GuidedJoinError):
            flow.submit_registration(node_a)
        restored = GuidedJoin(None, device_th=1.2)
        restored.restore_from_words(words)
        restored.confirm_address(restored.payout_address)
        with self.assertRaises(GuidedJoinError) as caught:
            restored.submit_registration(node_a)
        self.assertIn("registration rejected", str(caught.exception))
        self.assertEqual(restored.step, STEP_ADDRESS_CONFIRMED)

    def test_guided_registration_activates_in_compressed_time(self):
        config = ActivationConfig(enabled=True)
        miner = activated_system("v027-miner")
        chain = ChainState([miner], activation_config=config)
        flow, _words = confirmed_flow()
        tx = flow.registration_tx()
        mine_n(chain, miner["address"], 1, txs_by_height={1: [tx]})
        entry = [e for e in chain.systems if e["address"] == flow.payout_address][0]
        self.assertFalse(entry["attested"])
        mine_n(chain, miner["address"], 79)
        status = plain_status(chain, flow.payout_address)
        self.assertTrue(status["registered"])
        self.assertFalse(status["activated"])
        self.assertEqual(status["qualified_height"], 80)
        self.assertEqual(status["activation_estimate_height"], 81)
        mine_n(chain, miner["address"], 1)
        self.assertTrue(chain.activation[flow.payout_address]["activated"])
        status = plain_status(chain, flow.payout_address)
        self.assertTrue(status["activated"])
        self.assertEqual(status["activated_height"], 81)
        lines = "\n".join(flow.status_lines(chain))
        self.assertIn("Bond filled: 5.00 of 5.00 coins", lines)
        self.assertIn("56.0 of 56 days", lines)
        self.assertIn("Locked earnings:", lines)
        self.assertIn("Bond lock:", lines)

    def test_status_numbers_match_chain_exactly(self):
        config = ActivationConfig(enabled=True)
        miner = activated_system("v027-miner")
        chain = ChainState([miner], activation_config=config)
        flow, _words = confirmed_flow()
        mine_n(
            chain,
            miner["address"],
            1,
            txs_by_height={1: [flow.registration_tx()]},
        )
        mine_n(chain, miner["address"], 39)
        record = chain.activation[flow.payout_address]
        status = plain_status(chain, flow.payout_address)
        self.assertEqual(status["height"], chain.height)
        self.assertEqual(status["bond_filled"], record["escrow"])
        self.assertEqual(status["bond_total"], config.bond_amount)
        self.assertEqual(status["bond_posted"], record["bond_posted"])
        self.assertEqual(status["work_blocks"], record["work_blocks"])
        self.assertEqual(status["work_blocks_required"], config.work_blocks_required)
        self.assertEqual(
            status["work_days"],
            record["work_blocks"] * 56.0 / config.work_blocks_required,
        )
        self.assertEqual(status["work_days_total"], 56.0)
        self.assertEqual(
            status["spendable_balance"],
            chain.balances.get(flow.payout_address, 0.0),
        )
        locked = {LOCK_BOND: 0, LOCK_ESCROW: 0, "immature": 0, "spendable": 0}
        for out in chain.utxo_set.outputs.values():
            if out["address"] != flow.payout_address:
                continue
            if out["lock"] in (LOCK_BOND, LOCK_ESCROW):
                locked[out["lock"]] += int(out["amount"])
            elif out["lock"] == LOCK_SPENDABLE:
                if chain.height >= int(out.get("maturity_height", 0)):
                    locked["spendable"] += int(out["amount"])
                else:
                    locked["immature"] += int(out["amount"])
        self.assertEqual(status["bond_locked_units"], locked[LOCK_BOND])
        self.assertEqual(status["escrow_locked_units"], locked[LOCK_ESCROW])
        self.assertEqual(status["settlement_locked_units"], locked["immature"])
        self.assertEqual(status["spendable_units"], locked["spendable"])
        self.assertEqual(
            status["locked_units"],
            locked[LOCK_BOND] + locked[LOCK_ESCROW] + locked["immature"],
        )
        remaining = config.work_blocks_required - record["work_blocks"]
        self.assertEqual(
            status["activation_estimate_height"], chain.height + remaining + 1
        )

    def test_status_before_registration(self):
        config = ActivationConfig(enabled=True)
        miner = activated_system("v027-miner")
        chain = ChainState([miner], activation_config=config)
        flow, _words = confirmed_flow()
        status = plain_status(chain, flow.payout_address)
        self.assertFalse(status["registered"])
        self.assertFalse(status["activated"])
        self.assertEqual(status["bond_filled"], 0.0)
        self.assertEqual(status["work_blocks"], 0)
        self.assertIsNone(status["activation_estimate_height"])
        lines = "\n".join(flow.status_lines(chain))
        self.assertIn("not registered", lines)


class TestGuidedCli(unittest.TestCase):
    def test_cli_create_verify_confirm_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            printed = []
            answers = iter(["placeholder", "placeholder"])
            # Create step prints words; capture through injected
            # output, then feed challenge answers from state.
            code = guided_cli.main(
                ["create", "--state", path, "--device-th", "1.2"],
                input_fn=lambda prompt: next(answers),
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertNotEqual(code, 0)
            flow = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(flow.step, STEP_BACKUP_PENDING)
            words = flow.recovery_words()
            first, second = flow.backup_challenge_positions()
            answers = iter([words[first - 1], words[second - 1]])
            code = guided_cli.main(
                ["resume", "--state", path],
                input_fn=lambda prompt: next(answers),
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(GuidedJoin.load(path, passphrase=PASS).step, STEP_BACKUP_VERIFIED)
            answers = iter([flow.payout_address])
            code = guided_cli.main(
                ["confirm", "--state", path],
                input_fn=lambda prompt: next(answers),
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0)
            printed.clear()
            code = guided_cli.main(
                ["registration", "--state", path],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0)
            tx = json.loads("\n".join(printed))
            self.assertEqual(tx["payout_address"], flow.payout_address)
            text = "\n".join(printed).lower()
            for word in set(words):
                self.assertNotIn(word, text)

    def test_cli_restore_wrong_words_creates_no_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            words = encode_recovery_words(TEST_SEED)
            wrong = list(words)
            wrong[0] = WORDLIST[(WORDLIST.index(words[0]) + 1) % 256]
            printed = []
            wrong_answers = iter([" ".join(wrong), PASS, PASS])
            code = guided_cli.main(
                ["restore", "--state", path],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: next(wrong_answers),
                output_fn=printed.append,
            )
            self.assertNotEqual(code, 0)
            self.assertFalse(os.path.exists(path))
            right_answers = iter([" ".join(words), PASS, PASS])
            code = guided_cli.main(
                ["restore", "--state", path],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: next(right_answers),
                output_fn=printed.append,
            )
            self.assertEqual(code, 0)
            flow = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(flow.step, STEP_BACKUP_VERIFIED)
            _priv, _pub, addr = identity_from_seed(TEST_SEED)
            self.assertEqual(flow.payout_address, addr)

    def test_cli_status_reads_node_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            guided_path = os.path.join(tmp, "guided-state.json")
            node_path = os.path.join(tmp, "node-state.json")
            flow, _words = confirmed_flow(guided_path)
            config = ActivationConfig(enabled=True)
            miner = activated_system("v027-miner")
            chain = ChainState([miner], activation_config=config)
            mine_n(
                chain,
                miner["address"],
                1,
                txs_by_height={1: [flow.registration_tx()]},
            )
            mine_n(chain, miner["address"], 39)
            priv, pub, _addr = keypair_from_seed("v027-miner")
            holder = types.SimpleNamespace(
                chain=chain, mempool=Mempool(), activation_config=config
            )
            ok, _warned, message = save_state(
                node_path, holder, priv.hex(), pub, "00" * 32, False
            )
            self.assertTrue(ok, message)
            printed = []
            code = guided_cli.main(
                ["status", "--state", guided_path,
                 "--node-state", node_path],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0)
            text = "\n".join(printed)
            record = chain.activation[flow.payout_address]
            self.assertIn(
                "Bond filled: %.2f of 5.00 coins" % record["escrow"], text
            )
            self.assertIn("28.0 of 56 days", text)
            self.assertIn("Locked earnings:", text)


if __name__ == "__main__":
    unittest.main()
