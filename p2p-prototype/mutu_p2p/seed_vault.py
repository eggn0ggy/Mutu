"""Passphrase encryption for the guided-join identity seed (v031).

Standard primitives only, from the cryptography package: scrypt
key derivation plus ChaCha20-Poly1305 authenticated encryption.
No homebrew crypto. Random 16-byte salt and random 12-byte nonce
per encryption record. Associated data binds ciphertext to the
identity public key, so a swapped public key or swapped record
fails authentication.

Parameter status: proposal under founder trust instruction,
veto stands. scrypt n=65536, r=8, p=1 uses 64 MB during
derivation and takes a fraction of a second on a desktop CPU;
Pi-class hardware takes longer, on the order of seconds.
Unlock happens once per command; saves inside one process reuse
the derived key with a fresh nonce each time. Stored parameters
honor bounds on load, so a hostile state file cannot force
unbounded derivation work.

Passphrase handling: NFC-normalized, UTF-8 encoded, minimum
8 characters at set time (proposal). Passphrase never persists
and never logs. Forgotten passphrase plus paper recovery words
restores the identical identity under a new passphrase.
Forgotten passphrase plus lost paper means no recovery. No
reset path exists.
"""

import secrets
import unicodedata

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

VAULT_FORMAT = "mutu-seed-vault-1"
KDF_NAME = "scrypt"
CIPHER_NAME = "chacha20poly1305"
SALT_BYTES = 16
NONCE_BYTES = 12
KEY_BYTES = 32
MIN_PASSPHRASE_CHARS = 8
MAX_PASSPHRASE_CHARS = 1024

# Proposal, veto stands. See module docstring for timing notes.
DEFAULT_KDF_PARAMS = {"n": 65536, "r": 8, "p": 1}

# Load-time bounds for stored parameters. A record outside
# bounds rejects before any derivation work runs.
_KDF_BOUNDS = {
    "n": (16384, 1048576),
    "r": (1, 32),
    "p": (1, 8),
}
_MAX_KDF_MEMORY = 256 * 1024 * 1024


def validate_passphrase(passphrase):
    """Clean passphrase shape check. Error never echoes input."""
    if not isinstance(passphrase, str):
        raise ValueError("passphrase must be text")
    if len(passphrase) < MIN_PASSPHRASE_CHARS:
        raise ValueError(
            "passphrase needs at least %d characters"
            % MIN_PASSPHRASE_CHARS
        )
    if len(passphrase) > MAX_PASSPHRASE_CHARS:
        raise ValueError("passphrase too long")
    return passphrase


def _passphrase_bytes(passphrase):
    if not isinstance(passphrase, str) or not passphrase:
        raise ValueError("passphrase missing")
    if len(passphrase) > MAX_PASSPHRASE_CHARS:
        raise ValueError("passphrase too long")
    return unicodedata.normalize("NFC", passphrase).encode("utf-8")


def validate_kdf_params(params):
    """Bounded scrypt parameters or ValueError, before any work."""
    if not isinstance(params, dict):
        raise ValueError("kdf parameters malformed")
    clean = {}
    for name, (low, high) in _KDF_BOUNDS.items():
        value = params.get(name)
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < low
            or value > high
        ):
            raise ValueError("kdf parameter out of bounds")
        clean[name] = value
    if clean["n"] & (clean["n"] - 1):
        raise ValueError("kdf parameter out of bounds")
    if 128 * clean["r"] * clean["n"] > _MAX_KDF_MEMORY:
        raise ValueError("kdf parameter out of bounds")
    return clean


def derive_key(passphrase, salt, params):
    clean = validate_kdf_params(params)
    kdf = Scrypt(
        salt=salt, length=KEY_BYTES,
        n=clean["n"], r=clean["r"], p=clean["p"],
    )
    return kdf.derive(_passphrase_bytes(passphrase))


def encrypt_with_key(seed, key, salt, params, aad):
    """Vault record from an already-derived key, fresh nonce."""
    nonce = secrets.token_bytes(NONCE_BYTES)
    ciphertext = ChaCha20Poly1305(key).encrypt(nonce, bytes(seed), aad)
    clean = validate_kdf_params(params)
    return {
        "format": VAULT_FORMAT,
        "kdf": KDF_NAME,
        "n": clean["n"],
        "r": clean["r"],
        "p": clean["p"],
        "salt": salt.hex(),
        "cipher": CIPHER_NAME,
        "nonce": nonce.hex(),
        "ciphertext": ciphertext.hex(),
    }


def encrypt_seed(seed, passphrase, aad, kdf_params=None):
    """Vault record for seed bytes under passphrase."""
    validate_passphrase(passphrase)
    params = validate_kdf_params(kdf_params or DEFAULT_KDF_PARAMS)
    salt = secrets.token_bytes(SALT_BYTES)
    key = derive_key(passphrase, salt, params)
    return encrypt_with_key(seed, key, salt, params, aad)


def _hex_field(record, name, expected_len=None):
    value = record.get(name)
    if not isinstance(value, str):
        raise ValueError("vault record malformed")
    try:
        raw = bytes.fromhex(value)
    except ValueError:
        raise ValueError("vault record malformed")
    if expected_len is not None and len(raw) != expected_len:
        raise ValueError("vault record malformed")
    return raw


def decrypt_seed(record, passphrase, aad):
    """(seed, derived key) from a vault record.

    Wrong passphrase, tampered ciphertext, salt, nonce, or
    associated data all raise ValueError with one generic
    message. No partial seed returns.
    """
    if not isinstance(record, dict):
        raise ValueError("vault record malformed")
    if record.get("format") != VAULT_FORMAT:
        raise ValueError("vault record malformed")
    if record.get("kdf") != KDF_NAME or record.get("cipher") != CIPHER_NAME:
        raise ValueError("vault record malformed")
    params = validate_kdf_params(record)
    salt = _hex_field(record, "salt", SALT_BYTES)
    nonce = _hex_field(record, "nonce", NONCE_BYTES)
    ciphertext = _hex_field(record, "ciphertext")
    if len(ciphertext) < 17:
        raise ValueError("vault record malformed")
    key = derive_key(passphrase, salt, params)
    try:
        seed = ChaCha20Poly1305(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag:
        raise ValueError("passphrase wrong or vault record tampered")
    return seed, key
