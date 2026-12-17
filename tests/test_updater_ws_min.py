"""Phase 3 - stdlib WebSocket client of the frozen updater (CLIENT/client_updater/ws_min.py).

Interoperates with a real websockets server in a background thread: handshake, short /
16-bit / 64-bit frame lengths, fragmented messages, ping -> pong, close.
"""
import asyncio
import threading
import unittest

from _client_imports import client_import_root

try:
    import websockets
except Exception:  # pragma: no cover
    websockets = None


class _EchoServer(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.port = None
        self.ready = threading.Event()
        self.loop = None
        self._stop = None

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main())

    async def _main(self):
        self._stop = asyncio.Event()

        async def handler(ws):
            async for msg in ws:
                if msg == "frag":
                    await ws.send(["hel", "lo ", "world"])
                elif msg == "ping-me":
                    pong = await ws.ping()
                    await pong
                    await ws.send("ponged")
                elif msg == "close-me":
                    await ws.close()
                    return
                else:
                    await ws.send(msg)

        async with websockets.serve(handler, "127.0.0.1", 0, max_size=None) as server:
            self.port = server.sockets[0].getsockname()[1]
            self.ready.set()
            await self._stop.wait()

    def stop(self):
        if self.loop is not None and self._stop is not None:
            self.loop.call_soon_threadsafe(self._stop.set)


@unittest.skipIf(websockets is None, "websockets package not installed")
class WsMinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _EchoServer()
        cls.server.start()
        cls.ready = cls.server.ready.wait(10)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        from client_updater.ws_min import WebSocket, WebSocketError
        self.WebSocket = WebSocket
        self.WebSocketError = WebSocketError
        self.ws = WebSocket("127.0.0.1", self.server.port, "/ws/client", ssl_context=None, timeout=10)
        self.ws.connect()

    def tearDown(self):
        try:
            self.ws.close()
        except Exception:
            pass
        self._scope.__exit__(None, None, None)

    def test_roundtrip_short_message(self):
        self.ws.send_text("hello")
        self.assertEqual(self.ws.recv_text(), "hello")

    def test_roundtrip_16bit_length(self):
        msg = "x" * 1000
        self.ws.send_text(msg)
        self.assertEqual(self.ws.recv_text(), msg)

    def test_roundtrip_64bit_length(self):
        msg = "y" * 70000
        self.ws.send_text(msg)
        self.assertEqual(self.ws.recv_text(), msg)

    def test_unicode_text(self):
        msg = "héllo wörld ✓"
        self.ws.send_text(msg)
        self.assertEqual(self.ws.recv_text(), msg)

    def test_fragmented_message_is_reassembled(self):
        self.ws.send_text("frag")
        self.assertEqual(self.ws.recv_text(), "hello world")

    def test_ping_is_answered_while_waiting(self):
        self.ws.send_text("ping-me")
        self.assertEqual(self.ws.recv_text(), "ponged")

    def test_server_close_returns_none(self):
        self.ws.send_text("close-me")
        self.assertIsNone(self.ws.recv_text())

    def test_handshake_rejection_raises(self):
        # A plain TCP port that is not a WebSocket server: the handshake must fail cleanly.
        import socket
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            ws = self.WebSocket("127.0.0.1", port, "/ws/client", ssl_context=None, timeout=2)
            ws.timeout = 1
            with self.assertRaises((self.WebSocketError, ConnectionError, OSError, TimeoutError)):
                ws.connect()
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
