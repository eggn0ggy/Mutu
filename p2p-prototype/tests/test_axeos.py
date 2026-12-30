"""AxeOS translation: Bitcoin-format jobs, submits, difficulty.

No hardware, no live Tor. TCP tests run on loopback ephemeral
ports only. The simulated AxeOS client builds Bitcoin headers
with the same construction code as the server, so round-trip
tests prove wire format and validation agree. Agreement with
real AxeOS firmware is the live-run check, not a test claim.
"""

import unittest

from tests.helpers import make_node_pair, make_systems
from mutu_p2p.axeos import (
    COINB1,
    COINB2,
    MAX_TARGET,
    AxeOSController,
    AxeOSServer,
    difficulty_from_bits,
    nbits_hex_for_bits,
    nbits_to_target,
    target_for_bits,
    target_to_nbits,
)
from mutu_p2p.axeos_client import SimulatedAxeOSMiner, parse_axeos_notify
from mutu_p2p.node import Node
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.stratum import StratumController
from mutu_p2p.transport import LocalHub, LocalTransport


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


def make_axeos(node, share_bits=4, block_bits=8):
    controller = StratumController(node, share_bits=share_bits, block_bits=block_bits)
    node.stratum_controller = controller
    return controller, AxeOSController(controller)


def find_nonce_below(miner, job, target, extranonce2="00000000"):
    nonce = 0
    while True:
        if miner.header_value(job, extranonce2, nonce) < target:
            return nonce
        nonce += 1


def find_share_only_nonce(miner, job, axeos, extranonce2="00000000"):
    nonce = 0
    while True:
        value = miner.header_value(job, extranonce2, nonce)
        if value < axeos.share_target and value >= axeos.block_target:
            return nonce
        nonce += 1


