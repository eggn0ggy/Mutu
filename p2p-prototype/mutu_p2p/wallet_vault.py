"""Passphrase encryption for node wallet key material (v033).

Same standard primitives as guided seed storage (v031), one
implementation: scrypt key derivation plus ChaCha20-Poly1305
authenticated encryption from the cryptography package, through
seed_vault. No homebrew crypto. Random salt per session, random
nonce per record. Associated data binds ciphertext to the wallet
public key, so a swapped public key or swapped record fails
authentication.

Payload holds wallet private key hex and element secret hex in
one encrypted record. Wallet public key stays plaintext beside
the record: public material, needed for locked operation.

Locked operation, proposal under founder trust instruction,
veto stands: a locked node syncs, relays, reports status, and
mines to the public producer address. Spending, signing, and
registration creation need an unlocked wallet. Producer payout
records carry no signature, so mining locked earns to the same
address and spends later after unlock.

Passphrase handling: passphrase never persists, never logs,
never enters status or diagnose output, and never travels as a
command-line argument. Entry paths are an interactive prompt
or a named environment variable. In-process unlock attempts
back off after repeated failures, proposal under founder trust
instruction, veto stands. Backoff binds one process only: a
copied state file answers to scrypt cost alone, so passphrase
strength carries the real defence.

Forgotten passphrase plus paper recovery words restores the
identical wallet under a fresh passphrase. Forgotten
passphrase plus lost paper means no recovery. No reset path
exists. An unlocked running node holds key material in memory;
encryption protects the file at rest, not a live process.
"""

import json
import secrets
import time

from .seed_vault import (
    DEFAULT_KDF_PARAMS,
    SALT_BYTES,
    decrypt_seed,
    derive_key,
    encrypt_with_key,
    validate_kdf_params,
    validate_passphrase,
)

PAYLOAD_FORMAT = "mutu-node-wallet-payload-1"
AAD_PREFIX = b"mutu-node-wallet-v1:"

# Proposal, veto stands: first failures answer at scrypt speed,
# later failures in one process wait with doubling delay.
UNLOCK_FREE_ATTEMPTS = 2
UNLOCK_BASE_DELAY_SEC = 0.5
UNLOCK_MAX_DELAY_SEC = 30.0


class WalletVaultError(ValueError):
    """Clean wallet vault failure. Message never echoes secrets."""


def _aad(wallet_pub):
    if not isinstance(wallet_pub, str) or not wallet_pub:
        raise WalletVaultError("wallet public key missing")
    return AAD_PREFIX + wallet_pub.encode()


def _payload_bytes(wallet_priv_hex, element_secret_hex):
    return json.dumps(
        {
            "format": PAYLOAD_FORMAT,
            "wallet_priv": wallet_priv_hex,
            "element_secret": element_secret_hex,
        },
        sort_keys=True,
    ).encode()


def _parse_payload(raw):
    try:
        data = json.loads(raw.decode())
    except (ValueError, UnicodeDecodeError):
        raise WalletVaultError("wallet payload malformed")
    if not isinstance(data, dict) or data.get("format") != PAYLOAD_FORMAT:
        raise WalletVaultError("wallet payload malformed")
    priv_hex = data.get("wallet_priv")
    secret_hex = data.get("element_secret")
    if not isinstance(priv_hex, str):
        raise WalletVaultError("wallet payload malformed")
    try:
        if len(bytes.fromhex(priv_hex)) != 32:
            raise WalletVaultError("wallet payload malformed")
        if secret_hex is not None and len(bytes.fromhex(secret_hex)) != 32:
            raise WalletVaultError("wallet payload malformed")
    except ValueError:
        raise WalletVaultError("wallet payload malformed")
    return priv_hex, secret_hex


class UnlockLimiter:
    """In-process unlock backoff. Proposal, veto stands."""

    def __init__(self, max_free_attempts=UNLOCK_FREE_ATTEMPTS,
                 base_delay=UNLOCK_BASE_DELAY_SEC,
                 max_delay=UNLOCK_MAX_DELAY_SEC, sleep=time.sleep):
        self.max_free_attempts = max_free_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep
        self.failures = 0

    def record_failure(self):
        self.failures += 1
        over = self.failures - self.max_free_attempts
        if over > 0:
            delay = min(
                self.base_delay * (2 ** (over - 1)), self.max_delay)
            self._sleep(delay)

    def record_success(self):
        self.failures = 0


