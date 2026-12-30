import unittest

from tests.helpers import make_systems, mine_block_on
from mutu_p2p.block import (
    GENESIS_BLOCK,
    GENESIS_HASH,
    block_hash,
    build_genesis,
    hash_list,
    header_meets_target,
    mine_header,
)


class TestBlock(unittest.TestCase):
    def test_genesis_deterministic(self):
        first = build_genesis()
        second = build_genesis()
        self.assertEqual(block_hash(first), block_hash(second))
        self.assertEqual(block_hash(first), GENESIS_HASH)
        self.assertEqual(first["header"]["height"], 0)

    def test_mined_header_meets_target(self):
        systems, _keys = make_systems()
        block = mine_block_on(GENESIS_BLOCK, systems, systems[0]["address"])
        self.assertTrue(header_meets_target(block["header"]))

    def test_failing_nonce_rejected_by_target(self):
        systems, _keys = make_systems()
        block = mine_block_on(GENESIS_BLOCK, systems, systems[0]["address"])
        header = dict(block["header"])
        nonce = header["nonce"] + 1
        while True:
            header["nonce"] = nonce
            if not header_meets_target(header):
                break
            nonce += 1
        self.assertFalse(header_meets_target(header))

    def test_roots_change_with_content(self):
        self.assertEqual(hash_list([]), "0" * 64)
        self.assertEqual(hash_list(["a"]), hash_list(["a"]))
        self.assertNotEqual(hash_list(["a"]), hash_list(["b"]))
        self.assertNotEqual(hash_list(["a"]), hash_list(["a", "b"]))


if __name__ == "__main__":
    unittest.main()
