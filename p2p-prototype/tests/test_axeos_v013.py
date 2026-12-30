"""AxeOS v013: firmware software header and XOR version rule.

No hardware, no live Tor. The v012 live capture run
recorded 52 submits, all rejected below share target,
even though v012 fixed the coinbase stubs and combined
the version. The remaining error was header byte order:
the server hashed a textbook header with full 32-byte
reversals on prevhash and merkle root, while ESP-Miner
hashes its software header, where prevhash reverses
bytes inside each 4-byte word only and merkle root is
the raw coinbase digest with no reversal. These tests
cover that header, the XOR version rule, and captured
live vectors: the firmware header accepts every
captured live submit offline, while the old textbook
header accepts none of them.
"""

import hashlib
import struct
import unittest

from tests.helpers import make_node_pair
from mutu_p2p.axeos import (
    AxeOSController,
    bitcoin_hash_value,
    bitcoin_header_bytes,
    combine_version,
    per_word_reverse,
)
from mutu_p2p.axeos_client import (
    SimulatedAxeOSMiner,
    client_bitcoin_header_bytes,
    client_combine_version,
)
from mutu_p2p.stratum import StratumController


def make_axeos(node, share_bits=4, block_bits=8, diagnose_path=None):
    controller = StratumController(node, share_bits, block_bits)
    axeos = AxeOSController(controller, diagnose_path)
    return controller, axeos


# Captured live vectors: (extranonce2, ntime, nonce,
# version_bits, prevhash, merkle_root, nbits, share_target).
# Three v012 captures plus two v011 captures. No key
# material: submit fields and job fields only.
V012_VECTORS = [
    ('02000000', '6ae55e65', '08f55418', '00002000', 'fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5', 'c0a2a2b20b0ad873db2a1c99ef25890030c710541f54168107e1b7dacd4cdbc2', '1b0ffff0', '105310684730512927707642485721578091156292573197555328461475676160'),
    ('04000000', '6ae55e65', 'adcd65f9', '0000c000', 'fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5', '3ae875c93bbefc49b6927dcd61fe9cc750a8e7cf7203817f47c1b5e327b3be66', '1b0ffff0', '105310684730512927707642485721578091156292573197555328461475676160'),
    ('05000000', '6ae55e65', '4d059f56', '000fc000', 'fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5', '671e19a1baec9eb7f1946c9429780a9d0faad370a15dd51735db32be89e49eee', '1b0ffff0', '105310684730512927707642485721578091156292573197555328461475676160'),
]

V011_VECTORS = [
    ('00000000', '6ae557b6', '8018b4d9', '0000a000', 'fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5', '7aa1ee84185bb856b6c922b676fbe9a03860c4eb55f6891090e2353c5f0f7217', '1b0ffff0', '105310684730512927707642485721578091156292573197555328461475676160'),
    ('01000000', '6ae557b6', 'ab1adf54', '00024000', 'fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5', '8225e4216c491dbe986f4f0ab3fbe12e3348f04e2fb6560e91e8bfb2297027b8', '1b0ffff0', '105310684730512927707642485721578091156292573197555328461475676160'),
]

JOB_VERSION = "20000000"


def firmware_value(vector):
    (_en2, ntime, nonce, bits, prevhash, merkle, nbits, _target) = vector
    version = combine_version(JOB_VERSION, bits)
    header = bitcoin_header_bytes(
        version, prevhash, merkle, ntime, nbits, nonce,
    )
    return bitcoin_hash_value(header)


def textbook_value(vector):
    (_en2, ntime, nonce, bits, prevhash, merkle, nbits, _target) = vector
    version = combine_version(JOB_VERSION, bits)
    header = (
        struct.pack("<I", int(version, 16))
        + bytes.fromhex(prevhash)[::-1]
        + bytes.fromhex(merkle)[::-1]
        + struct.pack("<I", int(ntime, 16))
        + struct.pack("<I", int(nbits, 16))
        + struct.pack("<I", int(nonce, 16))
    )
    return bitcoin_hash_value(header)


