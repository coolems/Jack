"""Minimal synchronous WebSocket (RFC 6455) client - standard library only.

Used by the frozen updater to talk to the same /ws/client endpoint the client uses.
Supports: TCP + TLS (caller supplies the ssl.SSLContext), HTTP Upgrade handshake,
masked text frames (7/16/64-bit lengths), continuation reassembly, ping -> pong,
close. No extensions (permessage-deflate is not offered), no asyncio, no threads.
"""

import base64
import hashlib
import os
import socket
import struct

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_FRAME = 64 * 1024 * 1024   # generous ceiling for one update frame


class WebSocketError(Exception):
    """Handshake or protocol failure."""


class WebSocket:
    """Blocking text WebSocket client: connect(), send_text(), recv_text(), close()."""

    def __init__(self, host: str, port: int, path: str = "/ws/client",
                 ssl_context=None, timeout: float = 15.0, pin: str = ""):
        self.host = host
        self.port = int(port)
        self.path = path or "/"
        self.ssl_context = ssl_context
        self.timeout = timeout
        self.pin = pin
        self.sock = None
        self._buf = b""

    # ----- connect -------------------------------------------------------------

    def connect(self) -> "WebSocket":
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.ssl_context is not None:
            raw = self.ssl_context.wrap_socket(raw, server_hostname=self.host)
            if self.pin:
                self._check_pin(raw)
        raw.settimeout(self.timeout)
        self.sock = raw

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = f"[{self.host}]" if ":" in self.host else self.host
        request = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {host_hdr}:{self.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(request.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketError("connection closed during the WebSocket handshake")
            buf += chunk
            if len(buf) > 65536:
                raise WebSocketError("WebSocket handshake response too large")
        head, _, rest = buf.partition(b"\r\n\r\n")
        self._buf = rest
        lines = head.decode("latin-1").split("\r\n")
        if not lines or " 101 " not in (lines[0] + " "):
            status = lines[0] if lines else "empty response"
            raise WebSocketError(f"WebSocket handshake rejected: {status}")
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                name, _, value = line.partition(":")
                headers[name.strip().lower()] = value.strip()
        expect = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if headers.get("sec-websocket-accept") != expect:
            raise WebSocketError("WebSocket handshake: bad Sec-WebSocket-Accept")
        return self

    def _check_pin(self, sock) -> None:
        """Fail closed when the peer certificate fingerprint differs from *pin*."""
        der = sock.getpeercert(binary_form=True)
        if not der:
            raise WebSocketError("TLS pin check: peer presented no certificate")
        got = "sha256/" + base64.b64encode(hashlib.sha256(der).digest()).decode()
        if got != self.pin:
            raise WebSocketError(f"TLS certificate pin mismatch: got {got[:24]}...")

    # ----- reading -------------------------------------------------------------

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("connection closed")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def _read_frame(self) -> tuple:
        b1, b2 = self._read_exact(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        if length > _MAX_FRAME:
            raise WebSocketError(f"frame too large ({length} bytes)")
        mask = self._read_exact(4) if masked else None
        payload = self._read_exact(length) if length else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    def recv_text(self):
        """Next text message, or None when the peer closed the connection."""
        fragments = []
        while True:
            try:
                fin, opcode, payload = self._read_frame()
            except ConnectionError:
                return None
            if opcode == 0x9:              # ping -> pong with the same payload
                try:
                    self._send_frame(0xA, payload)
                except OSError:
                    return None
                continue
            if opcode == 0xA:              # pong
                continue
            if opcode == 0x8:              # close
                try:
                    self._send_frame(0x8, payload[:2])
                except OSError:
                    pass
                return None
            if opcode in (0x1, 0x2):
                fragments = [payload]
            elif opcode == 0x0 and fragments:
                fragments.append(payload)
            else:
                raise WebSocketError(f"unexpected frame opcode 0x{opcode:x}")
            if fin:
                data = b"".join(fragments)
                return data.decode("utf-8", errors="replace")

    # ----- writing -------------------------------------------------------------

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def close(self) -> None:
        try:
            if self.sock is not None:
                self._send_frame(0x8, b"\x03\xe8")   # 1000 normal closure
        except OSError:
            pass
        try:
            if self.sock is not None:
                self.sock.close()
        finally:
            self.sock = None
