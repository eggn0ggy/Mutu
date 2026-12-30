"""Ed25519 wallet keys and transaction signatures.

Same key format as the testnet: address = "mutu" + first 36 hex chars of
sha256(public key bytes). A transaction signature covers the full
transaction content except the signature field itself.
"""

import hashlib
import secrets

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives import serialization

from .block import canonical_json


def generate_keypair():
    """Return (private key bytes, public key hex, address)."""
    key = Ed25519PrivateKey.generate()
    priv = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    pub = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return priv, pub.hex(), address_of_pub(pub.hex())


def keypair_from_seed(seed):
    """Deterministic demo keypair from a seed string.

    Demo use only. Fixed seeds produce fixed keys, which is what lets two
    demo nodes share one system registry. Production keys are random.
    """
    digest = hashlib.sha256(seed.encode()).digest()
    key = Ed25519PrivateKey.from_private_bytes(digest)
    pub = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return digest, pub.hex(), address_of_pub(pub.hex())


def address_of_pub(pub_hex):
    pub = bytes.fromhex(pub_hex)
    return "mutu" + hashlib.sha256(pub).hexdigest()[:36]


def sign_message(priv_bytes, message_bytes):
    key = Ed25519PrivateKey.from_private_bytes(priv_bytes)
    return key.sign(message_bytes).hex()


def verify_signature(pub_hex, message_bytes, signature_hex):
    """True only for a valid signature. Any error means False."""
    try:
        pub = bytes.fromhex(pub_hex)
        sig = bytes.fromhex(signature_hex)
        key = Ed25519PublicKey.from_public_bytes(pub)
        key.verify(sig, message_bytes)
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
    }
    return hashlib.sha256(canonical_json(content).encode()).hexdigest()


def create_tx(priv_bytes, sender_pub_hex, recipient, amount, fee):
    """Build and sign a transfer transaction."""
    sender = address_of_pub(sender_pub_hex)
    nonce = secrets.token_hex(8)
    txid = compute_txid(sender, recipient, amount, fee, nonce)
    tx = {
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
