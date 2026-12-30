"""AxeOS v011: version field, reject reasons, diagnostics, independence.

No hardware, no live Tor. TCP tests run on loopback ephemeral
ports only. The v010 live run ended at height 0 with 0 shares
accepted and 300 rejected, with no reason breakdown in the
status file. These tests cover the v011 response: per-reason
counts, a diagnostic capture file, a proper version-rolling
disable, and a submitted version field that the server honors.
"""

import json
import os
import tempfile
import unittest

from tests.helpers import make_node_pair, make_systems
from mutu_p2p.axeos import (
    AxeOSController,
    AxeOSServer,
    bitcoin_hash_value,
    bitcoin_header_bytes,
    target_for_bits,
)
from mutu_p2p.axeos_client import SimulatedAxeOSMiner, parse_axeos_notify
from mutu_p2p.node import Node
from mutu_p2p.stratum import StratumController
from mutu_p2p.transport import LocalHub, LocalTransport


def make_axeos(node, share_bits=4, block_bits=8, diagnose_path=None):
    controller = StratumController(node, share_bits=share_bits, block_bits=block_bits)
    node.stratum_controller = controller
    return controller, AxeOSController(controller, diagnose_path=diagnose_path)


def make_connected_pair():
    """Two linked nodes with attested demo systems."""
    systems, keys = make_systems()
    hub = LocalHub()
    transport_a = LocalTransport("local://a", hub)
    transport_b = LocalTransport("local://b", hub)
    node_a = Node(
        transport_a,
        node_id="node-a",
        systems=systems,
        system_id=systems[0]["address"],
        wallet_priv=keys["test-a"][0],
        wallet_pub=keys["test-a"][1],
        services=["relay", "mine"],
        log=lambda msg: None,
    )
    node_b = Node(
        transport_b,
        node_id="node-b",
        systems=systems,
        system_id=systems[1]["address"],
        wallet_priv=keys["test-b"][0],
        wallet_pub=keys["test-b"][1],
        services=["relay", "mine"],
        log=lambda msg: None,
    )
    node_a.start()
    node_b.start()
    node_a.connect("local://b")
    return node_a, node_b


class TestKnownBitcoinHeader(unittest.TestCase):
    def test_genesis_header_hash_matches_known_value(self):
        """Genesis block header, from the Bitcoin chain itself.

        Version 1, zero prevhash, known merkle root, known
        time, bits, and nonce. The double hash, read as a
        little-endian integer, must equal the known genesis
        hash and must sit below the nbits target. This test
        uses header construction only, with no Mutu
        template and no simulated miner, so a pass rules
        out a construction error in the header builder.

        Merkle input order matters: the builder takes a
        digest-order root, the raw double hash of the
        coinbase as returned by merkle_root_hex, and uses
        it raw in the header, matching firmware. For
        genesis the display root is 4a5e..., so the
        digest-order input here is 3ba3..., the byte
        reverse of the display root. Passing the display
        root here would hash the wrong header, which is
        the convention this test pins.
        """
        header = bitcoin_header_bytes(
            "00000001",
            "00" * 32,
            "3ba3edfd7a7b12b27ac72c3e67768f617fc81bc3888a51323a9fb8aa4b1e5e4a",
            "%08x" % 1231006505,
            "1d00ffff",
            "%08x" % 2083236893,
        )
        self.assertEqual(len(header), 80)
        value = bitcoin_hash_value(header)
        self.assertEqual(
            value,
            0x000000000019D6689C085AE165831E934FF763AE46A2A6C172B3F1B60A8CE26F,
        )
        self.assertLess(value, 0x00000000FFFF0000000000000000000000000000000000000000000000000000)


