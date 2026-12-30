"""Block and header structures, hashing, and proof of work.

A block is a plain JSON-safe dict:
  {"header": header, "txs": [...], "payouts": {...}, "work_claims": {...}}

The header commits to transactions (tx_root) and payouts (payout_root),
so payout tampering invalidates the proof of work. The block hash is the
double sha256 of the canonical header JSON.
"""

import hashlib
import json

from .difficulty import bits_of_header
from .params import GENESIS_TIMESTAMP, PROTOCOL_VERSION, TARGET_BITS


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256d_hex(data_bytes):
    return hashlib.sha256(hashlib.sha256(data_bytes).digest()).hexdigest()


def hash_header(header):
    return sha256d_hex(canonical_json(header).encode())


def hash_list(items):
    if not items:
        return "0" * 64
    return sha256d_hex(canonical_json(items).encode())


def header_meets_target(header, target_bits=TARGET_BITS):
    digest = int(hash_header(header), 16)
    return digest < (1 << (256 - target_bits))


def work_of_header(header, target_bits=None):
    """Accumulated-work unit for one block.

    With an explicit target_bits, work equals 2**target_bits.
    Without one, work reads the header bits field (v029 difficulty
    mode), defaulting to TARGET_BITS for legacy and genesis
    headers, so fork choice sums cumulative work and a longer
    low-work fork loses to a shorter high-work fork. Bits clamp
    to a safe range for unvalidated headers.
    """
    if target_bits is None:
        target_bits = bits_of_header(header)
    return 1 << max(0, min(256, int(target_bits)))


def mine_header(header, target_bits=TARGET_BITS):
    """Find a nonce making the header meet the target. Returns the header."""
    header = dict(header)
    nonce = 0
    while True:
        header["nonce"] = nonce
        if header_meets_target(header, target_bits):
            return header
        nonce += 1


def block_hash(block):
    return hash_header(block["header"])


def build_genesis():
    """Deterministic genesis block. Identical on every node."""
    header = {
        "version": PROTOCOL_VERSION,
        "height": 0,
        "prev_hash": "0" * 64,
        "timestamp": GENESIS_TIMESTAMP,
        "tx_root": "0" * 64,
        "payout_root": "0" * 64,
        "producer": "genesis",
        "nonce": 0,
    }
    return {
        "header": header,
        "txs": [],
        "payouts": {"commons": 0.0, "producer": {}, "work": {}, "dividend": {}},
        "work_claims": {},
    }


GENESIS_BLOCK = build_genesis()
GENESIS_HASH = block_hash(GENESIS_BLOCK)


def build_block(prev_block, txs, payouts, work_claims, producer, timestamp, nonce=0, bits=TARGET_BITS):
    """Build one unmined block on prev_block.

    Bits defaults to TARGET_BITS (v034): difficulty runs by
    default and the first retarget interval requires exactly
    that value, so a default-built block validates on a default
    chain. Callers past a retarget boundary pass the required
    bits for the ancestor set. Explicit bits=None builds a
    legacy fixed-difficulty header with no bits field, so legacy
    header hashes stay unchanged in explicit legacy mode.
    """
    header = {
        "version": PROTOCOL_VERSION,
        "height": prev_block["header"]["height"] + 1,
        "prev_hash": block_hash(prev_block),
        "timestamp": timestamp,
        "tx_root": hash_list(txs),
        "payout_root": hash_list([payouts]),
        "producer": producer,
        "nonce": nonce,
    }
    if bits is not None:
        header["bits"] = int(bits)
    return {
        "header": header,
        "txs": list(txs),
        "payouts": payouts,
        "work_claims": dict(work_claims),
    }
