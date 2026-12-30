import argparse
import os
import socket
import tempfile
import threading
import unittest
from unittest import mock

import run_node
from mutu_p2p.tor import (
    TorControl,
    TorTransport,
    TorUnavailable,
    parse_onion_addr,
    socks5_connect,
    split_host_port,
)


class FakeSocket:
    """Scripted socket: recv serves queued bytes, sendall records bytes."""

    def __init__(self, recv_chunks):
        self._recv = [bytes(c) for c in recv_chunks]
        self.sent = b""
        self.closed = False

    def recv(self, count):
        if not self._recv:
            return b""
        chunk = self._recv[0]
        if len(chunk) <= count:
            self._recv.pop(0)
            return chunk
        self._recv[0] = chunk[count:]
        return chunk[:count]

    def sendall(self, data):
        self.sent += data

    def close(self):
        self.closed = True

    def settimeout(self, _timeout):
        pass


def control_replies(service_id, private_key=None):
    lines = [b"250 OK\r\n"]
    reply = b"250-ServiceID=" + service_id.encode("ascii") + b"\r\n"
    if private_key is not None:
        reply += b"250-PrivateKey=" + private_key.encode("ascii") + b"\r\n"
    reply += b"250 OK\r\n"
    return [lines[0], reply]


class SocksTests(unittest.TestCase):
    def test_handshake_bytes_and_domain_connect(self):
        fake = FakeSocket(
            [b"\x05\x00", b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50"]
        )
        out = socks5_connect(
            "127.0.0.1",
            9050,
            "abcdefghijklmnop.onion",
            18001,
            tcp_connect=lambda addr, timeout: fake,
        )
        self.assertIs(out, fake)
        host = b"abcdefghijklmnop.onion"
        expected = (
            b"\x05\x01\x00"
            + b"\x05\x01\x00\x03"
            + bytes([len(host)])
            + host
            + (18001).to_bytes(2, "big")
        )
        self.assertEqual(fake.sent, expected)

    def test_greeting_rejected(self):
        fake = FakeSocket([b"\x05\xff"])
        with self.assertRaises(OSError):
            socks5_connect(
                "127.0.0.1",
                9050,
                "abcdefghijklmnop.onion",
                18001,
                tcp_connect=lambda addr, timeout: fake,
            )

    def test_connect_failure_code(self):
        fake = FakeSocket(
            [b"\x05\x00", b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00"]
        )
        with self.assertRaises(OSError):
            socks5_connect(
                "127.0.0.1",
                9050,
                "abcdefghijklmnop.onion",
                18001,
                tcp_connect=lambda addr, timeout: fake,
            )

    def test_domain_reply_parsing(self):
        fake = FakeSocket([b"\x05\x00", b"\x05\x00\x00\x03\x03abc\x00\x50"])
        out = socks5_connect(
            "127.0.0.1",
            9050,
            "abcdefghijklmnop.onion",
            18001,
            tcp_connect=lambda addr, timeout: fake,
        )
        self.assertIs(out, fake)

    def test_parse_onion_addr(self):
        self.assertEqual(
            parse_onion_addr("abcdefghijklmnop.onion:18001"),
            ("abcdefghijklmnop.onion", 18001),
        )
        self.assertIsNone(parse_onion_addr("127.0.0.1:18001"))
        self.assertIsNone(parse_onion_addr("example.com:80"))
        self.assertIsNone(parse_onion_addr("abcdefghijklmnop.onion"))
        self.assertIsNone(parse_onion_addr("abcdefghijklmnop.onion:notaport"))
        self.assertIsNone(parse_onion_addr(".onion:18001"))
        self.assertIsNone(parse_onion_addr("abcdefghijklmnop.onion:0"))

    def test_split_host_port(self):
        self.assertEqual(split_host_port("127.0.0.1:9050", 9050), ("127.0.0.1", 9050))
        self.assertEqual(split_host_port("127.0.0.1", 9050), ("127.0.0.1", 9050))
        with self.assertRaises(ValueError):
            split_host_port("127.0.0.1:notaport", 9050)


class ControlTests(unittest.TestCase):
    def test_authenticate_no_auth(self):
        fake = FakeSocket([b"250 OK\r\n"])
        control = TorControl(fake)
        control.authenticate(None)
        self.assertEqual(fake.sent, b"AUTHENTICATE\r\n")

    def test_authenticate_cookie(self):
        fake = FakeSocket([b"250 OK\r\n"])
        control = TorControl(fake)
        control.authenticate(b"\x01\x02\xab")
        self.assertEqual(fake.sent, b"AUTHENTICATE 0102ab\r\n")

    def test_add_onion_new(self):
        fake = FakeSocket(
            control_replies("testservicea", "ED25519-V3:storedblob")
        )
        control = TorControl(fake)
        control.authenticate(None)
        service_id, private_key = control.add_onion(
            None, 18001, "127.0.0.1", 18001
        )
        self.assertEqual(service_id, "testservicea")
        self.assertEqual(private_key, "ED25519-V3:storedblob")
        self.assertIn(b"ADD_ONION NEW:ED25519-V3 Port=18001,127.0.0.1:18001", fake.sent)

    def test_add_onion_existing(self):
        fake = FakeSocket(control_replies("testservicea"))
        control = TorControl(fake)
        control.authenticate(None)
        service_id, private_key = control.add_onion(
            "ED25519-V3:storedblob", 18001, "127.0.0.1", 18001
        )
        self.assertEqual(service_id, "testservicea")
        self.assertIsNone(private_key)
        self.assertIn(b"ADD_ONION ED25519-V3:storedblob", fake.sent)

    def test_add_onion_error(self):
        fake = FakeSocket([b"250 OK\r\n", b"510 Bad onion key\r\n"])
        control = TorControl(fake)
        control.authenticate(None)
        with self.assertRaises(TorUnavailable):
            control.add_onion(None, 18001, "127.0.0.1", 18001)

    def test_del_onion_sends_without_reply(self):
        fake = FakeSocket([])
        control = TorControl(fake)
        control.del_onion("testservicea")
        self.assertEqual(fake.sent, b"DEL_ONION testservicea\r\n")


class TorTransportTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.transports = []

    def tearDown(self):
        for transport in self.transports:
            try:
                transport.stop()
            except OSError:
                pass
        self.dir.cleanup()

    def _make_transport(self, key_name, service_id, private_key, service_port,
                        socks_dial=None):
        key_file = os.path.join(self.dir.name, key_name)
        fake = FakeSocket(control_replies(service_id, private_key))
        transport = TorTransport(
            host="127.0.0.1",
            port=0,
            key_file=key_file,
            service_port=service_port,
            control_connect=lambda addr, timeout: fake,
            tcp_connect=lambda addr, timeout: FakeSocket([]),
            socks_dial=socks_dial,
        )
        transport._control_fake = fake
        self.transports.append(transport)
        return transport, key_file, fake

    def test_start_persists_new_key_and_reports_address(self):
        transport, key_file, fake = self._make_transport(
            "key-a.txt", "testservicea", "ED25519-V3:blob-a", 18001
        )
        transport.start(lambda *a: None, lambda *a: None, lambda *a: None)
        self.assertEqual(transport.onion_address, "testservicea.onion:18001")
        with open(key_file) as fh:
            self.assertEqual(fh.read().strip(), "ED25519-V3:blob-a")
        transport.stop()
        self.assertIn(b"DEL_ONION testservicea\r\n", fake.sent)
        self.assertIsNone(transport.onion_address)

    def test_start_reuses_stored_key(self):
        key_file = os.path.join(self.dir.name, "key-b.txt")
        with open(key_file, "w") as fh:
            fh.write("ED25519-V3:keptblob\n")
        fake = FakeSocket(control_replies("testserviceb"))
        transport = TorTransport(
            host="127.0.0.1",
            port=0,
            key_file=key_file,
            service_port=18002,
            control_connect=lambda addr, timeout: fake,
            tcp_connect=lambda addr, timeout: FakeSocket([]),
        )
        self.transports.append(transport)
        transport.start(lambda *a: None, lambda *a: None, lambda *a: None)
        self.assertEqual(transport.onion_address, "testserviceb.onion:18002")
        self.assertIn(b"ADD_ONION ED25519-V3:keptblob", fake.sent)
        with open(key_file) as fh:
            self.assertEqual(fh.read().strip(), "ED25519-V3:keptblob")

    def test_start_fails_without_control(self):
        transport = TorTransport(
            host="127.0.0.1",
            port=0,
            key_file=os.path.join(self.dir.name, "key-c.txt"),
            service_port=18001,
            control_connect=mock.Mock(side_effect=OSError("refused")),
            tcp_connect=lambda addr, timeout: FakeSocket([]),
        )
        self.transports.append(transport)
        with self.assertRaises(TorUnavailable):
            transport.start(lambda *a: None, lambda *a: None, lambda *a: None)
        self.assertIsNone(transport.server)
        self.assertIsNone(transport.onion_address)

    def test_start_fails_without_socks(self):
        transport = TorTransport(
            host="127.0.0.1",
            port=0,
            key_file=os.path.join(self.dir.name, "key-d.txt"),
            service_port=18001,
            control_connect=lambda addr, timeout: FakeSocket([]),
            tcp_connect=mock.Mock(side_effect=OSError("refused")),
        )
        self.transports.append(transport)
        with self.assertRaises(TorUnavailable):
            transport.start(lambda *a: None, lambda *a: None, lambda *a: None)
        self.assertIsNone(transport.server)

    def test_connect_refuses_non_onion(self):
        dial = mock.Mock()
        transport, _key, _fake = self._make_transport(
            "key-e.txt", "testservicee", "ED25519-V3:blob-e", 18001,
            socks_dial=dial,
        )
        transport.start(lambda *a: None, lambda *a: None, lambda *a: None)
        self.assertIsNone(transport.connect("127.0.0.1:18001"))
        self.assertIsNone(transport.connect("example.com:80"))
        dial.assert_not_called()

    def test_connect_failure_returns_none(self):
        def failing_dial(*args):
            raise OSError("circuit failed")

        transport, _key, _fake = self._make_transport(
            "key-f.txt", "testservicef", "ED25519-V3:blob-f", 18001,
            socks_dial=failing_dial,
        )
        transport.start(lambda *a: None, lambda *a: None, lambda *a: None)
        self.assertIsNone(transport.connect("testservicea.onion:18001"))

    def test_message_exchange_over_dial_direct(self):
        transport_a, _ka, _fa = self._make_transport(
            "key-g.txt", "testservicea", "ED25519-V3:blob-g", 18001
        )
        received = []
        got_message = threading.Event()

        def on_message_a(conn_id, msg_type, payload):
            received.append((msg_type, payload))
            got_message.set()

        transport_a.start(on_message_a, lambda *a: None, lambda *a: None)
        a_port = transport_a.server.getsockname()[1]

        def dial_direct(socks_host, socks_port, onion_host, onion_port):
            return socket.create_connection(("127.0.0.1", a_port), timeout=10)

        transport_b, _kb, _fb = self._make_transport(
            "key-h.txt", "testserviceb", "ED25519-V3:blob-h", 18002,
            socks_dial=dial_direct,
        )
        transport_b.start(lambda *a: None, lambda *a: None, lambda *a: None)
        conn = transport_b.connect(transport_a.onion_address)
        self.assertIsNotNone(conn)
        self.assertTrue(transport_b.send(conn, "ping", {"nonce": "abc"}))
        self.assertTrue(got_message.wait(5.0))
        self.assertEqual(received, [("ping", {"nonce": "abc"})])
        transport_b.disconnect(conn)
        self.assertFalse(transport_b.send(conn, "ping", {"nonce": "abc"}))


class BuildTransportTests(unittest.TestCase):
    def _args(self, tor):
        return argparse.Namespace(
            tor=tor,
            tor_socks="127.0.0.1:9050",
            tor_control="127.0.0.1:9051",
            tor_cookie_file=None,
            onion_key_file="onion-key.txt",
            host="127.0.0.1",
            port=18001,
        )

    def test_loopback_default(self):
        from mutu_p2p.transport import SocketTransport

        transport = run_node.build_transport(self._args(False))
        self.assertIsInstance(transport, SocketTransport)

    def test_tor_failure_never_falls_back(self):
        args = self._args(True)
        with mock.patch(
            "run_node.TorTransport", side_effect=TorUnavailable("no tor")
        ):
            with self.assertRaises(TorUnavailable):
                run_node.build_transport(args)

    def test_bad_tor_flag_value(self):
        args = self._args(True)
        args.tor_socks = "127.0.0.1:notaport"
        with self.assertRaises(TorUnavailable):
            run_node.build_transport(args)


if __name__ == "__main__":
    unittest.main()