class TestIndependentClient(unittest.TestCase):
    def test_client_shares_no_import_with_server(self):
        """Client source must not import the server module."""
        path = os.path.join(
            os.path.dirname(__file__), "..", "mutu_p2p", "axeos_client.py"
        )
        with open(path) as fh:
            for line in fh:
                stripped = line.strip()
                if stripped.startswith("from ") or stripped.startswith("import "):
                    self.assertNotIn("axeos", stripped)

    def test_independent_header_matches_server_header(self):
        """Independent client and server agree on standard fields."""
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = 0
        server_value = None
        client_value = miner.header_value(job, "00000000", nonce)
        # Server reconstruction for the same fields, via submit
        # internals: rebuild the header with server functions
        # and compare against the independent client value.
        from mutu_p2p.axeos import (
            bitcoin_header_bytes,
            bitcoin_hash_value,
            coinbase_bytes,
            merkle_root_hex,
        )

        coinbase = coinbase_bytes(job["coinb1"], "12345678", "00000000", job["coinb2"])
        merkle = merkle_root_hex(coinbase, job["merkle_branch"])
        header = bitcoin_header_bytes(
            job["version"], job["prevhash"], merkle, job["ntime"], job["nbits"], "%08x" % nonce
        )
        server_value = bitcoin_hash_value(header)
        self.assertEqual(client_value, server_value)


class TestVersionBitsRegression(unittest.TestCase):
    def test_rolled_version_share_rejected_without_version_field(self):
        """A share hashed with a rolled version, submitted with
        no version field, must fail: the server reconstructs
        with the job version, which is a different header.
        This is the v010 behavior, kept as a control."""
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        rolled = "20002000"
        nonce = None
        for candidate in range(10000):
            rolled_value = miner.header_value(job, "00000000", candidate, rolled)
            job_value = miner.header_value(job, "00000000", candidate)
            if rolled_value < axeos.share_target <= job_value:
                nonce = candidate
                break
        self.assertIsNotNone(nonce, "no discriminating nonce found in range")
        accepted, _is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "below share target")

    def test_rolled_version_share_accepted_with_version_field(self):
        """The same discriminating share, submitted with the
        rolled version as a sixth field, must pass. This is
        the v011 fix: the submitted version field is the
        header version when present."""
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        rolled = "20002000"
        nonce = None
        for candidate in range(10000):
            rolled_value = miner.header_value(job, "00000000", candidate, rolled)
            job_value = miner.header_value(job, "00000000", candidate)
            if axeos.block_target <= rolled_value < axeos.share_target <= job_value:
                nonce = candidate
                break
        self.assertIsNotNone(nonce, "no discriminating nonce found in range")
        accepted, is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"],
            "%08x" % nonce, rolled,
        )
        self.assertTrue(accepted, reason)
        self.assertFalse(is_block)
        self.assertEqual(controller.shares_accepted, 1)

    def test_bad_version_bits_rejected(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        accepted, _is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"],
            "00000000", "zz",
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "bad version bits")
        self.assertEqual(controller.reject_reasons.get("bad version bits"), 1)

    def test_tcp_rolled_version_share_via_submit_field(self):
        """End to end over TCP: independent client hashes with
        a rolled version and submits that version as the
        sixth field; the server accepts the share."""
        node_a, _node_b = make_connected_pair()
        controller, axeos = make_axeos(node_a)
        server = AxeOSServer(axeos, "127.0.0.1", 0)
        server.start_background()
        miner = SimulatedAxeOSMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            miner.subscribe()
            ok, reason, pending = miner.authorize(node_a.system_id, "x")
            self.assertTrue(ok, reason)
            job = None
            for msg in pending:
                if msg.get("method") == "mining.notify":
                    job = parse_axeos_notify(msg["params"])
            if job is None:
                job = miner.wait_job()
            rolled = "20002000"
            nonce = None
            for candidate in range(10000):
                rolled_value = miner.header_value(job, "00000000", candidate, rolled)
                job_value = miner.header_value(job, "00000000", candidate)
                if axeos.block_target <= rolled_value < axeos.share_target <= job_value:
                    nonce = candidate
                    break
            self.assertIsNotNone(nonce, "no discriminating nonce found in range")
            accepted, is_block = miner.submit(job, "00000000", nonce, rolled)
            self.assertTrue(accepted)
            self.assertFalse(is_block)
            self.assertGreaterEqual(controller.shares_accepted, 1)
        finally:
            miner.close()
            server.stop_server()


