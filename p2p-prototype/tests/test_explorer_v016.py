import json
import os
import tempfile
import time
import unittest

from explorer import collect, render


def axeos_status(balance):
    return {
        "node": "dce996107536",
        "height": 41,
        "tip": "00eedb18f7d00d73",
        "header_height": 41,
        "peers": 1,
        "peer_addrs": [],
        "mempool": 0,
        "banned": 0,
        "registry": 2,
        "own_balance": balance,
        "total_issued": 328.0,
        "commons": 6.56,
        "activated": 0,
        "escrow_total": 10.0,
        "stratum_shares": 585,
        "stratum_rejected": 3,
        "stratum_blocks": 41,
        "stratum_miners": 1,
        "stratum_reject_reasons": {"stale job": 3},
    }


def write_status(directory, filename, data, age=0):
    path = os.path.join(directory, filename)
    with open(path, "w") as handle:
        json.dump(data, handle)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_equal_height_grid_css_present(self):
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        page = render(collect(self.dir.name))
        self.assertIn("align-items: stretch", page)
        self.assertIn("height: 100%", page)
        self.assertIn("display: flex", page)
        self.assertIn("flex-direction: column", page)

    def test_summary_and_detail_grids_separate(self):
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        write_status(
            self.dir.name, "status-strat-axeos-b.json", axeos_status(241.2115)
        )
        page = render(collect(self.dir.name))
        self.assertIn('<div class="summary-grid">', page)
        self.assertIn('<div class="detail-grid">', page)
        self.assertLess(
            page.index('<div class="summary-grid">'),
            page.index('<div class="detail-grid">'),
        )
        # Summary heading is the unique pair h2; details use h3.
        self.assertIn("<h2>Axeos</h2>", page)
        self.assertEqual(page.count("<h2>Axeos</h2>"), 1)
        self.assertIn("Axeos nodes", page)

    def test_summary_grid_collapses_on_mobile(self):
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        page = render(collect(self.dir.name))
        self.assertIn(".summary-grid, .detail-grid", page)
        self.assertIn("grid-template-columns: 1fr;", page)

    def test_no_diamond_placeholder_for_pairs_without_stratum(self):
        standard = {
            "node": "abc123",
            "height": 303,
            "tip": "00b65015fb80b1f7",
            "header_height": 303,
            "peers": 1,
            "mempool": 0,
            "banned": 0,
            "registry": 2,
            "own_balance": 1514.7080,
            "total_issued": 2424.0,
            "commons": 48.48,
        }
        write_status(self.dir.name, "status-a.json", standard, age=9049)
        write_status(self.dir.name, "status-b.json", standard, age=9048)
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        write_status(
            self.dir.name, "status-strat-axeos-b.json", axeos_status(241.2115)
        )
        page = render(collect(self.dir.name))
        self.assertNotIn("\u2014", page)
        self.assertNotIn("\u25c6", page)
        self.assertNotIn("◆", page)
        # Standard summary sums default to 0, not a placeholder.
        self.assertIn("Stale pairs", page)

    def test_varied_issued_reads_varies_not_placeholder(self):
        first = axeos_status(70.1785)
        second = axeos_status(241.2115)
        second["total_issued"] = 4220.0
        write_status(self.dir.name, "status-strat-a.json", first)
        write_status(self.dir.name, "status-strat-b.json", second)
        page = render(collect(self.dir.name))
        self.assertIn("VARIES", page)
        self.assertNotIn("\u2014", page)

    def test_axeos_pair_still_height_41(self):
        first = axeos_status(70.1785)
        second = axeos_status(241.2115)
        second["peers"] = 0
        write_status(
            self.dir.name, "status-strat-axeos-a.json", first
        )
        write_status(
            self.dir.name, "status-strat-axeos-b.json", second
        )
        page = render(collect(self.dir.name))
        self.assertIn("<h2>Axeos</h2>", page)
        self.assertIn("00eedb18f7d00d73", page)
        self.assertIn("585", page)
        self.assertIn("328.00", page)
        self.assertIn("stale job: 3", page)


if __name__ == "__main__":
    unittest.main()
