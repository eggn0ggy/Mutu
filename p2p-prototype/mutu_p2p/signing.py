"""Hybrid Ed25519 + ML-DSA-44 wallet keys and signatures (v035).

Quantum-resistance lane. A large quantum computer running Shor's
algorithm breaks Ed25519 signature maths, so every signature now
carries two independent signatures and both must verify:

- Ed25519 (classical, 64-byte signature), and
- ML-DSA-44 (FIPS 204 post-quantum, 2,420-byte signature),
  through the maintained ``cryptography`` package. No homebrew
  cryptography stands anywhere in this module.

Breaking one scheme gains an attacker nothing while the other
holds. No absolute resistance claim stands: future cryptanalysis
can weaken either scheme, which is why every bundle, address, and
transaction format below carries an explicit version, so a later
migration is a planned format change instead of an emergency.

Key material stays one 32-byte master seed. Domain-separated
SHA-256 derivation splits the master seed into an Ed25519 seed and
an ML-DSA seed, so paper recovery words, the encrypted wallet
vault, and deterministic demo seeds keep restoring the identical
hybrid identity from the same single secret. The master seed
never appears in any transaction.

Wire formats (hex encoded in JSON, exact lengths enforced):

- Public bundle v2: 0x02 || Ed25519 pub (32) || ML-DSA-44 pub
  (1,312) = 1,345 bytes.
- Signature bundle v2: 0x02 || Ed25519 sig (64) || ML-DSA-44 sig
  (2,420) = 2,485 bytes.
- Address v2: "mutu2" + full 64-hex SHA-256 commitment over the
  versioned public bundle. The pre-v035 address truncated the
  hash to 36 hex chars (144 bits); v2 keeps all 256 bits.

Signed bytes bind the public bundle: both signatures cover
domain || sha256(public bundle) || message, and ML-DSA also
receives a context string. A signature therefore cannot replay
under a swapped public key, and the two component signatures
cannot be mixed across identities or message types that carry
their own domain in the message.

Legacy Ed25519-only material (pre-v035) verifies nowhere in
consensus. ``legacy_address_of_pub`` exists only so migration
tooling and tests can name the old format. Launch has not
happened and no dormant coins exist, so the migration story is
simple: fresh identities use v2 from genesis; old testnet state
does not carry over.

SHA-256 proof-of-work stands unchanged. Grover's algorithm gives
a square-root speedup against hash search, not a break, and
difficulty retarget plus the credited-work cap, bond, wait, and
queue bound any quantum miner to the same capped system rules.
"""

import hashlib
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.mldsa import (
    MLDSA44PrivateKey,
    MLDSA44PublicKey,
)

from .block import canonical_json

SIG_VERSION = 2
MASTER_SEED_BYTES = 32
ED_PUB_BYTES = 32
ED_SIG_BYTES = 64
MLDSA_PUB_BYTES = 1312
MLDSA_SIG_BYTES = 2420
PUB_BUNDLE_BYTES = 1 + ED_PUB_BYTES + MLDSA_PUB_BYTES
SIG_BUNDLE_BYTES = 1 + ED_SIG_BYTES + MLDSA_SIG_BYTES
PUB_HEX_LEN = PUB_BUNDLE_BYTES * 2
SIG_HEX_LEN = SIG_BUNDLE_BYTES * 2
ADDRESS_PREFIX = "mutu2"
ADDRESS_LEN = len(ADDRESS_PREFIX) + 64
COMMONS_ADDRESS = ADDRESS_PREFIX + "0" * 64
TX_VERSION = 2

_ED_DOMAIN = b"mutu-hybrid-v2-ed25519-seed"
_MLDSA_DOMAIN = b"mutu-hybrid-v2-ml-dsa-44-seed"
_SIGN_DOMAIN = b"mutu-hybrid-sig-v2"
_MLDSA_CONTEXT = b"mutu-hybrid-v2"
_ADDRESS_DOMAIN = b"mutu-address-v2"

_HEX = set("0123456789abcdef")


def _derive(master_seed):
    """(Ed25519 key, ML-DSA-44 key) from one 32-byte master seed."""
    if not isinstance(master_seed, (bytes, bytearray)) or len(
        master_seed
    ) != MASTER_SEED_BYTES:
        raise ValueError("master seed must hold exactly 32 bytes")
    master = bytes(master_seed)
    ed = Ed25519PrivateKey.from_private_bytes(
        hashlib.sha256(_ED_DOMAIN + master).digest()
    )
    mldsa = MLDSA44PrivateKey.from_seed_bytes(
        hashlib.sha256(_MLDSA_DOMAIN + master).digest()
    )
    return ed, mldsa


def _pub_bundle(ed_key, mldsa_key):
    ed_pub = ed_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    mldsa_pub = mldsa_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return bytes([SIG_VERSION]) + ed_pub + mldsa_pub


def public_from_priv(priv_bytes):
    """Hybrid public bundle hex for a 32-byte master seed."""
    ed, mldsa = _derive(priv_bytes)
    return _pub_bundle(ed, mldsa).hex()


def generate_keypair():
    """Return (master seed bytes, public bundle hex, address)."""
    master = secrets.token_bytes(MASTER_SEED_BYTES)
    pub = public_from_priv(master)
    return master, pub, address_of_pub(pub)


def keypair_from_seed(seed):
    """Deterministic demo keypair from a seed string.

    Demo use only. Fixed seeds produce fixed keys, which is what
    lets two demo nodes share one system registry. Production
    keys are random master seeds.
    """
    master = hashlib.sha256(seed.encode()).digest()
    pub = public_from_priv(master)
    return master, pub, address_of_pub(pub)


