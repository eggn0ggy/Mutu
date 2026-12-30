import json
import os
import tempfile
import time
import unittest

from explorer import (
    agreement,
    collect,
    display_int,
    display_number,
    display_text,
    load_status,
    main,
    render,
    write_once,
)


def full_status():
    return {
        "node": "abc123",
        "height": 301,
        "tip": "00468e07e0b2abcd",
        "header_height": 301,
        "peers": 1,
        "peer_addrs": ["127.0.0.1:18001"],
        "mempool": 0,
        "banned": 0,
        "registry": 2,
        "own_balance": 123.456789,
        "total_issued": 2408.0,
        "commons": 48.16,
        "activated": 2,
        "escrow_total": 10.0,
    }


def write_status(directory, filename, data, age=0):
    path = os.path.join(directory, filename)
    with open(path, "w") as handle:
        json.dump(data, handle)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


class LoadStatusTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_load_valid(self):
        write_status(self.dir.name, "status-a.json", full_status())
        entry = load_status(self.dir.name, "status-a.json", "Node A")
        self.assertIsNone(entry["problem"])
        self.assertEqual(entry["data"]["height"], 301)
        self.assertGreaterEqual(entry["age"], 0)

    def test_load_missing(self):
        entry = load_status(self.dir.name, "status-a.json", "Node A")
        self.assertIsNone(entry["data"])
        self.assertEqual(entry["problem"], "no file")
        self.assertIsNone(entry["age"])

    def test_load_bad_json(self):
        path = os.path.join(self.dir.name, "status-a.json")
        with open(path, "w") as handle:
            handle.write("{not json")
        entry = load_status(self.dir.name, "status-a.json", "Node A")
        self.assertIsNone(entry["data"])
        self.assertEqual(entry["problem"], "bad JSON")

    def test_load_non_object(self):
        write_status(self.dir.name, "status-a.json", [1, 2])
        entry = load_status(self.dir.name, "status-a.json", "Node A")
        self.assertIsNone(entry["data"])
        self.assertEqual(entry["problem"], "bad format")


class DisplayTests(unittest.TestCase):
    def test_display_number_values_and_missing(self):
        self.assertEqual(display_number({"x": 10.0}, "x", 2), "10.00")
        self.assertEqual(display_number({}, "x", 2), "-")
        self.assertEqual(display_number({"x": True}, "x", 2), "-")
        self.assertEqual(display_number({"x": "10"}, "x", 2), "-")

    def test_display_int_and_text(self):
        self.assertEqual(display_int({"x": 7}, "x"), "7")
        self.assertEqual(display_int({}, "x"), "-")
        self.assertEqual(display_text({"x": "abc"}, "x"), "abc")
        self.assertEqual(display_text({}, "x"), "-")


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_render_full_activation_fields(self):
        write_status(self.dir.name, "status-a.json", full_status())
        page = render(collect(self.dir.name))
        self.assertIn("<th>Height</th><td>301</td>", page)
        self.assertIn("00468e07e0b2abcd", page)
        self.assertIn("<th>Activated</th><td>2</td>", page)
        self.assertIn("<th>Escrow total</th><td>10.00</td>", page)
        self.assertIn("<th>Own balance</th><td>123.4568</td>", page)
        self.assertIn("<th>Total issued</th><td>2408.00</td>", page)
        self.assertIn("<th>Commons</th><td>48.16</td>", page)
        self.assertIn("127.0.0.1:18001", page)

    def test_render_legacy_missing_activation(self):
        data = full_status()
        del data["activated"]
        del data["escrow_total"]
        write_status(self.dir.name, "status-a.json", data)
        page = render(collect(self.dir.name))
        self.assertNotIn("<th>Activated</th>", page)
        self.assertNotIn("<th>Escrow total</th>", page)

    def test_render_escapes_text(self):
        data = full_status()
        data["node"] = "<b>bold</b>"
        write_status(self.dir.name, "status-a.json", data)
        page = render(collect(self.dir.name))
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", page)
        self.assertNotIn("<b>bold</b>", page)

    def test_render_peer_addresses_empty(self):
        data = full_status()
        data["peer_addrs"] = []
        write_status(self.dir.name, "status-a.json", data)
        page = render(collect(self.dir.name))
        self.assertNotIn("<th>Peer addresses</th>", page)

    def test_render_missing_and_bad_files(self):
        path = os.path.join(self.dir.name, "status-b.json")
        with open(path, "w") as handle:
            handle.write("{broken")
        page = render(collect(self.dir.name))
        self.assertIn("status-a.json: no file", page)
        self.assertIn("status-b.json: bad JSON", page)


class AgreementTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_agreement_matched(self):
        write_status(self.dir.name, "status-a.json", full_status())
        write_status(self.dir.name, "status-b.json", full_status())
        status, detail = agreement(collect(self.dir.name))
        self.assertEqual(status, "MATCHED")
        self.assertIn("301", detail)
        self.assertIn("00468e07e0b2abcd", detail)

    def test_agreement_diverged(self):
        first = full_status()
        second = full_status()
        second["tip"] = "ffffffffffffffff"
        write_status(self.dir.name, "status-a.json", first)
        write_status(self.dir.name, "status-b.json", second)
        status, _detail = agreement(collect(self.dir.name))
        self.assertEqual(status, "DIVERGED")

    def test_agreement_single_fresh(self):
        write_status(self.dir.name, "status-a.json", full_status())
        status, _detail = agreement(collect(self.dir.name))
        self.assertEqual(status, "SINGLE FRESH NODE")

    def test_agreement_no_fresh(self):
        status, _detail = agreement(collect(self.dir.name))
        self.assertEqual(status, "NO FRESH NODES")

    def test_agreement_groups_independent(self):
        first = full_status()
        second = full_status()
        second["tip"] = "eeeeeeeeeeeeeeee"
        write_status(self.dir.name, "status-a.json", first)
        write_status(self.dir.name, "status-b.json", first)
        write_status(self.dir.name, "status-act-a.json", second)
        write_status(self.dir.name, "status-act-b.json", second)
        status, _detail = agreement(collect(self.dir.name))
        self.assertEqual(status, "MATCHED")

    def test_agreement_group_diverged(self):
        first = full_status()
        second = full_status()
        second["tip"] = "eeeeeeeeeeeeeeee"
        third = full_status()
        third["tip"] = "ffffffffffffffff"
        write_status(self.dir.name, "status-a.json", first)
        write_status(self.dir.name, "status-b.json", first)
        write_status(self.dir.name, "status-act-a.json", second)
        write_status(self.dir.name, "status-act-b.json", third)
        status, _detail = agreement(collect(self.dir.name))
        self.assertEqual(status, "DIVERGED")

    def test_stale_excluded_from_agreement(self):
        first = full_status()
        second = full_status()
        second["tip"] = "ffffffffffffffff"
        write_status(self.dir.name, "status-a.json", first)
        write_status(self.dir.name, "status-b.json", second, age=120)
        entries = collect(self.dir.name)
        status, _detail = agreement(entries)
        self.assertEqual(status, "SINGLE FRESH NODE")
        page = render(entries)
        self.assertIn("STALE", page)


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_write_once_writes_page_with_refresh(self):
        write_status(self.dir.name, "status-a.json", full_status())
        write_status(self.dir.name, "status-b.json", full_status())
        page = write_once(self.dir.name)
        self.assertIn('<meta http-equiv="refresh" content="5">', page)
        self.assertIn("AGREEMENT: MATCHED", page)
        with open(os.path.join(self.dir.name, "explorer.html")) as handle:
            self.assertEqual(handle.read(), page)

    def test_write_once_picks_up_changes(self):
        write_status(self.dir.name, "status-a.json", full_status())
        first = write_once(self.dir.name)
        changed = full_status()
        changed["height"] = 302
        changed["tip"] = "1111111111111111"
        write_status(self.dir.name, "status-a.json", changed)
        second = write_once(self.dir.name)
        self.assertIn("302", second)
        self.assertIn("1111111111111111", second)
        self.assertNotEqual(first, second)

    def test_main_once_returns_zero(self):
        write_status(self.dir.name, "status-a.json", full_status())
        result = main(["--dir", self.dir.name, "--once"])
        self.assertEqual(result, 0)
        self.assertTrue(
            os.path.exists(os.path.join(self.dir.name, "explorer.html"))
        )


if __name__ == "__main__":
    unittest.main()
