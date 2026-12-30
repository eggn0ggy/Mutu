"""Bitcoin-format stratum translation for AxeOS hardware miners.

The Mutu-native controller in stratum.py serves header-template jobs
and expects a miner to hash the canonical Mutu header directly. A
scripted miner does exactly that. A real Bitaxe running AxeOS does
not: AxeOS speaks Bitcoin Stratum V1, hashes an 80-byte Bitcoin
block header built from a coinbase transaction and a merkle root,
and submits worker, job id, extranonce2, ntime, and nonce. A
Mutu-native notify is therefore unparsable by AxeOS, and AxeOS
drops the connection. That drop is the Oct 30 live-Gamma symptom:
controller bound, Gamma connected, connection reset, network
stable.

This module translates between the two shapes without changing
the Mutu-native path. The controller still builds the full Mutu
block template through the same path software mining uses, so
payouts, registrations, conservation, and activation gating are
unchanged. The translation layer only changes the wire shape:

- Subscribe returns the Bitcoin subscription triple: a method
  list, an extranonce1 value, and an extranonce2 size of 4 bytes,
  matching the v058 bridge shape proven with a real Gamma.
- Authorize takes worker and password. Worker is the node system
  address, password is ignored. Authorization checks the
  effective registry exactly as the Mutu-native path does, so an
  unregistered address is rejected and a pooled registration
  authorizes as pending. Attestation is deferred and gates
  nothing in the launch path.
- Notify sends a Bitcoin-format job: job id, prevhash, coinbase
  prefix, coinbase suffix, empty merkle branch, version, nbits,
  ntime, clean jobs. The coinbase prefix and suffix are fixed
  stubs, rebuilt in v012 as a parsable coinbase transaction
  (byte layout in the COINB1 and COINB2 comments below).
  The coinbase carries no Mutu payout: payouts live in the
  Mutu template, never in the Bitcoin coinbase, and the
  Bitcoin coinbase is never submitted to the Mutu chain
  and never pays anyone.
- Submit reconstructs the Bitcoin header from the submitted
  extranonce2, ntime, and nonce, double-hashes it, and checks
  the hash against translated difficulty targets. A hash meeting
  the share target counts as a share. A hash meeting the block
  target mints a Mutu block from the stored template.

Honest boundary, stated plainly: AxeOS hashes a Bitcoin-format
header, not a Mutu header. The Bitcoin header hash is never
presented as a Mutu header hash, and peer nodes never verify
it. On a block, the controller grinds a Mutu nonce meeting the
chain target (8 bits in the prototype, about 256 tries) and
adopts the template through submit_stratum_block, which runs
full chain validation: payout rules, registrations,
conservation, and Mutu proof of work. The AxeOS hash gates the
controller minting the block; the Mutu header proof of work is
what the chain verifies. The controller is a per-system
template service run by the system owner, not a pool: payouts
go on chain to the producer, no custody, no fee.

Difficulty translation, verified, not assumed. Bitcoin
difficulty 1 expects about 2 raised to 32 hashes. A share target
of 40 leading zero bits expects 2 raised to 40 hashes, which is
256 times 2 raised to 32, so the share difficulty is 256. A
block target of 44 bits expects 2 raised to 44 hashes, which is
4096 times 2 raised to 32, so the block difficulty is 4096. At
about 1.1 TH/s, a share arrives about once per second and a
block about every 16 seconds. The controller sends
mining.set_difficulty with 256, the share difficulty, and puts
the block difficulty into nbits. The Mutu-native path sent
share_bits as the difficulty value; that value is bits, not a
Bitcoin difficulty, and AxeOS cannot interpret it as one.

Header reconstruction follows standard Bitcoin stratum
convention: coinbase equals prefix plus extranonce1 plus
extranonce2 plus suffix; merkle root is the double hash of
the coinbase with an empty branch; header fields serialize
little-endian, with prevhash and merkle root byte-reversed
from display hex; the hash value is the double hash read as
a little-endian integer and compared against the target.
That convention is implemented in the simulated AxeOS client
in the tests and verified end to end there. It is not yet
verified against real AxeOS firmware: if a live Gamma
submits shares that the controller rejects as below target
while AxeOS reports the shares as meeting difficulty, header
byte order is the first suspect, and the live run is the check
that settles it.

Unsigned path: AxeOS cannot sign with an identity key, so the
AxeOS path is unsigned by necessity. Block validity rests on
registry membership, payout rules, and proof of work, exactly as
in the Mutu-native unsigned path. Attestation is deferred and
gates nothing. Whether a mainnet controller requires signed
shares remains an open decision, not a claim this module settles.

Version rolling in v013: mining.configure returns
version-rolling true with mask 1fffe000, and a submitted
version field reconstructs the rolled version as job
XOR bits (see combine_version), the ESP-Miner submit
rule. The v011 path used the submitted field as the
header version outright. The v011 live capture
disproved that reading: ESP-Miner sends version-bits
only (for example 0000a000, 00024000, 00030000,
00004000), not a full version, even though the v011
configure reply claimed rolling was off with a zero
mask. Firmware rolls anyway, so the server must
reconstruct, not replace. A submitted field that
already carries the job version bits outside the mask
is treated as a full version and used as-is. An
absent field falls back to the job version. The v010
configure reply was an empty object, which states
nothing about rolling, and the v010 submit path
ignored any sixth submit field entirely; both v010
behaviors are superseded.

Header byte order in v013: the controller hashes the
firmware software header, not a textbook header.
Prevhash reverses bytes inside each 4-byte word only,
merkle root is the raw coinbase digest with no
reversal, integers serialize little-endian (see
bitcoin_header_bytes). Offline recomputation on
captured live submits proves the change: the firmware
header plus XOR version accepts 145 of 145 v011
captures and 52 of 52 v012 captures, while the old
full-reversal header accepts 0 of 145 and 0 of 52.
The v012 valid stubs and mask combine stay in place;
the header order was the remaining error.

Live evidence for v011: the v010 live run ended at height
0 with 0 shares accepted, 0 blocks, and 300 rejected, with
registry 0 and mempool 2 (both registrations pooled, block
1 never mined, since neither AxeOS node software-mines).
Banned count was 0, so no peer flood ban occurred. The
v010 status file carried no reject-reason breakdown, so
the live data cannot distinguish below-target from
stale, unknown, or wrong-address rejects. The v011 reason
counts and diagnostic capture close that gap: the next
live run records reasons, and a capture file records raw
submit fields plus reconstructed header, hash, and target.

Live evidence for v012: the v011 live capture run
recorded 145 submits, all rejected below share target,
0 shares, 0 blocks, height 0, registry 0, mempool 2.
Analysis of the 145 capture records ruled out version
handling alone, byte-order and endianness variants,
extranonce reversal, script-length insertion, and
zero-byte insertion coinbase variants: every variant
scored 0 accepted out of 145. Server header
construction, targets, and the server merkle root
checked out against the server coinbase, so the
remaining suspect is the miner-side merkle root from
the coinbase template itself. The v012 stubs below
replace a malformed template: the v011 coinb1 was
40 bytes with a 31-byte prevhash field and no
script-length byte, and the original v058 bridge
coinb1 was 73 hex characters (odd length, invalid
hex). Neither stub was ever header-validated; the
v058 bridge counted submits without checking a
header. The v012 stubs are a parsable transaction,
and the v012 version rule is mask-combine. Neither
change fixed the live run: the v012 capture recorded
52 submits, all rejected below share target, with the
combined version and new merkle roots confirmed in
the capture records. The remaining error was header
byte order, fixed in v013 (see bitcoin_header_bytes):
the next live run with diagnostic capture is the check
that settles whether the firmware header fixes the
rejects.
"""

