"""Hybrid Ed25519 + ML-DSA-44 signatures (v035 quantum lane).

Both component signatures must verify. Ed-only, PQ-only, swapped,
truncated, oversized, downgraded, and cross-type replay material
all reject. Paper recovery and the wallet vault restore the
identical hybrid identity from the same single master seed.
"""

import copy
import hashlib
import json
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)
from cryptography.hazmat.primitives.asymmetric.mldsa import (
    MLDSA44PrivateKey,
)

from mutu_p2p.exit_tx import build_exit_tx, validate_exit_tx
from mutu_p2p.guided_join import (
    GuidedJoin,
    decode_recovery_words,
    encode_recovery_words,
    identity_from_seed,
)
from mutu_p2p.persist import wallet_pub_from_priv
from mutu_p2p.registration import build_software_registration
from mutu_p2p.signing import (
    ADDRESS_LEN,
    COMMONS_ADDRESS,
    PUB_HEX_LEN,
    SIG_HEX_LEN,
    address_of_pub,
    create_tx,
    generate_keypair,
    is_valid_address,
    keypair_from_seed,
    legacy_address_of_pub,
    public_from_priv,
    sign_message,
    verify_signature,
)
from mutu_p2p.utxo import (
    LOCK_SPENDABLE,
    UTXOSet,
    create_utxo_tx,
    tx_size_bytes,
    validate_utxo_tx,
)
from mutu_p2p.validation import (
    validate_software_registration,
    validate_tx,
)
from mutu_p2p.wallet_vault import WalletSession


def _components(pub_hex, sig_hex):
    pub = bytes.fromhex(pub_hex)
    sig = bytes.fromhex(sig_hex)
    return pub, sig


