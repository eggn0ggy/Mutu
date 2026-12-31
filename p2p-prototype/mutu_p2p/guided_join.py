"""Guided join setup for the Mutu prototype (v027, v031 wiring).

Design status: proposal under founder trust instruction.
Veto stands. Simulation only. No hardware takes part.

Flow order is fixed: create system, paper backup verification,
payout address confirmation, registration submission, plain
status. Backup verification cannot be skipped: address
confirmation, registration transaction creation, and registration
submission all reject before backup verification passes. No skip
path exists in the state machine.

Identity generation happens locally. A 16-byte seed generates
the hybrid Ed25519 + ML-DSA-44 identity key (v035) on
the local machine. Seed and private
key stay in local process memory and the local guided state
file. Registration transaction carries public key, derived
payout address, declared device rate, and identity signature
only. Payout address derives from the identity public key, so
address and identity are the same key, matching v025 software
registration rules exactly. No registration, payout, queue, cap,
or issuance rule changes here.

Recovery words use a prototype encoding, not BIP39-compatible:
18 words from a fixed 256-word list, 16 seed words plus 2
checksum words, one byte per word. No standard wordlist exists
in prototype dependencies, and no compatibility claim stands.
Paper words restore the identical identity and payout address
on a fresh machine. Wrong, missing, extra, unknown, or swapped
words fail checksum or shape checks cleanly, with no partial
restore and no echo of typed words in error text.

Seed storage (v031): guided state file version 2 holds the
seed encrypted under a passphrase, scrypt plus
ChaCha20-Poly1305 from the cryptography package, random salt
and nonce, ciphertext bound to the identity public key.
Parameters and passphrase minimum stand as proposals under
founder trust instruction, veto stands; see seed_vault.py.
Passphrase never persists and never logs. Wrong passphrase or
tampered ciphertext fails cleanly with no partial state and no
backup-file fallback. A torn main file still recovers the
encrypted last-good backup. Version 1 plaintext state migrates
only through an explicit passphrase load, with a warning, and
migration rewrites main and backup files encrypted. Forgotten
passphrase plus paper words restores the identical identity
under a new passphrase. Forgotten passphrase plus lost paper
means no recovery. Node wallet key storage in node state stays
plaintext prototype pattern, unchanged here; guided seed
encryption covers the guided state file only.

Live wiring (v031): submit_via_inbox queues the signed
registration in a local file-drop inbox directory. A running
node polls the directory and submits through the normal pool
and relay path. Pending intent saves before the drop, so a
kill mid-submit or a node-down window resumes with the
identical transaction and never a second registration.
Transport is a shared local directory only; no socket or RPC
submit path exists. Recovery words never persist in the state
file, registration transaction, inbox, receipt, or status
output. Module contains no logging calls.
"""

import hashlib
import json
import math
import os
import secrets
import time

from .activation import ActivationConfig, count_activated
from .persist import wallet_pub_from_priv, write_atomic
from .params import MAX_GUIDED_STATE_BYTES
from .registration import MAX_DEVICE_TH, build_software_registration
from .seed_vault import (
    DEFAULT_KDF_PARAMS,
    decrypt_seed,
    derive_key,
    encrypt_with_key,
    validate_kdf_params,
    validate_passphrase,
)
from .signing import address_of_pub
from .submit_inbox import drop_registration, read_receipt
from .utxo import LOCK_BOND, LOCK_ESCROW, LOCK_SPENDABLE, from_units

ENCODING_LABEL = "prototype recovery-word encoding, not BIP39-compatible"
SEED_BYTES = 16
CHECKSUM_BYTES = 2
RECOVERY_WORD_COUNT = SEED_BYTES + CHECKSUM_BYTES
STATE_VERSION = 2
LEGACY_STATE_VERSION = 1
MIGRATION_WARNING = (
    "Warning: legacy guided state held the identity seed in "
    "plaintext. State now stands encrypted under the passphrase. "
    "Old copies, backups, or synced folders can still hold the "
    "plaintext seed; deletion of old copies stays a manual step."
)
WORK_DAYS_TOTAL = 56.0

STEP_START = "start"
STEP_BACKUP_PENDING = "backup_pending"
STEP_BACKUP_VERIFIED = "backup_verified"
STEP_ADDRESS_CONFIRMED = "address_confirmed"
STEP_REGISTERED = "registered"
_STEPS = frozenset(
    {
        STEP_START,
        STEP_BACKUP_PENDING,
        STEP_BACKUP_VERIFIED,
        STEP_ADDRESS_CONFIRMED,
        STEP_REGISTERED,
    }
)

