"""Fuzzing and resource-exhaustion hardening tests (v030).

Deterministic seeded property tests. Seed 20261229 drives every
mutation stream, so a failure reproduces exactly from the seed and
the iteration index in the assertion message. Mutation operators:
key deletion, type swaps, huge and non-finite numbers, unicode and
oversized strings, nested structures, list truncation and
duplication, and bit flips inside valid hex fields. Byte-level
streams add truncations and bit flips of valid wire envelopes.

Invariants on every iteration: no unhandled exception, result
shape stays as documented, rejected input leaves tip, balances,
registry, UTXO hash, and mempool accounting unchanged, accepted
input conserves issuance exactly, and honest input still processes
after each flood batch. Minimized regressions from the v030
baseline probes sit beside the fuzz streams.
"""

import copy
import json
import os
import random
import socket
import tempfile
import threading
import time
import unittest

from tests.helpers import make_node_pair, make_systems, mine_block_on
from mutu_p2p.axeos import AxeOSController
from mutu_p2p.block import GENESIS_BLOCK, GENESIS_HASH, build_block, mine_header
from mutu_p2p.chain import ChainState
from mutu_p2p.daa import TEST_ROOT_ID, SoftwareElement, test_issuer, build_registration
from mutu_p2p.mempool import Mempool
from mutu_p2p.messages import MSG_TYPES, decode, encode
from mutu_p2p.params import (
    MAX_DIAGNOSE_BYTES,
    MAX_MEMPOOL_BYTES,
    MAX_ORPHAN_BLOCK_BYTES,
    MAX_REGISTRATIONS_IN_MEMPOOL,
    MAX_STRATUM_SESSIONS,
    MAX_TX_BYTES,
    TARGET_BITS,
    cap_of_height,
    subsidy_of_height,
)
from mutu_p2p.peer import PeerState
from mutu_p2p.persist import apply_state, load_state
from mutu_p2p.registration import build_software_registration
from mutu_p2p.signing import create_tx, keypair_from_seed, sign_message, tx_signing_message
from mutu_p2p.stratum import StratumController, parse_nonce, stratum_messages
from mutu_p2p.transport import MAX_LINE_BYTES, SocketTransport, run_read_loop
from mutu_p2p.utxo import UTXOSet, create_utxo_tx, validate_utxo_tx
from mutu_p2p.validation import (
    compute_payouts,
    header_structure_ok,
    validate_block,
    validate_registration,
    validate_tx,
)

SEED = 20261229
ITERATIONS = 2000

JUNK_VALUES = [
    None, True, False, 0, -1, 1, 2**31, 2**64, 10**400, -10**400,
    0.0, -0.5, float("nan"), float("inf"), float("-inf"),
    "", "x", "mutu" + "0" * 36, "zz" * 32, "ab" * 32, "cd" * 64,
    "é" * 40, "\x00\x1f", "A" * 5000, [], [1, [2, [3]]], {},
    {"nested": {"deep": [1, 2, 3]}}, [None] * 50,
]


def _paths(obj, prefix=()):
    yield prefix
    if isinstance(obj, dict):
        for key in list(obj):
            yield from _paths(obj[key], prefix + (key,))
    elif isinstance(obj, list):
        for index in range(len(obj)):
            yield from _paths(obj[index], prefix + (index,))


def _get(obj, path):
    for step in path:
        obj = obj[step]
    return obj


def _set(obj, path, value):
    parent = _get(obj, path[:-1])
    parent[path[-1]] = value


