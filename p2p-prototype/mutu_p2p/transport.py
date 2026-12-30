"""Transport interface with local and TCP loopback implementations.

A transport moves JSON envelopes between nodes. It knows nothing about
chain rules. The Tor transport plugs into this same interface later; the
local run uses loopback TCP, which stands in for onion services.

Callbacks, set by start():
  on_message(conn_id, msg_type, payload)
  on_peer_connected(conn_id, addr)
  on_peer_down(conn_id)
"""

import select
import socket
import threading
import time

from .messages import MAX_MESSAGE_BYTES, decode, encode
from .params import MAX_PARTIAL_MSG_SEC, MAX_TRANSPORT_CONNS

MAX_LINE_BYTES = MAX_MESSAGE_BYTES


def run_read_loop(sock, conn_id, on_message, disconnect,
                  max_partial_sec=MAX_PARTIAL_MSG_SEC,
                  clock=time.monotonic, poll_sec=1.0):
    """JSON-lines read loop with buffer and slow-loris bounds (v030).

    Baseline hole: the line cap checked only after a newline
    arrived, so a peer sending bytes without a newline grew the
    buffer without bound, and a partial line could sit forever.
    Bounds now: buffer over MAX_LINE_BYTES disconnects at once,
    newline or not, and a partial line older than
    max_partial_sec disconnects even while bytes keep trickling
    (deadline runs from the first partial byte, never resets on
    later bytes). Idle connections with an empty buffer stay
    open: select polls without putting a timeout on the socket,
    so long-lived quiet peers survive exactly as before.
    """
    buf = b""
    partial_since = None
    try:
        while True:
            try:
                ready, _w, _x = select.select([sock], [], [], poll_sec)
            except (OSError, ValueError):
                break
            if not ready:
                if (
                    buf
                    and partial_since is not None
                    and clock() - partial_since > max_partial_sec
                ):
                    break
                continue
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            if not buf:
                partial_since = clock()
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if len(line) > MAX_LINE_BYTES:
                    disconnect(conn_id)
                    return
                if not line.strip():
                    continue
                (decoded, _reason) = decode(line)
                if decoded is None:
                    continue
                msg_type, payload = decoded
                if on_message:
                    on_message(conn_id, msg_type, payload)
            if len(buf) > MAX_LINE_BYTES:
                break
            if buf:
                if partial_since is None:
                    partial_since = clock()
                elif clock() - partial_since > max_partial_sec:
                    break
            else:
                partial_since = None
    except OSError:
        pass
    finally:
        disconnect(conn_id)


class Transport:
    def start(self, on_message, on_peer_connected, on_peer_down):
        raise NotImplementedError

    def stop(self):
        raise NotImplementedError

    def connect(self, addr):
        """Dial addr. Returns a conn_id, or None on failure."""
        raise NotImplementedError

    def send(self, conn_id, msg_type, payload):
        """Send one message. Returns True on success."""
        raise NotImplementedError

    def disconnect(self, conn_id):
        raise NotImplementedError


class LocalHub:
    """Shared address book for in-process transports (tests and demos)."""

    def __init__(self):
        self.transports = {}

    def register(self, addr, transport):
        self.transports[addr] = transport

    def unregister(self, addr):
        self.transports.pop(addr, None)


class LocalTransport(Transport):
    """Synchronous in-process transport. No sockets, no Tor, deterministic."""

    def __init__(self, addr, hub):
        self.addr = addr
        self.hub = hub
        self.links = {}  # conn_id -> remote transport
        self.link_addr = {}  # conn_id -> remote addr
        self.on_message = None
        self.on_peer_connected = None
        self.on_peer_down = None
        self._counter = 0

    def start(self, on_message, on_peer_connected, on_peer_down):
        self.on_message = on_message
        self.on_peer_connected = on_peer_connected
        self.on_peer_down = on_peer_down
        self.hub.register(self.addr, self)

    def stop(self):
        for conn_id in list(self.links):
            self.disconnect(conn_id)
        self.hub.unregister(self.addr)

    def connect(self, addr):
        remote = self.hub.transports.get(addr)
        if remote is None or remote is self:
            return None
        self._counter += 1
        conn_id = "local:%s->%s#%d" % (self.addr, addr, self._counter)
        remote._counter += 1
        remote_conn = "local:%s->%s#%d" % (addr, self.addr, remote._counter)
        self.links[conn_id] = remote
        self.link_addr[conn_id] = addr
        remote.links[remote_conn] = self
        remote.link_addr[remote_conn] = self.addr
        if self.on_peer_connected:
            self.on_peer_connected(conn_id, addr)
        if remote.on_peer_connected:
            remote.on_peer_connected(remote_conn, self.addr)
        return conn_id

    def send(self, conn_id, msg_type, payload):
        remote = self.links.get(conn_id)
        if remote is None:
            return False
        data = encode(msg_type, payload)
        (decoded, _reason) = decode(data)
        msg_type2, payload2 = decoded
        if remote.on_message:
            remote.on_message(remote._conn_for(self), msg_type2, payload2)
        return True

    def _conn_for(self, remote_transport):
        for conn_id, transport in self.links.items():
            if transport is remote_transport:
                return conn_id
        return None

    def disconnect(self, conn_id):
        remote = self.links.pop(conn_id, None)
        self.link_addr.pop(conn_id, None)
        if remote is not None:
            for rid, transport in list(remote.links.items()):
                if transport is self:
                    remote.links.pop(rid, None)
                    remote.link_addr.pop(rid, None)
                    if remote.on_peer_down:
                        remote.on_peer_down(rid)
            if self.on_peer_down:
                self.on_peer_down(conn_id)