import hashlib
import json
import os
import socketserver
import struct
import threading
from collections import deque

from .block import mine_header, sha256d_hex
from .params import MAX_DIAGNOSE_BYTES, MAX_STRATUM_SESSIONS, TARGET_BITS
from .stratum import stratum_messages

# Fixed coinbase stubs, rebuilt in v012 as a parsable
# coinbase transaction. The stubs carry no payout data:
# the output script is empty and the output value is a
# placeholder, and the coinbase is never submitted to
# the Mutu chain and never pays anyone.
#
# Byte layout of one full coinbase transaction, 68 bytes:
#   COINB1, 42 bytes:
#     version      4 bytes, 01000000 (little-endian 1)
#     vin count    1 byte,  01
#     prevhash     32 bytes, all zero (coinbase input)
#     index        4 bytes, ffffffff
#     scriptlen    1 byte,  08 (script is the 8-byte extranonce)
#   extranonce, 8 bytes:
#     extranonce1  4 bytes, from mining.subscribe
#     extranonce2  4 bytes, from mining.submit
#   COINB2, 18 bytes:
#     sequence     4 bytes, ffffffff
#     vout count   1 byte,  01
#     value        8 bytes, 00f2052a01000000 (placeholder)
#     scriptlen    1 byte,  00 (empty output script)
#     locktime     4 bytes, 00000000
# COINB1 ends exactly at the extranonce start and COINB2
# starts exactly after the extranonce end, so coinbase
# equals coinb1 plus extranonce1 plus extranonce2 plus
# coinb2, and the script-length byte 08 matches the
# 8-byte extranonce script exactly. The v011 coinb1 was
# 40 bytes with a 31-byte prevhash field and no
# script-length byte, so it did not parse as a
# transaction at all; the v012 layout fixes that shape.
COINB1 = (
    "01000000"
    "01"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "ffffffff"
    "08"
)
COINB2 = (
    "ffffffff"
    "01"
    "00f2052a01000000"
    "00"
    "00000000"
)