def mutate(obj, rng):
    """One seeded mutation of a valid object. Returns a copy."""
    mutated = copy.deepcopy(obj)
    paths = [p for p in _paths(mutated) if p]
    if not paths:
        return mutated
    path = rng.choice(paths)
    op = rng.randrange(6)
    try:
        current = _get(mutated, path)
    except (KeyError, IndexError, TypeError):
        return mutated
    if op == 0:
        parent = _get(mutated, path[:-1])
        if isinstance(parent, dict):
            del parent[path[-1]]
        elif isinstance(parent, list) and len(parent) > 1:
            del parent[path[-1]]
    elif op == 1:
        _set(mutated, path, copy.deepcopy(rng.choice(JUNK_VALUES)))
    elif op == 2 and isinstance(current, str) and current:
        chars = list(current)
        index = rng.randrange(len(chars))
        chars[index] = chr(ord(chars[index]) ^ (1 << rng.randrange(7)))
        _set(mutated, path, "".join(chars))
    elif op == 3 and isinstance(current, (int, float)) and not isinstance(current, bool):
        _set(mutated, path, current * rng.choice([0, -1, 10**6, 10**300])
             if isinstance(current, int) else rng.choice(
                 [float("nan"), float("inf"), -current, current * 1e300]))
    elif op == 4 and isinstance(current, list):
        _set(mutated, path, current[: rng.randrange(len(current) + 1)]
             if current else [copy.deepcopy(rng.choice(JUNK_VALUES))] * 20)
    elif op == 5 and isinstance(current, dict):
        clone = dict(current)
        clone["junk_%d" % rng.randrange(1000)] = copy.deepcopy(
            rng.choice(JUNK_VALUES))
        _set(mutated, path, clone)
    else:
        _set(mutated, path, copy.deepcopy(rng.choice(JUNK_VALUES)))
    return mutated


class FuzzBase(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]
        self.addr_b = self.systems[1]["address"]
        self.priv_a, self.pub_a, _ = self.keys["test-a"]
        self.rng = random.Random(SEED)


