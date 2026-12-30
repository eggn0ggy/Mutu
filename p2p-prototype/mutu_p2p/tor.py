"""Tor transport: onion services over a local Tor daemon.

TorTransport plugs into the same Transport interface as SocketTransport.
Outbound dials go through SOCKS5 to a local Tor (default 127.0.0.1:9050,
overridable for Tor Browser on 9150). Peers are addressed by .onion
hostname plus service port. Inbound traffic arrives through an onion
service created over the Tor control port with ADD_ONION. The onion
private key persists to a file, so the onion address survives restarts.

Tor only, no clearnet fallback. A non-.onion peer address is refused.
A missing or unusable Tor fails start with TorUnavailable. Nothing
falls back to loopback.

Control-port auth: cookie auth when a cookie file exists, otherwise
no auth (bare AUTHENTICATE). The control connection stays open for
the node lifetime; stop sends DEL_ONION and closes it.

Inbound peers arrive at the local listener as loopback connections,
so an inbound peer address reads as 127.0.0.1 with an ephemeral port.
Tor does not disclose the remote onion address to the service. Outbound
dials carry the real onion address. Gossip of inbound loopback
addresses is harmless: a Tor dial to a non-.onion address is refused.
"""

import os
import socket
import threading

from .messages import decode, encode
from .params import MAX_TRANSPORT_CONNS
from .transport import Transport, run_read_loop

DEFAULT_SOCKS_HOST = "127.0.0.1"
DEFAULT_SOCKS_PORT = 9050
DEFAULT_CONTROL_HOST = "127.0.0.1"
DEFAULT_CONTROL_PORT = 9051
DEFAULT_KEY_FILE = "onion-key.txt"

_SOCKS_TIMEOUT = 30.0
_CONTROL_TIMEOUT = 10.0


class TorUnavailable(Exception):
    """Local Tor is missing, unreachable, or rejected a request."""


def parse_onion_addr(addr):
    """Split an onion peer address into (host, port), or None.

    Valid form: <56-char>.onion:<port>. Anything else returns None,
    including loopback and clearnet addresses.
    """
    if not isinstance(addr, str):
        return None
    try:
        host, port = addr.rsplit(":", 1)
        port = int(port)
    except ValueError:
        return None
    if not host.endswith(".onion") or not host[: -len(".onion")]:
        return None
    if port < 1 or port > 65535:
        return None
    return host, port


def split_host_port(value, default_port):
    """Split a host:port flag value. Returns (host, port)."""
    if ":" in value:
        host, port = value.rsplit(":", 1)
        return host, int(port)
    return value, default_port


def _read_exact(sock, count):
    """Read exactly count bytes, or raise OSError on EOF."""
    buf = b""
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise OSError("connection closed during read")
        buf += chunk
    return buf


def socks5_connect(socks_host, socks_port, onion_host, onion_port, tcp_connect=None):
    """Open a stream to an onion service through SOCKS5.

    Returns a connected socket ready for JSON-lines framing. Raises
    OSError on any handshake failure. The onion hostname is sent to
    Tor unresolved (ATYP domain); Tor resolves it.
    """
    if tcp_connect is None:
        tcp_connect = socket.create_connection
    host_bytes = onion_host.encode("ascii")
    if len(host_bytes) > 255:
        raise ValueError("onion hostname too long")
    sock = tcp_connect((socks_host, socks_port), timeout=_SOCKS_TIMEOUT)
    try:
        sock.sendall(b"\x05\x01\x00")
        greeting = _read_exact(sock, 2)
        if greeting != b"\x05\x00":
            raise OSError("SOCKS5 greeting rejected: %r" % (greeting,))
        request = (
            b"\x05\x01\x00\x03"
            + bytes([len(host_bytes)])
            + host_bytes
            + onion_port.to_bytes(2, "big")
        )
        sock.sendall(request)
        head = _read_exact(sock, 4)
        if head[0] != 0x05:
            raise OSError("bad SOCKS5 version in reply: %r" % (head,))
        if head[1] != 0x00:
            raise OSError("SOCKS5 connect failed, reply code %d" % head[1])
        atyp = head[3]
        if atyp == 0x01:
            _read_exact(sock, 4 + 2)
        elif atyp == 0x03:
            size = _read_exact(sock, 1)[0]
            _read_exact(sock, size + 2)
        elif atyp == 0x04:
            _read_exact(sock, 16 + 2)
        else:
            raise OSError("unknown SOCKS5 address type %d" % atyp)
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise
    try:
        sock.settimeout(None)
    except OSError:
        pass
    return sock