BACKUP_WARNING_LINES = (
    "Write recovery words on paper, in order, with numbers.",
    "Paper copy only. No photo copy. No cloud copy. No email copy.",
    "Stolen paper means stolen identity. Store paper like cash.",
    "Loss of paper plus loss of machine means no recovery.",
    "Forgotten passphrase plus paper words restores identity.",
    "Forgotten passphrase plus lost paper means no recovery.",
    "No reset path exists. No admin key exists.",
    "Backup verification comes next and cannot be skipped.",
)

# Fixed 256-word prototype list. One word encodes one byte.
# Order is part of the encoding: changing order or spelling
# changes every restored identity. List stays frozen for v027.
WORDLIST = (
    "acorn", "amber", "anchor", "apple", "apricot", "arch", "arrow",
    "aspen", "atlas", "autumn", "avocado", "bacon", "badge", "bamboo",
    "banana", "banner",
    "barley", "basket", "beacon", "beaver", "berry", "birch",
    "biscuit", "blanket", "blossom", "bolt", "bonnet", "border",
    "bottle", "boulder", "branch", "brass",
    "bread", "bridge", "brook", "bucket", "butter", "button", "cabin",
    "cactus", "camel", "candle", "canyon", "caramel", "carpet",
    "carrot", "castle", "cedar",
    "chalk", "cherry", "chestnut", "chimney", "cinnamon", "circle",
    "citrus", "cliff", "clover", "cobalt", "coconut", "coffee",
    "compass", "copper", "coral", "corn",
    "cottage", "cotton", "coyote", "cradle", "crane", "creek",
    "cricket", "crystal", "cucumber", "curtain", "cushion", "cypress",
    "daisy", "dawn", "desert", "diamond",
    "dolphin", "domino", "donkey", "dragon", "drum", "dune", "eagle",
    "earth", "easel", "ebony", "echo", "eclipse", "elbow", "elm",
    "ember", "emerald",
    "falcon", "feather", "fennel", "fern", "fig", "finch", "fir",
    "flannel", "flint", "flower", "flute", "fog", "forest", "fossil",
    "fountain", "foxglove",
    "garden", "garlic", "garnet", "glacier", "glove", "goat",
    "golden", "goose", "granite", "grape", "gravel", "grove",
    "guitar", "harbor", "harvest", "hazel",
    "heather", "hedgehog", "helmet", "heron", "hickory", "hill",
    "holly", "honey", "horizon", "horn", "horse", "igloo", "indigo",
    "iris", "island", "ivory",
    "jacket", "jasmine", "jasper", "jewel", "juniper", "kangaroo",
    "kayak", "kettle", "keystone", "kite", "kiwi", "ladder",
    "lagoon", "lake", "lantern", "larch",
    "laurel", "lava", "lavender", "leaf", "lemon", "leopard",
    "lettuce", "lily", "lime", "linen", "lion", "lobster", "lodge",
    "lotus", "lumber", "lunar",
    "magnet", "mango", "maple", "marble", "marsh", "meadow", "melon",
    "mesa", "meteor", "mint", "mirror", "mist", "mitten", "monarch",
    "monkey", "moss",
    "mulberry", "mushroom", "mustard", "nectar", "needle", "nest",
    "nettle", "nickel", "night", "nutmeg", "oak", "oasis", "ocean",
    "olive", "onyx", "opal",
    "orange", "orchard", "orchid", "otter", "owl", "oyster", "paddle",
    "palace", "palm", "pancake", "panda", "papaya", "parcel",
    "parsley", "parsnip", "pasture",
    "quarry", "quartz", "queen", "quilt", "rabbit", "raccoon",
    "radish", "rainbow", "raisin", "ranch", "raspberry", "raven",
    "reed", "ribbon", "ridge", "river",
    "robin", "rocket", "rose", "rosemary", "rowan", "ruby", "saddle",
    "saffron", "sage", "sail", "salmon", "salt", "sandstone",
    "sapphire", "sardine", "satin",
)
_WORD_INDEX = {word: index for index, word in enumerate(WORDLIST)}


class GuidedJoinError(Exception):
    """Clean guided-join failure. Message never echoes secrets."""


def _checksum(seed):
    digest = hashlib.sha256(b"mutu-recovery-checksum-v1" + seed).digest()
    return digest[:CHECKSUM_BYTES]