class SocketTransport(Transport):
    """TCP loopback transport with JSON-lines framing."""

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.server = None
        self.conns = {}  # conn_id -> socket
        self.conn_addrs = {}  # conn_id -> addr string
        self.send_locks = {}
        self.on_message = None
        self.on_peer_connected = None
        self.on_peer_down = None
        self._running = False
        self._accept_thread = None
        self._counter = 0
        self._lock = threading.Lock()

    def start(self, on_message, on_peer_connected, on_peer_down):
        self.on_message = on_message
        self.on_peer_connected = on_peer_connected
        self.on_peer_down = on_peer_down
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((self.host, self.port))
        self.server.listen(64)
        self._running = True
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    def stop(self):
        self._running = False
        for conn_id in list(self.conns):
            self.disconnect(conn_id)
        if self.server is not None:
            try:
                self.server.close()
            except OSError:
                pass
            self.server = None

    def _accept_loop(self):
        while self._running:
            try:
                sock, remote = self.server.accept()
            except OSError:
                return
            addr = "%s:%d" % (remote[0], remote[1])
            with self._lock:
                if len(self.conns) >= MAX_TRANSPORT_CONNS:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    continue
                self._counter += 1
                conn_id = "tcp:in:%d" % self._counter
                self.conns[conn_id] = sock
                self.conn_addrs[conn_id] = addr
                self.send_locks[conn_id] = threading.Lock()
            threading.Thread(target=self._read_loop, args=(conn_id, sock), daemon=True).start()
            if self.on_peer_connected:
                self.on_peer_connected(conn_id, addr)

    def connect(self, addr):
        try:
            host, port = addr.rsplit(":", 1)
            sock = socket.create_connection((host, int(port)), timeout=10)
        except (OSError, ValueError):
            return None
        # create_connection leaves the 10-second connect timeout on
        # the socket. Without this reset, the first idle 10-second
        # window in _read_loop raises socket.timeout, which used to
        # close the connection and log a peer drop on both sides.
        # The Tor SOCKS path already clears the timeout the same way.
        try:
            sock.settimeout(None)
        except OSError:
            pass
        with self._lock:
            self._counter += 1
            conn_id = "tcp:out:%d" % self._counter
            self.conns[conn_id] = sock
            self.conn_addrs[conn_id] = addr
            self.send_locks[conn_id] = threading.Lock()
        threading.Thread(target=self._read_loop, args=(conn_id, sock), daemon=True).start()
        if self.on_peer_connected:
            self.on_peer_connected(conn_id, addr)
        return conn_id

    def send(self, conn_id, msg_type, payload):
        with self._lock:
            sock = self.conns.get(conn_id)
            lock = self.send_locks.get(conn_id)
        if sock is None or lock is None:
            return False
        try:
            data = encode(msg_type, payload) + b"\n"
        except ValueError:
            return False
        with lock:
            try:
                sock.sendall(data)
            except OSError:
                self.disconnect(conn_id)
                return False
        return True

    def disconnect(self, conn_id):
        with self._lock:
            sock = self.conns.pop(conn_id, None)
            self.conn_addrs.pop(conn_id, None)
            self.send_locks.pop(conn_id, None)
        if sock is None:
            return
        # Shutdown first, then close. Close alone does not wake a
        # read loop blocked in recv on another thread, and it sends
        # no FIN while that reader holds the socket, so the peer
        # never sees end-of-file and the old peer entry lingers.
        # A lingering entry then drops a fast redial as a duplicate.
        # Shutdown wakes the local reader and sends FIN at once.
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
        if self.on_peer_down:
            self.on_peer_down(conn_id)

    def _read_loop(self, conn_id, sock):
        run_read_loop(sock, conn_id, self.on_message, self.disconnect)
