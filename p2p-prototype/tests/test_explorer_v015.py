import json
import os
import tempfile
import time
import unittest

from explorer import (
    agreement,
    collect,
    format_age,
    group_agreement,
    render,
)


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


class AxeosPairTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_collect_includes_axeos_files(self):
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        write_status(
            self.dir.name, "status-strat-axeos-b.json", axeos_status(241.2115)
        )
        entries = collect(self.dir.name)
        names = [entry["filename"] for entry in entries]
        self.assertIn("status-strat-axeos-a.json", names)
        self.assertIn("status-strat-axeos-b.json", names)

    def test_axeos_pair_shows_height_41_and_matching_tip(self):
        first = axeos_status(70.1785)
        second = axeos_status(241.2115)
        second["peers"] = 0
        second.pop("stratum_shares")
        second.pop("stratum_blocks")
        second.pop("stratum_rejected")
        second.pop("stratum_miners")
        second.pop("stratum_reject_reasons")
        write_status(self.dir.name, "status-strat-axeos-a.json", first)
        write_status(self.dir.name, "status-strat-axeos-b.json", second)
        page = render(collect(self.dir.name))
        self.assertIn("<h2>Axeos</h2>", page)
        self.assertIn("00eedb18f7d00d73", page)
        self.assertIn("AGREEMENT: MATCHED", page)

    def test_axeos_summary_fields(self):
        first = axeos_status(70.1785)
        second = axeos_status(241.2115)
        second["peers"] = 0
        write_status(self.dir.name, "status-strat-axeos-a.json", first)
        write_status(self.dir.name, "status-strat-axeos-b.json", second)
        page = render(collect(self.dir.name))
        for label in (
            "Height",
            "Tip",
            "Peers",
            "Shares",
            "Blocks",
            "Rejects",
            "Registry",
            "Issued",
        ):
            self.assertIn(label, page)
        self.assertIn("585", page)
        self.assertIn("328.00", page)
        self.assertIn("stale job: 3", page)

    def test_stratum_pair_included(self):
        data = axeos_status(10.0)
        data.pop("stratum_reject_reasons")
        write_status(self.dir.name, "status-strat-a.json", data)
        write_status(self.dir.name, "status-strat-b.json", data)
        page = render(collect(self.dir.name))
        self.assertIn("<h2>Stratum</h2>", page)


class StaleSeparationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_stale_pair_below_live_pair(self):
        stale = axeos_status(1.0)
        stale["height"] = 303
        write_status(self.dir.name, "status-a.json", stale, age=9049)
        write_status(self.dir.name, "status-b.json", stale, age=9048)
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        write_status(
            self.dir.name, "status-strat-axeos-b.json", axeos_status(241.2115)
        )
        page = render(collect(self.dir.name))
        self.assertEqual(agreement(collect(self.dir.name))[0], "MATCHED")
        self.assertIn("Stale pairs", page)
        self.assertLess(
            page.index("<h2>Axeos</h2>"), page.index("Stale pairs")
        )
        self.assertLess(
            page.index("Stale pairs"), page.index("<h2>Standard</h2>")
        )

    def test_no_fresh_never_claims_matched(self):
        status, _detail = agreement(collect(self.dir.name))
        self.assertEqual(status, "NO FRESH NODES")
        page = render(collect(self.dir.name))
        self.assertIn("AGREEMENT: NO FRESH NODES", page)
        self.assertNotIn("AGREEMENT: MATCHED", page)

    def test_stale_status_distinct_from_missing(self):
        stale = axeos_status(1.0)
        write_status(self.dir.name, "status-a.json", stale, age=120)
        write_status(self.dir.name, "status-b.json", stale, age=120)
        entries = collect(self.dir.name)
        by_name = {entry["filename"]: entry for entry in entries}
        status, _detail = group_agreement(
            [by_name["status-a.json"], by_name["status-b.json"]]
        )
        self.assertEqual(status, "STALE")
        self.assertEqual(
            agreement(collect(self.dir.name))[0], "NO FRESH NODES"
        )

    def test_stale_divergent_pair_excluded_from_overall(self):
        first = axeos_status(1.0)
        second = axeos_status(2.0)
        second["tip"] = "ffffffffffffffff"
        write_status(self.dir.name, "status-a.json", first, age=120)
        write_status(self.dir.name, "status-b.json", second, age=120)
        self.assertEqual(
            agreement(collect(self.dir.name))[0], "NO FRESH NODES"
        )


class HumanTimeTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_format_age_values(self):
        self.assertEqual(format_age(0), "just now")
        self.assertEqual(format_age(300), "5m ago")
        self.assertEqual(format_age(9000), "2h 30m ago")
        self.assertEqual(format_age(9049), "2h 30m ago")
        self.assertEqual(format_age(7200), "2h ago")
        self.assertEqual(format_age(86400), "1d ago")
        self.assertEqual(format_age(None), "unknown")

    def test_rendered_page_never_shows_raw_seconds(self):
        data = axeos_status(1.0)
        write_status(self.dir.name, "status-a.json", data, age=9049)
        page = render(collect(self.dir.name))
        self.assertNotIn("9049s ago", page)
        self.assertIn("2h 30m ago", page)


class NoiseSuppressionTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_absent_fields_produce_no_row(self):
        data = {
            "node": "abc123",
            "height": 41,
            "tip": "00eedb18f7d00d73",
            "peers": 0,
            "mempool": 0,
        }
        write_status(self.dir.name, "status-strat-axeos-a.json", data)
        page = render(collect(self.dir.name))
        self.assertNotIn("<th>Activated</th>", page)
        self.assertNotIn("<th>Escrow total</th>", page)
        self.assertNotIn("<th>Stratum shares</th>", page)
        self.assertNotIn("<th>Peer addresses</th>", page)

    def test_zero_values_still_show(self):
        data = {
            "node": "abc123",
            "height": 41,
            "tip": "00eedb18f7d00d73",
            "peers": 0,
            "mempool": 0,
        }
        write_status(self.dir.name, "status-strat-axeos-a.json", data)
        page = render(collect(self.dir.name))
        self.assertIn("<th>Mempool</th><td>0</td>", page)
        self.assertIn("<th>Peers</th><td>0</td>", page)


class StyleAndFooterTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_inline_dark_style_no_external_assets(self):
        write_status(
            self.dir.name, "status-strat-axeos-a.json", axeos_status(70.1785)
        )
        page = render(collect(self.dir.name))
        for token in ("#0A0A0B", "#16161A", "#232D4B", "#E57200", "#F2F2EF"):
            self.assertIn(token, page)
        self.assertNotIn('rel="stylesheet"', page)
        self.assertNotIn("<link", page)
        self.assertNotIn("<script", page)

    def test_footer_distinguishes_live_from_frozen(self):
        page = render(collect(self.dir.name))
        self.assertIn(
            "Content updates only when explorer.py is running.", page
        )
        self.assertIn("Page reloads every 5 seconds.", page)


if __name__ == "__main__":
    unittest.main()