def encode_recovery_words(seed):
    """Recovery words for a 16-byte seed. Prototype encoding."""
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != SEED_BYTES:
        raise GuidedJoinError("seed must hold exactly 16 bytes")
    payload = bytes(seed) + _checksum(bytes(seed))
    return [WORDLIST[byte] for byte in payload]


def decode_recovery_words(words):
    """Seed bytes from recovery words. Clean failure on any defect.

    Wrong, missing, extra, unknown, or swapped words reject.
    Error text never echoes typed words.
    """
    if isinstance(words, str):
        parts = words.split()
    elif isinstance(words, (list, tuple)):
        parts = list(words)
    else:
        raise GuidedJoinError("recovery words have wrong shape")
    if len(parts) != RECOVERY_WORD_COUNT:
        raise GuidedJoinError(
            "recovery words must hold exactly %d words" % RECOVERY_WORD_COUNT
        )
    payload = bytearray()
    for part in parts:
        if not isinstance(part, str):
            raise GuidedJoinError("recovery words have wrong shape")
        index = _WORD_INDEX.get(part.strip().lower())
        if index is None:
            raise GuidedJoinError("recovery word not in prototype word list")
        payload.append(index)
    seed = bytes(payload[:SEED_BYTES])
    if bytes(payload[SEED_BYTES:]) != _checksum(seed):
        raise GuidedJoinError("recovery words fail checksum")
    return seed


def identity_from_seed(seed):
    """(private bytes, public hex, address) for a 16-byte seed."""
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != SEED_BYTES:
        raise GuidedJoinError("seed must hold exactly 16 bytes")
    priv = hashlib.sha256(
        b"mutu-guided-join-identity-v1" + bytes(seed)
    ).digest()
    pub = wallet_pub_from_priv(priv.hex())
    return priv, pub, address_of_pub(pub)


def _validate_positions(positions):
    try:
        first, second = positions
    except (TypeError, ValueError):
        raise GuidedJoinError("backup challenge needs exactly two positions")
    for position in (first, second):
        if (
            not isinstance(position, int)
            or isinstance(position, bool)
            or position < 1
            or position > RECOVERY_WORD_COUNT
        ):
            raise GuidedJoinError("backup challenge position out of range")
    if first == second:
        raise GuidedJoinError("backup challenge positions must differ")
    return (first, second)


