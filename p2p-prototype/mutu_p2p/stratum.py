"""Stratum controller: hardware shares become header-validated blocks.

The controller serves candidate block templates as stratum jobs. A
miner hashes the candidate header: a hash meeting the share target
counts as a share, and a hash meeting the block target is a valid
block, adopted through the same chain validation as a software-mined
block. Nothing here bypasses validation: a stratum block replays
from genesis, checks payouts, registrations, conservation, and
proof of work before adoption, exactly like any other block.

Protocol shape: Stratum V1 JSON-RPC framing over TCP, with method
names matching the v058 bridge (mining.subscribe, mining.authorize,
mining.set_difficulty, mining.notify, mining.submit). One field
differs on purpose: Mutu blocks carry no coinbase transaction.
Payouts live in the header-committed payout record, so a job carries
the header template fields (prev_hash, height, tx_root, payout_root,
producer, timestamp) instead of coinbase stubs and merkle branches.
A miner iterates the header nonce directly. Submitted ntime is
accepted but ignored for hashing: the job timestamp is fixed, and
the header hash covers that timestamp.

Difficulty: two targets in leading-zero bits. The share target is
easier (share_bits < block_bits) so shares arrive often and
blocks rarely. Expected hashes per share are 2 raised to share_bits;
per block, 2 raised to block_bits. Demo and test runs use share_bits
4 with block_bits 8 (16 hashes per share, 256 per block). Stratum
block_bits is a controller filter, not the chain target: the job
template header carries the chain required bits (difficulty on by
default since v034, TARGET_BITS inside the first interval), and a
stratum block clears chain validation when the controller block
target meets or exceeds the template bits. A live Gamma at about 1.1 TH/s needs
share_bits near 40 for roughly one share per second (2 raised to
40 is about 1.1 trillion hashes, matching the Bitcoin difficulty
256 share rate the v058 bridge observed), valid only with block_bits
above 40; share_bits 40 with block_bits 8 is rejected. The Gamma
launcher uses share_bits 40 with block_bits 44. Share difficulty
is a controller setting, never a consensus change.

Gating: authorize checks the effective registry (tip registry plus
pooled registrations, the same effective set software mining uses),
so a miner may produce the block that confirms its own
registration. An unregistered address is rejected. Attestation is
deferred to a possible future upgrade and gates nothing in the
launch path. Activation gates producer pay. A pre-activation
producer block is valid
with the producer share redirected into the work pool, identical to
a software-mined pre-activation block. Activation is never a job
admission check: qualification auto-activates, so a miner cannot
farm the pre-activation fallback forever.

Work authentication: a standard submit authenticates by session
plus payout address, as in Bitcoin pools. A signed submit adds an
identity-key proof: the miner signs the canonical share message
with the element identity key, and the controller verifies it
against the registry identity public key for that payout address.
Signed submits require a registered system with an identity key
on file (demo registry entries carry no identity key, so they
cannot sign). Unsigned submits still produce valid blocks when
they meet the block target, because block validity rests on
registry membership, payout rules, and proof of work, not on
attestation or the share signature; the signature is an
authentication layer for the controller, not a consensus rule.
"""

import json
import socket
import socketserver
import threading
import time
from collections import deque

from .block import canonical_json, hash_header
from .daa import is_registration
from .params import (
    MAX_REGISTRATIONS_PER_BLOCK,
    MAX_STRATUM_LINE_BYTES,
    MAX_STRATUM_MSG_PER_SEC,
    MAX_STRATUM_SESSIONS,
    STRATUM_IDLE_SEC,
    TARGET_BITS,
)
from .signing import verify_signature
from .validation import resolve_registrations, validate_registration


def share_message(job_id, nonce, address):
    """Canonical bytes an identity signature covers for one share."""
    content = {
        "domain": "mutu-share",
        "job_id": job_id,
        "nonce": nonce,
        "address": address,
    }
    return canonical_json(content).encode()


def header_meets_bits(header, bits):
    """True when the header hash beats a leading-zero-bits target."""
    digest = int(hash_header(header), 16)
    return digest < (1 << (256 - bits))