class TestFirmwareHeader(unittest.TestCase):
    def test_per_word_reverse_reverses_inside_words_only(self):
        data = bytes.fromhex(
            "fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5"
        )
        out = per_word_reverse(data)
        self.assertEqual(out[:4], bytes.fromhex("5a4a27fc"))
        self.assertEqual(out[4:8], bytes.fromhex("80953fa0"))
        self.assertNotEqual(out, data[::-1])
        self.assertEqual(len(out), 32)

    def test_header_merkle_segment_is_raw_digest(self):
        header = bitcoin_header_bytes(
            JOB_VERSION,
            "fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5",
            "c0a2a2b20b0ad873db2a1c99ef25890030c710541f54168107e1b7dacd4cdbc2",
            "6ae55e65",
            "1b0ffff0",
            "08f55418",
        )
        self.assertEqual(len(header), 80)
        self.assertEqual(
            header[36:68],
            bytes.fromhex(
                "c0a2a2b20b0ad873db2a1c99ef25890030c710541f54168107e1b7dacd4cdbc2"
            ),
        )

    def test_header_prevhash_segment_is_per_word_reversed(self):
        header = bitcoin_header_bytes(
            JOB_VERSION,
            "fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5",
            "c0a2a2b20b0ad873db2a1c99ef25890030c710541f54168107e1b7dacd4cdbc2",
            "6ae55e65",
            "1b0ffff0",
            "08f55418",
        )
        self.assertEqual(header[4:8], bytes.fromhex("5a4a27fc"))
        self.assertEqual(header[0:4], struct.pack("<I", 0x20000000))

    def test_client_and_server_headers_agree(self):
        server = bitcoin_header_bytes(
            "20002000",
            "fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5",
            "c0a2a2b20b0ad873db2a1c99ef25890030c710541f54168107e1b7dacd4cdbc2",
            "6ae55e65",
            "1b0ffff0",
            "08f55418",
        )
        client = client_bitcoin_header_bytes(
            "20002000",
            "fc274a5aa03f95807e4666e987f781b58b7e2666df98dc0883eb0b6deebd2ce5",
            "c0a2a2b20b0ad873db2a1c99ef25890030c710541f54168107e1b7dacd4cdbc2",
            "6ae55e65",
            "1b0ffff0",
            "08f55418",
        )
        self.assertEqual(server, client)


class TestCapturedLiveVectors(unittest.TestCase):
    def test_v012_vectors_accept_with_firmware_header(self):
        for vector in V012_VECTORS:
            self.assertLess(
                firmware_value(vector), int(vector[7]),
                "v012 live submit must meet share target",
            )

    def test_v011_vectors_accept_with_firmware_header(self):
        for vector in V011_VECTORS:
            self.assertLess(
                firmware_value(vector), int(vector[7]),
                "v011 live submit must meet share target",
            )

    def test_textbook_header_rejects_every_captured_vector(self):
        for vector in V012_VECTORS + V011_VECTORS:
            self.assertGreaterEqual(
                textbook_value(vector), int(vector[7]),
                "old full-reversal header must reject live submits",
            )

    def test_v011_bits_alone_version_rejects(self):
        vector = V011_VECTORS[0]
        (_en2, ntime, nonce, bits, prevhash, merkle, nbits, target) = vector
        header = bitcoin_header_bytes(
            bits, prevhash, merkle, ntime, nbits, nonce,
        )
        self.assertGreaterEqual(bitcoin_hash_value(header), int(target))


class TestVersionXor(unittest.TestCase):
    def test_bits_reconstruct_by_xor(self):
        self.assertEqual(combine_version("20000000", "0000a000"), "2000a000")
        self.assertEqual(combine_version("20000000", "00002000"), "20002000")
        self.assertEqual(
            client_combine_version("20000000", "0000a000"), "2000a000"
        )

    def test_full_version_used_as_is(self):
        self.assertEqual(combine_version("20000000", "2000a000"), "2000a000")

    def test_absent_and_zero_bits_fall_back(self):
        self.assertEqual(combine_version("20000000", None), "20000000")
        self.assertEqual(combine_version("20000000", "00000000"), "20000000")

    def test_server_and_client_xor_agree(self):
        for bits in ("00002000", "0000c000", "000fc000", "0000a000", "00024000"):
            self.assertEqual(
                combine_version("20000000", bits),
                client_combine_version("20000000", bits),
            )


class TestBitsPathSubmitV013(unittest.TestCase):
    def test_bits_only_share_accepted_with_xor_hash(self):
        node_a, _node_b = make_node_pair()
        controller, axeos = make_axeos(node_a)
        job, reason = axeos.build_job(node_a.system_id, "12345678")
        self.assertIsNotNone(job, reason)
        miner = SimulatedAxeOSMiner()
        miner.extranonce1 = "12345678"
        bits = "0000a000"
        combined = combine_version(job["version"], bits)
        nonce = None
        for candidate in range(20000):
            combined_value = miner.header_value(job, "00000000", candidate, combined)
            job_value = miner.header_value(job, "00000000", candidate)
            # A nonce that also beats the block target is a block,
            # not a plain share, so the search must exclude it.
            # Without the block-target guard, the assertFalse(is_block)
            # below fails about one run in sixteen, depending on the
            # job time, even though the share logic is correct.
            if (
                axeos.block_target <= combined_value < axeos.share_target
                <= job_value
            ):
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
        accepted, _is_block, reason = axeos.submit(
            node_a.system_id, job["job_id"], "00000000", job["ntime"],
            "%08x" % nonce,
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "below share target")


if __name__ == "__main__":
    unittest.main()
