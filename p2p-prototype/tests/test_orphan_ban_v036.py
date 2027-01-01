"""Orphan excess drops silently, never bans (v036).

Regression from a live two-node run: the catching-up node
accepted sync blocks in a burst, live tip blocks far ahead
arrived as orphans, filled the per-peer orphan cap, and the
ban score banned the only honest peer mid-sync. Excess
orphans now drop at the cap with no ban score.
"""

import time
import unittest

from tests.helpers import make_node_pair, make_systems
from mutu_p2p.params import (
    MAX_ORPHANS_PER_PEER, TARGET_BITS, cap_of_height, subsidy_of_height)
from mutu_p2p.validation import compute_payouts


class OrphanBanV036Tests(unittest.TestCase):
    def setUp(self):
        self.systems, self.keys = make_systems()

    def test_excess_orphans_never_ban_honest_peer(self):
        node_a, node_b = make_node_pair(self.systems, self.keys)
        try:
            peer = node_a.peers.add("sync-peer", "addr-sync")
            addr = self.systems[0]["address"]
            payouts, claims = compute_payouts(
                subsidy_of_height(50), self.systems, addr,
                cap_of_height(50))
            for i in range(MAX_ORPHANS_PER_PEER + 30):
                header = {
                    "version": 1,
                    "height": 50,
                    "prev_hash": "%064x" % (9000 + i),
                    "timestamp": int(time.time()),
                    "tx_root": "0" * 64,
                    "payout_root": "0" * 64,
                    "producer": addr,
                    "nonce": i,
                    "bits": TARGET_BITS,
                }
                block = {"header": header, "txs": [],
                         "payouts": payouts, "work_claims": claims}
                outbox, disconnects = node_a._on_block(
                    "sync-peer", peer, {"block": block})
                self.assertEqual(disconnects, [])
            self.assertEqual(peer.ban_score, 0)
        finally:
            node_a.stop()
            node_b.stop()


if __name__ == "__main__":
    unittest.main()
