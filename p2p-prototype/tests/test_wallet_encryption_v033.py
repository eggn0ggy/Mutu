"""Node wallet encryption tests (v033).

Simulation only. No hardware, no live network, no real keys.
Test keys and passphrases are fixed throwaway values.
"""

import json
import os
import tempfile
import unittest

from mutu_p2p.daa import SoftwareElement
from mutu_p2p.guided_join import encode_recovery_words, identity_from_seed
from mutu_p2p.node import Node
from mutu_p2p.persist import (
    apply_state,
    load_keys,
    load_state,
    load_wallet_session,
    migrate_state_file,
    save_state,
    state_has_plaintext_keys,
    state_is_encrypted,
)
from mutu_p2p.signing import address_of_pub, keypair_from_seed
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.wallet_vault import (
    UnlockLimiter,
    WalletSession,
    WalletVaultError,
    restore_wallet_from_words,
)

PASS = "correct horse battery staple"
NEW_PASS = "a different passphrase entirely"
FAST_KDF = {"n": 16384, "r": 8, "p": 1}
TEST_SEED = bytes(range(16))


def make_node(priv=None, pub=None, address=None):
    _p, demo_pub, demo_addr = keypair_from_seed("mutu-demo-node-a")
    systems = [{"address": demo_addr, "device_th": 1.2,
                "attested": False, "delegated": False}]
    if address and address != demo_addr:
        systems.append({"address": address, "device_th": 1.2,
                        "attested": False, "delegated": False})
    hub = LocalHub()
    return Node(
        LocalTransport("local://v033", hub), node_id="v033",
        systems=systems, system_id=address or demo_addr,
        wallet_priv=priv, wallet_pub=pub, services=["relay", "mine"],
        log=lambda msg: None,
    )