EXTRANONCE2_SIZE = 4
BITCOIN_VERSION_HEX = "20000000"

# Version-rolling mask negotiated in mining.configure,
# BIP-310 form: bits 13 through 28 roll, the top three
# bits stay reserved, and the low 13 bits stay fixed.
# Every version-bits value in the v011 live capture
# falls inside this mask, so mask-combine and plain
# OR-combine agree on captured live data.
VERSION_ROLLING_MASK = 0x1FFFE000
VERSION_ROLLING_MASK_HEX = "1fffe000"


def combine_version(job_version_hex, version_bits_hex):
    """Header version from job version and submitted bits.

    Returns the job version when the submitted field is
    absent (None). ESP-Miner sends version bits as the
    XOR of the rolled version and the job version
    (main/tasks/stratum_v1_client.c
    stratum_v1_submit_share: version_bits =
    rolled_version ^ active_job->version), so the rolled
    version is job XOR bits. A submitted field that
    already carries the job version bits outside the
    mask is a full version and is used as-is. On
    captured live data XOR, mask combine, and plain OR
    agree, because the job version carries no masked
    bits; XOR is the firmware rule and generalizes
    when the job version does carry masked bits.
    """
    job = int(job_version_hex, 16)
    if version_bits_hex is None:
        return "%08x" % job
    bits = int(version_bits_hex, 16)
    if (bits & ~VERSION_ROLLING_MASK) == (job & ~VERSION_ROLLING_MASK):
        return "%08x" % bits
    return "%08x" % (job ^ bits)

# Bitcoin difficulty 1 target: 0xFFFF shifted left 208 bits.
MAX_TARGET = 0xFFFF << 208


def difficulty_from_bits(bits):
    """Bitcoin difficulty equivalent of a leading-zero-bits target.

    Difficulty 1 expects about 2 raised to 32 hashes. Bits expects
    2 raised to bits hashes, so the equivalent is 2 raised to
    (bits minus 32). Returned as a float for the set_difficulty
    message; the integer target functions below avoid float math.
    """
    return float(2 ** bits) / float(2 ** 32)


def target_for_bits(bits):
    """Integer Bitcoin target for a leading-zero-bits target.

    Target equals MAX_TARGET divided by the difficulty
    equivalent, computed in integers to avoid float rounding.
    """
    return (MAX_TARGET << 32) // (1 << bits)


def target_to_nbits(target):
    """Compact (nbits) encoding of an integer target."""
    if target <= 0:
        return 0
    size = (target.bit_length() + 7) // 8
    if size <= 3:
        compact = target << (8 * (3 - size))
    else:
        compact = target >> (8 * (size - 3))
    if compact & 0x800000:
        compact >>= 8
        size += 1
    return (size << 24) | compact


def nbits_to_target(nbits):
    """Integer target decoded from a compact (nbits) value."""
    size = nbits >> 24
    mantissa = nbits & 0x007FFFFF
    if size <= 3:
        return mantissa >> (8 * (3 - size))
    return mantissa << (8 * (size - 3))


