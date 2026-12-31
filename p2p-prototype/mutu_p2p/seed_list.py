"""Seed list mechanism for cold start (v032).

Design status: proposal under founder trust instruction. Veto
stands. Peer policy only; no consensus, payout, queue, cap,
issuance, bond, or registration rule changes.

Problem: a fresh node holds an empty address book. First peer
addresses must come from somewhere outside the network. Seed
addresses are that starting point, and seed addresses are a
trust point. Plain statement: shipped seed addresses are
trusted at cold start because no alternative exists at cold
start. A poisoned seed list, or a seed list where every seed
sits under attacker control, eclipses a fresh node until one
honest address arrives through another channel. Anchor and
tried-table history protect a node after honest contact.
History cannot protect first contact. Mitigations bound the
damage; no mitigation removes the trust point:

- Multiple sources. Shipped list, operator-added list, and
  explicit peer flags merge, with operator sources first.
- Operator override. Mode first-only ignores every source
  after the first, so a shipped list can drop out entirely.
- Rotation. Dial order rotates deterministically per round
  and per node salt, so first dials spread across seeds
  instead of landing on one seed from every fresh node.
- Signing, optional. A signed list proves list origin under
  one signer key. Signing moves trust to the signer key;
  signing does not remove trust. An unsigned shipped list
  rests on package integrity instead. Both options stay
  available; neither option makes seed addresses honest.
- Anchor learning. A seed address earns no lasting privilege.
  Completed handshakes promote addresses into the tried
  table, connected time ranks anchors, and anchors persist
  across restarts. Seed status ends at first contact.
- Staleness marking. Generation time travels with the list,
  and age status marks an old list stale instead of silent.

File format, JSON:

    {
      "format": "mutu-seed-list-1",
      "network": "testnet-prototype",
      "generated_at": 1767225600,
      "example": false,
      "seeds": ["host:port", {"addr": "host:port", "note": "text"}],
      "signature": {"signer_pub": "<hex>", "sig": "<hex>"}
    }

Signature field stands optional. Signature covers canonical
JSON of every other field. Example lists carry "example":
true and placeholder addresses on the .invalid domain, and
dial loading refuses an example list unless explicitly
allowed. No real onion address ships in the prototype tree.
"""

import hashlib
import json
import math
import os

from .block import canonical_json
from .peer import valid_addr
from .signing import (
    PUB_HEX_LEN,
    SIG_HEX_LEN,
    sign_message,
    verify_signature,
)

SEED_LIST_FORMAT = "mutu-seed-list-1"
MAX_SEED_FILE_BYTES = 256 * 1024
MAX_SEEDS_PER_LIST = 256
MAX_SEED_SOURCES = 8
MAX_NOTE_LEN = 128
# Proposal value, veto stands: a seed list older than 90 days
# reads stale. Stale marking warns; stale marking never blocks
# dialing, because a stale honest seed beats no seed at all.
SEED_STALE_AFTER_SEC = 90 * 24 * 3600

MERGE_MODES = ("merge", "first-only", "none")


class SeedListError(ValueError):
    """Malformed seed list. Loading fails loudly, never silently."""


