"""One in-process websocket connection to the FastAPI app (bridge-backed).

The JS WebSocket shim drives it:
    session.send_text(text)  queues a client frame ("websocket.receive")
    session.close(code)      queues "websocket.disconnect"

Server frames leave through on_open / on_message / on_close callbacks, called on the
ASGI loop thread (the bridge turns them into pushed JS events).
"""

import asyncio
import logging
from urllib.parse import urlsplit

logger = logging.getLogger("COOLEMS.Shell")

ORIGIN_HOST = "coolems.local"
# Host header of the synthesized scope - loopback literal, same rule as shell/app_host.py:
# app.auth.authenticate_websocket() picks the setup-mode close code from it (4001 local /
# 4003 remote), and "coolems.local" was reported as a remote caller.
LOCAL_HOST = "127.0.0.1"


class WsSession:
    def __init__(self, host, path_and_query: str, headers: dict | None = None):
        self.host = host
        self.path_and_query = path_and_query
        self.headers = headers or {}
        self.on_open = None
        self.on_message = None
        self.on_close = None
        self._inbox = None
        self._loop = None
        self._closed = False
        self._close_sent = False
        self._connect_sent = False
        self._closed_from_app = False

    # ------------------------------------------------------------------ loop side

    async def run(self):
        """ASGI handler task - runs on the host loop."""
        self._loop = asyncio.get_running_loop()
        self._inbox = asyncio.Queue()
        parts = urlsplit(self.path_and_query)
        raw_headers = []
        for k, v in self.headers.items():
            raw_headers.append((str(k).lower().encode("latin-1"), str(v).encode("latin-1")))
        if not any(k == b"host" for k, _ in raw_headers):
            raw_headers.append((b"host", LOCAL_HOST.encode("latin-1")))

        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "scheme": "wss",
            "path": parts.path or "/",
            "raw_path": (parts.path or "/").encode("latin-1"),
            "query_string": parts.query.encode("latin-1"),
            "root_path": "",
            "headers": raw_headers,
            "client": ("127.0.0.1", 0),
            "server": (LOCAL_HOST, 443),
            "subprotocols": [],
            "state": {},
        }
        close_code = {"code": 1000, "reason": ""}

        async def receive():
            if not self._connect_sent:
                self._connect_sent = True
                return {"type": "websocket.connect"}
            msg = await self._inbox.get()
            if msg["type"] == "websocket.disconnect":
                return msg
            return {"type": "websocket.receive", "text": msg.get("text")}

        async def send(message):
            mtype = message.get("type")
            if mtype == "websocket.accept":
                if self.on_open:
                    self.on_open()
            elif mtype == "websocket.send":
                text = message.get("text")
                if text is not None and self.on_message:
                    self.on_message(text)
            elif mtype == "websocket.close":
                self._close_sent = True
                close_code["code"] = int(message.get("code", 1000) or 1000)
                close_code["reason"] = message.get("reason", "") or ""

        try:
            await self.host.app(scope, receive, send)
        except Exception as e:
            logger.debug(f"WS handler ended: {type(e).__name__}: {e}")
        finally:
            if self.on_close and not self._closed_from_app:
                self._closed_from_app = True
                self.on_close(close_code["code"], close_code["reason"])

    # ------------------------------------------------------------------ bridge side

    def send_text(self, text: str) -> None:
        """Queue a client text frame (thread-safe)."""
        loop = self._loop
        if loop is None or self._closed:
            return
        loop.call_soon_threadsafe(self._inbox.put_nowait,
                                  {"type": "websocket.receive", "text": text})

    def close(self, code: int = 1000, reason: str = "") -> None:
        """Client-initiated close (thread-safe)."""
        if self._closed:
            return
        self._closed = True
        loop = self._loop
        if loop is None:
            return
        loop.call_soon_threadsafe(self._inbox.put_nowait,
                                  {"type": "websocket.disconnect", "code": code, "reason": reason})