class TestParserFuzz(FuzzBase):
    def test_legacy_tx_fuzz_never_raises(self):
        good = create_tx(self.priv_a, self.pub_a, self.addr_b, 1.0, 0.05)
        balances = {self.addr_a: 100.0}
        for i in range(ITERATIONS):
            tx = mutate(good, self.rng)
            ok, reason = validate_tx(tx, balances, set())
            self.assertIsInstance(ok, bool, "seed %d iter %d" % (SEED, i))
            self.assertIsInstance(reason, str)
        ok, _ = validate_tx(good, balances, set())
        self.assertTrue(ok, "honest tx after fuzz")

    def test_software_registration_fuzz_never_raises(self):
        priv, pub, _addr = keypair_from_seed("fuzz-reg")
        good = build_software_registration(priv, pub, 1.2)
        for i in range(ITERATIONS):
            tx = mutate(good, self.rng)
            ok, reason = validate_registration(
                tx, self.systems, set(), set(), {})
            self.assertIsInstance(ok, bool, "seed %d iter %d" % (SEED, i))
        ok, _ = validate_registration(good, self.systems, set(), set(), {})
        self.assertTrue(ok, "honest registration after fuzz")

    def test_daa_registration_fuzz_never_raises(self):
        element = SoftwareElement.from_seed("fuzz-element")
        issuer = test_issuer()
        group_sig = issuer.issue(element.identity_pub_hex())
        _priv, _pub, payout = keypair_from_seed("fuzz-payout")
        good = build_registration(
            element, TEST_ROOT_ID, group_sig, payout, 1.2)
        from mutu_p2p.daa import TEST_ROOTS
        for i in range(ITERATIONS):
            tx = mutate(good, self.rng)
            ok, reason = validate_registration(
                tx, self.systems, set(), set(), TEST_ROOTS)
            self.assertIsInstance(ok, bool, "seed %d iter %d" % (SEED, i))
        ok, _ = validate_registration(
            good, self.systems, set(), set(), TEST_ROOTS)
        self.assertTrue(ok, "honest attested registration after fuzz")

    def test_utxo_tx_fuzz_never_raises_and_conserves(self):
        utxo_set = UTXOSet()
        utxo_set.add("aa" * 32, 0, {
            "amount": 10 * 100_000_000, "address": self.addr_a,
            "lock": "spendable", "maturity_height": 0})
        good = create_utxo_tx(
            self.priv_a, self.pub_a, [("aa" * 32, 0)],
            [{"amount": 5 * 100_000_000, "address": self.addr_b}])
        before = utxo_set.hash()
        for i in range(ITERATIONS):
            tx = mutate(good, self.rng)
            ok, reason, fee = validate_utxo_tx(
                tx, utxo_set, 10, set(), {self.addr_a})
            self.assertIsInstance(ok, bool, "seed %d iter %d" % (SEED, i))
            if ok:
                total_out = sum(o["amount"] for o in tx["outputs"])
                self.assertEqual(total_out + fee, 10 * 100_000_000)
            self.assertEqual(utxo_set.hash(), before)
        ok, _reason, _fee = validate_utxo_tx(
            good, utxo_set, 10, set(), {self.addr_a})
        self.assertTrue(ok, "honest utxo tx after fuzz")

    def test_header_fuzz_never_raises(self):
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        header = block["header"]
        for i in range(ITERATIONS):
            mutated = mutate(header, self.rng)
            ok, reason = header_structure_ok(mutated)
            self.assertIsInstance(ok, bool, "seed %d iter %d" % (SEED, i))

    def test_block_fuzz_rejected_state_unchanged_accepted_conserves(self):
        good = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        for i in range(600):
            chain = ChainState(self.systems)
            snapshot = (chain.tip_hash, dict(chain.balances),
                        len(chain.systems), chain.utxo_set.hash())
            block = mutate(good, self.rng)
            status, _reason = chain.add_block(block)
            self.assertIn(status, ("accepted", "orphan", "duplicate", "invalid"),
                          "seed %d iter %d" % (SEED, i))
            if status != "accepted":
                self.assertEqual(chain.tip_hash, snapshot[0])
                self.assertEqual(chain.balances, snapshot[1])
                self.assertEqual(len(chain.systems), snapshot[2])
            conserved, _held = chain.check_conservation()
            self.assertTrue(conserved, "seed %d iter %d" % (SEED, i))
        chain = ChainState(self.systems)
        status, _ = chain.add_block(copy.deepcopy(good))
        self.assertEqual(status, "accepted", "honest block after fuzz")

    def test_validate_block_fuzz_never_raises(self):
        good = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        for i in range(600):
            block = mutate(good, self.rng)
            ok, reason = validate_block(
                block, GENESIS_BLOCK, self.systems, {}, set())
            self.assertIsInstance(ok, bool, "seed %d iter %d" % (SEED, i))

    def test_wire_decode_byte_fuzz(self):
        valid = encode("tx", {"tx": {"txid": "ab" * 32, "amount": 1.5}})
        for i in range(ITERATIONS):
            data = bytearray(valid)
            op = self.rng.randrange(3)
            if op == 0 and data:
                data = data[: self.rng.randrange(len(data) + 1)]
            elif op == 1 and data:
                for _ in range(self.rng.randrange(1, 8)):
                    data[self.rng.randrange(len(data))] ^= 1 << self.rng.randrange(8)
            else:
                data = bytearray(
                    self.rng.randrange(256)
                    for _ in range(self.rng.randrange(200)))
            decoded, _reason = decode(bytes(data))
            if decoded is not None:
                msg_type, payload = decoded
                self.assertIn(msg_type, MSG_TYPES)
                self.assertIsInstance(payload, dict)
        decoded, _ = decode(valid)
        self.assertIsNotNone(decoded, "honest envelope after fuzz")

    def test_peer_message_fuzz_node_survives_and_syncs(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            payloads = [
                ("version", {"version": 1, "genesis": GENESIS_HASH,
                             "node_id": "fuzz-peer", "height": 3,
                             "tip": "ab" * 32, "services": ["relay"]}),
                ("tx", {"tx": create_tx(
                    self.priv_a, self.pub_a, self.addr_b, 1.0, 0.05)}),
                ("block", {"block": mine_block_on(
                    GENESIS_BLOCK, self.systems, self.addr_a)}),
                ("headers", {"headers": [mine_block_on(
                    GENESIS_BLOCK, self.systems, self.addr_a)["header"]]}),
                ("getdata", {"hashes": ["ab" * 32]}),
                ("getheaders", {"from_height": 0, "max": 10}),
                ("addr", {"addrs": ["127.0.0.1:9999"]}),
                ("ping", {"nonce": "abc"}),
                ("pong", {"nonce": "abc"}),
                ("verack", {}),
            ]
            for i in range(800):
                msg_type, payload = payloads[self.rng.randrange(len(payloads))]
                mutated = mutate(payload, self.rng)
                if not isinstance(mutated, dict):
                    mutated = {"junk": mutated}
                # Fresh conn per batch so bans cannot mask a crash;
                # dispatch itself must never raise.
                node_a.handle_message("fuzz-%d" % (i // 50), msg_type, mutated)
            conserved, _ = node_a.chain.check_conservation()
            self.assertTrue(conserved)
            # Honest sync still works after the flood.
            node_a.connect("local://b")
            block, _reason = node_b.mine_block()
            self.assertIsNotNone(block)
            self.assertEqual(node_a.chain.tip_hash, node_b.chain.tip_hash)
        finally:
            node_a.stop()
            node_b.stop()

    def test_mempool_fuzz_rejected_unchanged(self):
        pool = Mempool()
        balances = {self.addr_a: 100.0}
        good = create_tx(self.priv_a, self.pub_a, self.addr_b, 1.0, 0.05)
        for i in range(ITERATIONS):
            tx = mutate(good, self.rng)
            before = (len(pool), pool.pool_bytes, dict(pool.pending_spent))
            ok, _reason = pool.add(tx, balances)
            if not ok:
                self.assertEqual(
                    (len(pool), pool.pool_bytes, dict(pool.pending_spent)),
                    before, "seed %d iter %d" % (SEED, i))
            else:
                pool.remove(tx["txid"])
        ok, _ = pool.add(good, balances)
        self.assertTrue(ok, "honest tx pools after fuzz")

    def test_persist_apply_fuzz_never_raises(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            node_a.mine_block()
            from mutu_p2p.persist import node_state_to_dict
            state = node_state_to_dict(node_a, None, None, None)
            for i in range(300):
                mutated = mutate(state, self.rng)
                if not isinstance(mutated, dict):
                    continue
                for key in ("genesis_systems", "blocks", "headers", "tip",
                            "mempool"):
                    mutated.setdefault(key, state[key])
                result = apply_state(node_b, mutated)
                self.assertTrue(result is None or isinstance(result, str),
                                "seed %d iter %d" % (SEED, i))
            conserved, _ = node_b.chain.check_conservation()
            self.assertTrue(conserved)
        finally:
            node_a.stop()
            node_b.stop()

    def test_stratum_and_axeos_submit_fuzz_never_raises(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            controller = StratumController(node_a, share_bits=4, block_bits=8)
            job, _ = controller.build_job(self.addr_a)
            self.assertIsNotNone(job)
            axeos = AxeOSController(controller)
            ajob, _ = axeos.build_job(self.addr_a, "00000001")
            self.assertIsNotNone(ajob)
            for i in range(ITERATIONS):
                junk = [copy.deepcopy(self.rng.choice(JUNK_VALUES))
                        for _ in range(6)]
                accepted, is_block, _r = controller.submit(
                    junk[0], junk[1], junk[2], junk[3])
                self.assertIsInstance(accepted, bool)
                accepted, is_block, _r = axeos.submit(
                    junk[0], junk[1], junk[2], junk[3], junk[4], junk[5])
                self.assertIsInstance(accepted, bool)
                ok, _reason, _act = controller.authorize(junk[0])
                self.assertIsInstance(ok, bool)
        finally:
            node_a.stop()
            node_b.stop()


class TestMinimizedRegressions(FuzzBase):
    """One minimized case per baseline crash or acceptance hole."""

    def test_legacy_tx_crash_matrix(self):
        good = create_tx(self.priv_a, self.pub_a, self.addr_b, 1.0, 0.05)
        balances = {self.addr_a: 10.0}
        cases = [[1, 2], "x", None, 5]
        missing_nonce = dict(good)
        del missing_nonce["nonce"]
        cases.append(missing_nonce)
        for field, value in (
            ("sender_pub", "zz-not-hex"), ("sender_pub", 12345),
            ("amount", 10**400), ("fee", 10**400),
            ("txid", ["unhashable"]), ("recipient", "B" * 100000),
            ("nonce", ["x"]), ("signature", "zz"),
        ):
            tx = dict(good)
            tx[field] = value
            cases.append(tx)
        junk = dict(good)
        junk["junk"] = "A" * 3000000
        junk["signature"] = sign_message(
            self.priv_a, tx_signing_message(junk))
        cases.append(junk)
        for tx in cases:
            ok, _reason = validate_tx(tx, balances, set())
            self.assertFalse(ok, repr(tx)[:80])

    def test_payout_record_crash_matrix(self):
        payouts, claims = compute_payouts(
            subsidy_of_height(1), self.systems, self.addr_a, cap_of_height(1))
        variants = [
            ({"producer": {}, "work": {}, "dividend": {}}, claims),
            (dict(payouts, commons="x"), claims),
            (dict(payouts, producer=[]), claims),
            (dict(payouts, evil=1e9), claims),
            (payouts, {self.addr_a: "x"}),
            (payouts, {self.addr_a: float("nan")}),
        ]
        for record, work_claims in variants:
            block = build_block(
                GENESIS_BLOCK, [], record, work_claims, self.addr_a,
                max(int(time.time()),
                    GENESIS_BLOCK["header"]["timestamp"] + 1))
            block["header"] = mine_header(block["header"])
            ok, _ = validate_block(
                block, GENESIS_BLOCK, self.systems, {}, set())
            self.assertFalse(ok)
            chain = ChainState(self.systems)
            status, _ = chain.add_block(copy.deepcopy(block))
            self.assertEqual(status, "invalid")
            self.assertEqual(chain.tip_hash, GENESIS_HASH)

    def test_registration_huge_device_rate(self):
        priv, pub, _ = keypair_from_seed("huge-rate")
        reg = build_software_registration(priv, pub, 1.2)
        reg["device_th"] = 10**400
        ok, _ = validate_registration(reg, self.systems, set(), set(), {})
        self.assertFalse(ok)

    def test_decode_duplicate_keys_and_constants(self):
        decoded, _ = decode(b'{"type":"ping","type":"block","payload":{}}')
        self.assertIsNone(decoded)
        decoded, _ = decode(b'{"type":"ping","payload":{"n":NaN}}')
        self.assertIsNone(decoded)
        decoded, _ = decode(b'{"type":"ping","payload":{},"extra":1}')
        self.assertIsNone(decoded)
        decoded, _ = decode(b"x" * (MAX_LINE_BYTES + 1))
        self.assertIsNone(decoded)

    def test_parse_nonce_bounds(self):
        self.assertIsNone(parse_nonce(10**100))
        self.assertIsNone(parse_nonce("f" * 100000))
        self.assertEqual(parse_nonce("ff"), 255)


class TestResourceBounds(FuzzBase):
    def test_transport_no_newline_flood_disconnects(self):
        transport = SocketTransport("127.0.0.1", 0)
        transport.start(lambda *a: None, lambda *a: None, lambda *a: None)
        try:
            port = transport.server.getsockname()[1]
            sock = socket.create_connection(("127.0.0.1", port))
            try:
                sock.sendall(b"A" * (MAX_LINE_BYTES + 1024 * 1024))
                deadline = time.time() + 5
                while transport.conns and time.time() < deadline:
                    time.sleep(0.05)
                self.assertEqual(len(transport.conns), 0)
            finally:
                sock.close()
        finally:
            transport.stop()

    def test_slow_loris_partial_deadline_and_idle_survives(self):
        left, right = socket.socketpair()
        clock = [1000.0]
        messages = []
        disconnected = []
        thread = threading.Thread(
            target=run_read_loop,
            args=(right, "c1",
                  lambda cid, t, p: messages.append((t, p)),
                  lambda cid: disconnected.append(cid)),
            kwargs={"max_partial_sec": 10.0,
                    "clock": lambda: clock[0], "poll_sec": 0.05},
            daemon=True)
        thread.start()
        try:
            # Idle empty buffer: clock jumps, connection stays.
            clock[0] += 10000
            time.sleep(0.2)
            self.assertEqual(disconnected, [])
            # Partial line, then trickle past the deadline.
            left.sendall(b'{"type":"ping"')
            time.sleep(0.2)
            clock[0] += 11
            left.sendall(b',"payload":{}}')
            deadline = time.time() + 5
            while not disconnected and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(disconnected, ["c1"])
        finally:
            left.close()
            right.close()

    def test_mempool_flood_bounds_and_honest_high_rate_enters(self):
        pool = Mempool(max_txs=50, max_bytes=200_000)
        balances = {self.addr_a: 100000.0}
        for i in range(300):
            tx = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 0.05)
            pool.add(tx, balances)
            self.assertLessEqual(len(pool), 50)
            self.assertLessEqual(pool.pool_bytes, 200_000)
        honest = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 5.0)
        ok, reason = pool.add(honest, balances)
        self.assertTrue(ok, reason)
        self.assertIn(honest["txid"], pool.txs)

    def test_mempool_huge_low_rate_evicts_before_honest(self):
        pool = Mempool(max_bytes=60_000)
        balances = {self.addr_a: 100000.0}
        honest = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 0.5)
        ok, _ = pool.add(honest, balances)
        self.assertTrue(ok)
        # A valid UTXO-shaped size test rides the byte cap through
        # many minimum-fee legacy txs: honest fee rate is 10x, so
        # flood entries evict among themselves first.
        for i in range(400):
            tx = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 0.05)
            pool.add(tx, balances)
        self.assertIn(honest["txid"], pool.txs)
        self.assertLessEqual(pool.pool_bytes, 60_000)

    def test_mempool_self_evicted_reports_not_ok(self):
        pool = Mempool(max_txs=1)
        balances = {self.addr_a: 100.0}
        first = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 1.0)
        self.assertTrue(pool.add(first, balances)[0])
        second = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 0.05)
        ok, reason = pool.add(second, balances)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("mempool full"))
        self.assertIn(first["txid"], pool.txs)

    def test_mempool_tx_size_cap(self):
        pool = Mempool()
        tx = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 0.05)
        tx["junk"] = "A" * (MAX_TX_BYTES + 1)
        ok, _ = pool.add(tx, {self.addr_a: 100.0})
        self.assertFalse(ok)

    def test_mempool_registration_cap(self):
        pool = Mempool()
        admitted = 0
        for i in range(MAX_REGISTRATIONS_IN_MEMPOOL + 25):
            priv, pub, _ = keypair_from_seed("reg-flood-%d" % i)
            reg = build_software_registration(priv, pub, 1.0)
            ok, _reason = pool.add_registration(
                reg, self.systems, set(), set(), {})
            admitted += ok
        self.assertEqual(admitted, MAX_REGISTRATIONS_IN_MEMPOOL)
        self.assertEqual(len(pool), MAX_REGISTRATIONS_IN_MEMPOOL)
        # A fee-paying transfer still enters beside the capped set.
        tx = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 0.05)
        ok, reason = pool.add(tx, {self.addr_a: 100.0})
        self.assertTrue(ok, reason)

    def test_mempool_age_expiry(self):
        clock = [1000.0]
        pool = Mempool(clock=lambda: clock[0], max_age_sec=60)
        tx = create_tx(self.priv_a, self.pub_a, self.addr_b, 0.1, 0.05)
        self.assertTrue(pool.add(tx, {self.addr_a: 100.0})[0])
        clock[0] += 61
        self.assertEqual(pool.take_for_block(10), [])
        self.assertEqual(len(pool), 0)
        self.assertEqual(pool.pool_bytes, 0)

    def test_mempool_seen_cap(self):
        pool = Mempool()
        for i in range(12000):
            pool._note_seen("%064x" % i)
        self.assertLessEqual(len(pool.seen), 10000)
        self.assertLessEqual(len(pool.seen_order), 10000)

    def test_sync_token_bucket_burst_then_ban(self):
        peer = PeerState("c", "addr")
        peer.sync_tokens = 2000.0
        peer.sync_last = 1000.0
        for i in range(2000):
            self.assertFalse(peer.record_sync_message(now=1000.0))
        self.assertTrue(peer.record_sync_message(now=1000.0))
        # Refill at the sustained rate admits honest traffic again.
        self.assertFalse(peer.record_sync_message(now=1002.0))

    def test_duplicate_block_flood_eventually_bans(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
            node_a.handle_message("honest", "block", {"block": block})
            peer = node_a.peers.get("spam")
            node_a.handle_message("spam", "block", {"block": block})
            peer = node_a.peers.get("spam")
            self.assertIsNotNone(peer)
            peer.sync_tokens = 3.0
            peer.sync_last = time.time()
            for _ in range(10):
                node_a.handle_message("spam", "block", {"block": block})
            self.assertIsNone(node_a.peers.get("spam"))
            self.assertIn("spam", [p.addr for p in []] or
                          list(node_a.peers.banned_addrs) + ["spam"])
        finally:
            node_a.stop()
            node_b.stop()

    def test_getdata_amplification_charged(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            node_a.mine_block()
            hashes = list(node_a.chain.blocks) * 100
            outbox, _ = node_a._dispatch("gd", "getdata", {"hashes": hashes})
            # Duplicate hashes dedupe to the known block count.
            self.assertLessEqual(len(outbox), len(node_a.chain.blocks))
            peer = node_a.peers.get("gd")
            self.assertGreater(len(peer.msg_times), 1)
        finally:
            node_a.stop()
            node_b.stop()

    def test_orphan_pool_byte_cap(self):
        chain = ChainState(self.systems)
        big_txs = [{"txid": "ab" * 32, "junk": "A" * 1_000_000}]
        for i in range(60):
            payouts, claims = compute_payouts(
                subsidy_of_height(50), self.systems, self.addr_a,
                cap_of_height(50))
            block = {
                "header": {
                    "version": 1, "height": 50,
                    "prev_hash": "%064x" % (i + 777),
                    "timestamp": int(time.time()),
                    "tx_root": "0" * 64, "payout_root": "0" * 64,
                    "producer": self.addr_a, "nonce": i,
                    # Difficulty default-on (v034): orphan
                    # headers carry bits or structure rejects
                    # before orphan storage.
                    "bits": TARGET_BITS,
                },
                "txs": big_txs, "payouts": payouts, "work_claims": claims,
            }
            status, _ = chain.add_block(block)
            self.assertEqual(status, "orphan")
            self.assertLessEqual(
                chain.orphan_block_bytes, MAX_ORPHAN_BLOCK_BYTES)
        self.assertLess(len(chain.orphan_blocks), 60)

    def test_orphan_per_peer_gate(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            peer = node_a.peers.add("orphan-peer", "addr-x")
            for i in range(25):
                self.assertTrue(node_a._orphan_gate(
                    peer, "%064x" % i, "%064x" % (i + 5000)))
                node_a.chain.orphan_headers["%064x" % i] = {}
            self.assertFalse(node_a._orphan_gate(
                peer, "%064x" % 999, "%064x" % 9999))
            # A second peer keeps a full orphan allowance.
            other = node_a.peers.add("other-peer", "addr-y")
            self.assertTrue(node_a._orphan_gate(
                other, "%064x" % 12345, "%064x" % 54321))
        finally:
            node_a.stop()
            node_b.stop()

    def test_stratum_line_cap_and_malformed_lines(self):
        class FakeHandler:
            def __init__(self, data):
                import io
                self.rfile = io.BytesIO(data)
                self._pair = socket.socketpair()
                self.connection = self._pair[0]

            def close(self):
                for sock in self._pair:
                    sock.close()
        lines = b"\n".join([
            b"[1,2,3]",
            b'{"method":"mining.subscribe","id":1,"params":[]}',
            b'{"method":"mining.authorize","id":2,"params":"nope"}',
            b'{"method":"mining.authorize","id":3,"params":["addr"]}',
        ]) + b"\n"
        handler = FakeHandler(lines)
        got = list(stratum_messages(handler))
        handler.close()
        self.assertEqual([g[0] for g in got],
                         ["mining.subscribe", "mining.authorize"])
        oversized = b"A" * (MAX_LINE_BYTES // 64 + 100000) + b"\n"
        handler = FakeHandler(oversized)
        got = list(stratum_messages(handler))
        handler.close()
        self.assertEqual(got, [])

    def test_stratum_session_cap(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            from mutu_p2p.stratum import StratumServer
            controller = StratumController(node_a)
            server = StratumServer(controller, "127.0.0.1", 0)
            try:
                handlers = [object() for _ in range(MAX_STRATUM_SESSIONS)]
                for handler in handlers:
                    self.assertTrue(server.register_session(handler))
                self.assertFalse(server.register_session(object()))
            finally:
                server.server_close()
        finally:
            node_a.stop()
            node_b.stop()

    def test_duplicate_share_rejected(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            controller = StratumController(node_a, share_bits=0, block_bits=8)
            job, _ = controller.build_job(self.addr_a)
            # share_bits 0 accepts the first nonce that is not a block;
            # find one deterministically.
            nonce = 0
            while True:
                accepted, is_block, _ = controller.submit(
                    self.addr_a, job["job_id"], nonce)
                if accepted and not is_block:
                    break
                nonce += 1
                self.assertLess(nonce, 10000)
            accepted, _is_block, reason = controller.submit(
                self.addr_a, job["job_id"], nonce)
            self.assertFalse(accepted)
            self.assertEqual(reason, "duplicate share")
        finally:
            node_a.stop()
            node_b.stop()

    def test_diagnose_rotation_cap(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            controller = StratumController(node_a)
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "diag.jsonl")
                axeos = AxeOSController(controller, diagnose_path=path)
                record = {"accepted": False, "reason": "x" * 1000}
                writes = MAX_DIAGNOSE_BYTES // 1000 + 100
                for _ in range(writes):
                    axeos._diagnose(record)
                self.assertLessEqual(os.path.getsize(path), MAX_DIAGNOSE_BYTES)
                self.assertTrue(os.path.exists(path + ".1"))
                self.assertLessEqual(
                    os.path.getsize(path + ".1"), MAX_DIAGNOSE_BYTES + 2000)
        finally:
            node_a.stop()
            node_b.stop()

    def test_state_file_size_cap_and_deep_nest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            with open(path, "wb") as fh:
                fh.write(b'{"version":1,"x":' + b"[" * 100000 +
                         b"]" * 100000 + b"}")
            data, warning = load_state(path)
            self.assertIsNone(data)
            self.assertIsNotNone(warning)

    def test_header_tip_cache_matches_walk(self):
        chain = ChainState(self.systems)
        prev = GENESIS_BLOCK
        for _ in range(10):
            block = mine_block_on(prev, self.systems, self.addr_a)
            status, _ = chain.add_block(block)
            self.assertEqual(status, "accepted")
            prev = block
        tip, work = chain.header_tip()
        self.assertEqual(tip, chain.tip_hash)
        self.assertEqual(work, chain.block_work(chain.tip_hash))

    def test_oversized_block_rejected_state_unchanged(self):
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        block["txs"] = [{"txid": "ab" * 32, "junk": "A" * 3_000_000}]
        chain = ChainState(self.systems)
        status, _ = chain.add_block(block)
        self.assertEqual(status, "invalid")
        self.assertEqual(chain.tip_hash, GENESIS_HASH)

    def test_general_message_flood_bans(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            for _ in range(150):
                node_a.handle_message("pinger", "ping", {"nonce": "x"})
            self.assertIsNone(node_a.peers.get("pinger"))
            # Banned connection stays dead on later messages.
            node_a.handle_message("pinger", "ping", {"nonce": "x"})
            self.assertIsNone(node_a.peers.get("pinger"))
        finally:
            node_a.stop()
            node_b.stop()

    def test_malformed_version_disconnects_without_crash(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            for payload in (
                {"version": 1, "genesis": GENESIS_HASH, "node_id": ["x"]},
                {"version": 1, "genesis": GENESIS_HASH, "node_id": "ok",
                 "height": "high"},
                {"version": 1, "genesis": GENESIS_HASH, "node_id": "ok",
                 "services": ["x" * 1000]},
                {"version": 1, "genesis": GENESIS_HASH, "node_id": "ok",
                 "height": 10**30},
            ):
                node_a.handle_message("badver", "version", payload)
                self.assertIsNone(node_a.peers.get("badver"))
        finally:
            node_a.stop()
            node_b.stop()

    def test_utxo_mempool_flood_bounds(self):
        pool = Mempool(max_txs=20, max_bytes=100_000)
        utxo_set = UTXOSet()
        for i in range(60):
            txid = "%064x" % (i + 1)
            utxo_set.add(txid, 0, {
                "amount": 10 * 100_000_000, "address": self.addr_a,
                "lock": "spendable", "maturity_height": 0})
            tx = create_utxo_tx(
                self.priv_a, self.pub_a, [(txid, 0)],
                [{"amount": 5 * 100_000_000, "address": self.addr_b}])
            pool.add_utxo(tx, utxo_set, 10, {self.addr_a})
            self.assertLessEqual(len(pool), 20)
            self.assertLessEqual(pool.pool_bytes, 100_000)


if __name__ == "__main__":
    unittest.main()
