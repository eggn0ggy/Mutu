import json
import os
import tempfile
import time
import unittest

from explorer import collect, render


def stratum_status(height, tip, registry, issued):
    return {
        "node": "dce996107536",
        "height": height,
        "tip": tip,
        "header_height": height,
        "peers": 0,
        "peer_addrs": [],
        "mempool": 0,
        "banned": 0,
        "registry": registry,
        "own_balance": 0.0,
        "total_issued": issued,
        "commons": 0.0,
        "activated": 0,
        "escrow_total": 0.0,
        "stratum_shares": 0,
        "stratum_rejected": 0,
        "stratum_blocks": 0,
        "stratum_miners": 0,
    }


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


def write_status(directory, filename, data, age=1000):
    path = os.path.join(directory, filename)
    with open(path, "w") as handle:
        json.dump(data, handle)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


class VariesOverlayTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def _varies_page(self):
        # Exact v016 screenshot case: Stratum A and B disagree on
        # height, tip, registry, and issued, so all four read VARIES.
        write_status(
            self.dir.name,
            "status-strat-a.json",
            stratum_status(0, "0000000000000000", 0, 0.0),
        )
        write_status(
            self.dir.name,
            "status-strat-b.json",
            stratum_status(485, "00abcdef12345678", 2, 4220.0),
        )
        return render(collect(self.dir.name))

    def test_all_varies_stratum_pair_renders(self):
        page = self._varies_page()
        self.assertIn("<h2>Stratum</h2>", page)
        # Height, tip, registry, and issued each read VARIES.
        self.assertGreaterEqual(page.count("VARIES"), 4)

    def test_varies_height_uses_small_text_size(self):
        page = self._varies_page()
        # Text height, not the 36px numeric height, so the word
        # fits its grid cell instead of spilling into the tip cell.
        self.assertIn('stat-value big text">VARIES', page)
        self.assertIn(
            ".stat-value.big.text { font-size: clamp(18px, 3vw, 22px); }",
            page,
        )

    def test_summary_values_wrap_inside_their_cells(self):
        page = self._varies_page()
        self.assertIn("overflow-wrap: anywhere", page)
        self.assertIn("word-break: break-word", page)
        self.assertIn("overflow: hidden", page)

    def test_numeric_axeos_pair_unchanged(self):
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        write_status(
            self.dir.name, "status-strat-axeos-b.json", axeos_status(241.2115)
        )
        page = render(collect(self.dir.name))
        self.assertIn("<h2>Axeos</h2>", page)
        self.assertIn('stat-value big">41', page)
        self.assertIn("00eedb18f7d00d73", page)
        self.assertIn("585", page)
        self.assertIn("328.00", page)

    def test_bat_diagnose_flag_a_line_only(self):
        bat_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "run_two_nodes_stratum_gamma_axeos.bat",
        )
        with open(bat_path) as handle:
            text = handle.read()
        lines = text.splitlines()
        flag = "--stratum-diagnose-file axeos-diagnose.json"
        flagged = [line for line in lines if flag in line]
        self.assertEqual(len(flagged), 1)
        line = flagged[0]
        self.assertIn("strat-axeos-a", line)
        self.assertNotIn("strat-axeos-b", line)
        # Flag sits after the block-bits flag, before the quote.
        self.assertLess(
            line.index("--stratum-block-bits 44"), line.index(flag)
        )
        # Baked-in hotspot IP: exactly once, on the A line only,
        # as the stratum host field; no placeholder remains.
        host = "--stratum-host 172.20.10.3"
        hosted = [line for line in lines if host in line]
        self.assertEqual(len(hosted), 1)
        self.assertIs(hosted[0], line)
        self.assertEqual(text.count("172.20.10.3"), 1)
        self.assertNotIn("PC-HOTSPOT-IP", text)
        # No other IP is baked into this bat.
        self.assertNotIn("172.20.10.2", text)

    def test_summary_grid_collapses_when_squeezed(self):
        page = self._varies_page()
        # Auto-fit columns collapse 4 -> 2 -> 1 as the card
        # narrows, instead of four cramped fixed columns.
        self.assertIn(
            "repeat(auto-fit, minmax(85px, 1fr))", page
        )
        self.assertNotIn("repeat(4, minmax(0, 1fr))", page)
        # Cards stop sitting two-across before they get cramped.
        self.assertIn("@media (max-width: 900px)", page)
        # Very narrow windows stack the summary fully.
        self.assertIn("@media (max-width: 420px)", page)

    def test_large_values_shrink_with_viewport(self):
        page = self._varies_page()
        self.assertIn("font-size: clamp(24px, 4vw, 36px)", page)
        self.assertIn("font-size: clamp(18px, 3vw, 22px)", page)

    def test_cards_and_details_collapse_without_blowout(self):
        page = self._varies_page()
        # minmax(0, ...) lets grid tracks shrink instead of
        # forcing long values into the next cell.
        self.assertIn("repeat(2, minmax(0, 1fr))", page)
        self.assertIn("min-width: 0", page)


if __name__ == "__main__":
    unittest.main()
