"""Encrypted guided state plus live submit wiring tests (v031).

Simulation only. No hardware, no live network, no real keys.
Test seeds and passphrases are fixed throwaway values.
Compressed activation scale: small windows stand in for
56 days. No real 56-day run happens here.
"""

import json
import os
import tempfile
import time
import unittest

import guided_join as guided_cli
from mutu_p2p.activation import ActivationConfig
from mutu_p2p.guided_join import (
    STEP_ADDRESS_CONFIRMED,
    STEP_BACKUP_PENDING,
    STEP_BACKUP_VERIFIED,
    STEP_REGISTERED,
    GuidedJoin,
    GuidedJoinError,
    encode_recovery_words,
    identity_from_seed,
    plain_status,
)
from mutu_p2p.node import Node
from mutu_p2p.seed_vault import (
    DEFAULT_KDF_PARAMS,
    decrypt_seed,
    encrypt_seed,
)
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.submit_inbox import drop_registration, process_inbox
from mutu_p2p.transport import LocalHub, LocalTransport
from tests.test_activation import activated_system

TEST_SEED = bytes(range(16))
PASS = "correct horse battery staple"
NEW_PASS = "a different passphrase entirely"
FAST_KDF = {"n": 16384, "r": 8, "p": 1}


def fixed_random(seed):
    def _random(count):
        assert count == len(seed)
        return seed

    return _random


def make_flow(path=None, seed=TEST_SEED, passphrase=PASS):
    flow = GuidedJoin(path, device_th=1.2, passphrase=passphrase,
                      kdf_params=FAST_KDF)
    words = flow.create_system(
        random_bytes=fixed_random(seed), challenge_positions=(3, 11)
    )
    return flow, words


def confirmed_flow(path=None, seed=TEST_SEED, passphrase=PASS):
    flow, words = make_flow(path, seed, passphrase)
    first, second = flow.backup_challenge_positions()
    flow.verify_backup(words[first - 1], words[second - 1])
    flow.confirm_address(flow.payout_address)
    return flow, words


