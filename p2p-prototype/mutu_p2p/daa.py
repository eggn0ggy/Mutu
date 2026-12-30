"""Direct anonymous attestation scaffolding for the Mutu prototype.

DEFERRED future-upgrade scaffolding, not a launch requirement.
Stock hardware with a software identity must mine, count work,
escrow a bond, and activate with no attestation. Code in this
module stays for a possible future upgrade and grants no mining,
payout, work-counting, or activation advantage in the launch
path.

PROTOTYPE-ONLY construction, not a mainnet scheme. Read this header
before reusing any of it outside the prototype.

Construction: test-issuer Ed25519 credential. One group keypair per
test root. The issuer signs a credential over an identity public key;
a verifier checks that credential against the shared group public
key. Verification proves group membership without revealing which
physical element holds the key, because every member credential
verifies under the same group public key. No unique device
certificate is presented, so no chip serial leaks.

Why this construction is prototype-only:

- The test group seed is published in this file. Anyone reading the
  code can derive the test group private key and forge test
  credentials. Test roots offer no Sybil resistance against a reader
  of the code. Real security comes from vendor roots plus hardware,
  after vendor research, not from test seeds.
- The test issuer issues on request, with no genuineness check.
  Production issuance verifies hardware at manufacture.
- Nullifier derivation is trusted, not proven. The element derives
  the nullifier inside the element API, and verifiers trust that
  derivation. A mainnet scheme (BBS+ or EPID-style zero knowledge)
  must let verifiers check derivation without learning the secret.
  What the prototype does prove: the same element re-attesting
  yields the same nullifier, so double registration is caught by
  duplicate-nullifier rejection, and distinct elements yield
  distinct nullifiers.
- Credential presentation links an identity public key across
  registrations. System actions stay public under that pseudonym,
  as the design allows. The credential reveals nothing about a
  real identity, and the payout key stays separate from identity.

Element interface: generate a key inside the element, sign with it,
attest group membership. The private key material never leaves the
element object: the API exposes signing, never key bytes.
"""

import hashlib
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .block import canonical_json
from .signing import keypair_from_seed, sign_message, verify_signature

BASENAME = "mutu-registration"
TEST_ROOT_ID = "test-root-1"
TEST_GROUP_SEED = "mutu-test-root-1"


def credential_message(root_id, identity_pub):
    """Canonical bytes a group credential signature covers."""
    content = {
        "domain": "mutu-group-credential",
        "identity_pub": identity_pub,
        "root_id": root_id,
    }
    return canonical_json(content).encode()


def attestation_message(identity_pub, root_id, nullifier, group_sig):
    """Canonical bytes an identity signature covers (no identity_sig)."""
    content = {
        "group_sig": group_sig,
        "identity_pub": identity_pub,
        "nullifier": nullifier,
        "root_id": root_id,
    }
    return canonical_json(content).encode()


def compute_registration_txid(identity_pub, root_id, nullifier, payout_address, device_th):
    """Deterministic registration id over content, not signatures.

    Mirrors transfer txids, which cover content and exclude the
    signature field. The same registration content always maps to
    the same txid, so replays are caught by txid dedup.
    """
    content = {
        "device_th": device_th,
        "identity_pub": identity_pub,
        "nullifier": nullifier,
        "payout_address": payout_address,
        "root_id": root_id,
    }
    return hashlib.sha256(canonical_json(content).encode()).hexdigest()


def is_registration(tx):
    return isinstance(tx, dict) and tx.get("type") == "registration"


class SecureElement:
    """Element interface. Implementations hold key material privately.

    Methods:
      identity_pub_hex() -> hex public key of the element identity key
      sign(data) -> hex Ed25519 signature under the identity key
      nullifier() -> hex nullifier for the fixed basename
      attest(root_id, group_sig) -> attestation dict
    """

    def identity_pub_hex(self):
        raise NotImplementedError

    def sign(self, data):
        raise NotImplementedError

    def nullifier(self):
        raise NotImplementedError

    def attest(self, root_id, group_sig):
        raise NotImplementedError


