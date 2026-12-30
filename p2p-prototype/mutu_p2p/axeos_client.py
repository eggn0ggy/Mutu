"""Simulated AxeOS miner for tests and demos. No hardware required.

Speaks Bitcoin Stratum V1 against the AxeOS translation layer:
subscribe, authorize, notify, submit, with Bitcoin field order.
A job carries coinbase parts and a merkle branch; the miner
builds the coinbase, computes the merkle root, builds the
80-byte Bitcoin header, and searches the nonce for a hash
meeting the set difficulty. A hash meeting the block target
from nbits is a block.

Independence rule: this module shares no code with the
server module. Header construction below is written
directly from the Bitcoin stratum field layout, not
imported from the server. A round-trip test with this
client therefore checks server validation against an
independent header builder, not against the server code
itself. The v010 client imported server functions, which
masked a server-side field error: both sides agreed with
each other while real firmware disagreed.

Submit version field: ESP-Miner sends version-bits only
as a sixth submit field, not a full version, and hashes
with the rolled version, job XOR bits. The client
mirrors that path in submit_version_bits: hash with
the XOR version, send only the bits. The plain submit
path still sends a full version as the sixth field
when one is given, for miners that send full versions.
"""

import hashlib
import json
import socket
import struct


def client_sha256d_bytes(data):
    """Double SHA-256, returned as raw bytes."""
    first = hashlib.sha256(data).digest()
    return hashlib.sha256(first).digest()


def client_coinbase_bytes(coinb1, extranonce1, extranonce2, coinb2):
    """One coinbase transaction from four hex parts, in order."""
    return bytes.fromhex(coinb1 + extranonce1 + extranonce2 + coinb2)


def client_merkle_root_hex(coinbase, branch):
    """Merkle root hex for one coinbase and a branch list.

    Branch entries arrive as display hex and reverse to
    internal byte order before combining.
    """
    root = client_sha256d_bytes(coinbase)
    for entry in branch:
        root = client_sha256d_bytes(root + bytes.fromhex(entry)[::-1])
    return root.hex()


def client_per_word_reverse(data):
    """Reverse bytes inside each 4-byte word, word order kept.

    Written directly from the firmware rule, not imported
    from the server module. Prevhash as stored by firmware
    reverses bytes inside each word only.
    """
    out = bytearray()
    for idx in range(0, len(data), 4):
        out += data[idx:idx + 4][::-1]
    return bytes(out)


def client_bitcoin_header_bytes(version_hex, prevhash_hex, merkle_hex,
                                ntime_hex, nbits_hex, nonce_hex):
    """80-byte Bitcoin header from job and submit fields.

    Firmware software header, written independently from
    the firmware rule: version, ntime, nbits, and nonce
    serialize little-endian; prevhash reverses bytes
    inside each 4-byte word only; merkle root is the raw
    coinbase digest with no reversal.
    """
    version = struct.pack("<I", int(version_hex, 16))
    prevhash = client_per_word_reverse(bytes.fromhex(prevhash_hex))
    merkle = bytes.fromhex(merkle_hex)
    ntime = struct.pack("<I", int(ntime_hex, 16))
    nbits = struct.pack("<I", int(nbits_hex, 16))
    nonce = struct.pack("<I", int(nonce_hex, 16))
    return version + prevhash + merkle + ntime + nbits + nonce


def client_bitcoin_hash_value(header):
    """Hash value of one Bitcoin header as a little-endian integer."""
    digest = client_sha256d_bytes(header)
    return int.from_bytes(digest, "little")


CLIENT_VERSION_ROLLING_MASK = 0x1FFFE000


def client_combine_version(job_version_hex, version_bits_hex):
    """Header version from job version and submitted bits.

    Written directly from the firmware submit rule, not
    imported from the server module. Firmware sends
    version bits as rolled version XOR job version, so
    the rolled version is job XOR bits. A submitted
    field that already carries the job version bits
    outside the mask is a full version and is used
    as-is. An absent field falls back to the job
    version.
    """
    job = int(job_version_hex, 16)
    if version_bits_hex is None:
        return "%08x" % job
    bits = int(version_bits_hex, 16)
    if (bits & ~CLIENT_VERSION_ROLLING_MASK) == (job & ~CLIENT_VERSION_ROLLING_MASK):
        return "%08x" % bits
    return "%08x" % (job ^ bits)


def client_nbits_to_target(nbits):
    """Integer target decoded from a compact (nbits) value."""
    size = nbits >> 24
    mantissa = nbits & 0x007FFFFF
    if size <= 3:
        return mantissa >> (8 * (3 - size))
    return mantissa << (8 * (size - 3))


class AxeOSError(Exception):
    pass