def read_text(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


class TestSeedVault(unittest.TestCase):
    def test_roundtrip_and_random_salt_nonce(self):
        aad = b"mutu-guided-seed-v2:pub"
        one = encrypt_seed(TEST_SEED, PASS, aad, kdf_params=FAST_KDF)
        two = encrypt_seed(TEST_SEED, PASS, aad, kdf_params=FAST_KDF)
        self.assertNotEqual(one["salt"], two["salt"])
        self.assertNotEqual(one["nonce"], two["nonce"])
        self.assertNotEqual(one["ciphertext"], two["ciphertext"])
        seed, _key = decrypt_seed(one, PASS, aad)
        self.assertEqual(seed, TEST_SEED)
        self.assertEqual(one["kdf"], "scrypt")
        self.assertEqual(one["cipher"], "chacha20poly1305")

    def test_wrong_passphrase_and_tamper_fail(self):
        aad = b"mutu-guided-seed-v2:pub"
        record = encrypt_seed(TEST_SEED, PASS, aad, kdf_params=FAST_KDF)
        with self.assertRaises(ValueError):
            decrypt_seed(record, NEW_PASS, aad)
        for field in ("ciphertext", "salt", "nonce"):
            bad = dict(record)
            raw = bytearray(bytes.fromhex(bad[field]))
            raw[0] ^= 1
            bad[field] = raw.hex()
            with self.assertRaises(ValueError):
                decrypt_seed(bad, PASS, aad)
        with self.assertRaises(ValueError):
            decrypt_seed(record, PASS, b"mutu-guided-seed-v2:other")

    def test_hostile_kdf_params_rejected_before_work(self):
        aad = b"mutu-guided-seed-v2:pub"
        record = encrypt_seed(TEST_SEED, PASS, aad, kdf_params=FAST_KDF)
        for change in ({"n": 2 ** 30}, {"n": 1000}, {"r": 999},
                       {"p": 999}, {"kdf": "md5"}, {"cipher": "rc4"}):
            bad = dict(record)
            bad.update(change)
            with self.assertRaises(ValueError):
                decrypt_seed(bad, PASS, aad)

    def test_default_kdf_benchmark(self):
        start = time.time()
        record = encrypt_seed(TEST_SEED, PASS, b"aad")
        seed, _key = decrypt_seed(record, PASS, b"aad")
        elapsed = time.time() - start
        print("v031 default scrypt encrypt+decrypt: %.3fs params=%s"
              % (elapsed, DEFAULT_KDF_PARAMS))
        self.assertEqual(seed, TEST_SEED)
        self.assertLess(elapsed, 10.0)


class TestEncryptedState(unittest.TestCase):
    def test_state_file_holds_ciphertext_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            flow, words = confirmed_flow(path)
            for candidate in (path, path + ".bak"):
                text = read_text(candidate)
                lowered = text.lower()
                self.assertNotIn("seed_hex", lowered)
                self.assertNotIn(TEST_SEED.hex(), lowered)
                self.assertNotIn(PASS, text)
                for word in set(words):
                    self.assertNotIn(word, lowered)
            state = json.loads(read_text(path))
            self.assertEqual(state["version"], 2)
            self.assertIn("seed_vault", state)
            loaded = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(loaded.step, STEP_ADDRESS_CONFIRMED)
            self.assertEqual(loaded.payout_address, flow.payout_address)

    def test_wrong_passphrase_fails_clean_no_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            confirmed_flow(path)
            before = read_text(path)
            with self.assertRaises(GuidedJoinError) as caught:
                GuidedJoin.load(path, passphrase=NEW_PASS)
            self.assertNotIn(NEW_PASS, str(caught.exception))
            self.assertNotIn(TEST_SEED.hex(), str(caught.exception))
            self.assertEqual(read_text(path), before)
            with self.assertRaises(GuidedJoinError):
                GuidedJoin.load(path)

    def test_tampered_ciphertext_fails_no_backup_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            confirmed_flow(path)
            state = json.loads(read_text(path))
            raw = bytearray(bytes.fromhex(state["seed_vault"]["ciphertext"]))
            raw[0] ^= 1
            state["seed_vault"]["ciphertext"] = raw.hex()
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            with self.assertRaises(GuidedJoinError):
                GuidedJoin.load(path, passphrase=PASS)

    def test_torn_main_recovers_encrypted_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            flow, words = make_flow(path)
            first, second = flow.backup_challenge_positions()
            flow.verify_backup(words[first - 1], words[second - 1])
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{torn")
            loaded = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(loaded.step, STEP_BACKUP_PENDING)

    def test_create_without_passphrase_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            flow = GuidedJoin(path, device_th=1.2, kdf_params=FAST_KDF)
            with self.assertRaises(GuidedJoinError):
                flow.create_system(random_bytes=fixed_random(TEST_SEED),
                                   challenge_positions=(3, 11))
            self.assertFalse(os.path.exists(path))
            short = GuidedJoin(path, device_th=1.2, passphrase="short",
                               kdf_params=FAST_KDF)
            with self.assertRaises(GuidedJoinError):
                short.create_system(random_bytes=fixed_random(TEST_SEED),
                                    challenge_positions=(3, 11))
            self.assertFalse(os.path.exists(path))

    def test_paper_restore_reencrypts_under_new_passphrase(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            _flow, words = confirmed_flow(path)
            fresh = os.path.join(tmp, "restored.json")
            restored = GuidedJoin(fresh, device_th=1.2,
                                  passphrase=NEW_PASS, kdf_params=FAST_KDF)
            restored.restore_from_words(words)
            self.assertEqual(restored.step, STEP_BACKUP_VERIFIED)
            _priv, _pub, addr = identity_from_seed(TEST_SEED)
            self.assertEqual(restored.payout_address, addr)
            loaded = GuidedJoin.load(fresh, passphrase=NEW_PASS)
            self.assertEqual(loaded.payout_address, addr)
            with self.assertRaises(GuidedJoinError):
                GuidedJoin.load(fresh, passphrase=PASS)

    def test_change_passphrase(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            confirmed_flow(path)
            flow = GuidedJoin.load(path, passphrase=PASS)
            flow.change_passphrase(NEW_PASS)
            with self.assertRaises(GuidedJoinError):
                GuidedJoin.load(path, passphrase=PASS)
            loaded = GuidedJoin.load(path, passphrase=NEW_PASS)
            self.assertEqual(loaded.step, STEP_ADDRESS_CONFIRMED)
            text = read_text(path) + read_text(path + ".bak")
            self.assertNotIn(PASS, text)
            self.assertNotIn(NEW_PASS, text)
            self.assertNotIn(TEST_SEED.hex(), text.lower())

    def test_legacy_plaintext_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guided-state.json")
            _priv, pub, addr = identity_from_seed(TEST_SEED)
            legacy = {
                "version": 1,
                "step": STEP_ADDRESS_CONFIRMED,
                "seed_hex": TEST_SEED.hex(),
                "identity_pub": pub,
                "payout_address": addr,
                "device_th": 1.2,
                "challenge_positions": [3, 11],
                "backup_attempts": 0,
                "restored": False,
                "registration_txid": None,
            }
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(legacy, fh)
            with open(path + ".bak", "w", encoding="utf-8") as fh:
                json.dump(legacy, fh)
            with self.assertRaises(GuidedJoinError) as caught:
                GuidedJoin.load(path)
            self.assertIn("plaintext", str(caught.exception))
            self.assertIn(TEST_SEED.hex(), read_text(path))
            flow = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(flow.payout_address, addr)
            self.assertTrue(flow.migration_warning)
            self.assertIn("plaintext", flow.migration_warning)
            for candidate in (path, path + ".bak"):
                text = read_text(candidate)
                self.assertNotIn("seed_hex", text)
                self.assertNotIn(TEST_SEED.hex(), text.lower())
            loaded = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(loaded.step, STEP_ADDRESS_CONFIRMED)
            self.assertIsNone(loaded.migration_warning)


def make_nodes(config):
    miner = activated_system("v031-miner")
    priv, pub, _addr = keypair_from_seed("v031-miner")
    hub = LocalHub()
    logs = {"a": [], "b": []}
    node_a = Node(
        LocalTransport("local://a", hub), node_id="node-a",
        systems=[miner], system_id=miner["address"],
        wallet_priv=priv, wallet_pub=pub, services=["relay", "mine"],
        log=logs["a"].append, activation_config=config,
    )
    node_b = Node(
        LocalTransport("local://b", hub), node_id="node-b",
        systems=[miner], system_id=miner["address"],
        wallet_priv=priv, wallet_pub=pub, services=["relay"],
        log=logs["b"].append, activation_config=config,
    )
    node_a.start()
    node_b.start()
    node_a.connect("local://b")
    return node_a, node_b, miner, logs


def small_config():
    return ActivationConfig(
        enabled=True, bond_amount=1.0, work_windows=2,
        window_blocks=5, queue_threshold=1000, queue_frac=0.10,
    )


class TestLiveWiring(unittest.TestCase):
    def test_inbox_submit_relays_mines_activates(self):
        config = small_config()
        node_a, node_b, miner, logs = make_nodes(config)
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox")
            path = os.path.join(tmp, "guided-state.json")
            flow, words = confirmed_flow(path)
            ok, message = flow.submit_via_inbox(inbox)
            self.assertTrue(ok, message)
            self.assertEqual(flow.step, STEP_ADDRESS_CONFIRMED)
            self.assertTrue(flow.submission_pending_txid)
            results = process_inbox(node_b, inbox)
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["ok"], results)
            # Relay: miner node holds the pooled registration.
            self.assertIn(flow.submission_pending_txid, node_a.mempool.txs)
            self.assertTrue(flow.check_submission(inbox))
            self.assertEqual(flow.step, STEP_REGISTERED)
            for _ in range(12):
                block, reason = node_a.mine_block()
                self.assertIsNotNone(block, reason)
            self.assertEqual(node_b.chain.height, node_a.chain.height)
            self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
            record = node_b.chain.activation[flow.payout_address]
            self.assertTrue(record["activated"], record)
            status = plain_status(node_b.chain, flow.payout_address, config)
            self.assertEqual(status["bond_filled"], record["escrow"])
            self.assertEqual(status["bond_total"], config.bond_amount)
            self.assertEqual(status["work_blocks"], record["work_blocks"])
            self.assertEqual(status["activated_height"],
                             record["activated_height"])
            self.assertEqual(
                status["spendable_balance"],
                node_b.chain.balances.get(flow.payout_address, 0.0),
            )
            locked = sum(
                int(out["amount"])
                for out in node_b.chain.utxo_set.outputs.values()
                if out["address"] == flow.payout_address
                and not (out["lock"] == "spendable"
                         and node_b.chain.height
                         >= int(out.get("maturity_height", 0)))
            )
            self.assertEqual(status["locked_units"], locked)
            lines = "\n".join(flow.status_lines(node_b.chain, config))
            self.assertIn("Bond filled: 1.00 of 1.00 coins", lines)
            self.assertIn("activated at block", lines)
            blob = "\n".join(logs["a"] + logs["b"]).lower()
            self.assertNotIn(TEST_SEED.hex(), blob)
            self.assertNotIn(PASS, blob)
            for word in set(words):
                self.assertNotIn(word, blob)

    def test_double_submit_rejects_and_duplicate_drop_no_second(self):
        config = small_config()
        node_a, node_b, _miner, _logs = make_nodes(config)
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox")
            flow, _words = confirmed_flow(os.path.join(tmp, "g.json"))
            flow.submit_via_inbox(inbox)
            txid = flow.submission_pending_txid
            # Retry while pending re-queues the identical tx only.
            flow.submit_via_inbox(inbox)
            drops = [n for n in os.listdir(inbox) if n.endswith(".json")]
            self.assertEqual(drops, [txid + ".json"])
            process_inbox(node_b, inbox)
            flow.check_submission(inbox)
            self.assertEqual(flow.step, STEP_REGISTERED)
            with self.assertRaises(GuidedJoinError):
                flow.submit_via_inbox(inbox)
            # Same tx dropped again: node duplicate rejects, pool holds one.
            drop_registration(inbox, flow.registration_tx())
            results = process_inbox(node_b, inbox)
            self.assertFalse(results[0]["ok"])
            self.assertTrue(results[0]["duplicate"], results)
            pooled = [t for t in node_b.mempool.txs.values()
                      if t.get("payout_address") == flow.payout_address]
            self.assertEqual(len(pooled), 1)

    def test_node_down_queues_then_retry_loses_nothing(self):
        config = small_config()
        node_a, node_b, _miner, _logs = make_nodes(config)
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox")
            path = os.path.join(tmp, "g.json")
            flow, _words = confirmed_flow(path)
            flow.submit_via_inbox(inbox)
            # Node down: nobody processes the inbox. State survives
            # a reload with the pending marker and plain retry text.
            loaded = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(loaded.step, STEP_ADDRESS_CONFIRMED)
            self.assertEqual(loaded.submission_pending_txid,
                             flow.submission_pending_txid)
            self.assertFalse(loaded.check_submission(inbox))
            lines = "\n".join(loaded.submission_lines())
            self.assertIn("pending", lines)
            self.assertIn("retry", lines)
            # Node returns: same drop processes, registration lands.
            results = process_inbox(node_b, inbox)
            self.assertTrue(results[0]["ok"], results)
            self.assertTrue(loaded.check_submission(inbox))
            self.assertEqual(loaded.step, STEP_REGISTERED)

    def test_kill_mid_submit_resumes_without_duplicate(self):
        config = small_config()
        node_a, node_b, _miner, _logs = make_nodes(config)
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox")
            path = os.path.join(tmp, "g.json")
            flow, _words = confirmed_flow(path)
            tx = flow.registration_tx()
            # Kill window: pending intent saved, drop never landed.
            flow._record_submission_intent(tx["txid"])
            loaded = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(loaded.submission_pending_txid, tx["txid"])
            loaded.submit_via_inbox(inbox)
            process_inbox(node_b, inbox)
            self.assertTrue(loaded.check_submission(inbox))
            block, reason = node_a.mine_block()
            self.assertIsNotNone(block, reason)
            entries = [e for e in node_a.chain.systems
                       if e["address"] == flow.payout_address]
            self.assertEqual(len(entries), 1)
            # Kill window two: drop landed, receipt never read.
            flow2, _w2 = confirmed_flow(
                os.path.join(tmp, "g2.json"), seed=bytes(range(16, 32)))
            flow2.submit_via_inbox(inbox)
            process_inbox(node_b, inbox)
            loaded2 = GuidedJoin.load(os.path.join(tmp, "g2.json"),
                                      passphrase=PASS)
            self.assertTrue(loaded2.check_submission(inbox))
            self.assertEqual(loaded2.step, STEP_REGISTERED)

    def test_inbox_unreachable_fails_with_retry_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = os.path.join(tmp, "blocker")
            with open(blocker, "w", encoding="utf-8") as fh:
                fh.write("file, not a directory")
            path = os.path.join(tmp, "g.json")
            flow, _words = confirmed_flow(path)
            with self.assertRaises(GuidedJoinError) as caught:
                flow.submit_via_inbox(os.path.join(blocker, "inbox"))
            self.assertIn("retry", str(caught.exception))
            self.assertEqual(flow.step, STEP_ADDRESS_CONFIRMED)
            loaded = GuidedJoin.load(path, passphrase=PASS)
            self.assertTrue(loaded.submission_pending_txid)
            self.assertIn("retry",
                          "\n".join(loaded.submission_lines()))
            inbox = os.path.join(tmp, "inbox")
            loaded.submit_via_inbox(inbox)
            drops = [n for n in os.listdir(inbox) if n.endswith(".json")]
            self.assertEqual(len(drops), 1)

    def test_malformed_drop_rejected_with_receipt(self):
        config = small_config()
        _a, node_b, _miner, _logs = make_nodes(config)
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox")
            os.makedirs(inbox)
            with open(os.path.join(inbox, "junk.json"), "w") as fh:
                fh.write("{not json")
            results = process_inbox(node_b, inbox)
            self.assertEqual(len(results), 1)
            self.assertFalse(results[0]["ok"])
            self.assertNotIn("junk.json", os.listdir(inbox))

    def test_registration_tx_and_receipt_hold_no_secrets(self):
        config = small_config()
        _a, node_b, _miner, _logs = make_nodes(config)
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox")
            flow, words = confirmed_flow(os.path.join(tmp, "g.json"))
            flow.submit_via_inbox(inbox)
            process_inbox(node_b, inbox)
            blob = ""
            for root, _dirs, names in os.walk(inbox):
                for name in names:
                    blob += read_text(os.path.join(root, name))
            lowered = blob.lower()
            self.assertNotIn(TEST_SEED.hex(), lowered)
            self.assertNotIn(PASS, blob)
            priv, _pub, _addr = identity_from_seed(TEST_SEED)
            self.assertNotIn(priv.hex(), lowered)
            for word in set(words):
                self.assertNotIn(word, lowered)


class TestGuidedCliV031(unittest.TestCase):
    def test_cli_create_submit_check_status(self):
        config = small_config()
        node_a, node_b, _miner, _logs = make_nodes(config)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "g.json")
            inbox = os.path.join(tmp, "inbox")
            printed = []
            secrets_iter = iter([PASS, PASS])
            # First pass fails backup typing on purpose; words print
            # once, state stays backup_pending, passphrase unlocks.
            code = guided_cli.main(
                ["create", "--state", path],
                input_fn=lambda prompt: "placeholder",
                secret_input_fn=lambda prompt: next(secrets_iter),
                output_fn=printed.append,
            )
            self.assertNotEqual(code, 0)
            self.assertNotIn(PASS, "\n".join(printed))
            flow = GuidedJoin.load(path, passphrase=PASS)
            words = flow.recovery_words()
            first, second = flow.backup_challenge_positions()
            answers = iter([words[first - 1], words[second - 1]])
            code = guided_cli.main(
                ["resume", "--state", path],
                input_fn=lambda prompt: next(answers),
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0, printed)
            code = guided_cli.main(
                ["confirm", "--state", path],
                input_fn=lambda prompt: flow.payout_address,
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0, printed)
            code = guided_cli.main(
                ["submit", "--state", path, "--inbox", inbox],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0, printed)
            self.assertIn("pending", "\n".join(printed))
            process_inbox(node_b, inbox)
            printed.clear()
            code = guided_cli.main(
                ["submit", "--state", path, "--inbox", inbox],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: PASS,
                output_fn=printed.append,
            )
            self.assertEqual(code, 0, printed)
            self.assertIn("registered", "\n".join(printed))
            loaded = GuidedJoin.load(path, passphrase=PASS)
            self.assertEqual(loaded.step, STEP_REGISTERED)

    def test_cli_wrong_passphrase_no_state_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "g.json")
            confirmed_flow(path)
            before = read_text(path)
            printed = []
            code = guided_cli.main(
                ["resume", "--state", path],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: NEW_PASS,
                output_fn=printed.append,
            )
            self.assertNotEqual(code, 0)
            self.assertEqual(read_text(path), before)
            self.assertNotIn(NEW_PASS, "\n".join(printed))

    def test_cli_restore_new_passphrase(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "g.json")
            words = encode_recovery_words(TEST_SEED)
            secrets_iter = iter([" ".join(words), NEW_PASS, NEW_PASS])
            printed = []
            code = guided_cli.main(
                ["restore", "--state", path],
                input_fn=lambda prompt: "",
                secret_input_fn=lambda prompt: next(secrets_iter),
                output_fn=printed.append,
            )
            self.assertEqual(code, 0, printed)
            flow = GuidedJoin.load(path, passphrase=NEW_PASS)
            _priv, _pub, addr = identity_from_seed(TEST_SEED)
            self.assertEqual(flow.payout_address, addr)
            blob = "\n".join(printed)
            self.assertNotIn(NEW_PASS, blob)
            for word in set(words):
                self.assertNotIn(word, blob.lower())


if __name__ == "__main__":
    unittest.main()
