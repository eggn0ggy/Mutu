"""Software-identity registration for the Mutu prototype (v025).

Launch joining path. A new system generates one hybrid Ed25519 + ML-DSA-44
identity keypair in software (v035), derives the payout address from the identity
public key, and signs one registration transaction. No attestation
field, no vendor credential, and no chip proof take part. Stock
hardware with a software identity registers, counts work, escrows
a bond, and activates under the same rules as every other system.

One key, one address, by design: payout_address must equal the
address derived from identity_pub, and the identity signature
covers the full registration content. Registration of an address
controlled by a different key therefore fails validation.

Registration moves no funds and carries fee 0.0: a new system
holds no balance to pay with. Cost sits in the bond, the credited
work wait, and the activation queue, not in a registration fee.
Funded extra identities stay possible. Bond, wait, and queue
price extra identities; registration prevents none.

Deferred attestation scaffolding stays in daa.py, clearly
labelled, granting no advantage. A registration through that path
and a registration through this path enter the same registry,
under the same activation rules.

Rejoin after exit (v034 launch decision) uses an optional
rejoin_nonce field. Registration content without a nonce is
deterministic, so a same-content rejoin would collide with the
original registration txid in seen history. A nonce registration
carries fresh txid and signature content and validates under
the same rules, subject to exit cooldown in validation.
Registrations without a nonce keep the original field set,
txid, and signing message exactly.
"""

import hashlib

from .block import canonical_json
from .signing import address_of_pub, sign_message

SOFTWARE_KIND = "software"
MAX_SOFTWARE_REGISTRATION_BYTES = 16384
MAX_DEVICE_TH = 1000.0

SOFTWARE_REGISTRATION_FIELDS = frozenset(
    {
        "type",
        "kind",
        "version",
        "txid",
        "identity_pub",
        "payout_address",
        "device_th",
        "fee",
        "identity_sig",
    }
)
SOFTWARE_REGISTRATION_FIELDS_WITH_NONCE = SOFTWARE_REGISTRATION_FIELDS | {
    "rejoin_nonce"
}
MAX_REJOIN_NONCE_LEN = 64


def is_software_registration(tx):
    """True for a registration transaction on the software path."""
    return (
        isinstance(tx, dict)
        and tx.get("type") == "registration"
        and tx.get("kind") == SOFTWARE_KIND
    )


def software_registration_message(
    identity_pub, payout_address, device_th, rejoin_nonce=None
):
    """Canonical bytes an identity signature covers.

    The nonce enters the message only when present, so original
    registrations keep the original signing message exactly.
    """
    content = {
        "device_th": device_th,
        "domain": "mutu-software-registration-v2",
        "version": 2,
        "identity_pub": identity_pub,
        "payout_address": payout_address,
    }
    if rejoin_nonce is not None:
        content["rejoin_nonce"] = rejoin_nonce
    return canonical_json(content).encode()


def compute_software_registration_txid(
    identity_pub, payout_address, device_th, rejoin_nonce=None
):
    """Deterministic registration id over content, not signatures.

    The same registration content always maps to the same txid, so
    replays are caught by txid dedup and duplicate-identity checks.
    A rejoin nonce enters the content only when present, giving a
    post-exit rejoin a fresh txid beside the original.
    """
    content = {
        "device_th": device_th,
        "identity_pub": identity_pub,
        "kind": SOFTWARE_KIND,
        "payout_address": payout_address,
        "type": "registration",
        "version": 2,
    }
    if rejoin_nonce is not None:
        content["rejoin_nonce"] = rejoin_nonce
    return hashlib.sha256(canonical_json(content).encode()).hexdigest()


def build_software_registration(
    priv_bytes, identity_pub, device_th, rejoin_nonce=None
):
    """Build and sign one software-identity registration transaction.

    priv_bytes stays with the caller. The transaction carries the
    public key, the derived payout address, the declared device
    rate, and the identity signature. Nothing else, apart from an
    optional rejoin_nonce for registration after exit cooldown.
    """
    payout_address = address_of_pub(identity_pub)
    txid = compute_software_registration_txid(
        identity_pub, payout_address, device_th, rejoin_nonce
    )
    signature = sign_message(
        priv_bytes,
        software_registration_message(
            identity_pub, payout_address, device_th, rejoin_nonce
        ),
    )
    tx = {
        "type": "registration",
        "kind": SOFTWARE_KIND,
        "version": 2,
        "txid": txid,
        "identity_pub": identity_pub,
        "payout_address": payout_address,
        "device_th": device_th,
        "fee": 0.0,
        "identity_sig": signature,
    }
    if rejoin_nonce is not None:
        tx["rejoin_nonce"] = rejoin_nonce
    return tx