def read_text(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def save_encrypted(path, node, priv, pub, element_secret=None,
                   passphrase=PASS):
    session = WalletSession.create(
        priv.hex(), pub, element_secret, passphrase, kdf_params=FAST_KDF)
    ok, _w, message = save_state(
        path, node, priv.hex(), pub, element_secret, False,
        sleep=lambda s: None, wallet_session=session)
    assert ok, message
    return session


class TestEncryptedSaveLoad(unittest.TestCase):
    def test_state_holds_ciphertext_only(self):
        priv, pub, address = keypair_from_seed("v033-wallet")
        element = SoftwareElement.from_seed("v033-element")
        node = make_node(priv, pub, address)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            save_encrypted(path, node, priv, pub, element.secret_hex())
            # Second save rotates backup; backup stays encrypted.
            save_encrypted(path, node, priv, pub, element.secret_hex())
            for candidate in (path, path + ".bak"):
                text = read_text(candidate)
                lowered = text.lower()
                self.assertNotIn(priv.hex(), lowered)
                self.assertNotIn(element.secret_hex(), lowered)
                self.assertNotIn(PASS, text)
                self.assertNotIn("wallet_priv", lowered)
                self.assertNotIn("element_secret", lowered)
            data, warning = load_state(path)
            self.assertIsNone(warning)
            self.assertTrue(state_is_encrypted(data))
            self.assertFalse(state_has_plaintext_keys(data))
            self.assertEqual(data["wallet_pub"], pub)

    def test_unlock_roundtrip_and_chain_restore(self):
        priv, pub, address = keypair_from_seed("v033-wallet")
        element = SoftwareElement.from_seed("v033-element")
        node = make_node(priv, pub, address)
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            save_encrypted(path, node, priv, pub, element.secret_hex())
            data, _w = load_state(path)
            saved_priv, saved_pub, saved_secret = load_keys(
                data, passphrase=PASS)
            self.assertEqual(saved_priv, priv.hex())
            self.assertEqual(saved_pub, pub)
            self.assertEqual(saved_secret, element.secret_hex())
            fresh = make_node()
            self.assertIsNone(apply_state(fresh, data))
            self.assertEqual(fresh.chain.height, node.chain.height)
            self.assertEqual(fresh.chain.tip_hash, node.chain.tip_hash)
            self.assertEqual(fresh.chain.balances, node.chain.balances)

    def test_wrong_passphrase_clean_no_partial_no_corruption(self):
        priv, pub, address = keypair_from_seed("v033-wallet")
        node = make_node(priv, pub, address)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            save_encrypted(path, node, priv, pub)
            before = read_text(path)
            data, _w = load_state(path)
            with self.assertRaises(WalletVaultError) as caught:
                load_keys(data, passphrase=NEW_PASS)
            self.assertNotIn(NEW_PASS, str(caught.exception))
            self.assertNotIn(priv.hex(), str(caught.exception))
            self.assertEqual(read_text(path), before)
            # Chain portion still restores; keys stay locked.
            locked_priv, locked_pub, locked_secret = load_keys(data)
            self.assertIsNone(locked_priv)
            self.assertEqual(locked_pub, pub)
            self.assertIsNone(locked_secret)
            fresh = make_node()
            self.assertIsNone(apply_state(fresh, data))

    def test_tampered_ciphertext_and_swapped_pub_fail(self):
        priv, pub, address = keypair_from_seed("v033-wallet")
        node = make_node(priv, pub, address)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            save_encrypted(path, node, priv, pub)
            data, _w = load_state(path)
            bad = json.loads(json.dumps(data))
            raw = bytearray(bytes.fromhex(
                bad["wallet_vault"]["ciphertext"]))
            raw[0] ^= 1
            bad["wallet_vault"]["ciphertext"] = raw.hex()
            with self.assertRaises(WalletVaultError):
                load_keys(bad, passphrase=PASS)
            swapped = json.loads(json.dumps(data))
            _p2, other_pub, _a2 = keypair_from_seed("v033-other")
            swapped["wallet_pub"] = other_pub
            with self.assertRaises(WalletVaultError):
                load_keys(swapped, passphrase=PASS)

    def test_torn_main_recovers_encrypted_backup(self):
        priv, pub, address = keypair_from_seed("v033-wallet")
        node = make_node(priv, pub, address)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            save_encrypted(path, node, priv, pub)
            save_encrypted(path, node, priv, pub)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{torn")
            data, warning = load_state(path)
            self.assertIsNotNone(data)
            self.assertIn("backup", warning)
            saved_priv, _pub, _secret = load_keys(data, passphrase=PASS)
            self.assertEqual(saved_priv, priv.hex())

    def test_short_passphrase_rejected(self):
        priv, pub, _address = keypair_from_seed("v033-wallet")
        with self.assertRaises(WalletVaultError):
            WalletSession.create(priv.hex(), pub, None, "short",
                                 kdf_params=FAST_KDF)


class TestMigration(unittest.TestCase):
    def _legacy_state(self, tmp):
        priv, pub, address = keypair_from_seed("v033-legacy")
        element = SoftwareElement.from_seed("v033-legacy-element")
        node = make_node(priv, pub, address)
        block, reason = node.mine_block()
        self.assertIsNotNone(block, reason)
        path = os.path.join(tmp, "node-state.json")
        for index in range(2):
            if index:
                block, reason = node.mine_block()
                self.assertIsNotNone(block, reason)
            ok, _w, message = save_state(
                path, node, priv.hex(), pub, element.secret_hex(),
                False, sleep=lambda s: None)
            self.assertTrue(ok, message)
        self.assertIn(priv.hex(), read_text(path).lower())
        self.assertIn(priv.hex(), read_text(path + ".bak").lower())
        return path, node, priv, pub, element

    def test_plaintext_migration_scrubs_main_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, node, priv, pub, element = self._legacy_state(tmp)
            session, warning = migrate_state_file(
                path, PASS, kdf_params=FAST_KDF)
            self.assertIsNotNone(session)
            self.assertIn("plaintext", warning)
            for candidate in (path, path + ".bak"):
                lowered = read_text(candidate).lower()
                self.assertNotIn(priv.hex(), lowered)
                self.assertNotIn(element.secret_hex(), lowered)
                self.assertNotIn("wallet_priv", lowered)
            data, _w = load_state(path)
            self.assertTrue(state_is_encrypted(data))
            saved_priv, saved_pub, saved_secret = load_keys(
                data, passphrase=PASS)
            self.assertEqual(saved_priv, priv.hex())
            self.assertEqual(saved_pub, pub)
            self.assertEqual(saved_secret, element.secret_hex())
            fresh = make_node()
            self.assertIsNone(apply_state(fresh, data))
            self.assertEqual(fresh.chain.tip_hash, node.chain.tip_hash)

    def test_migration_idempotent_and_wrong_pass_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _node, priv, _pub, _el = self._legacy_state(tmp)
            migrate_state_file(path, PASS, kdf_params=FAST_KDF)
            before = read_text(path)
            with self.assertRaises(WalletVaultError):
                migrate_state_file(path, NEW_PASS, kdf_params=FAST_KDF)
            self.assertEqual(read_text(path), before)
            session, warning = migrate_state_file(
                path, PASS, kdf_params=FAST_KDF)
            self.assertIsNotNone(session)
            self.assertIsNone(warning)
            data, _w = load_state(path)
            saved_priv, _p, _s = load_keys(data, passphrase=PASS)
            self.assertEqual(saved_priv, priv.hex())

    def test_crash_windows_recover_old_or_new(self):
        # Backup encrypted, main still plaintext: load reads main,
        # keys intact, migration can rerun and finish scrubbing.
        with tempfile.TemporaryDirectory() as tmp:
            path, _node, priv, _pub, _el = self._legacy_state(tmp)
            legacy_main = read_text(path)
            migrate_state_file(path, PASS, kdf_params=FAST_KDF)
            encrypted_backup = read_text(path + ".bak")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(legacy_main)
            with open(path + ".bak", "w", encoding="utf-8") as fh:
                fh.write(encrypted_backup)
            data, _w = load_state(path)
            saved_priv, _p, _s = load_keys(data)
            self.assertEqual(saved_priv, priv.hex())
            migrate_state_file(path, PASS, kdf_params=FAST_KDF)
            self.assertNotIn(priv.hex(), read_text(path).lower())
            self.assertNotIn(priv.hex(), read_text(path + ".bak").lower())
        # Main encrypted, backup still plaintext (interrupted scrub):
        # next encrypted save scrubs the backup.
        with tempfile.TemporaryDirectory() as tmp:
            path, node, priv, pub, element = self._legacy_state(tmp)
            legacy_backup = read_text(path + ".bak")
            session, _warning = migrate_state_file(
                path, PASS, kdf_params=FAST_KDF)
            with open(path + ".bak", "w", encoding="utf-8") as fh:
                fh.write(legacy_backup)
            ok, _w, message = save_state(
                path, node, priv.hex(), pub, element.secret_hex(),
                False, sleep=lambda s: None, wallet_session=session)
            self.assertTrue(ok, message)
            self.assertNotIn(priv.hex(), read_text(path + ".bak").lower())


class TestLockedNode(unittest.TestCase):
    def test_locked_sync_mine_status_no_spend(self):
        priv, pub, address = keypair_from_seed("mutu-demo-node-a")
        locked = make_node(None, pub, address)
        status = locked.status()
        self.assertTrue(status["wallet_locked"])
        self.assertNotIn(PASS, json.dumps(status))
        block, reason = locked.mine_block()
        self.assertIsNotNone(block, reason)
        tx, reason = locked.create_and_broadcast_tx(address, 0.1)
        self.assertIsNone(tx)
        self.assertIn("locked", reason)
        locked.unlock_wallet(priv, pub)
        self.assertFalse(locked.status()["wallet_locked"])
        locked.lock_wallet()
        self.assertTrue(locked.status()["wallet_locked"])
        self.assertIsNone(locked.wallet_priv)

    def test_locked_save_preserves_vault_record(self):
        priv, pub, address = keypair_from_seed("v033-wallet")
        node = make_node(priv, pub, address)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            save_encrypted(path, node, priv, pub)
            data, _w = load_state(path)
            record = data["wallet_vault"]
            locked = make_node(None, pub, address)
            self.assertIsNone(apply_state(locked, data))
            ok, _w2, message = save_state(
                path, locked, None, pub, None, False,
                sleep=lambda s: None, wallet_vault_record=record)
            self.assertTrue(ok, message)
            lowered = read_text(path).lower()
            self.assertNotIn(priv.hex(), lowered)
            data2, _w3 = load_state(path)
            saved_priv, _p, _s = load_keys(data2, passphrase=PASS)
            self.assertEqual(saved_priv, priv.hex())


class TestPaperRecovery(unittest.TestCase):
    def test_words_restore_identical_wallet_new_passphrase(self):
        words = encode_recovery_words(TEST_SEED)
        priv, pub, address = identity_from_seed(TEST_SEED)
        session, restored_address = restore_wallet_from_words(
            words, NEW_PASS, kdf_params=FAST_KDF)
        self.assertEqual(restored_address, address)
        self.assertEqual(session.wallet_priv_hex, priv.hex())
        self.assertEqual(session.wallet_pub, pub)
        record = session.record()
        unlocked = WalletSession.from_record(record, NEW_PASS, pub)
        self.assertEqual(unlocked.wallet_priv_hex, priv.hex())
        with self.assertRaises(WalletVaultError):
            WalletSession.from_record(record, PASS, pub)

    def test_wrong_words_fail_clean(self):
        words = encode_recovery_words(TEST_SEED)
        bad = list(words)
        bad[0], bad[1] = bad[1], bad[0]
        with self.assertRaises(WalletVaultError):
            restore_wallet_from_words(bad, NEW_PASS, kdf_params=FAST_KDF)


class TestUnlockLimiter(unittest.TestCase):
    def test_backoff_after_failures(self):
        sleeps = []
        limiter = UnlockLimiter(max_free_attempts=2, base_delay=0.5,
                                sleep=sleeps.append)
        limiter.record_failure()
        limiter.record_failure()
        self.assertEqual(sleeps, [])
        limiter.record_failure()
        limiter.record_failure()
        self.assertEqual(sleeps, [0.5, 1.0])
        limiter.record_success()
        limiter.record_failure()
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_load_session_uses_limiter(self):
        priv, pub, address = keypair_from_seed("v033-wallet")
        node = make_node(priv, pub, address)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "node-state.json")
            save_encrypted(path, node, priv, pub)
            data, _w = load_state(path)
            sleeps = []
            limiter = UnlockLimiter(max_free_attempts=0, base_delay=0.25,
                                    sleep=sleeps.append)
            with self.assertRaises(WalletVaultError):
                load_wallet_session(data, NEW_PASS, limiter=limiter)
            self.assertEqual(sleeps, [0.25])
            session = load_wallet_session(data, PASS, limiter=limiter)
            self.assertEqual(session.wallet_priv_hex, priv.hex())


class TestRunNodePassphraseSource(unittest.TestCase):
    def test_no_passphrase_cli_argument(self):
        import run_node
        parser = run_node.build_parser()
        flags = {a.option_strings[0] for a in parser._actions
                 if a.option_strings}
        self.assertNotIn("--wallet-passphrase", flags)
        self.assertIn("--wallet-passphrase-env", flags)
        self.assertIn("--unlock-wallet", flags)
        self.assertIn("--locked", flags)

    def test_env_passphrase_resolution(self):
        import run_node
        os.environ["MUTU_TEST_WALLET_PASS"] = PASS
        try:
            value = run_node.resolve_wallet_passphrase(
                env_name="MUTU_TEST_WALLET_PASS", prompt=False)
            self.assertEqual(value, PASS)
        finally:
            del os.environ["MUTU_TEST_WALLET_PASS"]
        with self.assertRaises(ValueError):
            run_node.resolve_wallet_passphrase(
                env_name="MUTU_TEST_WALLET_PASS_MISSING", prompt=False)


if __name__ == "__main__":
    unittest.main()