def nbits_hex_for_bits(bits):
    """Eight-hex-digit nbits string for a leading-zero-bits target."""
    return "%08x" % target_to_nbits(target_for_bits(bits))


def sha256d_bytes(data):
    """Double SHA-256, returned as raw bytes."""
    first = hashlib.sha256(data).digest()
    return hashlib.sha256(first).digest()


def coinbase_bytes(coinb1, extranonce1, extranonce2, coinb2):
    """One coinbase transaction from its four hex parts."""
    return bytes.fromhex(coinb1 + extranonce1 + extranonce2 + coinb2)


def merkle_root_hex(coinbase, branch):
    """Merkle root hex for one coinbase and a branch list.

    Branch entries arrive as display hex and reverse to internal
    byte order before combining. AxeOS jobs in this module always
    carry an empty branch, so the loop is present for shape
    completeness and is not a tested path.
    """
    root = sha256d_bytes(coinbase)
    for entry in branch:
        root = sha256d_bytes(root + bytes.fromhex(entry)[::-1])
    return root.hex()


def per_word_reverse(data):
    """Reverse bytes inside each 4-byte word, word order kept.

    This matches ESP-Miner reverse_endianness_per_word
    (components/stratum/hash_bytes.c), applied to the notify
    prevhash in components/stratum/stratum_api.c. It is not
    a full 32-byte reversal.
    """
    out = bytearray()
    for idx in range(0, len(data), 4):
        out += data[idx:idx + 4][::-1]
    return bytes(out)


def bitcoin_header_bytes(version_hex, prevhash_hex, merkle_hex,
                         ntime_hex, nbits_hex, nonce_hex):
    """80-byte Bitcoin header from job and submit fields.

    This is the firmware software header, not a textbook
    header. ESP-Miner asic_job_header
    (components/mining_job/asic_job.c) writes little-endian
    integers and copies prevhash and merkle root directly
    as stored. Prevhash as stored is the notify display hex
    with bytes reversed inside each 4-byte word
    (stratum_api.c notify parse plus hash_bytes.c
    reverse_endianness_per_word). Merkle root as stored is
    the raw double-SHA-256 digest of the coinbase
    (components/stratum/mining.c
    calculate_coinbase_tx_hash_bin plus
    calculate_merkle_root_hash, empty branch), used raw
    with no reversal. The ASIC result task validates a
    found nonce by hashing exactly this header
    (main/tasks/asic_result_task.c mining_nonce_hash),
    so a controller must hash this header to accept a
    firmware share. A header with full 32-byte reversals
    on both fields rejects every captured live share;
    this header accepts 52 of 52 v012 captures and
    145 of 145 v011 captures offline.
    """
    version = struct.pack("<I", int(version_hex, 16))
    prevhash = per_word_reverse(bytes.fromhex(prevhash_hex))
    merkle = bytes.fromhex(merkle_hex)
    ntime = struct.pack("<I", int(ntime_hex, 16))
    nbits = struct.pack("<I", int(nbits_hex, 16))
    nonce = struct.pack("<I", int(nonce_hex, 16))
    return version + prevhash + merkle + ntime + nbits + nonce


def bitcoin_hash_value(header):
    """Hash value of one Bitcoin header as a little-endian integer."""
    digest = sha256d_bytes(header)
    return int.from_bytes(digest, "little")


def parse_hex_int(value, bits):
    """Parse a hex string into an int of the given bit width.

    Returns None for bad hex, wrong length, or negative values.
    Nonce, ntime, and nbits fields are 32-bit; extranonce2 is
    bounded by the extranonce2 size.
    """
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = int(value, 16)
    except ValueError:
        return None
    if parsed < 0 or parsed >= (1 << bits):
        return None
    return parsed