class TorControl:
    """Minimal Tor control-port client: AUTHENTICATE, ADD_ONION, DEL_ONION."""

    def __init__(self, sock):
        self.sock = sock
        self._buf = b""

    def _readline(self):
        while b"\n" not in self._buf:
            if len(self._buf) > 65536:
                raise TorUnavailable("control reply over size cap")
            chunk = self.sock.recv(4096)
            if not chunk:
                raise TorUnavailable("control connection closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return line.rstrip(b"\r").decode("ascii", "replace")

    def _read_reply(self):
        lines = []
        while True:
            line = self._readline()
            if line.startswith("250 "):
                lines.append(line[4:])
                return lines
            if line == "250":
                return lines
            if line.startswith("250-"):
                lines.append(line[4:])
                continue
            raise TorUnavailable("control error: %s" % line)

    def _command(self, text):
        self.sock.sendall(text.encode("ascii") + b"\r\n")
        return self._read_reply()

    def authenticate(self, cookie_bytes=None):
        if cookie_bytes is None:
            self._command("AUTHENTICATE")
        else:
            self._command("AUTHENTICATE %s" % cookie_bytes.hex())

    def add_onion(self, key_blob, vport, target_host, target_port):
        """Create the onion service. Returns (service_id, private_key).

        key_blob None creates a fresh key; the returned private key is
        the full ED25519-V3 blob to persist. A stored blob reuses the
        same onion address; the returned private key is then None.
        """
        if key_blob is None:
            key_part = "NEW:ED25519-V3"
        else:
            key_part = key_blob
        lines = self._command(
            "ADD_ONION %s Port=%d,%s:%d" % (key_part, vport, target_host, target_port)
        )
        service_id = None
        private_key = None
        for line in lines:
            if line.startswith("ServiceID="):
                service_id = line[len("ServiceID="):]
            elif line.startswith("PrivateKey="):
                private_key = line[len("PrivateKey="):]
        if service_id is None:
            raise TorUnavailable("ADD_ONION reply without ServiceID")
        return service_id, private_key

    def del_onion(self, service_id):
        """Best-effort removal. No reply is read."""
        try:
            self.sock.sendall(("DEL_ONION %s\r\n" % service_id).encode("ascii"))
        except OSError:
            pass

    def close(self):
        try:
            self.sock.sendall(b"QUIT\r\n")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def _read_key_file(path):
    try:
        with open(path, "r") as fh:
            blob = fh.read().strip()
        return blob or None
    except OSError:
        return None


def _write_key_file(path, blob):
    with open(path, "w") as fh:
        fh.write(blob + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class TorTransport(Transport):
    """Onion-service transport over a local Tor daemon."""

    def __init__(
        self,
        host="127.0.0.1",
        port=18001,
        socks_host=DEFAULT_SOCKS_HOST,
        socks_port=DEFAULT_SOCKS_PORT,
        control_host=DEFAULT_CONTROL_HOST,
        control_port=DEFAULT_CONTROL_PORT,
        cookie_file=None,
        key_file=DEFAULT_KEY_FILE,
        service_port=None,
        control_connect=None,
        tcp_connect=None,
        socks_dial=None,
    ):
        self.host = host
        self.port = port
        self.socks_host = socks_host
        self.socks_port = socks_port
        self.control_host = control_host
        self.control_port = control_port
        self.cookie_file = cookie_file
        self.key_file = key_file
        self.service_port = service_port if service_port is not None else port
        self._control_connect = control_connect or socket.create_connection
        self._tcp_connect = tcp_connect or socket.create_connection
        self._socks_dial = socks_dial or self._default_socks_dial
        self.server = None
        self.conns = {}
        self.conn_addrs = {}
        self.send_locks = {}
        self.on_message = None
        self.on_peer_connected = None
        self.on_peer_down = None
        self._running = False
        self._accept_thread = None
        self._counter = 0
        self._lock = threading.Lock()
        self._control = None
        self._service_id = None
        self.onion_address = None

    def _default_socks_dial(self, socks_host, socks_port, onion_host, onion_port):
        return socks5_connect(socks_host, socks_port, onion_host, onion_port)

    def _check_socks(self):
        try:
            probe = self._tcp_connect(
                (self.socks_host, self.socks_port), timeout=_CONTROL_TIMEOUT
            )
        except OSError as exc:
            raise TorUnavailable(
                "SOCKS port %s:%d unreachable: %s"
                % (self.socks_host, self.socks_port, exc)
            )
        try:
            probe.close()
        except OSError:
            pass

    def _start_control(self):
        try:
            sock = self._control_connect(
                (self.control_host, self.control_port), timeout=_CONTROL_TIMEOUT
            )
        except OSError as exc:
            raise TorUnavailable(
                "control port %s:%d unreachable: %s"
                % (self.control_host, self.control_port, exc)
            )
        control = TorControl(sock)
        try:
            cookie_bytes = None
            if self.cookie_file is not None:
                try:
                    with open(self.cookie_file, "rb") as fh:
                        cookie_bytes = fh.read()
                except OSError:
                    cookie_bytes = None
            control.authenticate(cookie_bytes)
            blob = _read_key_file(self.key_file)
            service_id, private_key = control.add_onion(
                blob, self.service_port, self.host, self.port
            )
            if private_key is not None:
                try:
                    _write_key_file(self.key_file, private_key)
                except OSError as exc:
                    raise TorUnavailable(
                        "cannot write onion key file %s: %s" % (self.key_file, exc)
                    )
        except TorUnavailable:
            try:
                control.close()
            except OSError:
                pass
            raise
        self._control = control
        self._service_id = service_id
        self.onion_address = "%s.onion:%d" % (service_id, self.service_port)

    def _cleanup_start(self):
        if self.server is not None:
            try:
                self.server.close()
            except OSError:
                pass
            self.server = None
        if self._control is not None:
            try:
                self._control.close()
            except OSError:
                pass
            self._control = None
        self._service_id = None
        self.onion_address = None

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
        try:
            self._check_socks()
            self._start_control()
        except TorUnavailable:
            self._running = False
            self._cleanup_start()
            raise

    def stop(self):
        self._running = False
        for conn_id in list(self.conns):
            self.disconnect(conn_id)
        if self._control is not None and self._service_id is not None:
            self._control.del_onion(self._service_id)
        if self._control is not None:
            try:
                self._control.close()
            except OSError:
                pass
            self._control = None
        self._service_id = None
        self.onion_address = None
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
                conn_id = "tor:in:%d" % self._counter
                self.conns[conn_id] = sock
                self.conn_addrs[conn_id] = addr
                self.send_locks[conn_id] = threading.Lock()
            threading.Thread(target=self._read_loop, args=(conn_id, sock), daemon=True).start()
            if self.on_peer_connected:
                self.on_peer_connected(conn_id, addr)

    def connect(self, addr):
        parsed = parse_onion_addr(addr)
        if parsed is None:
            return None
        onion_host, onion_port = parsed
        try:
            sock = self._socks_dial(
                self.socks_host, self.socks_port, onion_host, onion_port
            )
        except (OSError, ValueError):
            return None
        with self._lock:
            self._counter += 1
            conn_id = "tor:out:%d" % self._counter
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
        # Shutdown first, then close: close alone does not wake a
        # read loop blocked in recv on another thread, and it sends
        # no FIN while that reader holds the socket, so the peer
        # never sees end-of-file and the old peer entry lingers.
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