def parse_nonce(value):
    """Accept an int nonce or a hex-string nonce. Returns int or None.

    Bounded to 64 bits (v030): a giant integer nonce previously
    rode into canonical header encoding, and a giant hex string
    raised past the integer digit limit instead of rejecting.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value < 2**64 else None
    if isinstance(value, str):
        if not (1 <= len(value) <= 16):
            return None
        try:
            parsed = int(value, 16)
        except ValueError:
            return None
        return parsed if 0 <= parsed < 2**64 else None
    return None


def stratum_messages(handler):
    """Yield parsed JSON-RPC objects from one miner session.

    Bounds (v030): one line caps at MAX_STRATUM_LINE_BYTES, an
    idle session times out after STRATUM_IDLE_SEC, message rate
    caps per session, and malformed lines (non-object JSON,
    non-list params, oversized id) skip without killing the
    handler thread. Baseline iterated the buffered reader with
    no cap, so one miner could grow memory without a newline,
    hold a thread forever, and crash the handler with a JSON
    array. Each yielded value is (method, msg_id, params) with
    method a bounded string, id a bounded scalar or None, and
    params a list.
    """
    try:
        handler.connection.settimeout(STRATUM_IDLE_SEC)
    except (OSError, AttributeError):
        pass
    window = deque()
    while True:
        try:
            raw = handler.rfile.readline(MAX_STRATUM_LINE_BYTES + 2)
        except (OSError, socket.timeout):
            return
        if not raw:
            return
        if len(raw) > MAX_STRATUM_LINE_BYTES + 1 or not raw.endswith(b"\n"):
            if len(raw) > MAX_STRATUM_LINE_BYTES:
                return
            if not raw.strip():
                continue
        now = time.monotonic()
        window.append(now)
        while window and window[0] <= now - 1.0:
            window.popleft()
        if len(window) > MAX_STRATUM_MSG_PER_SEC:
            return
        try:
            msg = json.loads(raw.decode())
        except (ValueError, UnicodeDecodeError, RecursionError):
            continue
        if not isinstance(msg, dict):
            continue
        method = msg.get("method", "")
        if not isinstance(method, str) or len(method) > 64:
            continue
        mid = msg.get("id")
        if not (
            mid is None
            or (isinstance(mid, str) and len(mid) <= 64)
            or (isinstance(mid, int) and not isinstance(mid, bool)
                and abs(mid) < 2**63)
        ):
            mid = None
        params = msg.get("params")
        if params is None:
            params = []
        if not isinstance(params, list) or len(params) > 16:
            continue
        yield method, mid, params


class StratumController:
    """Job builder and share validator bound to one node."""

    def __init__(self, node, share_bits=4, block_bits=TARGET_BITS):
        if not isinstance(share_bits, int) or isinstance(share_bits, bool):
            raise ValueError("share_bits must be an integer")
        if not isinstance(block_bits, int) or isinstance(block_bits, bool):
            raise ValueError("block_bits must be an integer")
        if share_bits < 0 or block_bits <= 0 or share_bits >= block_bits:
            raise ValueError(
                "share_bits must be at least 0 and below block_bits"
            )
        self.node = node
        self.share_bits = share_bits
        self.block_bits = block_bits
        self.jobs = {}
        self._job_counter = 0
        self.shares_accepted = 0
        self.shares_rejected = 0
        self.shares_signed = 0
        self.blocks_found = 0
        self.shares_by_address = {}
        self.reject_reasons = {}
        self._seen_shares = set()
        self._seen_share_order = deque()

    def reject(self, reason):
        """Count one rejection under a stable reason key.

        The full reason string stays in the submit return value.
        The reason key in the counts strips any detail after a
        colon, so per-reason totals stay small and comparable.
        """
        key = reason.split(":")[0].strip()
        self.shares_rejected += 1
        self.reject_reasons[key] = self.reject_reasons.get(key, 0) + 1

    # -- authorization ------------------------------------------------------
    def authorize(self, address):
        """Check one payout address against the effective registry.

        Returns (ok, reason, activated_or_none). Activated is None
        without an enabled activation config, True or False with one.
        A pooled valid registration authorizes as pending, matching
        the software miner producing its own registration block.
        """
        if not isinstance(address, str) or len(address) > 128:
            return False, "address not registered", None
        node = self.node
        with node._lock:
            node._sync_registry()
            entry = node.system_by_addr.get(address)
            if entry is not None:
                return True, "", self._activated_flag(node, address)
            for tx in node.mempool.txs.values():
                if tx.get("payout_address") != address:
                    continue
                ok, _reason = validate_registration(
                    tx,
                    node.chain.systems,
                    node.chain.seen_nullifiers,
                    node.chain.seen_txids,
                    node.roots,
                    activation=(
                        node.chain.activation
                        if node.activation_on else None
                    ),
                    height=node.chain.height + 1,
                    activation_config=node.activation_config,
                )
                if ok:
                    return True, "", self._activated_flag(node, address)
            return False, "address not registered", None

    def _activated_flag(self, node, address):
        if not node.activation_on:
            return None
        record = node.chain.activation.get(address, {})
        return bool(record.get("activated"))

    def _identity_pub_for(self, address):
        """Identity key for one address from the effective registry.

        The tip registry alone is not enough: in DAA mode before the
        first block, the identity lives in a pooled registration, not
        in the tip registry yet. Resolve the tip registry plus pooled
        registrations, the same effective set template building uses.
        Callers hold the node lock.
        """
        node = self.node
        entry = node.system_by_addr.get(address)
        if entry is not None and entry.get("identity_pub"):
            return entry["identity_pub"]
        # Pooled registrations resolve in cap-sized chunks
        # (v034): the per-block registration cap bounds one
        # block, never identity lookup across the whole pool,
        # so a pooled identity past the first chunk still
        # resolves for signed shares.
        pooled = [
            tx for tx in node.mempool.txs.values() if is_registration(tx)
        ]
        effective = list(node.chain.systems)
        nullifiers = set(node.chain.seen_nullifiers)
        seen = set(node.chain.seen_txids)
        for start in range(0, len(pooled), MAX_REGISTRATIONS_PER_BLOCK):
            chunk = pooled[start:start + MAX_REGISTRATIONS_PER_BLOCK]
            effective, nullifiers, ok, _reason = resolve_registrations(
                effective, nullifiers, seen, chunk, node.roots,
                activation=(
                    node.chain.activation if node.activation_on else None
                ),
                height=node.chain.height + 1,
                activation_config=node.activation_config,
            )
            if not ok:
                return None
            seen.update(tx["txid"] for tx in chunk)
        for system in effective:
            if system["address"] == address:
                return system.get("identity_pub")
        return None

    # -- jobs -----------------------------------------------------------------
    def build_job(self, address):
        """Build one job for one producer address.

        Returns (job, reason). The job template is a full block
        template from the current tip, mempool, and payout rules, so
        a stratum block pays exactly what a software-mined block
        would pay at the same tip.
        """
        node = self.node
        template, reason = node.build_block_template(producer=address)
        if template is None:
            return None, reason
        with node._lock:
            self._job_counter += 1
            job_id = "job%d" % self._job_counter
            header = dict(template["header"])
            job = {
                "job_id": job_id,
                "address": address,
                "template": template,
                "header": header,
                "height": header["height"],
                "prev_hash": header["prev_hash"],
                "timestamp": header["timestamp"],
                "share_bits": self.share_bits,
                "block_bits": self.block_bits,
                # Chain required bits from the template header
                # (v034 default-on; None only in explicit legacy
                # mode). Notify carries this value so a miner
                # reconstructs the exact header the controller
                # validates.
                "bits": header.get("bits"),
            }
            self.jobs[job_id] = job
            while len(self.jobs) > 50:
                oldest = next(iter(self.jobs))
                if oldest == job_id:
                    break
                del self.jobs[oldest]
            return job, ""

    def notify_params(self, job):
        """mining.notify params for one job.

        Final param carries template header bits (v034), or None
        in explicit legacy mode, so miner-side header
        reconstruction hashes the identical header. Appended
        last, after the clean-jobs flag, so earlier field
        positions stay stable.
        """
        header = job["header"]
        return [
            job["job_id"],
            header["prev_hash"],
            header["height"],
            header["tx_root"],
            header["payout_root"],
            header["producer"],
            header["timestamp"],
            job["share_bits"],
            job["block_bits"],
            True,
            header.get("bits"),
        ]

    # -- shares ----------------------------------------------------------------
    def submit(self, address, job_id, nonce, identity_sig=None):
        """Validate one share. Returns (accepted, is_block, reason).

        Stale jobs, below-target hashes, and bad identity signatures
        are rejected and counted. A hash meeting the block target
        builds the full block from the job template and adopts it
        through node validation and relay.
        """
        node = self.node
        if not isinstance(address, str) or not isinstance(job_id, str):
            self.reject("bad submit fields")
            return False, False, "bad submit fields"
        nonce = parse_nonce(nonce)
        if nonce is None:
            self.reject("bad nonce")
            return False, False, "bad nonce"
        with node._lock:
            job = self.jobs.get(job_id)
            if job is None:
                self.reject("unknown job")
                return False, False, "unknown job"
            if job["address"] != address:
                self.reject("job belongs to another address")
                return False, False, "job belongs to another address"
            if job["prev_hash"] != node.chain.tip_hash:
                self.reject("stale job")
                return False, False, "stale job"
            share_key = (job_id, address, nonce)
            if share_key in self._seen_shares:
                self.reject("duplicate share")
                return False, False, "duplicate share"
            header = dict(job["header"])
            header["nonce"] = nonce
            if not header_meets_bits(header, self.share_bits):
                self.reject("below share target")
                return False, False, "below share target"
            if identity_sig is not None:
                identity_pub = self._identity_pub_for(address)
                if not identity_pub:
                    self.reject("no identity on file")
                    return False, False, "no identity on file"
                if not verify_signature(
                    identity_pub,
                    share_message(job_id, nonce, address),
                    identity_sig,
                ):
                    self.reject("bad identity signature")
                    return False, False, "bad identity signature"
                self.shares_signed += 1
            self._seen_shares.add(share_key)
            self._seen_share_order.append(share_key)
            while len(self._seen_share_order) > 10000:
                self._seen_shares.discard(self._seen_share_order.popleft())
            self.shares_accepted += 1
            self.shares_by_address[address] = (
                self.shares_by_address.get(address, 0) + 1
            )
            if not header_meets_bits(header, self.block_bits):
                return True, False, ""
            block = dict(job["template"])
            block["header"] = header
            ok, reason = node.submit_stratum_block(block)
            if not ok:
                self.reject("invalid block: %s" % reason)
                return False, False, "invalid block: %s" % reason
            self.blocks_found += 1
            return True, True, ""

    def stats(self):
        """JSON-safe controller stats for status files."""
        return {
            "stratum_shares": self.shares_accepted,
            "stratum_rejected": self.shares_rejected,
            "stratum_signed": self.shares_signed,
            "stratum_blocks": self.blocks_found,
            "stratum_miners": len(self.shares_by_address),
            "stratum_shares_by_address": dict(self.shares_by_address),
        "stratum_reject_reasons": dict(self.reject_reasons),
        }


class _StratumHandler(socketserver.StreamRequestHandler):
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
                "params": self.server.controller.notify_params(job),
            }
        )

    def handle(self):
        server = self.server
        address = None
        if not server.register_session(self):
            return
        try:
            for method, mid, params in stratum_messages(self):
                if method == "mining.subscribe":
                    self.send_obj(
                        {
                            "id": mid,
                            "result": [
                                [
                                    ["mining.notify", "1"],
                                    ["mining.set_difficulty", "1"],
                                ],
                                "00000000",
                                4,
                            ],
                            "error": None,
                        }
                    )
                    self.send_obj(
                        {
                            "id": None,
                            "method": "mining.set_difficulty",
                            "params": [server.controller.share_bits],
                        }
                    )
                elif method == "mining.authorize":
                    candidate = params[0] if params else None
                    ok, reason, _activated = server.controller.authorize(candidate)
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
                        job, _reason = server.controller.build_job(address)
                        if job is not None:
                            self.send_notify(job)
                elif method == "mining.submit":
                    accepted, is_block, reason = self._handle_submit(params, None)
                    self.send_obj(
                        {
                            "id": mid,
                            "result": accepted,
                            "error": None if accepted else reason,
                        }
                    )
                    if is_block:
                        server.refresh_sessions()
                elif method == "mining.submit_signed":
                    sig = params[4] if len(params) > 4 else None
                    accepted, is_block, reason = self._handle_submit(params, sig)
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
                    self.send_obj({"id": mid, "result": {}, "error": None})
                elif method == "mining.suggest_difficulty":
                    self.send_obj({"id": mid, "result": True, "error": None})
                else:
                    self.send_obj({"id": mid, "result": None, "error": None})
        finally:
            server.unregister_session(self)

    def _handle_submit(self, params, identity_sig):
        if len(params) < 4:
            return False, False, "bad submit params"
        address, job_id, _ntime, nonce = params[0], params[1], params[2], params[3]
        return self.server.controller.submit(address, job_id, nonce, identity_sig)


class StratumServer(socketserver.ThreadingTCPServer):
    """TCP stratum listener bound to one controller."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, controller, host, port):
        self.controller = controller
        self.sessions = {}
        self._sessions_lock = threading.Lock()
        super().__init__((host, port), _StratumHandler)

    @property
    def port(self):
        return self.server_address[1]

    def register_session(self, handler):
        with self._sessions_lock:
            if len(self.sessions) >= MAX_STRATUM_SESSIONS:
                return False
            self.sessions[handler] = None
            return True

    def set_session_address(self, handler, address):
        with self._sessions_lock:
            if handler in self.sessions:
                self.sessions[handler] = address

    def unregister_session(self, handler):
        with self._sessions_lock:
            self.sessions.pop(handler, None)

    def refresh_sessions(self):
        """Send a fresh job to every authorized session after a block."""
        with self._sessions_lock:
            targets = [
                (handler, address)
                for handler, address in self.sessions.items()
                if address is not None
            ]
        for handler, address in targets:
            job, _reason = self.controller.build_job(address)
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