class TestHybridBundle(unittest.TestCase):
    def setUp(self):
        self.priv, self.pub, self.addr = keypair_from_seed("quantum-a")
        self.priv_b, self.pub_b, self.addr_b = keypair_from_seed(
            "quantum-b"
        )
        self.msg = b"mutu hybrid test message"
        self.sig = sign_message(self.priv, self.msg)

    def test_sizes_and_address(self):
        self.assertEqual(len(self.pub), PUB_HEX_LEN)
        self.assertEqual(len(self.sig), SIG_HEX_LEN)
        self.assertEqual(len(self.addr), ADDRESS_LEN)
        self.assertTrue(self.addr.startswith("mutu2"))
        self.assertTrue(is_valid_address(self.addr))
        self.assertTrue(is_valid_address(COMMONS_ADDRESS))
        self.assertEqual(address_of_pub(self.pub), self.addr)

    def test_both_signatures_verify(self):
        self.assertTrue(verify_signature(self.pub, self.msg, self.sig))
        self.assertFalse(
            verify_signature(self.pub, b"other message", self.sig)
        )
        self.assertFalse(verify_signature(self.pub_b, self.msg, self.sig))

    def test_random_keypair_roundtrip(self):
        priv, pub, addr = generate_keypair()
        self.assertEqual(len(priv), 32)
        self.assertEqual(public_from_priv(priv), pub)
        self.assertEqual(address_of_pub(pub), addr)
        self.assertTrue(
            verify_signature(pub, self.msg, sign_message(priv, self.msg))
        )

    def test_ed_only_forgery_rejects(self):
        # Attacker with a quantum computer forges Ed25519 perfectly
        # but cannot forge ML-DSA: bundle with valid Ed component
        # and garbage ML-DSA component must reject.
        pub, sig = _components(self.pub, self.sig)
        forged = bytearray(sig)
        forged[-1] ^= 0x01
        self.assertFalse(
            verify_signature(self.pub, self.msg, bytes(forged).hex())
        )
        # Pure legacy Ed25519 signature, old 128-hex shape.
        legacy_priv = Ed25519PrivateKey.from_private_bytes(self.priv)
        legacy_sig = legacy_priv.sign(self.msg).hex()
        self.assertEqual(len(legacy_sig), 128)
        self.assertFalse(
            verify_signature(self.pub, self.msg, legacy_sig)
        )

    def test_pq_only_forgery_rejects(self):
        pub, sig = _components(self.pub, self.sig)
        forged = bytearray(sig)
        forged[10] ^= 0x01  # inside Ed25519 component
        self.assertFalse(
            verify_signature(self.pub, self.msg, bytes(forged).hex())
        )

    def test_swapped_components_reject(self):
        sig_b = sign_message(self.priv_b, self.msg)
        _pub, sig = _components(self.pub, self.sig)
        _pub_b, sig_b_raw = _components(self.pub_b, sig_b)
        # Ed from A, ML-DSA from B.
        mixed = sig[:65] + sig_b_raw[65:]
        self.assertFalse(
            verify_signature(self.pub, self.msg, mixed.hex())
        )
        # Ed from B, ML-DSA from A.
        mixed2 = sig_b_raw[:65] + sig[65:]
        self.assertFalse(
            verify_signature(self.pub, self.msg, mixed2.hex())
        )
        # Whole signature under swapped public key.
        self.assertFalse(verify_signature(self.pub_b, self.msg, self.sig))

    def test_swapped_pubkey_components_reject(self):
        pub, _sig = _components(self.pub, self.sig)
        pub_b, _sig_b = _components(self.pub_b, self.sig)
        # Ed pub from A, ML-DSA pub from B: address changes and
        # signature binding to the bundle hash fails.
        mixed_pub = (pub[:33] + pub_b[33:]).hex()
        self.assertNotEqual(address_of_pub(mixed_pub), self.addr)
        self.assertFalse(
            verify_signature(mixed_pub, self.msg, self.sig)
        )

    def test_truncated_oversized_and_garbage_reject(self):
        for bad_sig in (
            self.sig[:-2],
            self.sig + "00",
            "",
            "zz" * (SIG_HEX_LEN // 2),
            None,
            12345,
            self.sig.upper(),
        ):
            self.assertFalse(
                verify_signature(self.pub, self.msg, bad_sig), bad_sig
            )
        for bad_pub in (
            self.pub[:-2],
            self.pub + "00",
            "",
            None,
            self.pub[:64],  # legacy Ed-only public key shape
        ):
            self.assertFalse(
                verify_signature(bad_pub, self.msg, self.sig), bad_pub
            )
            self.assertEqual(address_of_pub(bad_pub), "")

    def test_version_downgrade_rejects(self):
        pub, sig = _components(self.pub, self.sig)
        for version in (0, 1, 3, 255):
            bad_pub = bytes([version]) + pub[1:]
            bad_sig = bytes([version]) + sig[1:]
            self.assertFalse(
                verify_signature(bad_pub.hex(), self.msg, self.sig)
            )
            self.assertFalse(
                verify_signature(self.pub, self.msg, bad_sig.hex())
            )
        # Legacy truncated address never validates as v2.
        ed_pub_hex = pub[1:33].hex()
        legacy = legacy_address_of_pub(ed_pub_hex)
        self.assertEqual(len(legacy), 40)
        self.assertFalse(is_valid_address(legacy))

    def test_mldsa_seed_derivation_deterministic(self):
        # Same master seed, same hybrid identity, every time.
        self.assertEqual(public_from_priv(self.priv), self.pub)
        self.assertEqual(
            keypair_from_seed("quantum-a")[1:], (self.pub, self.addr)
        )


class TestSurfaces(unittest.TestCase):
    def setUp(self):
        self.priv, self.pub, self.addr = keypair_from_seed("surface-a")
        self.priv_b, self.pub_b, self.addr_b = keypair_from_seed(
            "surface-b"
        )

    def test_legacy_transfer_tx_hybrid(self):
        tx = create_tx(self.priv, self.pub, self.addr_b, 1.0, 0.05)
        self.assertEqual(tx["version"], 2)
        ok, reason = validate_tx(tx, {self.addr: 10.0}, set())
        self.assertTrue(ok, reason)
        # Downgrade version rejects even with valid hybrid sig.
        bad = copy.deepcopy(tx)
        bad["version"] = 1
        ok, _reason = validate_tx(bad, {self.addr: 10.0}, set())
        self.assertFalse(ok)
        # Ed-only signature shape rejects.
        bad = copy.deepcopy(tx)
        bad["signature"] = bad["signature"][:128]
        ok, _reason = validate_tx(bad, {self.addr: 10.0}, set())
        self.assertFalse(ok)

    def test_utxo_tx_hybrid_and_size(self):
        utxo_set = UTXOSet()
        utxo_set.add(
            "funding", 0,
            {"amount": 1_000_000, "address": self.addr,
             "lock": LOCK_SPENDABLE, "maturity_height": 0},
        )
        tx = create_utxo_tx(
            self.priv, self.pub, [("funding", 0)],
            [{"amount": 500_000, "address": self.addr_b},
             {"amount": 480_000, "address": self.addr}],
        )
        self.assertEqual(tx["version"], 2)
        ok, reason, fee = validate_utxo_tx(
            tx, utxo_set, 10, set(), {self.addr}
        )
        self.assertTrue(ok, reason)
        self.assertEqual(fee, 20_000)
        # One hybrid input in JSON hex: pub 2,690 + sig 4,970 chars
        # plus framing. Bounded well under mempool/block caps.
        size = tx_size_bytes(tx)
        self.assertGreater(size, 7_000)
        self.assertLess(size, 9_000)
        # Forged ML-DSA component rejects.
        bad = copy.deepcopy(tx)
        sig = bytearray(bytes.fromhex(bad["inputs"][0]["signature"]))
        sig[-5] ^= 0x02
        bad["inputs"][0]["signature"] = bytes(sig).hex()
        ok, _reason, _fee = validate_utxo_tx(
            bad, utxo_set, 10, set(), {self.addr}
        )
        self.assertFalse(ok)

    def test_registration_hybrid_impersonation_rejects(self):
        reg = build_software_registration(self.priv, self.pub, 1.2)
        self.assertEqual(reg["version"], 2)
        ok, reason = validate_software_registration(reg, [], set())
        self.assertTrue(ok, reason)
        # Impersonation: attacker key signs victim identity content.
        forged = build_software_registration(
            self.priv_b, self.pub, 1.2
        )
        ok, _reason = validate_software_registration(
            forged, [], set()
        )
        self.assertFalse(ok)
        # Downgrade version rejects.
        bad = copy.deepcopy(reg)
        bad["version"] = 1
        ok, _reason = validate_software_registration(bad, [], set())
        self.assertFalse(ok)
        # Registration size stays bounded for the 20/block cap:
        # 20 registrations fit far inside the 2 MB block cap.
        size = len(json.dumps(reg, sort_keys=True).encode())
        self.assertLess(size, 16_384)
        self.assertLess(20 * size, 2 * 1024 * 1024 // 8)

    def test_exit_hybrid_forgery_rejects(self):
        registry = [
            {"address": self.addr, "identity_pub": self.pub}
        ]

        class _Cfg:
            enabled = True

        tx = build_exit_tx(self.priv, self.pub)
        self.assertEqual(tx["version"], 2)
        ok, reason = validate_exit_tx(
            tx, registry, {}, set(), _Cfg()
        )
        self.assertTrue(ok, reason)
        forged = build_exit_tx(self.priv_b, self.pub)
        ok, _reason = validate_exit_tx(
            forged, registry, {}, set(), _Cfg()
        )
        self.assertFalse(ok)
        bad = copy.deepcopy(tx)
        bad["version"] = 1
        ok, _reason = validate_exit_tx(
            bad, registry, {}, set(), _Cfg()
        )
        self.assertFalse(ok)

    def test_cross_type_replay_rejects(self):
        # A registration signature cannot replay as an exit or
        # transfer signature: domains and content differ.
        reg = build_software_registration(self.priv, self.pub, 1.2)
        registry = [
            {"address": self.addr, "identity_pub": self.pub}
        ]

        class _Cfg:
            enabled = True

        exit_tx = build_exit_tx(self.priv, self.pub)
        replay = copy.deepcopy(exit_tx)
        replay["signature"] = reg["identity_sig"]
        ok, _reason = validate_exit_tx(
            replay, registry, {}, set(), _Cfg()
        )
        self.assertFalse(ok)
        tx = create_tx(self.priv, self.pub, self.addr_b, 1.0, 0.05)
        replay_tx = copy.deepcopy(tx)
        replay_tx["signature"] = reg["identity_sig"]
        ok, _reason = validate_tx(
            replay_tx, {self.addr: 10.0}, set()
        )
        self.assertFalse(ok)


class TestRecoveryAndVault(unittest.TestCase):
    def test_paper_words_restore_hybrid_identity(self):
        seed = bytes(range(16))
        words = encode_recovery_words(seed)
        self.assertEqual(decode_recovery_words(words), seed)
        priv, pub, addr = identity_from_seed(seed)
        flow = GuidedJoin(None, device_th=1.2)
        flow.restore_from_words(words)
        self.assertEqual(flow.identity_pub, pub)
        self.assertEqual(flow.payout_address, addr)
        # Restored identity signs hybrid-valid registrations.
        flow.confirm_address(addr)
        reg = flow.registration_tx()
        ok, reason = validate_software_registration(reg, [], set())
        self.assertTrue(ok, reason)

    def test_wallet_vault_restores_hybrid_identity(self):
        priv, pub, addr = keypair_from_seed("vault-quantum")
        session = WalletSession.create(
            priv.hex(), pub, "ab" * 32, "correct horse battery",
            kdf_params={"n": 16384, "r": 8, "p": 1},
        )
        record = session.record()
        restored = WalletSession.from_record(
            record, "correct horse battery", pub
        )
        self.assertEqual(restored.wallet_priv_hex, priv.hex())
        self.assertEqual(
            wallet_pub_from_priv(restored.wallet_priv_hex), pub
        )
        self.assertEqual(address_of_pub(pub), addr)
        sig = sign_message(
            bytes.fromhex(restored.wallet_priv_hex), b"vault"
        )
        self.assertTrue(verify_signature(pub, b"vault", sig))


class TestParserBounds(unittest.TestCase):
    def test_fuzz_signature_parser_never_raises(self):
        priv, pub, _addr = keypair_from_seed("fuzz-quantum")
        sig = sign_message(priv, b"fuzz")
        rng_state = 20261230
        for i in range(300):
            rng_state = (
                rng_state * 6364136223846793005 + 1442695040888963407
            ) % (2 ** 64)
            raw = bytearray(bytes.fromhex(sig))
            pos = rng_state % len(raw)
            raw[pos] ^= (rng_state >> 32) & 0xFF or 1
            mutated = bytes(raw).hex()
            if mutated != sig:
                self.assertFalse(
                    verify_signature(pub, b"fuzz", mutated)
                )
            # Random garbage of assorted shapes.
            garbage = hashlib.sha256(
                str(rng_state).encode()
            ).hexdigest() * (i % 90)
            self.assertFalse(verify_signature(pub, b"fuzz", garbage))
            self.assertFalse(verify_signature(garbage, b"fuzz", sig))


if __name__ == "__main__":
    unittest.main()