class TestRejectReasons(unittest.TestCase):
    def test_reason_counts_and_status_field(self):
        node_a, node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        # Unknown job.
        axeos.submit(node_a.system_id, "axeos999", "00000000", "00000000", "00000000")
        # Wrong address.
        nonce = miner.find_nonce(job, axeos.share_target)
        axeos.submit(node_b.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce)
        # Bad nonce hex.
        axeos.submit(node_a.system_id, job["job_id"], "00000000", job["ntime"], "zz")
        # Below target.
        bad = 0
        while miner.header_value(job, "00000000", bad) < axeos.share_target:
            bad += 1
        axeos.submit(node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % bad)
        # Stale job after the tip moves.
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        stale_nonce = miner.find_nonce(job, axeos.share_target)
        axeos.submit(node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % stale_nonce)
        self.assertEqual(controller.shares_rejected, 5)
        self.assertEqual(
            controller.reject_reasons,
            {
                "unknown job": 1,
                "job belongs to another address": 1,
                "bad nonce": 1,
                "below share target": 1,
                "stale job": 1,
            },
        )
        status = node_a.status()
        self.assertEqual(status["stratum_rejected"], 5)
        self.assertEqual(status["stratum_reject_reasons"], controller.reject_reasons)


class TestDiagnoseCapture(unittest.TestCase):
    def test_diagnose_file_records_share_and_reject(self):
        node_a, _node_b = make_node_pair()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "diagnose.jsonl")
            controller, axeos = make_axeos(node_a, diagnose_path=path)
            job, _reason = axeos.build_job(node_a.system_id, "12345678")
            miner = SimulatedAxeOSMiner()
            miner.extranonce1 = "12345678"
            nonce = miner.find_nonce(job, axeos.share_target)
            axeos.submit(node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce)
            # Fresh job for the reject: an accepted share can meet
            # the block target and move the tip, which makes the
            # first job stale. A job built after the accept sits
            # on the current tip, so the bad nonce below is
            # rejected as below target, never as stale.
            job2, _reason = axeos.build_job(node_a.system_id, "12345678")
            bad = 0
            while miner.header_value(job2, "00000000", bad) < axeos.share_target:
                bad += 1
            axeos.submit(node_a.system_id, job2["job_id"], "00000000", job2["ntime"], "%08x" % bad)
            with open(path) as fh:
                records = [json.loads(line) for line in fh if line.strip()]
            self.assertEqual(len(records), 2)
            accepted_record = [r for r in records if r["accepted"]][0]
            rejected_record = [r for r in records if not r["accepted"]][0]
            self.assertEqual(len(accepted_record["header_hex"]), 160)
            self.assertEqual(len(accepted_record["hash_hex"]), 64)
            self.assertIn("share_target", accepted_record)
            self.assertIn("block_target", accepted_record)
            self.assertEqual(rejected_record["reason"], "below share target")
            self.assertEqual(rejected_record["job_id"], job2["job_id"])

    def test_diagnose_off_by_default_writes_nothing(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        self.assertIsNone(axeos.diagnose_path)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = miner.find_nonce(job, axeos.share_target)
        accepted, _is_block, _reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        self.assertTrue(accepted)
        self.assertEqual(controller.shares_accepted, 1)


class TestSetDifficultyInt(unittest.TestCase):
    def test_gamma_bits_set_difficulty_is_int_256(self):
        node_a, _node_b = make_connected_pair()
        _controller, axeos = make_axeos(node_a, share_bits=40, block_bits=44)
        server = AxeOSServer(axeos, "127.0.0.1", 0)
        server.start_background()
        miner = SimulatedAxeOSMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            miner.subscribe()
            self.assertEqual(miner.share_difficulty, 256)
            self.assertIsInstance(miner.share_difficulty, int)
        finally:
            miner.close()
            server.stop_server()


class TestDiagnoseFlag(unittest.TestCase):
    def test_flag_parses(self):
        from run_node import build_parser

        args = build_parser().parse_args(["--stratum-diagnose-file", "diag.jsonl"])
        self.assertEqual(args.stratum_diagnose_file, "diag.jsonl")
        args = build_parser().parse_args([])
        self.assertIsNone(args.stratum_diagnose_file)


if __name__ == "__main__":
    unittest.main()
