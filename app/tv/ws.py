"""Minimal WebSocket client, with only the standard library."""
import base64, json, os, socket, ssl, struct, threading, time

from i18n import tr


def keepalive(sock: socket.socket) -> None:
    """Notices a peer or network that went down in about 10 s, instead of 15 min."""
    try:
        for level, option, value in ((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1), (socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 4), (socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 2),
                                     (socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3), (socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 10000)):
            sock.setsockopt(level, option, value)
    except (OSError, AttributeError): pass


class WS:
    def __init__(self, host: str, port: int, path: str = "/", secure: bool = False):
        raw = socket.create_connection((host, port), timeout=10)
        if secure:                                   # TVs have a self-signed certificate
            c = ssl.create_default_context(); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE
            try: raw = c.wrap_socket(raw)
            except BaseException: raw.close(); raise
        self.s = raw; self.wlock = threading.Lock(); self.last = time.time()
        try: self._handshake(host, port, path)
        except BaseException: self.kill(); raise

    def _handshake(self, host, port, path):
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while not buf.endswith(b"\r\n\r\n"):         # byte by byte: whatever comes next is already a frame
            if len(buf) > 16384: raise OSError(tr("WS handshake failed"))
            buf += self._rd(1)
        if b" 101 " not in buf.split(b"\r\n")[0]: raise OSError(tr("WS handshake failed"))

    def send(self, obj) -> None: self.send_text(json.dumps(obj))

    def _frame(self, op, d):
        mask = os.urandom(4); n = len(d)
        h = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n))
        with self.wlock: self.s.sendall(h + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(d)))

    def send_text(self, text: str) -> None: self._frame(1, text.encode())

    def kill(self) -> None:
        """Really closes: close alone does not end the connection while another thread is in recv."""
        try: self.s.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        try: self.s.close()
        except OSError: pass

    def _rd(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c: raise OSError(tr("connection closed"))
            b += c
        return b

    def recv(self):
        """The next message, decoded from JSON."""
        while True:
            b0, b1 = self._rd(2); n = b1 & 0x7F
            if n == 126: n = struct.unpack(">H", self._rd(2))[0]
            elif n == 127: n = struct.unpack(">Q", self._rd(8))[0]
            d = self._rd(n); self.last = time.time()
            if b0 & 0xF == 1: return json.loads(d)
            if b0 & 0xF == 9: self._frame(10, d[:125])      # without the pong the TV closes the connection
            if b0 & 0xF == 8: raise OSError(tr("the TV closed the connection"))
