"""AxeOS v012: valid coinbase stubs and version mask combine.

No hardware, no live Tor. TCP tests run on loopback ephemeral
ports only. The v011 live capture run recorded 145 submits,
all rejected below share target, with version-bits only in
the sixth submit field (for example 0000a000, 00024000,
00030000, 00004000). The v011 server used that field as
the header version outright, which mismatches bits-only
data, and the v011 coinbase stubs did not parse as a
transaction at all: coinb1 was 40 bytes with a 31-byte
prevhash field and no script-length byte. These tests
cover the v012 response: a parsable coinbase split, a
mask combine rule, and a simulated client path that
hashes with the combined version while sending only
the bits, matching the captured firmware shape.
"""

import unittest

from tests.helpers import make_node_pair, make_systems
from mutu_p2p.axeos import (
    AxeOSController,
    AxeOSServer,
    COINB1,
    COINB2,
    VERSION_ROLLING_MASK,
    VERSION_ROLLING_MASK_HEX,
    combine_version,
)
from mutu_p2p.axeos_client import (
    SimulatedAxeOSMiner,
    client_combine_version,
    parse_axeos_notify,
)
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


def parse_stub_coinbase(tx):
    """Parse one coinbase transaction, independently of server code.

    Returns a field dict. Any structural mismatch raises
    AssertionError, so a malformed stub fails the test
    instead of passing silently.
    """
    assert tx[0:4] == bytes.fromhex("01000000"), "version must be 1"
    assert tx[4] == 0x01, "vin count must be 1"
    assert tx[5:37] == bytes(32), "prevhash must be 32 zero bytes"
    assert tx[37:41] == bytes.fromhex("ffffffff"), "index must be ffffffff"
    scriptlen = tx[41]
    script = tx[42 : 42 + scriptlen]
    off = 42 + scriptlen
    assert tx[off : off + 4] == bytes.fromhex("ffffffff"), "sequence must be ffffffff"
    off += 4
    assert tx[off] == 0x01, "vout count must be 1"
    off += 1
    value = tx[off : off + 8]
    off += 8
    outlen = tx[off]
    off += 1
    outscript = tx[off : off + outlen]
    off += outlen
    locktime = tx[off : off + 4]
    off += 4
    assert off == len(tx), "trailing bytes after locktime"
    return {
        "scriptlen": scriptlen,
        "script": script,
        "value": value,
        "outscript": outscript,
        "locktime": locktime,
    }


class TestValidCoinbaseStubs(unittest.TestCase):
    def test_coinb1_layout(self):
        """Coinb1: 42 bytes, version, vin, 32-byte prevhash,
        index, script-length 08. The v011 coinb1 was 40
        bytes with a 31-byte prevhash field and no
        script-length byte."""
        raw = bytes.fromhex(COINB1)
        self.assertEqual(len(COINB1), 84)
        self.assertEqual(len(raw), 42)
        self.assertEqual(raw[0:4], bytes.fromhex("01000000"))
        self.assertEqual(raw[4], 0x01)
        self.assertEqual(raw[5:37], bytes(32))
        self.assertEqual(raw[37:41], bytes.fromhex("ffffffff"))
        self.assertEqual(raw[41], 0x08)

    def test_coinb2_layout(self):
        """Coinb2: 18 bytes, sequence, vout count, value,
        empty output script, locktime. The v011 coinb2
        had no locktime at all."""
        raw = bytes.fromhex(COINB2)
        self.assertEqual(len(COINB2), 36)
        self.assertEqual(len(raw), 18)
        self.assertEqual(raw[0:4], bytes.fromhex("ffffffff"))
        self.assertEqual(raw[4], 0x01)
        self.assertEqual(raw[13], 0x00)
        self.assertEqual(raw[14:18], bytes(4))

    def test_full_coinbase_parses(self):
        """Coinb1 plus extranonce plus coinb2 parses end
        to end, with the script exactly equal to the
        8-byte extranonce."""
        extranonce1 = "12345678"
        extranonce2 = "00000000"
        tx = bytes.fromhex(COINB1 + extranonce1 + extranonce2 + COINB2)
        self.assertEqual(len(tx), 68)
        fields = parse_stub_coinbase(tx)
        self.assertEqual(fields["scriptlen"], 8)
        self.assertEqual(
            fields["script"], bytes.fromhex(extranonce1 + extranonce2)
        )
        self.assertEqual(fields["outscript"], b"")
        self.assertEqual(fields["locktime"], bytes(4))

    def test_split_boundaries(self):
        """Coinb1 ends exactly at the extranonce start and
        coinb2 starts exactly after the extranonce end."""
        extranonce1 = "12345678"
        extranonce2 = "abcdef01"
        tx = bytes.fromhex(COINB1 + extranonce1 + extranonce2 + COINB2)
        self.assertEqual(tx[:42], bytes.fromhex(COINB1))
        self.assertEqual(tx[42:50], bytes.fromhex(extranonce1 + extranonce2))
        self.assertEqual(tx[50:], bytes.fromhex(COINB2))

    def test_hex_lengths_are_even(self):
        """Even hex lengths only. The original v058
        bridge coinb1 was 73 hex characters, odd length,
        invalid hex."""
        self.assertEqual(len(COINB1) % 2, 0)
        self.assertEqual(len(COINB2) % 2, 0)
        bytes.fromhex(COINB1)
        bytes.fromhex(COINB2)


