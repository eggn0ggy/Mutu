"""Scripted stratum miner for tests and demos. No hardware required.

Speaks the controller protocol: subscribe, authorize, notify, submit,
submit_signed. A job carries header template fields; the miner
iterates the header nonce and hashes the canonical header JSON, the
same hash the chain validates. Signed submits use an element
identity key over the canonical share message.
"""

import json
import socket

from .block import hash_header
from .params import PROTOCOL_VERSION
from .stratum import header_meets_bits, share_message


class StratumError(Exception):
    pass


class ScriptedMiner:
    """One stratum session. Synchronous request handling over TCP."""

    def __init__(self, timeout=30.0):
        self.timeout = timeout
        self.sock = None
        self.rfile = None
        self.wfile = None
        self._next_id = 1
        self.address = None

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
        self.wfile.write(json.dumps({"id": msg_id, "method": method, "params": params}) + "\n")
        self.wfile.flush()
        return msg_id

    def _read(self):
        line = self.rfile.readline()
        if not line:
            raise StratumError("connection closed by server")
        return json.loads(line)

    def _read_until_id(self, msg_id):
        """Read messages until the response with msg_id, keeping notifies.

        The server sends a response before any follow-up notify, so a
        notify for the current request cannot arrive before the
        response. Notifies collected here belong to the caller.
        """
        notifies = []
        while True:
            msg = self._read()
            if msg.get("id") == msg_id:
                return msg, notifies
            if msg.get("method") == "mining.notify":
                notifies.append(msg)

    def subscribe(self):
        msg_id = self._send("mining.subscribe", [])
        resp, _notifies = self._read_until_id(msg_id)
        if resp.get("error") is not None:
            raise StratumError("subscribe failed: %s" % resp.get("error"))
        return resp.get("result")

    def authorize(self, address, password="x"):
        self.address = address
        msg_id = self._send("mining.authorize", [address, password])
        resp, notifies = self._read_until_id(msg_id)
        if resp.get("error") is not None:
            return False, resp.get("error"), notifies
        return bool(resp.get("result")), "", notifies

    def wait_job(self, timeout=None):
        """Read messages until a mining.notify arrives. Returns a job dict."""
        if timeout is not None:
            self.sock.settimeout(timeout)
        try:
            while True:
                msg = self._read()
                if msg.get("method") == "mining.notify":
                    return parse_notify(msg["params"])
        finally:
            if timeout is not None:
                self.sock.settimeout(self.timeout)

    @staticmethod
    def header_for_job(job, nonce):
        header = {
            "version": job["version"],
            "height": job["height"],
            "prev_hash": job["prev_hash"],
            "timestamp": job["timestamp"],
            "tx_root": job["tx_root"],
            "payout_root": job["payout_root"],
            "producer": job["producer"],
            "nonce": nonce,
        }
        # Template bits ride in notify (v034 default-on); legacy
        # jobs carry None and reconstruct without the field.
        if job.get("bits") is not None:
            header["bits"] = job["bits"]
        return header

    def find_nonce(self, job, bits, start=0, limit=None):
        """Search nonces from start for a hash meeting bits. Returns nonce or None."""
        nonce = start
        checked = 0
        while limit is None or checked < limit:
            header = self.header_for_job(job, nonce)
            if header_meets_bits(header, bits):
                return nonce
            nonce += 1
            checked += 1
        return None

    def submit(self, job, nonce, identity_sig=None):
        """Submit one nonce. Returns (accepted, is_block)."""
        header = self.header_for_job(job, nonce)
        is_block = header_meets_bits(header, job["block_bits"])
        if identity_sig is None:
            method = "mining.submit"
            params = [job["producer"], job["job_id"], job["timestamp"], nonce]
        else:
            method = "mining.submit_signed"
            params = [
                job["producer"],
                job["job_id"],
                job["timestamp"],
                nonce,
                identity_sig,
            ]
        msg_id = self._send(method, params)
        resp, _notifies = self._read_until_id(msg_id)
        if resp.get("error") is not None:
            return False, False
        return bool(resp.get("result")), is_block and bool(resp.get("result"))

    def sign_share(self, element, job, nonce):
        """Sign one share with an element identity key. Returns hex signature."""
        return element.sign(
            share_message(job["job_id"], nonce, job["producer"])
        )


def parse_notify(params):
    """Convert mining.notify params into a job dict.

    Final param carries template header bits (v034), None in
    explicit legacy mode. Ten-param notifies from older servers
    parse with bits None.
    """
    (
        job_id,
        prev_hash,
        height,
        tx_root,
        payout_root,
        producer,
        timestamp,
        share_bits,
        block_bits,
        _clean,
    ) = params[:10]
    bits = params[10] if len(params) > 10 else None
    return {
        "job_id": job_id,
        "prev_hash": prev_hash,
        "height": height,
        "tx_root": tx_root,
        "payout_root": payout_root,
        "producer": producer,
        "timestamp": timestamp,
        "share_bits": share_bits,
        "block_bits": block_bits,
        "bits": bits,
        "version": PROTOCOL_VERSION,
    }