class GuidedJoin:
    """Guided setup state machine for one new system."""

    def __init__(self, state_path=None, device_th=1.2, passphrase=None,
                 kdf_params=None):
        if (
            not isinstance(device_th, (int, float))
            or isinstance(device_th, bool)
            or (isinstance(device_th, float) and not math.isfinite(device_th))
            or device_th <= 0
            or device_th > MAX_DEVICE_TH
        ):
            raise GuidedJoinError("device rate out of range")
        self.state_path = state_path
        self.device_th = float(device_th)
        self.step = STEP_START
        self._seed = None
        self.identity_pub = None
        self.payout_address = None
        self._challenge_positions = None
        self.backup_attempts = 0
        self.restored = False
        self.registration_txid = None
        self.submission_pending_txid = None
        self.submission_error = None
        self.migration_warning = None
        # Passphrase and derived key live in process memory only.
        # Neither persists, logs, nor enters any output.
        self._passphrase = passphrase
        self._vault_key = None
        self._vault_salt = None
        self._kdf_params = kdf_params

    # -- creation and recovery -------------------------------------------

    def create_system(self, random_bytes=secrets.token_bytes,
                      challenge_positions=None):
        """One-button system creation. Returns recovery words.

        Identity key generates locally from a fresh random seed.
        Step moves to backup_pending. Backup verification gates
        every later step.
        """
        if self.step != STEP_START:
            raise GuidedJoinError("system creation already happened")
        self._require_passphrase_for_state()
        seed = random_bytes(SEED_BYTES)
        if not isinstance(seed, (bytes, bytearray)) or len(seed) != SEED_BYTES:
            raise GuidedJoinError("random source returned wrong seed shape")
        if challenge_positions is None:
            challenge_positions = tuple(
                sorted(
                    secrets.SystemRandom().sample(
                        range(1, RECOVERY_WORD_COUNT + 1), 2
                    )
                )
            )
        self._challenge_positions = _validate_positions(challenge_positions)
        self._adopt_seed(bytes(seed), STEP_BACKUP_PENDING, restored=False)
        self._save()
        return self.recovery_words()

    def _require_passphrase_for_state(self):
        """Persisted seed needs a passphrase. In-memory flow does not."""
        if self.state_path is None:
            return
        try:
            validate_passphrase(self._passphrase)
        except ValueError as exc:
            raise GuidedJoinError(str(exc))

    def change_passphrase(self, new_passphrase):
        """Re-encrypt the seed under a new passphrase, fresh salt."""
        if self._seed is None:
            raise GuidedJoinError("passphrase change needs a loaded system")
        try:
            validate_passphrase(new_passphrase)
        except ValueError as exc:
            raise GuidedJoinError(str(exc))
        self._passphrase = new_passphrase
        self._vault_key = None
        self._vault_salt = None
        self._save()
        return True

    def restore_from_words(self, words):
        """Restore identical identity from paper words.

        Paper entry proves backup possession, so step lands at
        backup_verified. Address confirmation still gates
        registration. Wrong words fail before any state change
        or state-file write.
        """
        if self.step != STEP_START:
            raise GuidedJoinError("restore needs a fresh setup")
        self._require_passphrase_for_state()
        seed = decode_recovery_words(words)
        self._challenge_positions = (1, RECOVERY_WORD_COUNT)
        self._adopt_seed(seed, STEP_BACKUP_VERIFIED, restored=True)
        self._save()
        return self.payout_address

    def _adopt_seed(self, seed, step, restored):
        _priv, pub, address = identity_from_seed(seed)
        self._seed = seed
        self.identity_pub = pub
        self.payout_address = address
        self.step = step
        self.restored = bool(restored)

    # -- backup verification ---------------------------------------------

    def recovery_words(self):
        """Words for paper copying. Backup step only."""
        if self.step != STEP_BACKUP_PENDING or self._seed is None:
            raise GuidedJoinError(
                "recovery words display only during backup step"
            )
        return encode_recovery_words(self._seed)

    def backup_challenge_positions(self):
        """Two 1-based paper positions for type-back verification."""
        if self._challenge_positions is None:
            raise GuidedJoinError("backup challenge not set")
        return self._challenge_positions

    def verify_backup(self, first_word, second_word):
        """Type-two-words-back verification. No skip path exists."""
        if self.step != STEP_BACKUP_PENDING:
            raise GuidedJoinError("backup verification is not the current step")
        words = encode_recovery_words(self._seed)
        first, second = self._challenge_positions
        typed = [
            first_word.strip().lower() if isinstance(first_word, str) else "",
            second_word.strip().lower() if isinstance(second_word, str) else "",
        ]
        if typed != [words[first - 1], words[second - 1]]:
            self.backup_attempts += 1
            self._save()
            raise GuidedJoinError(
                "typed words do not match paper positions %d and %d"
                % (first, second)
            )
        self.step = STEP_BACKUP_VERIFIED
        self._save()
        return True

    # -- address confirmation and registration ---------------------------

    def confirm_address(self, address):
        """Confirm payout address. Address and identity are one key."""
        if self.step != STEP_BACKUP_VERIFIED:
            raise GuidedJoinError(
                "address confirmation needs completed backup verification"
            )
        if not isinstance(address, str) or address.strip() != self.payout_address:
            raise GuidedJoinError("typed address does not match payout address")
        self.step = STEP_ADDRESS_CONFIRMED
        self._save()
        return True

    def registration_tx(self):
        """Signed software-identity registration transaction."""
        if self.step not in (STEP_ADDRESS_CONFIRMED, STEP_REGISTERED):
            raise GuidedJoinError(
                "registration needs backup verification and address confirmation"
            )
        priv, pub, _address = identity_from_seed(self._seed)
        return build_software_registration(priv, pub, self.device_th)

    def submit_registration(self, target):
        """Self-sending registration through a node submit path.

        Target is a node with submit_registration(tx) or a plain
        callable taking the transaction. Both return (ok, reason).
        Rejection, including duplicate registration from the same
        key, raises cleanly and leaves step at address_confirmed.
        """
        if self.step == STEP_REGISTERED:
            raise GuidedJoinError("registration already submitted")
        tx = self.registration_tx()
        submit = getattr(target, "submit_registration", None)
        if submit is None and callable(target):
            submit = target
        if submit is None:
            raise GuidedJoinError("registration target has no submit path")
        ok, reason = submit(tx)
        if not ok:
            raise GuidedJoinError("registration rejected: %s" % reason)
        self.step = STEP_REGISTERED
        self.registration_txid = tx["txid"]
        self.submission_pending_txid = None
        self.submission_error = None
        self._save()
        return True, ""

    def _record_submission_intent(self, txid):
        """Save pending intent before any drop. Kill-safe resume."""
        self.submission_pending_txid = txid
        self.submission_error = None
        self._save()

    def submit_via_inbox(self, inbox_dir):
        """Queue registration in a running node submit inbox.

        Pending intent saves first, then the identical signed
        transaction drops into the inbox directory. Node down
        leaves the drop queued; retry re-drops the identical
        transaction only. Step moves to registered only after
        a node receipt or chain confirmation, through
        check_submission. Returns (True, plain message).
        """
        if self.step == STEP_REGISTERED:
            raise GuidedJoinError("registration already submitted")
        tx = self.registration_tx()
        if self.submission_pending_txid != tx["txid"]:
            self._record_submission_intent(tx["txid"])
        try:
            drop_registration(inbox_dir, tx)
        except (OSError, ValueError):
            self.submission_error = (
                "submit inbox unreachable; registration stays "
                "pending, retry submit command after node starts"
            )
            self._save()
            raise GuidedJoinError(self.submission_error)
        self.submission_error = None
        self._save()
        return True, (
            "registration queued in submit inbox; status pending "
            "until node receipt, retry submit command to check"
        )

    def check_submission(self, inbox_dir=None, chain=None):
        """Advance pending submission from receipt or chain state.

        Returns True once registered. Duplicate receipt counts
        as registered: the identical transaction already pooled
        or confirmed. Plain rejection clears pending and keeps
        the reason for status, with retry open.
        """
        if self.step == STEP_REGISTERED:
            return True
        if chain is not None and self.payout_address is not None:
            registry = list(getattr(chain, "systems", []))
            if any(e.get("address") == self.payout_address
                   for e in registry):
                self.step = STEP_REGISTERED
                self.registration_txid = (
                    self.registration_txid
                    or self.submission_pending_txid
                )
                self.submission_pending_txid = None
                self.submission_error = None
                self._save()
                return True
        if inbox_dir is None or not self.submission_pending_txid:
            return False
        receipt = read_receipt(inbox_dir, self.submission_pending_txid)
        if receipt is None:
            return False
        if receipt.get("ok") or receipt.get("duplicate"):
            self.step = STEP_REGISTERED
            self.registration_txid = self.submission_pending_txid
            self.submission_pending_txid = None
            self.submission_error = None
            self._save()
            return True
        reason = receipt.get("reason")
        self.submission_error = (
            "registration rejected by node: %s; retry submit "
            "command after cause clears"
            % (reason if isinstance(reason, str) and reason else "unknown")
        )
        self.submission_pending_txid = None
        self._save()
        return False

    def submission_lines(self):
        """Plain submission status. Impersonal voice."""
        if self.step == STEP_REGISTERED:
            return ["Submission status: registered."]
        if self.submission_pending_txid:
            lines = [
                "Submission status: pending. Registration queues "
                "in submit inbox until a running node pools the "
                "transaction. Retry submit command to check the "
                "node receipt; retry loses nothing and never "
                "creates a second registration."
            ]
            if self.submission_error:
                lines.append("Submission note: %s" % self.submission_error)
            return lines
        if self.submission_error:
            return ["Submission status: not submitted. %s"
                    % self.submission_error]
        return ["Submission status: not submitted."]

    # -- status ------------------------------------------------------------

    def status(self, chain, config=None):
        if self.payout_address is None:
            raise GuidedJoinError("status needs a created or restored system")
        return plain_status(chain, self.payout_address, config)

    def status_lines(self, chain, config=None):
        return status_lines(self.status(chain, config))

    # -- persistence ---------------------------------------------------------

    def _vault_aad(self):
        return b"mutu-guided-seed-v2:" + self.identity_pub.encode()

    def _seed_vault_record(self):
        if self._seed is None:
            return None
        self._require_passphrase_for_state()
        if self._vault_key is None:
            params = validate_kdf_params(
                self._kdf_params or DEFAULT_KDF_PARAMS
            )
            self._vault_salt = secrets.token_bytes(16)
            self._vault_key = derive_key(
                self._passphrase, self._vault_salt, params
            )
            self._kdf_params = params
        return encrypt_with_key(
            self._seed, self._vault_key, self._vault_salt,
            self._kdf_params, self._vault_aad(),
        )

    def _state_dict(self):
        return {
            "version": STATE_VERSION,
            "step": self.step,
            "seed_vault": self._seed_vault_record(),
            "identity_pub": self.identity_pub,
            "payout_address": self.payout_address,
            "device_th": self.device_th,
            "challenge_positions": (
                list(self._challenge_positions)
                if self._challenge_positions is not None
                else None
            ),
            "backup_attempts": self.backup_attempts,
            "restored": self.restored,
            "registration_txid": self.registration_txid,
            "submission_pending_txid": self.submission_pending_txid,
            "submission_error": self.submission_error,
        }

    def _save(self):
        if self.state_path is None:
            return
        payload = json.dumps(self._state_dict(), sort_keys=True).encode()
        ok, _warned, _message = write_atomic(
            self.state_path, payload, False, time.sleep
        )
        if not ok:
            raise GuidedJoinError("guided state write failed")
        return payload

    @classmethod
    def load(cls, state_path, passphrase=None):
        """Resume setup from a guided state file.

        Version 2 state needs the passphrase; wrong passphrase
        or tampered ciphertext fails cleanly, no partial state,
        no backup fallback. Torn or unparseable main file
        recovers the encrypted last-good backup. Version 1
        plaintext state migrates only with a passphrase, with
        an explicit warning on the returned flow, and migration
        rewrites main and backup encrypted.
        """
        data = _read_state(state_path)
        if data is None:
            data = _read_state(state_path + ".bak")
        if data is None:
            raise GuidedJoinError("guided state file unreadable")
        return cls._from_state(state_path, data, passphrase)

    @classmethod
    def _from_state(cls, state_path, data, passphrase):
        try:
            version = data.get("version")
            if version not in (STATE_VERSION, LEGACY_STATE_VERSION):
                raise GuidedJoinError("guided state version unknown")
            step = data["step"]
            if step not in _STEPS or step == STEP_START:
                raise GuidedJoinError("guided state step unknown")
            flow = cls(state_path, device_th=data["device_th"],
                       passphrase=passphrase)
            flow._challenge_positions = _validate_positions(
                data["challenge_positions"]
            )
            if version == LEGACY_STATE_VERSION:
                seed = cls._legacy_seed(data, passphrase)
            else:
                seed = flow._unlock_seed(data, passphrase)
            flow._adopt_seed(seed, step, restored=bool(data["restored"]))
            if flow.identity_pub != data["identity_pub"]:
                raise GuidedJoinError("guided state identity mismatch")
            if flow.payout_address != data["payout_address"]:
                raise GuidedJoinError("guided state address mismatch")
            attempts = data["backup_attempts"]
            if not isinstance(attempts, int) or attempts < 0:
                raise GuidedJoinError("guided state attempts malformed")
            flow.backup_attempts = attempts
            for field in ("registration_txid", "submission_pending_txid"):
                value = data.get(field)
                if value is not None and not isinstance(value, str):
                    raise GuidedJoinError("guided state txid malformed")
                setattr(flow, field, value)
            error = data.get("submission_error")
            if error is not None and not isinstance(error, str):
                raise GuidedJoinError("guided state submission malformed")
            flow.submission_error = error
            if version == LEGACY_STATE_VERSION:
                flow._migrate_legacy()
            return flow
        except GuidedJoinError:
            raise
        except Exception:
            raise GuidedJoinError("guided state file malformed")

    @staticmethod
    def _legacy_seed(data, passphrase):
        if passphrase is None:
            raise GuidedJoinError(
                "legacy guided state holds the seed in plaintext; "
                "migration needs a passphrase, then state rewrites "
                "encrypted"
            )
        try:
            validate_passphrase(passphrase)
        except ValueError as exc:
            raise GuidedJoinError(str(exc))
        seed = bytes.fromhex(data["seed_hex"])
        if len(seed) != SEED_BYTES:
            raise GuidedJoinError("guided state seed malformed")
        return seed

    def _unlock_seed(self, data, passphrase):
        if passphrase is None:
            raise GuidedJoinError(
                "guided state stands encrypted; passphrase required"
            )
        record = data.get("seed_vault")
        aad = b"mutu-guided-seed-v2:" + str(data.get("identity_pub")).encode()
        try:
            seed, key = decrypt_seed(record, passphrase, aad)
        except ValueError:
            raise GuidedJoinError(
                "passphrase wrong or guided state tampered; "
                "no state changed, paper words restore identity "
                "under a new passphrase"
            )
        if len(seed) != SEED_BYTES:
            raise GuidedJoinError("guided state seed malformed")
        self._vault_key = key
        self._vault_salt = bytes.fromhex(record["salt"])
        self._kdf_params = {
            "n": record["n"], "r": record["r"], "p": record["p"],
        }
        return seed

    def _migrate_legacy(self):
        payload = self._save()
        # Atomic save copied plaintext main into the backup file.
        # Overwrite backup with the encrypted payload directly,
        # so no plaintext seed remains in main or backup.
        backup = self.state_path + ".bak"
        tmp = backup + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, backup)
        self.migration_warning = MIGRATION_WARNING