class WalletSession:
    """Unlocked wallet material plus derived vault key, memory only.

    Saves inside one process reuse the derived key with a fresh
    nonce each record, matching guided seed storage. Locking
    drops references; memory wiping in a managed runtime stays
    best effort and claims nothing stronger.
    """

    def __init__(self, wallet_priv_hex, wallet_pub, element_secret_hex,
                 key, salt, params):
        self.wallet_priv_hex = wallet_priv_hex
        self.wallet_pub = wallet_pub
        self.element_secret_hex = element_secret_hex
        self._key = key
        self._salt = salt
        self._params = params

    @property
    def locked(self):
        return self._key is None

    def lock(self):
        self.wallet_priv_hex = None
        self.element_secret_hex = None
        self._key = None

    def record(self):
        """Vault record for state storage, fresh nonce."""
        if self.locked:
            raise WalletVaultError("wallet locked")
        return encrypt_with_key(
            _payload_bytes(self.wallet_priv_hex, self.element_secret_hex),
            self._key, self._salt, self._params, _aad(self.wallet_pub),
        )

    @classmethod
    def create(cls, wallet_priv_hex, wallet_pub, element_secret_hex,
               passphrase, kdf_params=None):
        """Fresh session from plaintext material under a passphrase."""
        try:
            validate_passphrase(passphrase)
            params = validate_kdf_params(kdf_params or DEFAULT_KDF_PARAMS)
        except ValueError as exc:
            raise WalletVaultError(str(exc))
        _parse_payload(_payload_bytes(wallet_priv_hex, element_secret_hex))
        salt = secrets.token_bytes(SALT_BYTES)
        key = derive_key(passphrase, salt, params)
        return cls(wallet_priv_hex, wallet_pub, element_secret_hex,
                   key, salt, params)

    @classmethod
    def from_record(cls, record, passphrase, wallet_pub):
        """Unlock a vault record. Wrong passphrase fails cleanly.

        No partial material returns. Error text stays generic and
        never echoes passphrase or key material.
        """
        if not passphrase:
            raise WalletVaultError("passphrase missing")
        try:
            raw, key = decrypt_seed(record, passphrase, _aad(wallet_pub))
        except ValueError:
            raise WalletVaultError(
                "passphrase wrong or wallet record tampered")
        priv_hex, secret_hex = _parse_payload(raw)
        salt = bytes.fromhex(record["salt"])
        params = {"n": record["n"], "r": record["r"], "p": record["p"]}
        return cls(priv_hex, wallet_pub, secret_hex, key, salt, params)

    def change_passphrase(self, new_passphrase, kdf_params=None):
        """Re-encrypt under a fresh passphrase and fresh salt."""
        if self.locked:
            raise WalletVaultError("wallet locked")
        fresh = WalletSession.create(
            self.wallet_priv_hex, self.wallet_pub,
            self.element_secret_hex, new_passphrase,
            kdf_params=kdf_params or self._params,
        )
        self._key, self._salt, self._params = (
            fresh._key, fresh._salt, fresh._params)


def restore_wallet_from_words(words, new_passphrase, kdf_params=None):
    """(session, address) from paper recovery words, fresh passphrase.

    Recovery words restore the identical guided identity wallet.
    Old passphrase plays no part and opens nothing after restore.
    Encoding stays prototype pattern, not BIP39.
    """
    from .guided_join import GuidedJoinError, decode_recovery_words
    from .guided_join import identity_from_seed

    try:
        seed = decode_recovery_words(words)
    except GuidedJoinError:
        raise WalletVaultError("recovery words invalid")
    priv, pub, address = identity_from_seed(seed)
    session = WalletSession.create(
        priv.hex(), pub, None, new_passphrase, kdf_params=kdf_params)
    return session, address