class SimulatedAxeOSMiner:
    """One Bitcoin-format stratum session. Synchronous over TCP."""

    def __init__(self, timeout=30.0):
        self.timeout = timeout
        self.sock = None
        self.rfile = None
        self.wfile = None
        self._next_id = 1
        self._pending = []
        self.address = None
        self.extranonce1 = None
        self.extranonce2_size = None
        self.share_difficulty = None

    def connect(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        self.rfile = self.sock.makefile("r")
        self.wfile = self.sock.makefile("w")
        return self

    def close(self):
        try:
            if self.rfile is not None:
                self.rfile.close()
            if self.wfile is not None:
                self.wfile.close()
            if self.sock is not None:
                self.sock.close()
        except OSError:
            pass
        self.rfile = None
        self.wfile = None
        self.sock = None

    def _send(self, method, params):
        msg_id = self._next_id
        self._next_id += 1
        self.wfile.write(
            json.dumps({"id": msg_id, "method": method, "params": params}) + "\n"
        )
        self.wfile.flush()
        return msg_id

    def _read(self):
        if self._pending:
            return self._pending.pop(0)
        line = self.rfile.readline()
        if not line:
            raise AxeOSError("connection closed by server")
        return json.loads(line)

    def _read_until_id(self, msg_id):
        """Read messages until the response with msg_id."""
        extra = []
        while True:
            msg = self._read()
            if msg.get("id") == msg_id:
                return msg, extra
            extra.append(msg)

    def subscribe(self):
        """Subscribe. Returns the subscription triple."""
        msg_id = self._send("mining.subscribe", ["simulated-axeos/1"])
        resp, extra = self._read_until_id(msg_id)
        if resp.get("error") is not None:
            raise AxeOSError("subscribe failed: %s" % resp.get("error"))
        _methods, extranonce1, extranonce2_size = resp["result"]
        self.extranonce1 = extranonce1
        self.extranonce2_size = extranonce2_size
        for msg in extra:
            if msg.get("method") == "mining.set_difficulty":
                self.share_difficulty = msg["params"][0]
        # The server sends set_difficulty directly after the
        # subscribe response. Consume it here; any other message
        # goes back on the pending queue instead of being lost.
        following = self._read()
        if following.get("method") == "mining.set_difficulty":
            self.share_difficulty = following["params"][0]
        else:
            self._pending.append(following)
        return extranonce1, extranonce2_size

    def authorize(self, address, password="x"):
        self.address = address
        msg_id = self._send("mining.authorize", [address, password])
        resp, extra = self._read_until_id(msg_id)
        for msg in extra:
            if msg.get("method") == "mining.set_difficulty":
                self.share_difficulty = msg["params"][0]
        if resp.get("error") is not None:
            return False, resp.get("error"), extra
        return bool(resp.get("result")), "", extra

    def wait_job(self, timeout=None):
        """Read messages until a mining.notify arrives."""
        if timeout is not None:
            self.sock.settimeout(timeout)
        try:
            while True:
                msg = self._read()
                if msg.get("method") == "mining.set_difficulty":
                    self.share_difficulty = msg["params"][0]
                    continue
                if msg.get("method") == "mining.notify":
                    return parse_axeos_notify(msg["params"])
        finally:
            if timeout is not None:
                self.sock.settimeout(self.timeout)

    def header_value(self, job, extranonce2, nonce, version_hex=None):
        """Bitcoin hash value for one job, extranonce2, and nonce."""
        version = version_hex if version_hex is not None else job["version"]
        coinbase = client_coinbase_bytes(
            job["coinb1"],
            self.extranonce1,
            extranonce2,
            job["coinb2"],
        )
        merkle = client_merkle_root_hex(coinbase, job["merkle_branch"])
        header = client_bitcoin_header_bytes(
            version,
            job["prevhash"],
            merkle,
            job["ntime"],
            job["nbits"],
            "%08x" % nonce,
        )
        return client_bitcoin_hash_value(header)

    def find_nonce(self, job, target, extranonce2="00000000", start=0,
                   version_hex=None):
        """Search nonces for a hash value below target."""
        nonce = start
        while True:
            if self.header_value(job, extranonce2, nonce, version_hex) < target:
                return nonce
            nonce += 1

    def block_target(self, job):
        """Block target decoded from the job nbits field."""
        return client_nbits_to_target(int(job["nbits"], 16))

    def submit(self, job, extranonce2, nonce, version_hex=None):
        """Submit one nonce. Returns (accepted, is_block)."""
        value = self.header_value(job, extranonce2, nonce, version_hex)
        is_block = value < self.block_target(job)
        worker = job.get("worker") or self.address
        params = [worker, job["job_id"], extranonce2, job["ntime"], "%08x" % nonce]
        if version_hex is not None:
            params.append(version_hex)
        msg_id = self._send("mining.submit", params)
        resp, _extra = self._read_until_id(msg_id)
        if resp.get("error") is not None:
            return False, False
        accepted = bool(resp.get("result"))
        return accepted, is_block and accepted

    def submit_version_bits(self, job, extranonce2, nonce, version_bits):
        """Submit one nonce hashed with XOR version bits.

        Hashes with the rolled version, job XOR bits,
        sends only the version bits as the sixth field,
        matching the ESP-Miner path in the v011 live
        capture. Returns (accepted, is_block).
        """
        combined = client_combine_version(job["version"], version_bits)
        value = self.header_value(job, extranonce2, nonce, combined)
        is_block = value < self.block_target(job)
        worker = job.get("worker") or self.address
        params = [
            worker,
            job["job_id"],
            extranonce2,
            job["ntime"],
            "%08x" % nonce,
            version_bits,
        ]
        msg_id = self._send("mining.submit", params)
        resp, _extra = self._read_until_id(msg_id)
        if resp.get("error") is not None:
            return False, False
        accepted = bool(resp.get("result"))
        return accepted, is_block and accepted


def parse_axeos_notify(params):
    """Convert Bitcoin mining.notify params into a job dict."""
    (
        job_id,
        prevhash,
        coinb1,
        coinb2,
        merkle_branch,
        version,
        nbits,
        ntime,
        _clean,
    ) = params
    return {
        "job_id": job_id,
        "prevhash": prevhash,
        "coinb1": coinb1,
        "coinb2": coinb2,
        "merkle_branch": merkle_branch,
        "version": version,
        "nbits": nbits,
        "ntime": ntime,
        "worker": None,
    }
