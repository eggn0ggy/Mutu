import unittest

from mutu_p2p.messages import MSG_TYPES, decode, encode


class TestMessages(unittest.TestCase):
    def test_round_trip_all_types(self):
        for msg_type in sorted(MSG_TYPES):
            payload = {"key": "value", "n": 3}
            decoded, reason = decode(encode(msg_type, payload))
            self.assertEqual(reason, "")
            self.assertEqual(decoded, (msg_type, payload))

    def test_encode_unknown_type_rejected(self):
        with self.assertRaises(ValueError):
            encode("nope", {})

    def test_decode_bad_json_rejected(self):
        decoded, reason = decode(b"{not json")
        self.assertIsNone(decoded)
        self.assertTrue(reason)

    def test_decode_unknown_type_rejected(self):
        decoded, reason = decode(b'{"type": "nope", "payload": {}}')
        self.assertIsNone(decoded)
        self.assertTrue(reason)

    def test_decode_non_object_payload_rejected(self):
        decoded, reason = decode(b'{"type": "ping", "payload": [1]}')
        self.assertIsNone(decoded)
        self.assertTrue(reason)


if __name__ == "__main__":
    unittest.main()