def _check_generated_at(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SeedListError("generated_at must hold a number")
    if not math.isfinite(value) or value < 0 or value > 4102444800:
        raise SeedListError("generated_at out of bounds")
    return int(value)


def parse_seed_list(raw, source_label="seed"):
    """Parse one seed list. Returns a result dict.

    Result keys: source, network, generated_at, example,
    seeds (address list, deduplicated, file order kept),
    rejected (per-entry rejection reasons), signed,
    signer_pub. Top-level malformation raises SeedListError.
    Entry-level malformation lands in rejected and never
    crashes parsing. Count and size bounds apply before any
    address reaches the address book.
    """
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > MAX_SEED_FILE_BYTES:
            raise SeedListError("seed list exceeds size bound")
        try:
            raw = bytes(raw).decode("utf-8")
        except UnicodeDecodeError:
            raise SeedListError("seed list holds invalid utf-8")
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_SEED_FILE_BYTES:
            raise SeedListError("seed list exceeds size bound")
        try:
            raw = json.loads(raw)
        except ValueError:
            raise SeedListError("seed list holds invalid JSON")
    if not isinstance(raw, dict):
        raise SeedListError("seed list must hold a JSON object")
    if raw.get("format") != SEED_LIST_FORMAT:
        raise SeedListError("seed list format marker missing or wrong")
    network = raw.get("network")
    if network is not None and (
        not isinstance(network, str) or len(network) > 64
    ):
        raise SeedListError("network field malformed")
    generated_at = _check_generated_at(raw.get("generated_at"))
    example = raw.get("example", False)
    if not isinstance(example, bool):
        raise SeedListError("example field must hold a boolean")
    entries = raw.get("seeds")
    if not isinstance(entries, list):
        raise SeedListError("seeds field must hold a list")
    if len(entries) > MAX_SEEDS_PER_LIST:
        raise SeedListError("seed list exceeds seed count bound")
    seeds = []
    rejected = []
    seen = set()
    for entry in entries:
        addr = None
        if isinstance(entry, str):
            addr = entry.strip()
        elif isinstance(entry, dict):
            if set(entry) - {"addr", "note"}:
                rejected.append("entry holds unknown fields")
                continue
            note = entry.get("note")
            if note is not None and (
                not isinstance(note, str) or len(note) > MAX_NOTE_LEN
            ):
                rejected.append("entry note malformed")
                continue
            raw_addr = entry.get("addr")
            addr = raw_addr.strip() if isinstance(raw_addr, str) else None
        if not valid_addr(addr):
            rejected.append("entry address malformed")
            continue
        if addr in seen:
            rejected.append("duplicate seed address")
            continue
        seen.add(addr)
        seeds.append(addr)
    signature = raw.get("signature")
    signed = signature is not None
    signer_pub = None
    if signed:
        if not isinstance(signature, dict) or set(signature) != {
            "signer_pub",
            "sig",
        }:
            raise SeedListError("signature field malformed")
        signer_pub = signature.get("signer_pub")
        sig = signature.get("sig")
        if (
            not isinstance(signer_pub, str)
            or len(signer_pub) != PUB_HEX_LEN
            or not isinstance(sig, str)
            or len(sig) != SIG_HEX_LEN
        ):
            raise SeedListError("signature field malformed")
        try:
            bytes.fromhex(signer_pub)
            bytes.fromhex(sig)
        except ValueError:
            raise SeedListError("signature field malformed")
    return {
        "source": source_label,
        "network": network,
        "generated_at": generated_at,
        "example": example,
        "seeds": seeds,
        "rejected": rejected,
        "signed": signed,
        "signer_pub": signer_pub,
        "raw": raw,
    }


def load_seed_file(path, source_label="seed", allow_example=False):
    """Load and parse one seed file. Missing file raises OSError.

    Example lists refuse loading for dialing unless
    allow_example stands set, so placeholder addresses never
    reach a dialer through a copied example file.
    """
    size = os.path.getsize(path)
    if size > MAX_SEED_FILE_BYTES:
        raise SeedListError("seed list exceeds size bound")
    with open(path, "rb") as handle:
        raw = handle.read(MAX_SEED_FILE_BYTES + 1)
    result = parse_seed_list(raw, source_label=source_label)
    if result["example"] and not allow_example:
        raise SeedListError(
            "example seed list holds placeholder addresses; "
            "refusing dial load"
        )
    return result


def _signing_payload(raw):
    content = {k: v for k, v in raw.items() if k != "signature"}
    return canonical_json(content).encode()


def sign_seed_list(raw, priv_bytes, signer_pub):
    """Return a copy of a seed list dict carrying a signature.

    Signing proves origin under signer_pub. Signing does not
    prove seed honesty, and signer key distribution carries
    the same cold-start trust problem as seed distribution.
    """
    if not isinstance(raw, dict) or raw.get("format") != SEED_LIST_FORMAT:
        raise SeedListError("seed list format marker missing or wrong")
    signed = {k: v for k, v in raw.items() if k != "signature"}
    signed["signature"] = {
        "signer_pub": signer_pub,
        "sig": sign_message(priv_bytes, _signing_payload(signed)),
    }
    return signed


def verify_seed_list(parsed, trusted_signer_pub=None):
    """True only for a valid signature under the trusted signer.

    Unsigned lists return False. A signature from a signer
    other than trusted_signer_pub returns False when a trusted
    signer stands specified. Callers decide policy: accept
    unsigned shipped lists on package integrity, or require a
    signature. Verification never upgrades seed honesty.
    """
    if not isinstance(parsed, dict) or not parsed.get("signed"):
        return False
    raw = parsed.get("raw")
    if not isinstance(raw, dict):
        return False
    signature = raw.get("signature") or {}
    signer_pub = signature.get("signer_pub")
    if trusted_signer_pub is not None and signer_pub != trusted_signer_pub:
        return False
    return verify_signature(
        signer_pub, _signing_payload(raw), signature.get("sig", "")
    )


def merge_seed_sources(sources, mode="merge"):
    """Merge (label, address list) sources into dial entries.

    Returns [(addr, label), ...], deduplicated, first source
    wins. Source order stands as priority order: operator
    sources first, shipped source last. Mode first-only keeps
    the first source only, dropping shipped seeds entirely
    behind an operator list. Mode none returns empty. Source
    count and per-source count bounds apply.
    """
    if mode not in MERGE_MODES:
        raise SeedListError("unknown seed merge mode")
    if mode == "none" or not sources:
        return []
    if len(sources) > MAX_SEED_SOURCES:
        raise SeedListError("seed source count exceeds bound")
    chosen = sources[:1] if mode == "first-only" else sources
    merged = []
    seen = set()
    for label, addrs in chosen:
        if not isinstance(label, str) or not label or len(label) > 64:
            raise SeedListError("seed source label malformed")
        if len(addrs) > MAX_SEEDS_PER_LIST:
            raise SeedListError("seed source exceeds seed count bound")
        for addr in addrs:
            if not valid_addr(addr) or addr in seen:
                continue
            seen.add(addr)
            merged.append((addr, label))
    return merged


def rotate_seeds(entries, round_index=0, node_salt=""):
    """Deterministic rotated dial order for merged seed entries.

    Hash order over round index, node salt, and address.
    Same inputs give same order; a later round or a different
    node salt spreads first dials across seeds. Rotation
    spreads load and first-contact trust; rotation cannot
    detect a poisoned list.
    """
    if isinstance(round_index, bool) or not isinstance(round_index, int):
        raise SeedListError("round index must hold an integer")
    if round_index < 0:
        raise SeedListError("round index must stay non-negative")
    salt = str(node_salt)

    def order(entry):
        addr, label = entry
        material = "%d:%s:%s:%s" % (round_index, salt, label, addr)
        return hashlib.sha256(material.encode()).hexdigest()

    return sorted(entries, key=order)


def seed_age_status(generated_at, now, stale_after_sec=SEED_STALE_AFTER_SEC):
    """Age label for a seed list: fresh, stale, or unknown."""
    if generated_at is None:
        return "unknown"
    age = float(now) - float(generated_at)
    if age < 0:
        return "unknown"
    return "stale" if age > stale_after_sec else "fresh"


def apply_seeds_to_book(peer_manager, entries, now=None):
    """Add merged seed entries into the address book new table.

    Source label becomes seed:<label>, so outbound diversity
    caps count each seed source as one group. Seed addresses
    enter as ordinary new-table entries: no anchor privilege,
    no tried status, promotion only through a completed
    outbound handshake, exactly like gossiped addresses.
    Returns accepted count.
    """
    by_source = {}
    for addr, label in entries:
        by_source.setdefault("seed:%s" % label, []).append(addr)
    accepted = 0
    for source, addrs in by_source.items():
        accepted += peer_manager.add_known_addrs(
            addrs, source=source, now=now
        )
    return accepted