class TestDifficultyTranslation(unittest.TestCase):
    def test_share_40_is_difficulty_256(self):
        self.assertEqual(difficulty_from_bits(40), 256.0)

    def test_block_44_is_difficulty_4096(self):
        self.assertEqual(difficulty_from_bits(44), 4096.0)

    def test_target_for_bits_matches_difficulty(self):
        self.assertEqual(target_for_bits(40), MAX_TARGET // 256)
        self.assertEqual(target_for_bits(44), MAX_TARGET // 4096)

    def test_nbits_round_trip(self):
        for bits in (4, 8, 40, 44):
            nbits = target_to_nbits(target_for_bits(bits))
            self.assertEqual(nbits_to_target(nbits), target_for_bits(bits))
            self.assertEqual(nbits_hex_for_bits(bits), "%08x" % nbits)

    def test_gamma_share_and_block_intervals_at_1_1_th(self):
        rate = 1.1e12
        share_seconds = float(2 ** 40) / rate
        block_seconds = float(2 ** 44) / rate
        self.assertAlmostEqual(share_seconds, 1.0, places=1)
        self.assertAlmostEqual(block_seconds, 16.0, places=0)

    def test_axeos_controller_carries_translated_difficulties(self):
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a, share_bits=40, block_bits=44)
        self.assertEqual(axeos.share_difficulty, 256.0)
        self.assertEqual(axeos.block_difficulty, 4096.0)
        self.assertEqual(axeos.share_target, target_for_bits(40))
        self.assertEqual(axeos.block_target, target_for_bits(44))


class TestBitcoinJobFormat(unittest.TestCase):
    def test_notify_params_in_bitcoin_field_order(self):
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        params = axeos.notify_params(job)
        self.assertEqual(len(params), 9)
        (
            job_id,
            prevhash,
            coinb1,
            coinb2,
            branch,
            version,
            nbits,
            ntime,
            clean,
        ) = params
        self.assertEqual(job_id, job["job_id"])
        self.assertEqual(prevhash, job["prevhash"])
        self.assertEqual(coinb1, COINB1)
        self.assertEqual(coinb2, COINB2)
        self.assertEqual(branch, [])
        self.assertEqual(version, "20000000")
        self.assertEqual(nbits, nbits_hex_for_bits(8))
        self.assertEqual(ntime, "%08x" % job["mutu_job"]["header"]["timestamp"])
        self.assertTrue(clean)

    def test_job_keeps_mutu_template_beside_bitcoin_fields(self):
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        self.assertEqual(job["template"]["header"]["producer"], node_a.system_id)
        self.assertEqual(job["mutu_job"]["header"]["producer"], node_a.system_id)
        self.assertEqual(job["prevhash"], node_a.chain.tip_hash)

    def test_axeos_job_ids_do_not_collide_with_native_ids(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        native_job, _reason = controller.build_job(node_a.system_id)
        axeos_job, _reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertNotEqual(native_job["job_id"], axeos_job["job_id"])
        self.assertTrue(axeos_job["job_id"].startswith("axeos"))


class TestAxeOSSubmits(unittest.TestCase):
    def test_share_accepted_and_counted(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = find_share_only_nonce(miner, job, axeos)
        accepted, is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        self.assertTrue(accepted, reason)
        self.assertFalse(is_block)
        self.assertEqual(controller.shares_accepted, 1)
        self.assertEqual(controller.shares_by_address[node_a.system_id], 1)
        self.assertEqual(node_a.chain.height, 0)

    def test_block_adopted_and_peer_syncs(self):
        node_a, node_b = make_connected_pair()
        controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = find_nonce_below(miner, job, axeos.block_target)
        accepted, is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        self.assertTrue(accepted, reason)
        self.assertTrue(is_block)
        self.assertEqual(controller.blocks_found, 1)
        self.assertEqual(node_a.chain.height, 1)
        self.assertEqual(node_b.chain.height, 1)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        self.assertTrue(node_a.chain.check_conservation()[0])
        self.assertTrue(node_b.chain.check_conservation()[0])

    def test_status_carries_axeos_counts(self):
        node_a, _node_b = make_connected_pair()
        controller, axeos = make_axeos(node_a)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = find_nonce_below(miner, job, axeos.block_target)
        axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        status = node_a.status()
        self.assertEqual(status["stratum_blocks"], 1)
        self.assertGreaterEqual(status["stratum_shares"], 1)
        self.assertEqual(status["stratum_miners"], 1)

    def test_below_target_rejected(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = 0
        while miner.header_value(job, "00000000", nonce) < axeos.share_target:
            nonce += 1
        accepted, is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        self.assertFalse(accepted)
        self.assertFalse(is_block)
        self.assertEqual(reason, "below share target")
        self.assertEqual(controller.shares_rejected, 1)

    def test_stale_job_rejected_after_tip_moves(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = find_nonce_below(miner, job, axeos.share_target)
        accepted, _is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "stale job")

    def test_unknown_job_rejected(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        accepted, _is_block, reason = axeos.submit(
            node_a.system_id, "axeos999", "00000000", "00000000", "00000000"
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "unknown job")

    def test_job_for_another_address_rejected(self):
        node_a, node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        nonce = find_nonce_below(miner, job, axeos.share_target)
        accepted, _is_block, reason = axeos.submit(
            node_b.system_id, job["job_id"], "00000000", job["ntime"], "%08x" % nonce
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "job belongs to another address")

    def test_bad_hex_fields_rejected(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, _reason = axeos.build_job(node_a.system_id, "12345678")
        for extranonce2, ntime, nonce in (
            ("zz", job["ntime"], "00000000"),
            ("00000000", "zz", "00000000"),
            ("00000000", job["ntime"], "zz"),
            ("0000000000", job["ntime"], "00000000"),
        ):
            accepted, _is_block, reason = axeos.submit(
                node_a.system_id, job["job_id"], extranonce2, ntime, nonce
            )
            self.assertFalse(accepted, reason)
        self.assertEqual(controller.shares_rejected, 4)

    def test_unregistered_address_cannot_build_axeos_job(self):
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a)
        _priv, _pub, addr = keypair_from_seed("outsider")
        job, reason = axeos.build_job(addr, "12345678")
        self.assertIsNone(job)
        self.assertEqual(reason, "mining system not registered")


class TestAxeOSTcp(unittest.TestCase):
    def test_tcp_end_to_end_share_then_block(self):
        node_a, node_b = make_connected_pair()
        controller, axeos = make_axeos(node_a)
        server = AxeOSServer(axeos, "127.0.0.1", 0)
        server.start_background()
        miner = SimulatedAxeOSMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            extranonce1, extranonce2_size = miner.subscribe()
            self.assertEqual(len(extranonce1), 8)
            self.assertEqual(extranonce2_size, 4)
            ok, reason, pending = miner.authorize(node_a.system_id, "x")
            self.assertTrue(ok, reason)
            job = None
            for msg in pending:
                if msg.get("method") == "mining.notify":
                    job = parse_axeos_notify(msg["params"])
            if job is None:
                job = miner.wait_job()
            self.assertEqual(job["coinb1"], COINB1)
            self.assertEqual(job["coinb2"], COINB2)
            self.assertEqual(job["merkle_branch"], [])
            self.assertEqual(job["version"], "20000000")
            nonce = find_share_only_nonce(miner, job, axeos)
            accepted, is_block = miner.submit(job, "00000000", nonce)
            self.assertTrue(accepted)
            self.assertFalse(is_block)
            self.assertGreaterEqual(controller.shares_accepted, 1)
            block_nonce = find_nonce_below(miner, job, axeos.block_target)
            accepted, is_block = miner.submit(job, "00000000", block_nonce)
            self.assertTrue(accepted)
            self.assertTrue(is_block)
            self.assertEqual(node_a.chain.height, 1)
            self.assertEqual(node_b.chain.height, 1)
            self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        finally:
            miner.close()
            server.stop_server()

    def test_tcp_unregistered_authorize_rejected(self):
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a)
        server = AxeOSServer(axeos, "127.0.0.1", 0)
        server.start_background()
        miner = SimulatedAxeOSMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            miner.subscribe()
            _priv, _pub, addr = keypair_from_seed("outsider")
            ok, reason, _pending = miner.authorize(addr, "x")
            self.assertFalse(ok)
            self.assertEqual(reason, "address not registered")
        finally:
            miner.close()
            server.stop_server()

    def test_tcp_configure_returns_version_mask(self):
        # v012 supersedes the v011 disable reply: firmware
        # rolls version bits even when told not to, so the
        # server now negotiates a mask and combines through
        # it instead of claiming rolling is off.
        node_a, _node_b = make_node_pair()
        _controller, axeos = make_axeos(node_a)
        server = AxeOSServer(axeos, "127.0.0.1", 0)
        server.start_background()
        miner = SimulatedAxeOSMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            miner.subscribe()
            msg_id = miner._send("mining.configure", [["version-rolling"], {}])
            resp, _extra = miner._read_until_id(msg_id)
            self.assertEqual(
                resp["result"],
                {"version-rolling": True, "version-rolling.mask": "1fffe000"},
            )
        finally:
            miner.close()
            server.stop_server()

    def test_tcp_gamma_bits_format_and_rejection(self):
        node_a, _node_b = make_connected_pair()
        controller, axeos = make_axeos(node_a, share_bits=40, block_bits=44)
        server = AxeOSServer(axeos, "127.0.0.1", 0)
        server.start_background()
        miner = SimulatedAxeOSMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            miner.subscribe()
            self.assertEqual(miner.share_difficulty, 256.0)
            ok, reason, pending = miner.authorize(node_a.system_id, "x")
            self.assertTrue(ok, reason)
            job = None
            for msg in pending:
                if msg.get("method") == "mining.notify":
                    job = parse_axeos_notify(msg["params"])
            if job is None:
                job = miner.wait_job()
            self.assertEqual(job["nbits"], nbits_hex_for_bits(44))
            self.assertEqual(
                miner.block_target(job), target_for_bits(44)
            )
            accepted, is_block = miner.submit(job, "00000000", 0)
            self.assertFalse(accepted)
            self.assertFalse(is_block)
            self.assertGreaterEqual(controller.shares_rejected, 1)
            self.assertEqual(node_a.chain.height, 0)
        finally:
            miner.close()
            server.stop_server()


class TestAxeOSFlag(unittest.TestCase):
    def test_flag_defaults_off(self):
        from run_node import build_parser

        args = build_parser().parse_args([])
        self.assertFalse(args.stratum_axeos)

    def test_flag_parses_with_gamma_bits(self):
        from run_node import build_parser

        args = build_parser().parse_args([
            "--stratum", "--stratum-axeos", "--stratum-host", "172.20.10.3",
            "--stratum-share-bits", "40", "--stratum-block-bits", "44",
        ])
        self.assertTrue(args.stratum)
        self.assertTrue(args.stratum_axeos)
        self.assertEqual(args.stratum_host, "172.20.10.3")
        self.assertEqual(args.stratum_share_bits, 40)
        self.assertEqual(args.stratum_block_bits, 44)


if __name__ == "__main__":
    unittest.main()