class AxeOSController:
    """Bitcoin-format translation over one Mutu-native controller."""

    def __init__(self, controller, diagnose_path=None):
        self.controller = controller
        self.share_difficulty = difficulty_from_bits(controller.share_bits)
        self.block_difficulty = difficulty_from_bits(controller.block_bits)
        self.share_target = target_for_bits(controller.share_bits)
        self.block_target = target_for_bits(controller.block_bits)
        self.jobs = {}
        self._job_counter = 0
        self.diagnose_path = diagnose_path
        self._reject_log_total = 0
        self._seen_shares = set()
        self._seen_share_order = deque()

    def _log_reject(self, reason):
        """Log a reject to the node log, sampled to avoid spam.

        The first 5 rejects log, then every 50th. A live run
        with hundreds of rejects stays readable, and the
        status reason counts carry the full totals.
        """
        self._reject_log_total += 1
        total = self._reject_log_total
        if total <= 5 or total % 50 == 0:
            try:
                self.controller.node.log("axeos reject: %s (total %d)" % (reason, total))
            except Exception:
                pass

    def _diagnose(self, record):
        """Append one diagnostic record as JSON, when enabled.

        Rotation cap (v030): one record per submit appended
        forever, so a submitting miner filled the disk through a
        diagnostics file. At MAX_DIAGNOSE_BYTES the file rotates
        to a single .1 generation, bounding total diagnose disk
        near twice the cap.
        """
        if not self.diagnose_path:
            return
        try:
            line = json.dumps(record) + "\n"
            try:
                size = os.path.getsize(self.diagnose_path)
            except OSError:
                size = 0
            if size + len(line) > MAX_DIAGNOSE_BYTES:
                os.replace(self.diagnose_path, self.diagnose_path + ".1")
            with open(self.diagnose_path, "a") as fh:
                fh.write(line)
        except OSError:
            pass

    def _fail(self, reason, address=None, job_id=None, record=None):
        """Count, log, and diagnose one rejection."""
        self.controller.reject(reason)
        self._log_reject(reason)
        entry = {"accepted": False, "reason": reason}
        if address is not None:
            entry["address"] = address
        if job_id is not None:
            entry["job_id"] = job_id
        if record:
            entry.update(record)
        self._diagnose(entry)
        return False, False, reason

    def build_job(self, address, extranonce1):
        """Build one Bitcoin-format job for one producer address.

        Returns (job, reason). The stored job keeps the full Mutu
        template beside the Bitcoin job fields, keyed by a
        Bitcoin job id that never collides with Mutu-native ids.
        """
        template_job, reason = self.controller.build_job(address)
        if template_job is None:
            return None, reason
        template = template_job["template"]
        header = template_job["header"]
        with self.controller.node._lock:
            self._job_counter += 1
            job_id = "axeos%d" % self._job_counter
            job = {
                "job_id": job_id,
                "address": address,
                "template": template,
                "mutu_job": template_job,
                "prevhash": header["prev_hash"],
                "coinb1": COINB1,
                "coinb2": COINB2,
                "merkle_branch": [],
                "version": BITCOIN_VERSION_HEX,
                "nbits": nbits_hex_for_bits(self.controller.block_bits),
                "ntime": "%08x" % header["timestamp"],
                "extranonce1": extranonce1,
                "share_difficulty": self.share_difficulty,
                "block_difficulty": self.block_difficulty,
            }
            self.jobs[job_id] = job
            while len(self.jobs) > 50:
                oldest = next(iter(self.jobs))
                if oldest == job_id:
                    break
                del self.jobs[oldest]
            return job, ""

    def notify_params(self, job):
        """mining.notify params in Bitcoin field order."""
        return [
            job["job_id"],
            job["prevhash"],
            job["coinb1"],
            job["coinb2"],
            job["merkle_branch"],
            job["version"],
            job["nbits"],
            job["ntime"],
            True,
        ]

    def submit(self, address, job_id, extranonce2, ntime_hex, nonce_hex,
                 version_bits_hex=None):
        """Validate one AxeOS submit. Returns (accepted, is_block, reason).

        Stale jobs, wrong addresses, bad hex, and below-target
        hashes are rejected and counted on the shared controller
        counters, with per-reason totals in status files, so status
        files carry AxeOS counts beside Mutu-native counts. A block
        mints the stored Mutu template with a controller-ground
        nonce meeting the chain target, then adopts it through full
        chain validation.

        Version handling: when a sixth submit field is present
        and parses as a 32-bit value, combine_version
        reconstructs the rolled version as job XOR bits,
        the ESP-Miner submit rule. ESP-Miner sends
        version-bits only in that field, not a full
        version, even when the pool reply claims rolling
        is off. When the field is absent, the job
        version is the header version. Ignoring the field
        reconstructs a different header whenever firmware
        rolls version bits.
        """
        controller = self.controller
        node = controller.node
        if not isinstance(address, str) or not isinstance(job_id, str):
            return self._fail("bad submit fields")
        with node._lock:
            job = self.jobs.get(job_id)
            if job is None:
                return self._fail("unknown job", address, job_id)
            if job["address"] != address:
                return self._fail("job belongs to another address", address, job_id)
            if job["mutu_job"]["prev_hash"] != node.chain.tip_hash:
                return self._fail("stale job", address, job_id)
            if not isinstance(extranonce2, str):
                return self._fail("bad extranonce2", address, job_id)
            try:
                bytes.fromhex(extranonce2)
            except ValueError:
                return self._fail("bad extranonce2", address, job_id)
            if len(extranonce2) > 2 * EXTRANONCE2_SIZE:
                return self._fail("bad extranonce2", address, job_id)
            if parse_hex_int(ntime_hex, 32) is None:
                return self._fail("bad ntime", address, job_id)
            if parse_hex_int(nonce_hex, 32) is None:
                return self._fail("bad nonce", address, job_id)
            version_hex = job["version"]
            if version_bits_hex is not None:
                parsed_version = parse_hex_int(version_bits_hex, 32)
                if parsed_version is None:
                    return self._fail("bad version bits", address, job_id)
                version_hex = combine_version(job["version"], version_bits_hex)
            coinbase = coinbase_bytes(
                job["coinb1"],
                job["extranonce1"],
                extranonce2,
                job["coinb2"],
            )
            merkle = merkle_root_hex(coinbase, job["merkle_branch"])
            header = bitcoin_header_bytes(
                version_hex,
                job["prevhash"],
                merkle,
                ntime_hex,
                job["nbits"],
                nonce_hex,
            )
            value = bitcoin_hash_value(header)
            record = {
                "address": address,
                "job_id": job_id,
                "extranonce2": extranonce2,
                "ntime": ntime_hex,
                "nonce": nonce_hex,
                "version_bits": version_bits_hex,
                "version_used": version_hex,
                "prevhash": job["prevhash"],
                "merkle_root": merkle,
                "nbits": job["nbits"],
                "header_hex": header.hex(),
                "hash_hex": "%064x" % value,
                "hash_value": str(value),
                "share_target": str(self.share_target),
                "block_target": str(self.block_target),
            }
            if value >= self.share_target:
                return self._fail("below share target", address, job_id, record)
            share_key = (job_id, address, extranonce2, ntime_hex,
                         nonce_hex, version_bits_hex)
            if share_key in self._seen_shares:
                return self._fail("duplicate share", address, job_id, record)
            self._seen_shares.add(share_key)
            self._seen_share_order.append(share_key)
            while len(self._seen_share_order) > 10000:
                self._seen_shares.discard(self._seen_share_order.popleft())
            controller.shares_accepted += 1
            controller.shares_by_address[address] = (
                controller.shares_by_address.get(address, 0) + 1
            )
            if value >= self.block_target:
                record["accepted"] = True
                record["is_block"] = False
                record["reason"] = ""
                self._diagnose(record)
                return True, False, ""
            block = dict(job["template"])
            # Mint at the template bits (difficulty on by
            # default since v034; TARGET_BITS inside the first
            # interval, legacy templates carry no bits field).
            block["header"] = mine_header(
                job["template"]["header"],
                job["template"]["header"].get("bits", TARGET_BITS),
            )
            ok, reason = node.submit_stratum_block(block)
            if not ok:
                full = "invalid block: %s" % reason
                return self._fail(full, address, job_id, record)
            controller.blocks_found += 1
            record["accepted"] = True
            record["is_block"] = True
            record["reason"] = ""
            self._diagnose(record)
            return True, True, ""


