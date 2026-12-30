"""Stratum controller: jobs, shares, blocks, gating, signed shares.

No hardware, no live Tor. TCP tests run on loopback ephemeral ports
only. Software mining behavior stays untouched: stratum blocks pay
exactly what software-mined blocks pay at the same tip.
"""

import unittest

from tests.helpers import make_node_pair, make_systems
from mutu_p2p.activation import ActivationConfig
from mutu_p2p.block import GENESIS_BLOCK, hash_header
from mutu_p2p.daa import (
    TEST_ROOT_ID,
    SoftwareElement,
    build_registration,
    test_issuer,
)
from mutu_p2p.node import Node
from mutu_p2p.params import TARGET_BITS
from mutu_p2p.signing import keypair_from_seed
from mutu_p2p.stratum import (
    StratumController,
    StratumServer,
    header_meets_bits,
    parse_nonce,
    share_message,
)
from mutu_p2p.stratum_client import ScriptedMiner
from mutu_p2p.transport import LocalHub, LocalTransport
from mutu_p2p.validation import compute_payouts


def systems_with_identity():
    """Two attested systems carrying element identity keys."""
    systems = []
    elements = {}
    for seed, device_th in (("strat-a", 1.2), ("strat-b", 4.0)):
        _priv, _pub, addr = keypair_from_seed(seed)
        element = SoftwareElement.from_seed(seed + "|element")
        elements[seed] = element
        systems.append(
            {
                "address": addr,
                "device_th": device_th,
                "attested": True,
                "delegated": False,
                "identity_pub": element.identity_pub_hex(),
            }
        )
    return systems, elements


def make_pair_with_identity():
    systems, elements = systems_with_identity()
    hub = LocalHub()
    transport_a = LocalTransport("local://a", hub)
    transport_b = LocalTransport("local://b", hub)
    keys_a = keypair_from_seed("strat-a")
    keys_b = keypair_from_seed("strat-b")
    node_a = Node(
        transport_a,
        node_id="node-a",
        systems=systems,
        system_id=systems[0]["address"],
        wallet_priv=keys_a[0],
        wallet_pub=keys_a[1],
        services=["relay", "mine"],
        log=lambda msg: None,
    )
    node_b = Node(
        transport_b,
        node_id="node-b",
        systems=systems,
        system_id=systems[1]["address"],
        wallet_priv=keys_b[0],
        wallet_pub=keys_b[1],
        services=["relay", "mine"],
        log=lambda msg: None,
    )
    node_a.start()
    node_b.start()
    node_a.connect("local://b")
    return node_a, node_b, systems, elements


def find_nonce_for_bits(job, bits, start=0):
    """Search nonces for a hash meeting bits. Returns (nonce, header)."""
    nonce = start
    while True:
        header = {
            "version": job["header"]["version"],
            "height": job["header"]["height"],
            "prev_hash": job["header"]["prev_hash"],
            "timestamp": job["header"]["timestamp"],
            "tx_root": job["header"]["tx_root"],
            "payout_root": job["header"]["payout_root"],
            "producer": job["header"]["producer"],
            "nonce": nonce,
        }
        # Template bits (v034 default-on) form part of the
        # hashed header; reconstruction must carry the field.
        if job["header"].get("bits") is not None:
            header["bits"] = job["header"]["bits"]
        if header_meets_bits(header, bits):
            return nonce, header
        nonce += 1


class TestDifficulty(unittest.TestCase):
    def test_share_bits_must_be_below_block_bits(self):
        node_a, _node_b = make_node_pair()
        with self.assertRaises(ValueError):
            StratumController(node_a, share_bits=8, block_bits=8)
        with self.assertRaises(ValueError):
            StratumController(node_a, share_bits=9, block_bits=8)
        with self.assertRaises(ValueError):
            StratumController(node_a, share_bits=-1, block_bits=8)

    def test_share_bits_zero_means_every_nonce_is_a_share(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=0, block_bits=8)
        job, reason = controller.build_job(node_a.system_id)
        self.assertIsNotNone(job, reason)
        accepted, is_block, _reason = controller.submit(
            node_a.system_id, job["job_id"], 0
        )
        self.assertTrue(accepted)
        self.assertFalse(is_block)

    def test_parse_nonce(self):
        self.assertEqual(parse_nonce(42), 42)
        self.assertEqual(parse_nonce("2a"), 42)
        self.assertEqual(parse_nonce("0000002a"), 42)
        self.assertIsNone(parse_nonce(-1))
        self.assertIsNone(parse_nonce("zz"))
        self.assertIsNone(parse_nonce(None))
        self.assertIsNone(parse_nonce(True))


