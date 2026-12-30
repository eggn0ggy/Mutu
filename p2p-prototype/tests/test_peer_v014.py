"""Peer-drop fix tests for v014.

The v009 through v013 live runs dropped the A-B peer about 10 to
11 seconds after handshake, on both sides, with no error, no ban,
and no crash. The cause was a socket timeout, not a peer failure:
SocketTransport.connect used create_connection with a 10-second
timeout, and create_connection leaves that timeout on the connected
socket. The first idle 10-second window raised socket.timeout in
the read loop, which closed the connection. The dialing side closed
first; the listening side then saw end-of-file and closed second,
so both sides logged a peer drop in the same second. The Tor SOCKS
path already cleared the timeout the same way; the loopback path
did not. Standard demos never hit the window because software
mining relayed a block every 5 seconds. The AxeOS demo has no
software mining on the dialing side and no P2P traffic until the
first stratum block, so the idle window expired.
"""

import os
import sys
import threading
import time
import unittest

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

from tests.helpers import make_node_pair, make_systems
from mutu_p2p.node import Node
from mutu_p2p.transport import SocketTransport


def make_socket_pair(port_a, port_b):
    """Two nodes linked by loopback TCP. Returns (node_a, node_b)."""
    systems, keys = make_systems()
    transport_a = SocketTransport("127.0.0.1", port_a)
    transport_b = SocketTransport("127.0.0.1", port_b)
    node_a = Node(
        transport_a,
        node_id="node-a",
        systems=systems,
        system_id=systems[0]["address"],
        wallet_priv=keys["test-a"][0],
        wallet_pub=keys["test-a"][1],
        log=lambda msg: None,
    )
    node_b = Node(
        transport_b,
        node_id="node-b",
        systems=systems,
        system_id=systems[1]["address"],
        wallet_priv=keys["test-b"][0],
        wallet_pub=keys["test-b"][1],
        log=lambda msg: None,
    )
    node_a.start()
    node_b.start()
    return node_a, node_b


def wait_until(predicate, timeout=3.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class TestPeerV014(unittest.TestCase):
    def tearDown(self):
        pass

    def test_outbound_socket_is_blocking_after_connect(self):
        node_a, node_b = make_socket_pair(18201, 18202)
        try:
            conn = node_b.connect("127.0.0.1:18201")
            self.assertIsNotNone(conn)
            sock = node_b.transport.conns[conn]
            self.assertIsNone(sock.gettimeout())
        finally:
            node_a.stop()
            node_b.stop()

    def test_idle_peers_survive_past_ten_seconds(self):
        # The exact live symptom, at the live timescale: idle for
        # longer than the old 10-second window, with no traffic.
        node_a, node_b = make_socket_pair(18203, 18204)
        try:
            conn = node_b.connect("127.0.0.1:18203")
            self.assertIsNotNone(conn)
            self.assertTrue(
                wait_until(lambda: len(node_a.peers.peers) == 1)
            )
            time.sleep(11.0)
            self.assertEqual(len(node_a.peers.peers), 1)
            self.assertEqual(len(node_b.peers.peers), 1)
            self.assertIsNotNone(node_b.peers.by_node_id("node-a"))
        finally:
            node_a.stop()
            node_b.stop()

    def test_read_loop_survives_recv_timeout(self):
        # A socket that still carries a timeout must keep waiting
        # for traffic instead of closing the connection.
        node_a, node_b = make_socket_pair(18205, 18206)
        try:
            conn = node_b.connect("127.0.0.1:18205")
            self.assertIsNotNone(conn)
            node_b.transport.conns[conn].settimeout(0.2)
            time.sleep(0.6)
            self.assertEqual(len(node_a.peers.peers), 1)
            self.assertEqual(len(node_b.peers.peers), 1)
            node_b._send(conn, "ping", {"nonce": "v014ping"})
            self.assertTrue(
                wait_until(lambda: node_b.last_pong_nonce == "v014ping")
            )
            self.assertEqual(len(node_a.peers.peers), 1)
            self.assertEqual(len(node_b.peers.peers), 1)
        finally:
            node_a.stop()
            node_b.stop()

    def test_reconnect_after_transport_drop(self):
        # The production guarantee is that a redial eventually
        # handshakes, the way the maintain loop redials. Remote-side
        # removal timing is not asserted: a peer entry can linger
        # briefly after the local side drops, and a fast redial
        # that hits the duplicate check is retried, exactly as
        # the maintain loop does live.
        node_a, node_b = make_socket_pair(18207, 18208)
        try:
            conn = node_b.connect("127.0.0.1:18207")
            self.assertIsNotNone(conn)
            self.assertTrue(
                wait_until(lambda: len(node_b.peers.peers) == 1)
            )
            node_b.transport.disconnect(conn)
            self.assertTrue(
                wait_until(lambda: len(node_b.peers.peers) == 0)
            )
            handshaked = False
            for _attempt in range(3):
                conn2 = node_b.connect("127.0.0.1:18207")
                self.assertIsNotNone(conn2)
                # Wait for the handshake to complete, not just for
                # the peer entry to appear: the entry exists before
                # the version exchange sets the node id.
                handshaked = wait_until(
                    lambda: node_b.peers.by_node_id("node-a") is not None,
                    timeout=10.0,
                )
                if handshaked:
                    break
                node_b.transport.disconnect(conn2)
            self.assertTrue(handshaked)
        finally:
            node_a.stop()
            node_b.stop()

    def test_connected_peer_addrs(self):
        node_a, node_b = make_node_pair()
        self.assertEqual(node_a.connected_peer_addrs(), set())
        node_a.connect("local://b")
        self.assertEqual(node_a.connected_peer_addrs(), {"local://b"})
        self.assertEqual(node_b.connected_peer_addrs(), {"local://a"})

    def test_maintain_peers_redials_after_drop(self):
        from run_node import maintain_peers

        class FakeNode:
            def __init__(self):
                self.connected = set()
                self.dials = 0
                self.lock = threading.Lock()

            def connected_peer_addrs(self):
                with self.lock:
                    return set(self.connected)

            def connect(self, addr):
                with self.lock:
                    self.dials += 1
                    self.connected.add(addr)
                return "conn"

        node = FakeNode()
        stop_event = threading.Event()
        thread = threading.Thread(
            target=maintain_peers,
            args=(node, ["127.0.0.1:18001"], stop_event),
            kwargs={"interval": 0.05},
            daemon=True,
        )
        thread.start()
        try:
            self.assertTrue(wait_until(lambda: node.dials >= 1))
            with node.lock:
                node.connected.discard("127.0.0.1:18001")
            self.assertTrue(wait_until(lambda: node.dials >= 2))
        finally:
            stop_event.set()
            thread.join(timeout=2.0)

    def test_maintain_peers_empty_returns(self):
        from run_node import maintain_peers

        class FakeNode:
            def connected_peer_addrs(self):
                raise AssertionError("no peers to check")

            def connect(self, addr):
                raise AssertionError("no peers to dial")

        stop_event = threading.Event()
        maintain_peers(FakeNode(), [], stop_event, interval=0.05)


if __name__ == "__main__":
    unittest.main()