class _AxeOSHandler(socketserver.StreamRequestHandler):
    def send_obj(self, obj):
        try:
            self.wfile.write((json.dumps(obj) + "\n").encode())
            self.wfile.flush()
        except OSError:
            pass

    def send_notify(self, job):
        self.send_obj(
            {
                "id": None,
                "method": "mining.notify",
                "params": self.server.axeos.notify_params(job),
            }
        )

    def handle(self):
        server = self.server
        address = None
        extranonce1 = None
        if not server.register_session(self):
            return
        try:
            for method, mid, params in stratum_messages(self):
                if method == "mining.subscribe":
                    extranonce1 = server.next_extranonce1()
                    server.set_session_extranonce1(self, extranonce1)
                    self.send_obj(
                        {
                            "id": mid,
                            "result": [
                                [
                                    ["mining.set_difficulty", "1"],
                                    ["mining.notify", "1"],
                                ],
                                extranonce1,
                                EXTRANONCE2_SIZE,
                            ],
                            "error": None,
                        }
                    )
                    difficulty = server.axeos.share_difficulty
                    if float(difficulty).is_integer():
                        difficulty = int(difficulty)
                    self.send_obj(
                        {
                            "id": None,
                            "method": "mining.set_difficulty",
                            "params": [difficulty],
                        }
                    )
                elif method == "mining.authorize":
                    candidate = params[0] if params else None
                    ok, reason, _activated = server.axeos.controller.authorize(
                        candidate
                    )
                    if ok:
                        address = candidate
                        server.set_session_address(self, address)
                    self.send_obj(
                        {
                            "id": mid,
                            "result": ok,
                            "error": None if ok else reason,
                        }
                    )
                    if ok:
                        if extranonce1 is None:
                            extranonce1 = server.next_extranonce1()
                            server.set_session_extranonce1(self, extranonce1)
                        job, _reason = server.axeos.build_job(
                            address, extranonce1
                        )
                        if job is not None:
                            self.send_notify(job)
                elif method == "mining.submit":
                    if len(params) < 5:
                        accepted, is_block, reason = (
                            False, False, "bad submit params"
                        )
                    else:
                        version_bits = params[5] if len(params) > 5 else None
                        accepted, is_block, reason = server.axeos.submit(
                            params[0],
                            params[1],
                            params[2],
                            params[3],
                            params[4],
                            version_bits,
                        )
                    self.send_obj(
                        {
                            "id": mid,
                            "result": accepted,
                            "error": None if accepted else reason,
                        }
                    )
                    if is_block:
                        server.refresh_sessions()
                elif method == "mining.configure":
                    self.send_obj(
                        {
                            "id": mid,
                            "result": {
                                "version-rolling": True,
                                "version-rolling.mask": VERSION_ROLLING_MASK_HEX,
                            },
                            "error": None,
                        }
                    )
                elif method == "mining.suggest_difficulty":
                    self.send_obj({"id": mid, "result": True, "error": None})
                else:
                    self.send_obj({"id": mid, "result": None, "error": None})
        finally:
            server.unregister_session(self)