class TestVersionCombine(unittest.TestCase):
    def test_mask_constant(self):
        self.assertEqual(VERSION_ROLLING_MASK, 0x1FFFE000)
        self.assertEqual(VERSION_ROLLING_MASK_HEX, "1fffe000")

    def test_live_capture_bits_combine(self):
        """Captured live version-bits values combine with
        the job version to the job version with those
        bits set."""
        cases = [
            ("0000a000", "2000a000"),
            ("00024000", "20024000"),
            ("00030000", "20030000"),
            ("00004000", "20004000"),
            ("0007a000", "2007a000"),
        ]
        for bits, expected in cases:
            self.assertEqual(combine_version("20000000", bits), expected)
            self.assertEqual(client_combine_version("20000000", bits), expected)

    def test_full_version_used_as_is(self):
        """A submitted field that already carries the job
        version bits outside the mask is a full version."""
        self.assertEqual(combine_version("20000000", "20002000"), "20002000")
        self.assertEqual(combine_version("20000000", "2000a000"), "2000a000")
        self.assertEqual(
            client_combine_version("20000000", "20002000"), "20002000"
        )

    def test_absent_and_zero_bits_fall_back(self):
        self.assertEqual(combine_version("20000000", None), "20000000")
        self.assertEqual(combine_version("20000000", "00000000"), "20000000")
        self.assertEqual(client_combine_version("20000000", None), "20000000")

    def test_server_and_client_combine_agree(self):
        """Server and client combine rules agree across a
        sweep of bit patterns, including bits outside the
        mask and full versions."""
        values = [
            "00000000",
            "0000a000",
            "00024000",
            "0007a000",
            "1fffe000",
            "20000000",
            "2000a000",
            "20002000",
            "00000001",
            "00100000",
        ]
        for bits in values:
            self.assertEqual(
                combine_version("20000000", bits),
                client_combine_version("20000000", bits),
                bits,
            )


class TestBitsPathSubmit(unittest.TestCase):
    def test_bits_only_share_accepted_with_combined_hash(self):
        """A share hashed with the combined version, sent
        with bits only as the sixth field, must pass.
        This is the captured firmware shape: hash with
        the combine, send only the bits."""
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        self.assertEqual(job["coinb1"], COINB1)
        self.assertEqual(job["coinb2"], COINB2)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        bits = "0000a000"
        combined = combine_version(job["version"], bits)
        nonce = None
        for candidate in range(20000):
            combined_value = miner.header_value(job, "00000000", candidate, combined)
            job_value = miner.header_value(job, "00000000", candidate)
            if axeos.block_target <= combined_value < axeos.share_target <= job_value:
                nonce = candidate
                break
        self.assertIsNotNone(nonce, "no discriminating nonce found in range")
        accepted, is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"],
            "%08x" % nonce, bits,
        )
        self.assertTrue(accepted, reason)
        self.assertFalse(is_block)
        self.assertEqual(controller.shares_accepted, 1)
        # Control: the same nonce with no version field
        # reconstructs with the job version and must fail.
        accepted, _is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"],
            "%08x" % nonce,
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "below share target")

    def test_tcp_bits_only_share_via_client(self):
        """End to end over TCP: independent client hashes
        with the combined version and submits bits only;
        the server accepts the share."""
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
            bits = "0000a000"
            combined = client_combine_version(job["version"], bits)
            nonce = None
            for candidate in range(20000):
                combined_value = miner.header_value(job, "00000000", candidate, combined)
                job_value = miner.header_value(job, "00000000", candidate)
                if (
                    axeos.block_target <= combined_value < axeos.share_target
                    <= job_value
                ):
                    nonce = candidate
                    break
            self.assertIsNotNone(nonce, "no discriminating nonce found in range")
            accepted, is_block = miner.submit_version_bits(job, "00000000", nonce, bits)
            self.assertTrue(accepted)
            self.assertFalse(is_block)
            self.assertGreaterEqual(controller.shares_accepted, 1)
        finally:
            miner.close()
            server.stop_server()


if __name__ == "__main__":
    unittest.main()