def _parse_pub(pub_hex):
    """(ed_pub_bytes, mldsa_pub_bytes) or None on any defect."""
    if (
        not isinstance(pub_hex, str)
        or len(pub_hex) != PUB_HEX_LEN
        or any(ch not in _HEX for ch in pub_hex)
    ):
        return None
    try:
        raw = bytes.fromhex(pub_hex)
    except ValueError:
        return None
    if len(raw) != PUB_BUNDLE_BYTES or raw[0] != SIG_VERSION:
        return None
    return raw[1:1 + ED_PUB_BYTES], raw[1 + ED_PUB_BYTES:]


def _parse_sig(signature_hex):
    """(ed_sig_bytes, mldsa_sig_bytes) or None on any defect."""
    if (
        not isinstance(signature_hex, str)
        or len(signature_hex) != SIG_HEX_LEN
        or any(ch not in _HEX for ch in signature_hex)
    ):
        return None
    try:
        raw = bytes.fromhex(signature_hex)
    except ValueError:
        return None
    if len(raw) != SIG_BUNDLE_BYTES or raw[0] != SIG_VERSION:
        return None
    return raw[1:1 + ED_SIG_BYTES], raw[1 + ED_SIG_BYTES:]


def is_valid_pub_hex(pub_hex):
    return _parse_pub(pub_hex) is not None


def is_valid_sig_hex(signature_hex):
    return _parse_sig(signature_hex) is not None


def is_valid_address(value):
    return (
        isinstance(value, str)
        and len(value) == ADDRESS_LEN
        and value.startswith(ADDRESS_PREFIX)
        and all(ch in _HEX for ch in value[len(ADDRESS_PREFIX):])
    )


def address_of_pub(pub_hex):
    """Versioned full-hash address, or empty string on bad input.

    Empty string never equals a real address, so comparisons in
    validation fail closed on malformed key material.
    """
    if _parse_pub(pub_hex) is None:
        return ""
    digest = hashlib.sha256(
        _ADDRESS_DOMAIN + bytes.fromhex(pub_hex)
    ).hexdigest()
    return ADDRESS_PREFIX + digest


def legacy_address_of_pub(ed_pub_hex):
    """Pre-v035 truncated address. Migration naming only.

    Nothing in consensus accepts this format. The helper exists
    so migration notes and downgrade tests can construct the old
    shape explicitly instead of guessing at it.
    """
    pub = bytes.fromhex(ed_pub_hex)
    return "mutu" + hashlib.sha256(pub).hexdigest()[:36]


def _signed_bytes(pub_bundle_bytes, message_bytes):
    return (
        _SIGN_DOMAIN
        + b"\x00"
        + hashlib.sha256(pub_bundle_bytes).digest()
        + b"\x00"
        + bytes(message_bytes)
    )


def sign_message(priv_bytes, message_bytes):
    """Hybrid signature bundle hex. Both schemes sign."""
    ed, mldsa = _derive(priv_bytes)
    pub_bundle = _pub_bundle(ed, mldsa)
    payload = _signed_bytes(pub_bundle, message_bytes)
    ed_sig = ed.sign(payload)
    mldsa_sig = mldsa.sign(payload, context=_MLDSA_CONTEXT)
    bundle = bytes([SIG_VERSION]) + ed_sig + mldsa_sig
    return bundle.hex()


def verify_signature(pub_hex, message_bytes, signature_hex):
    """True only when BOTH component signatures verify.

    Any defect (wrong version, wrong length, non-hex, swapped
    component, one scheme forged) means False. Never raises.
    """
    try:
        parsed_pub = _parse_pub(pub_hex)
        parsed_sig = _parse_sig(signature_hex)
        if parsed_pub is None or parsed_sig is None:
            return False
        if not isinstance(message_bytes, (bytes, bytearray)):
            return False
        ed_pub, mldsa_pub = parsed_pub
        ed_sig, mldsa_sig = parsed_sig
        payload = _signed_bytes(bytes.fromhex(pub_hex), message_bytes)
        Ed25519PublicKey.from_public_bytes(ed_pub).verify(
            ed_sig, payload
        )
        MLDSA44PublicKey.from_public_bytes(mldsa_pub).verify(
            mldsa_sig, payload, context=_MLDSA_CONTEXT
        )
        return True
    except Exception:
        return False


def tx_signing_message(tx):
    """Canonical message a transaction signature covers."""
    content = {k: v for k, v in tx.items() if k != "signature"}
    return canonical_json(content).encode()


def compute_txid(sender, recipient, amount, fee, nonce):
    content = {
        "sender": sender,
        "recipient": recipient,
        "amount": amount,
        "fee": fee,
        "nonce": nonce,
        "version": TX_VERSION,
    }
    return hashlib.sha256(canonical_json(content).encode()).hexdigest()


def create_tx(priv_bytes, sender_pub_hex, recipient, amount, fee):
    """Build and sign a version-2 transfer transaction."""
    sender = address_of_pub(sender_pub_hex)
    nonce = secrets.token_hex(8)
    txid = compute_txid(sender, recipient, amount, fee, nonce)
    tx = {
        "version": TX_VERSION,
        "txid": txid,
        "sender": sender,
        "sender_pub": sender_pub_hex,
        "recipient": recipient,
        "amount": amount,
        "fee": fee,
        "nonce": nonce,
        "signature": "",
    }
    tx["signature"] = sign_message(priv_bytes, tx_signing_message(tx))
    return tx