class TestJobsAndShares(unittest.TestCase):
    def test_job_template_payouts_match_software_mining(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, reason = controller.build_job(node_a.system_id)
        self.assertIsNotNone(job, reason)
        expected_payouts, expected_claims = compute_payouts(
            8, node_a.systems, node_a.system_id, 4.57
        )
        self.assertEqual(job["template"]["payouts"], expected_payouts)
        self.assertEqual(job["template"]["work_claims"], expected_claims)
        self.assertEqual(job["header"]["producer"], node_a.system_id)
        self.assertEqual(job["height"], 1)
        self.assertEqual(job["prev_hash"], node_a.chain.tip_hash)

    def test_share_below_target_rejected(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(node_a.system_id)
        nonce = 0
        while True:
            header = dict(job["header"])
            header["nonce"] = nonce
            if not header_meets_bits(header, 4):
                break
            nonce += 1
        accepted, is_block, reason = controller.submit(
            node_a.system_id, job["job_id"], nonce
        )
        self.assertFalse(accepted)
        self.assertFalse(is_block)
        self.assertEqual(reason, "below share target")
        self.assertEqual(controller.shares_rejected, 1)

    def test_share_accepted_and_counted(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(node_a.system_id)
        nonce, _header = find_nonce_for_bits(job, 4)
        accepted, is_block, reason = controller.submit(
            node_a.system_id, job["job_id"], nonce
        )
        self.assertTrue(accepted, reason)
        self.assertEqual(controller.shares_accepted, 1)
        self.assertEqual(
            controller.shares_by_address[node_a.system_id], 1
        )
        # A share is not a block unless it also meets block bits.
        header = dict(job["header"])
        header["nonce"] = nonce
        self.assertEqual(is_block, header_meets_bits(header, 8))

    def test_block_share_adopts_and_peer_syncs(self):
        node_a, node_b, _systems, _elements = make_pair_with_identity()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(node_a.system_id)
        nonce, _header = find_nonce_for_bits(job, 8)
        accepted, is_block, reason = controller.submit(
            node_a.system_id, job["job_id"], nonce
        )
        self.assertTrue(accepted, reason)
        self.assertTrue(is_block)
        self.assertEqual(controller.blocks_found, 1)
        self.assertEqual(node_a.chain.height, 1)
        self.assertEqual(node_b.chain.height, 1)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        self.assertTrue(node_a.chain.check_conservation()[0])
        self.assertTrue(node_b.chain.check_conservation()[0])

    def test_stale_job_rejected_after_tip_moves(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(node_a.system_id)
        block, reason = node_a.mine_block()
        self.assertIsNotNone(block, reason)
        nonce, _header = find_nonce_for_bits(job, 4)
        accepted, _is_block, reason = controller.submit(
            node_a.system_id, job["job_id"], nonce
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "stale job")

    def test_unknown_job_rejected(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        accepted, _is_block, reason = controller.submit(
            node_a.system_id, "job999", 0
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "unknown job")

    def test_job_for_another_address_rejected(self):
        node_a, node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(node_a.system_id)
        nonce, _header = find_nonce_for_bits(job, 4)
        accepted, _is_block, reason = controller.submit(
            node_b.system_id, job["job_id"], nonce
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "job belongs to another address")


class TestAuthorization(unittest.TestCase):
    def test_attested_address_authorized(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        ok, reason, activated = controller.authorize(node_a.system_id)
        self.assertTrue(ok, reason)
        self.assertIsNone(activated)

    def test_unregistered_address_rejected(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        _priv, _pub, addr = keypair_from_seed("outsider")
        ok, reason, _activated = controller.authorize(addr)
        self.assertFalse(ok)
        self.assertEqual(reason, "address not registered")

    def test_pending_registration_authorizes(self):
        node_a, _node_b = make_node_pair()
        element = SoftwareElement.from_seed("new-system|element")
        _priv, _pub, addr = keypair_from_seed("new-system")
        group_sig = test_issuer().issue(element.identity_pub_hex())
        tx = build_registration(element, TEST_ROOT_ID, group_sig, addr, 1.2)
        # Pool directly: the node has an empty-tip registry check via pool.
        node_a.mempool.add_registration(
            tx,
            node_a.chain.systems,
            node_a.chain.seen_nullifiers,
            node_a.chain.seen_txids,
            node_a.roots,
        )
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        ok, reason, _activated = controller.authorize(addr)
        self.assertTrue(ok, reason)
        job, reason = controller.build_job(addr)
        self.assertIsNotNone(job, reason)
        self.assertEqual(job["header"]["producer"], addr)


class TestSignedShares(unittest.TestCase):
    def test_valid_identity_signature_accepted(self):
        node_a, _node_b, systems, elements = make_pair_with_identity()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(systems[0]["address"])
        nonce, _header = find_nonce_for_bits(job, 4)
        sig = elements["strat-a"].sign(
            share_message(job["job_id"], nonce, systems[0]["address"])
        )
        accepted, _is_block, reason = controller.submit(
            systems[0]["address"], job["job_id"], nonce, sig
        )
        self.assertTrue(accepted, reason)
        self.assertEqual(controller.shares_signed, 1)

    def test_bad_identity_signature_rejected(self):
        node_a, _node_b, systems, elements = make_pair_with_identity()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(systems[0]["address"])
        nonce, _header = find_nonce_for_bits(job, 4)
        # Wrong element signs: B signs for A's address.
        sig = elements["strat-b"].sign(
            share_message(job["job_id"], nonce, systems[0]["address"])
        )
        accepted, _is_block, reason = controller.submit(
            systems[0]["address"], job["job_id"], nonce, sig
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "bad identity signature")

    def test_signed_share_before_first_block(self):
        """Identity resolves from a pooled registration, not just the tip.

        In DAA mode before any block, the tip registry is empty and
        the identity lives in the pooled registration. A signed share
        for that pending system must verify, or the first block could
        never be signed-mined.
        """
        hub = LocalHub()
        transport = LocalTransport("local://a", hub)
        keys = keypair_from_seed("strat-a")
        node = Node(
            transport,
            node_id="node-a",
            systems=[],
            system_id=keys[2],
            wallet_priv=keys[0],
            wallet_pub=keys[1],
            services=["relay", "mine"],
            log=lambda msg: None,
        )
        node.start()
        element = SoftwareElement.from_seed("strat-a|element")
        group_sig = test_issuer().issue(element.identity_pub_hex())
        tx = build_registration(
            element, TEST_ROOT_ID, group_sig, keys[2], 1.2
        )
        ok, reason = node.submit_registration(tx)
        self.assertTrue(ok, reason)
        controller = StratumController(node, share_bits=4, block_bits=8)
        job, reason = controller.build_job(keys[2])
        self.assertIsNotNone(job, reason)
        nonce, _header = find_nonce_for_bits(job, 4)
        sig = element.sign(share_message(job["job_id"], nonce, keys[2]))
        accepted, _is_block, reason = controller.submit(
            keys[2], job["job_id"], nonce, sig
        )
        self.assertTrue(accepted, reason)

    def test_signed_share_without_identity_on_file_rejected(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        job, _reason = controller.build_job(node_a.system_id)
        nonce, _header = find_nonce_for_bits(job, 4)
        accepted, _is_block, reason = controller.submit(
            node_a.system_id, job["job_id"], nonce, "00" * 64
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "no identity on file")


class TestActivationGating(unittest.TestCase):
    def test_pre_activation_producer_redirected(self):
        config = ActivationConfig(
            enabled=True, bond_amount=5.0, work_windows=2,
            window_blocks=5, queue_threshold=1000, queue_frac=0.10,
        )
        systems, _elements = systems_with_identity()
        hub = LocalHub()
        transport = LocalTransport("local://a", hub)
        keys = keypair_from_seed("strat-a")
        node = Node(
            transport,
            node_id="node-a",
            systems=[],
            system_id=systems[0]["address"],
            wallet_priv=keys[0],
            wallet_pub=keys[1],
            services=["relay", "mine"],
            log=lambda msg: None,
            activation_config=config,
        )
        node.start()
        element = SoftwareElement.from_seed("strat-a|element")
        group_sig = test_issuer().issue(element.identity_pub_hex())
        tx = build_registration(
            element, TEST_ROOT_ID, group_sig, systems[0]["address"], 1.2
        )
        ok, reason = node.submit_registration(tx)
        self.assertTrue(ok, reason)
        controller = StratumController(node, share_bits=4, block_bits=8)
        job, reason = controller.build_job(systems[0]["address"])
        self.assertIsNotNone(job, reason)
        payouts = job["template"]["payouts"]
        self.assertEqual(payouts["producer"], {})
        self.assertGreater(sum(payouts["work"].values()), 0.0)

    def test_genesis_activated_producer_paid(self):
        config = ActivationConfig(enabled=True)
        systems, _elements = systems_with_identity()
        hub = LocalHub()
        transport = LocalTransport("local://a", hub)
        keys = keypair_from_seed("strat-a")
        node = Node(
            transport,
            node_id="node-a",
            systems=systems,
            system_id=systems[0]["address"],
            wallet_priv=keys[0],
            wallet_pub=keys[1],
            services=["relay", "mine"],
            log=lambda msg: None,
            activation_config=config,
        )
        node.start()
        controller = StratumController(node, share_bits=4, block_bits=8)
        job, reason = controller.build_job(systems[0]["address"])
        self.assertIsNotNone(job, reason)
        payouts = job["template"]["payouts"]
        self.assertIn(systems[0]["address"], payouts["producer"])
        self.assertGreater(payouts["producer"][systems[0]["address"]], 0.0)


class TestStatusAndTcp(unittest.TestCase):
    def test_status_carries_stratum_counts(self):
        node_a, _node_b, _systems, _elements = make_pair_with_identity()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        node_a.stratum_controller = controller
        job, _reason = controller.build_job(node_a.system_id)
        nonce, _header = find_nonce_for_bits(job, 8)
        controller.submit(node_a.system_id, job["job_id"], nonce)
        status = node_a.status()
        self.assertEqual(status["stratum_blocks"], 1)
        self.assertGreaterEqual(status["stratum_shares"], 1)
        self.assertEqual(status["stratum_miners"], 1)

    def test_tcp_end_to_end(self):
        node_a, node_b, _systems, _elements = make_pair_with_identity()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        node_a.stratum_controller = controller
        server = StratumServer(controller, "127.0.0.1", 0)
        server.start_background()
        miner = ScriptedMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            miner.subscribe()
            ok, reason, pending = miner.authorize(node_a.system_id, "x")
            self.assertTrue(ok, reason)
            job = None
            for msg in pending:
                if msg.get("method") == "mining.notify":
                    from mutu_p2p.stratum_client import parse_notify

                    job = parse_notify(msg["params"])
            if job is None:
                job = miner.wait_job()
            self.assertEqual(job["producer"], node_a.system_id)
            nonce = miner.find_nonce(job, job["share_bits"])
            self.assertIsNotNone(nonce)
            accepted, was_block = miner.submit(job, nonce)
            self.assertTrue(accepted)
            self.assertGreaterEqual(controller.shares_accepted, 1)
            if not was_block:
                block_nonce = miner.find_nonce(job, job["block_bits"])
                self.assertIsNotNone(block_nonce)
                accepted, is_block = miner.submit(job, block_nonce)
                self.assertTrue(accepted)
                self.assertTrue(is_block)
            self.assertEqual(node_a.chain.height, 1)
            self.assertEqual(node_b.chain.height, 1)
            self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        finally:
            miner.close()
            server.stop_server()

    def test_explorer_renders_stratum_rows(self):
        from explorer import render_card

        entry = {
            "label": "Node A",
            "filename": "status-a.json",
            "data": {
                "node": "node-a",
                "height": 5,
                "tip": "00abcdef12345678",
                "header_height": 5,
                "registry": 2,
                "own_balance": 10.0,
                "total_issued": 40.0,
                "commons": 0.8,
                "peers": 1,
                "peer_addrs": [],
                "mempool": 0,
                "banned": 0,
                "stratum_shares": 12,
                "stratum_blocks": 2,
                "stratum_rejected": 1,
                "stratum_miners": 1,
            },
            "problem": None,
            "age": 1.0,
        }
        card = render_card(entry)
        self.assertIn("<th>Stratum shares</th><td>12</td>", card)
        self.assertIn("<th>Stratum blocks</th><td>2</td>", card)
        self.assertIn("<th>Stratum rejected</th><td>1</td>", card)
        self.assertIn("<th>Stratum miners</th><td>1</td>", card)

    def test_books_close_after_stratum_blocks(self):
        node_a, node_b, _systems, _elements = make_pair_with_identity()
        controller = StratumController(node_a, share_bits=4, block_bits=8)
        for _ in range(5):
            job, reason = controller.build_job(node_a.system_id)
            self.assertIsNotNone(job, reason)
            nonce, _header = find_nonce_for_bits(job, 8)
            accepted, is_block, reason = controller.submit(
                node_a.system_id, job["job_id"], nonce
            )
            self.assertTrue(accepted, reason)
            self.assertTrue(is_block)
        self.assertEqual(node_a.chain.height, 5)
        self.assertEqual(node_b.chain.height, 5)
        self.assertEqual(node_b.chain.tip_hash, node_a.chain.tip_hash)
        self.assertTrue(node_a.chain.check_conservation()[0])
        self.assertEqual(node_a.chain.total_issued, 5 * 8)
        self.assertAlmostEqual(node_a.chain.commons, 5 * 8 * 0.02)


class TestBlockBitsFlag(unittest.TestCase):
    def test_flag_defaults_preserve_demo_behavior(self):
        from run_node import build_parser

        args = build_parser().parse_args([])
        self.assertEqual(args.stratum_share_bits, 4)
        self.assertEqual(args.stratum_block_bits, TARGET_BITS)
        self.assertEqual(args.stratum_block_bits, 8)
        self.assertEqual(args.stratum_host, "127.0.0.1")
        self.assertEqual(args.stratum_port, 3333)

    def test_flag_parses_gamma_bits(self):
        from run_node import build_parser

        args = build_parser().parse_args([
            "--stratum", "--stratum-host", "172.20.10.3",
            "--stratum-share-bits", "40", "--stratum-block-bits", "44",
        ])
        self.assertTrue(args.stratum)
        self.assertEqual(args.stratum_host, "172.20.10.3")
        self.assertEqual(args.stratum_share_bits, 40)
        self.assertEqual(args.stratum_block_bits, 44)

    def test_share_40_with_default_block_bits_still_rejected(self):
        node_a, _node_b = make_node_pair()
        with self.assertRaises(ValueError):
            StratumController(node_a, share_bits=40, block_bits=8)

    def test_share_at_or_above_block_bits_rejected(self):
        node_a, _node_b = make_node_pair()
        with self.assertRaises(ValueError):
            StratumController(node_a, share_bits=44, block_bits=44)
        with self.assertRaises(ValueError):
            StratumController(node_a, share_bits=45, block_bits=44)

    def test_share_40_block_44_accepted_and_job_carries_bits(self):
        node_a, _node_b = make_node_pair()
        controller = StratumController(node_a, share_bits=40, block_bits=44)
        self.assertEqual(controller.share_bits, 40)
        self.assertEqual(controller.block_bits, 44)
        job, reason = controller.build_job(node_a.system_id)
        self.assertIsNotNone(job, reason)
        self.assertEqual(job["share_bits"], 40)
        self.assertEqual(job["block_bits"], 44)
        accepted, is_block, reason = controller.submit(
            node_a.system_id, job["job_id"], 0
        )
        self.assertFalse(accepted)
        self.assertFalse(is_block)
        self.assertEqual(reason, "below share target")

    def test_tcp_server_starts_at_gamma_bits(self):
        node_a, _node_b, _systems, _elements = make_pair_with_identity()
        controller = StratumController(node_a, share_bits=40, block_bits=44)
        node_a.stratum_controller = controller
        server = StratumServer(controller, "127.0.0.1", 0)
        server.start_background()
        miner = ScriptedMiner(timeout=30.0)
        try:
            miner.connect("127.0.0.1", server.port)
            miner.subscribe()
            ok, reason, pending = miner.authorize(node_a.system_id, "x")
            self.assertTrue(ok, reason)
            job = None
            for msg in pending:
                if msg.get("method") == "mining.notify":
                    from mutu_p2p.stratum_client import parse_notify

                    job = parse_notify(msg["params"])
            if job is None:
                job = miner.wait_job()
            self.assertEqual(job["share_bits"], 40)
            self.assertEqual(job["block_bits"], 44)
            accepted, _was_block = miner.submit(job, 0)
            self.assertFalse(accepted)
            self.assertGreaterEqual(controller.shares_rejected, 1)
        finally:
            miner.close()
            server.stop_server()


if __name__ == "__main__":
    unittest.main()