def _read_state(path):
    try:
        if os.path.getsize(path) > MAX_GUIDED_STATE_BYTES:
            return None
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode())
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def plain_status(chain, address, config=None):
    """Plain status numbers for one system, read from chain state.

    Bond, work, activation, and locked amounts come directly
    from activation records and coin records at chain tip.
    Work days map credited blocks onto the 56-day requirement:
    prototype compressed time uses 80 blocks for 56 days.
    Activation estimate is earliest possible height under
    stated assumptions, never a promise. Exit notice, effect,
    and cooldown heights surface from the same record, and no
    activation estimate stands under a standing notice or
    after exit.
    """
    if config is None:
        config = getattr(chain, "activation_config", None)
    if config is None or not getattr(config, "enabled", False):
        config = ActivationConfig(enabled=True)
        activation_enabled = False
    else:
        activation_enabled = True
    registry = list(getattr(chain, "systems", []))
    registered = any(entry.get("address") == address for entry in registry)
    record = {}
    activation = getattr(chain, "activation", {}) or {}
    if isinstance(activation, dict):
        record = activation.get(address, {}) or {}
    height = int(getattr(chain, "height", 0))
    bond_filled = float(record.get("escrow", 0.0))
    work_blocks = int(record.get("work_blocks", 0))
    required = int(config.work_blocks_required)
    th_days = float(record.get("th_days", 0.0))
    min_th_days = float(getattr(config, "min_th_days", 10.0))
    activated = bool(record.get("activated", False))
    qualified_height = record.get("qualified_height")
    activated_height = record.get("activated_height")
    exit_notice_height = record.get("exit_notice_height")
    exit_effect_height = record.get("exit_effect_height")
    cooldown_until_height = record.get("cooldown_until_height")
    exited = bool(record.get("exited", False))

    bond_locked = escrow_locked = settlement_locked = spendable_units = 0
    other_locked = 0
    outputs = getattr(getattr(chain, "utxo_set", None), "outputs", {})
    for out in outputs.values():
        if out.get("address") != address:
            continue
        amount = int(out.get("amount", 0))
        lock = out.get("lock")
        if lock == LOCK_BOND:
            bond_locked += amount
        elif lock == LOCK_ESCROW:
            escrow_locked += amount
        elif lock == LOCK_SPENDABLE:
            if height >= int(out.get("maturity_height", 0)):
                spendable_units += amount
            else:
                settlement_locked += amount
        else:
            other_locked += amount
    locked_units = bond_locked + escrow_locked + settlement_locked + other_locked

    queue_position = None
    estimate = None
    if exited or exit_notice_height is not None:
        estimate = None
    elif activated:
        estimate = activated_height
    elif registered and qualified_height is not None:
        order = {entry["address"]: idx for idx, entry in enumerate(registry)}
        pending = []
        for entry in registry:
            rec = activation.get(entry["address"], {}) or {}
            if (
                rec.get("activated")
                or rec.get("qualified_height") is None
                or rec.get("exit_notice_height") is not None
                or rec.get("exited")
            ):
                continue
            pending.append(
                (rec["qualified_height"], order[entry["address"]], entry["address"])
            )
        pending.sort()
        for index, (_height, _order, addr) in enumerate(pending):
            if addr == address:
                queue_position = index + 1
                break
        activated_count = count_activated(activation, registry)
        if activated_count < config.queue_threshold:
            estimate = height + 1
        else:
            window = int(config.window_blocks)
            next_boundary = ((height - 1) // window + 1) * window + 1
            cap = int(math.floor(config.queue_frac * activated_count))
            if cap < 1:
                cap = 1
            position = queue_position or 1
            boundaries = (position + cap - 1) // cap
            estimate = next_boundary + (boundaries - 1) * window
    elif registered:
        remaining = required - work_blocks
        if remaining > 0:
            estimate = height + remaining + 1

    balances = getattr(chain, "balances", {}) or {}
    return {
        "address": address,
        "height": height,
        "registered": registered,
        "activation_enabled": activation_enabled,
        "activated": activated,
        "activated_height": activated_height,
        "qualified_height": qualified_height,
        "queue_position": queue_position,
        "activation_estimate_height": estimate,
        "bond_filled": bond_filled,
        "bond_total": float(config.bond_amount),
        "bond_posted": bool(record.get("bond_posted", False)),
        "work_blocks": work_blocks,
        "work_blocks_required": required,
        "th_days": th_days,
        "min_th_days": min_th_days,
        "work_days": work_blocks * WORK_DAYS_TOTAL / required if required else 0.0,
        "work_days_total": WORK_DAYS_TOTAL,
        "spendable_balance": float(balances.get(address, 0.0)),
        "spendable_units": spendable_units,
        "bond_locked_units": bond_locked,
        "escrow_locked_units": escrow_locked,
        "settlement_locked_units": settlement_locked,
        "other_locked_units": other_locked,
        "locked_units": locked_units,
        "locked_coins": from_units(locked_units),
        "exit_notice_height": exit_notice_height,
        "exit_effect_height": exit_effect_height,
        "cooldown_until_height": cooldown_until_height,
        "exited": exited,
    }


def status_lines(status):
    """Plain status lines. Impersonal voice, reasons stated."""
    lines = ["Payout address: %s" % status["address"]]
    if not status["registered"]:
        lines.append(
            "Registration status: not registered. "
            "Registration submission comes first."
        )
    elif status["activated"]:
        lines.append(
            "Activation status: activated at block %s."
            % status["activated_height"]
        )
    elif status["qualified_height"] is not None:
        lines.append(
            "Activation status: qualified at block %d. "
            "Activation estimate: block %d at earliest. "
            "Queue cap can delay activation past estimate."
            % (status["qualified_height"], status["activation_estimate_height"])
        )
    elif status["activation_estimate_height"] is not None:
        lines.append(
            "Activation status: waiting. Activation estimate: "
            "block %d at earliest, assuming credited work in "
            "every block and a full bond by qualification."
            % status["activation_estimate_height"]
        )
    elif status.get("th_days", 0.0) < status.get("min_th_days", 10.0):
        lines.append(
            "Activation status: waiting. Activation estimate: "
            "unavailable until credited work amount reaches "
            "%.1f TH-days. Bond and work-block requirements "
            "stand complete or pending separately."
            % status.get("min_th_days", 10.0)
        )
    else:
        lines.append(
            "Activation status: waiting. Activation estimate: "
            "unavailable until bond fills. Work requirement "
            "stands complete."
        )
    if status.get("exited"):
        lines.append(
            "Exit status: exited at block %s. Bond escrow stands "
            "released. Rejoin cooldown runs until block %s, and "
            "rejoin restarts the full activation path."
            % (
                status.get("exit_effect_height"),
                status.get("cooldown_until_height"),
            )
        )
    elif status.get("exit_notice_height") is not None:
        lines.append(
            "Exit notice: standing since block %s. Exit takes "
            "effect at block %s, bond escrow releases at effect, "
            "and queue place stands dropped."
            % (
                status.get("exit_notice_height"),
                status.get("exit_effect_height"),
            )
        )
    if not status["activation_enabled"]:
        lines.append(
            "Activation tracking: off on current chain view. "
            "Bond and work numbers need an activation-enabled chain."
        )
    lines.append(
        "Bond filled: %.2f of %.2f coins."
        % (status["bond_filled"], status["bond_total"])
    )
    lines.append(
        "Work counted: %.1f of 56 days (%d of %d credited blocks, "
        "compressed prototype time)."
        % (
            status["work_days"],
            status["work_blocks"],
            status["work_blocks_required"],
        )
    )
    lines.append(
        "Credited work amount: %.2f of %.1f TH-days."
        % (status.get("th_days", 0.0), status.get("min_th_days", 10.0))
    )
    lines.append(
        "Spendable balance: %.8f coins." % status["spendable_balance"]
    )
    lines.append("Locked earnings: %.8f coins." % status["locked_coins"])
    if status["bond_locked_units"]:
        lines.append(
            "Bond lock: %.8f coins. Bond stays locked while "
            "activation stands." % from_units(status["bond_locked_units"])
        )
    if status["escrow_locked_units"]:
        lines.append(
            "Escrow lock: %.8f coins. Escrow unlocks at activation."
            % from_units(status["escrow_locked_units"])
        )
    if status["settlement_locked_units"]:
        lines.append(
            "Settlement lock: %.8f coins. Settlement delay holds "
            "earnings until maturity height passes."
            % from_units(status["settlement_locked_units"])
        )
    if status["other_locked_units"]:
        lines.append(
            "Other lock: %.8f coins. Lock type sits outside bond, "
            "escrow, and settlement categories."
            % from_units(status["other_locked_units"])
        )
    if not status["locked_units"]:
        lines.append("Lock reason: no lock applies at current height.")
    return lines
