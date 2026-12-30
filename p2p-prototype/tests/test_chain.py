import unittest

from tests.helpers import make_systems, mine_block_on
from mutu_p2p.block import (
    GENESIS_BLOCK,
    block_hash,
    hash_list,
    header_meets_target,
    mine_header,
)
from mutu_p2p.chain import ChainState
from mutu_p2p.params import cap_of_height


class TestChain(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()
        self.addr_a = self.systems[0]["address"]
        self.addr_b = self.systems[1]["address"]
        self.chain = ChainState(self.systems)

    def add_n(self, n, producer):
        tip = self.chain.blocks[self.chain.tip_hash]
        for _ in range(n):
            block = mine_block_on(tip, self.systems, producer)
            status, reason = self.chain.add_block(block)
            self.assertEqual(status, "accepted", reason)
            tip = block
        return tip

    def test_genesis_state(self):
        self.assertEqual(self.chain.height, 0)
        self.assertEqual(self.chain.tip_hash, block_hash(GENESIS_BLOCK))
        self.assertEqual(self.chain.balances, {})

    def test_extend_and_conservation(self):
        self.add_n(3, self.addr_a)
        self.assertEqual(self.chain.height, 3)
        ok, _held = self.chain.check_conservation()
        self.assertTrue(ok)
        self.assertAlmostEqual(self.chain.total_issued, 24.0)

    def test_reorg_to_heavier_fork(self):
        # Main chain: 3 blocks from producer A.
        self.add_n(3, self.addr_a)
        main_tip = self.chain.tip_hash
        main_balances = dict(self.chain.balances)
        # Fork from height 1 with producer B, extended past the main chain.
        block1 = self.chain.blocks[self.chain.chain_hashes_to(main_tip)[1]]
        fork_tip = block1
        for _ in range(4):
            fork_tip = mine_block_on(fork_tip, self.systems, self.addr_b)
            status, reason = self.chain.add_block(fork_tip)
            self.assertEqual(status, "accepted", reason)
        self.assertEqual(self.chain.tip_hash, block_hash(fork_tip))
        self.assertEqual(self.chain.height, 5)
        # Producer earnings moved from A-only heights to the B fork.
        self.assertGreater(self.chain.balances.get(self.addr_b, 0.0), main_balances.get(self.addr_b, 0.0))
        ok, _held = self.chain.check_conservation()
        self.assertTrue(ok)

    def test_orphan_drained_on_parent_arrival(self):
        first = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        second = mine_block_on(first, self.systems, self.addr_a)
        status, _reason = self.chain.add_block(second)
        self.assertEqual(status, "orphan")
        self.assertEqual(self.chain.height, 0)
        status, reason = self.chain.add_block(first)
        self.assertEqual(status, "accepted", reason)
        self.assertEqual(self.chain.height, 2)

    def test_bad_pow_rejected(self):
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        header = dict(block["header"])
        nonce = header["nonce"] + 1
        while True:
            header["nonce"] = nonce
            if not header_meets_target(header):
                break
            nonce += 1
        block["header"] = header
        status, _reason = self.chain.add_block(block)
        self.assertEqual(status, "invalid")

    def test_tampered_payout_rejected(self):
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        payouts = block["payouts"]
        payouts["producer"][self.addr_a] += 1.0
        block["header"]["payout_root"] = hash_list([payouts])
        block["header"] = mine_header(block["header"])
        status, _reason = self.chain.add_block(block)
        self.assertEqual(status, "invalid")

    def test_over_cap_claim_rejected(self):
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        claims = dict(block["work_claims"])
        claims[self.addr_b] = cap_of_height(1) + 5.0
        block["work_claims"] = claims
        block["header"]["payout_root"] = hash_list([block["payouts"]])
        block["header"] = mine_header(block["header"])
        status, _reason = self.chain.add_block(block)
        self.assertEqual(status, "invalid")

    def test_duplicate_ignored(self):
        block = mine_block_on(GENESIS_BLOCK, self.systems, self.addr_a)
        status, _reason = self.chain.add_block(block)
        self.assertEqual(status, "accepted")
        status, _reason = self.chain.add_block(block)
        self.assertEqual(status, "duplicate")


if __name__ == "__main__":
    unittest.main()