class SoftwareElement(SecureElement):
    """Software stand-in for a secure element (tests and demo runs).

    The secret and the identity private key live only as private
    attributes. No method returns them. Signing happens inside the
    object, mirroring an element that signs but never exports keys.
    """

    def __init__(self, secret):
        self._secret = bytes(secret)
        identity_priv = hashlib.sha256(self._secret + b"|identity").digest()
        self._identity_priv = identity_priv
        # Derive the identity public key from the private bytes.
        key = Ed25519PrivateKey.from_private_bytes(identity_priv)
        pub_bytes = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self._identity_pub = pub_bytes.hex()

    @classmethod
    def from_seed(cls, seed):
        """Deterministic element from a seed string (demo and tests)."""
        return cls(hashlib.sha256(seed.encode()).digest())

    @classmethod
    def generate(cls):
        """Random element (production-shaped, still software)."""
        return cls(secrets.token_bytes(32))

    def secret_hex(self):
        """Secret material for state persistence (software stand-in only).

        A hardware element never exports its secret. The software
        stand-in has no silicon, so the state file is its secure
        storage: persisting the secret here is what lets identity
        survive a restart. Treat the state file like a key file:
        never commit it, never share it.
        """
        return self._secret.hex()

    def identity_pub_hex(self):
        return self._identity_pub

    def sign(self, data):
        return sign_message(self._identity_priv, data)

    def nullifier(self):
        return hashlib.sha256(self._secret + b"|" + BASENAME.encode()).hexdigest()

    def attest(self, root_id, group_sig):
        identity_pub = self._identity_pub
        nullifier = self.nullifier()
        identity_sig = self.sign(
            attestation_message(identity_pub, root_id, nullifier, group_sig)
        )
        return {
            "identity_pub": identity_pub,
            "root_id": root_id,
            "nullifier": nullifier,
            "group_sig": group_sig,
            "identity_sig": identity_sig,
        }


class TestIssuer:
    """Test group issuer. Issues credentials on request (test-only).

    Production issuance verifies hardware at manufacture. Test
    issuance performs no check, and the test group seed is public,
    so test credentials carry no security. They exist to prove the
    protocol: format, verification, nullifier handling, registry sync.
    """

    def __init__(self, root_id, group_priv, group_pub):
        self.root_id = root_id
        self._group_priv = group_priv
        self.group_pub = group_pub

    @classmethod
    def from_seed(cls, root_id, seed):
        priv, pub, _addr = keypair_from_seed(seed)
        return cls(root_id, priv, pub)

    def issue(self, identity_pub):
        """Sign a group credential over an identity public key."""
        return sign_message(
            self._group_priv, credential_message(self.root_id, identity_pub)
        )


def test_issuer():
    """The shared test issuer (deterministic, same on every node)."""
    return TestIssuer.from_seed(TEST_ROOT_ID, TEST_GROUP_SEED)


def _test_group_pub():
    _priv, pub, _addr = keypair_from_seed(TEST_GROUP_SEED)
    return pub


TEST_ROOTS = {TEST_ROOT_ID: _test_group_pub()}


def verify_attestation(att, roots):
    """Check an attestation dict against known roots.

    Returns (ok, reason). Checks root membership, nullifier format,
    group credential, and identity signature. It does NOT verify
    nullifier derivation: derivation is trusted to the element in
    the prototype (see the module header). Duplicate nullifiers are
    caught by the caller against the seen-nullifier set.
    """
    if not isinstance(att, dict):
        return False, "attestation not an object"
    try:
        identity_pub = att["identity_pub"]
        root_id = att["root_id"]
        nullifier = att["nullifier"]
        group_sig = att["group_sig"]
        identity_sig = att["identity_sig"]
    except KeyError as exc:
        return False, "attestation missing field %s" % exc
    if not all(isinstance(v, str) for v in (identity_pub, root_id, nullifier, group_sig, identity_sig)):
        return False, "attestation field type"
    if root_id not in roots:
        return False, "unknown root"
    if len(nullifier) != 64:
        return False, "bad nullifier format"
    try:
        int(nullifier, 16)
    except ValueError:
        return False, "bad nullifier format"
    if not verify_signature(
        roots[root_id], credential_message(root_id, identity_pub), group_sig
    ):
        return False, "bad group signature"
    if not verify_signature(
        identity_pub,
        attestation_message(identity_pub, root_id, nullifier, group_sig),
        identity_sig,
    ):
        return False, "bad identity signature"
    return True, ""


def build_registration(element, root_id, group_sig, payout_address, device_th):
    """Build a registration transaction from an element attestation.

    Registration is fee-free in the prototype: a new system holds no
    balance to pay with, and the bond/activation queue that prices
    registration is deferred scope. The fee field stays present for
    uniform transaction handling; block packing puts registrations
    first regardless of fee.
    """
    att = element.attest(root_id, group_sig)
    txid = compute_registration_txid(
        att["identity_pub"], root_id, att["nullifier"], payout_address, device_th
    )
    return {
        "type": "registration",
        "txid": txid,
        "identity_pub": att["identity_pub"],
        "root_id": root_id,
        "nullifier": att["nullifier"],
        "group_sig": att["group_sig"],
        "identity_sig": att["identity_sig"],
        "payout_address": payout_address,
        "device_th": device_th,
        "fee": 0.0,
    }
