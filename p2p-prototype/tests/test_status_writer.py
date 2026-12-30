import json
import os
import tempfile
import unittest
from unittest import mock

from run_node import write_status_once


def no_sleep(_seconds):
    pass


class WriteStatusOnceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "status.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_success_first_try(self):
        ok, warned, message = write_status_once(
            self.path, {"height": 7}, False, sleep=no_sleep
        )
        self.assertTrue(ok)
        self.assertFalse(warned)
        self.assertIsNone(message)
        with open(self.path) as fh:
            self.assertEqual(json.load(fh), {"height": 7})

    def test_transient_failure_absorbed_by_retries(self):
        calls = {"n": 0}
        real_replace = os.replace

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError("locked")
            return real_replace(src, dst)

        with mock.patch("run_node.os.replace", side_effect=flaky_replace):
            ok, warned, message = write_status_once(
                self.path, {"height": 8}, False, sleep=no_sleep
            )
        self.assertTrue(ok)
        self.assertFalse(warned)
        self.assertIsNone(message)

    def test_persistent_lock_warns_once_then_resumes(self):
        with mock.patch("run_node.os.replace", side_effect=PermissionError("locked")):
            ok, warned, message = write_status_once(
                self.path, {"height": 9}, False, sleep=no_sleep
            )
            self.assertFalse(ok)
            self.assertTrue(warned)
            self.assertEqual(
                message, "status write skipped: file locked; retrying silently"
            )
            ok, warned, message = write_status_once(
                self.path, {"height": 10}, True, sleep=no_sleep
            )
            self.assertFalse(ok)
            self.assertTrue(warned)
            self.assertIsNone(message)
        ok, warned, message = write_status_once(
            self.path, {"height": 11}, True, sleep=no_sleep
        )
        self.assertTrue(ok)
        self.assertFalse(warned)
        self.assertEqual(message, "status write resumed")


if __name__ == "__main__":
    unittest.main()