class AxeOSServer(socketserver.ThreadingTCPServer):
    """TCP stratum listener serving Bitcoin-format jobs."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, axeos, host, port):
        self.axeos = axeos
        self.sessions = {}
        self._sessions_lock = threading.Lock()
        self._extranonce_counter = 0
        super().__init__((host, port), _AxeOSHandler)

    @property
    def port(self):
        return self.server_address[1]

    def next_extranonce1(self):
        """One fresh extranonce1 per subscription, 4 bytes hex."""
        with self._sessions_lock:
            self._extranonce_counter += 1
            return "%08x" % self._extranonce_counter

    def register_session(self, handler):
        with self._sessions_lock:
            if len(self.sessions) >= MAX_STRATUM_SESSIONS:
                return False
            self.sessions[handler] = {"address": None, "extranonce1": None}
            return True

    def set_session_address(self, handler, address):
        with self._sessions_lock:
            if handler in self.sessions:
                self.sessions[handler]["address"] = address

    def set_session_extranonce1(self, handler, extranonce1):
        with self._sessions_lock:
            if handler in self.sessions:
                self.sessions[handler]["extranonce1"] = extranonce1

    def unregister_session(self, handler):
        with self._sessions_lock:
            self.sessions.pop(handler, None)

    def refresh_sessions(self):
        """Send a fresh job to every authorized session after a block."""
        with self._sessions_lock:
            targets = [
                (handler, session["address"], session["extranonce1"])
                for handler, session in self.sessions.items()
                if session["address"] is not None
            ]
        for handler, address, extranonce1 in targets:
            job, _reason = self.axeos.build_job(address, extranonce1)
            if job is not None:
                try:
                    handler.send_notify(job)
                except OSError:
                    pass

    def start_background(self):
        thread = threading.Thread(target=self.serve_forever, daemon=True)
        thread.start()
        return thread

    def stop_server(self):
        self.shutdown()
        self.server_close()
