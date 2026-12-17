"""In-process ASGI host - the FastAPI app called directly, without uvicorn or a socket.

One dedicated thread owns one asyncio loop. The FastAPI app is an ASGI callable, so:

    call_http()  builds an http scope, feeds the request body, collects the response
    WsSession    builds a websocket scope, feeds client frames, receives server frames

Every call is thread-safe (run_coroutine_threadsafe) and is made from the WebView2
request handler thread or from a pywebview js_api worker thread.
"""

import asyncio
import logging
import threading
from urllib.parse import urlsplit

logger = logging.getLogger("COOLEMS.Shell")

ORIGIN_HOST = "coolems.local"
ORIGIN = "https://" + ORIGIN_HOST
LOCAL_CLIENT = ("127.0.0.1", 0)
# Host header of the synthesized scope. The page origin stays https://coolems.local, but
# the local-owner gates (app.auth._is_localhost_client: POST /api/auth/set-key, the
# setup-mode lock, /api/shutdown-all, /api/client/update/start, setup-mode WS) require a
# literal loopback Host - "coolems.local" is rejected, which locked a fresh install in
# setup mode forever. This host is a loopback call by construction (no socket involved).
LOCAL_HOST = "127.0.0.1"


class AppHost:
    """Runs the FastAPI app's lifespan on a private loop thread and exposes call_http()."""

    def __init__(self, app):
        self.app = app
        self.loop = None
        self._thread = None
        self._ready = threading.Event()
        self._start_error = None
        self._lifespan_done = threading.Event()
        self._shutdown_event = None

    # ------------------------------------------------------------------ lifecycle

    def start(self, timeout: float = 60.0) -> None:
        """Start the loop thread and run the app lifespan (startup_event)."""
        self._thread = threading.Thread(target=self._run, name="coolems-asgi", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError("ASGI host did not start in time")
        if self._start_error is not None:
            raise self._start_error

    def stop(self, timeout: float = 20.0) -> None:
        """Run the app shutdown (shutdown_event) and stop the loop."""
        loop = self.loop
        if loop is None:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
            fut.result(timeout)
        except Exception as e:  # pragma: no cover - shutdown must never raise
            logger.warning(f"ASGI host shutdown failed (non-fatal): {e}")
        try:
            loop.call_soon_threadsafe(loop.stop)
        except Exception:
            pass

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        try:
            loop.create_task(self._lifespan())
            self._ready.set()
            loop.run_forever()
        except Exception as e:  # pragma: no cover
            self._start_error = e
            self._ready.set()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()

    async def _lifespan(self):
        """Drive the ASGI lifespan protocol: startup_event, then wait for shutdown."""
        startup_done = asyncio.Event()
        shutdown_requested = asyncio.Event()
        started = {"flag": False}

        async def receive():
            if not started["flag"]:
                started["flag"] = True
                return {"type": "lifespan.startup"}
            await shutdown_requested.wait()
            return {"type": "lifespan.shutdown"}

        async def send(message):
            mtype = message.get("type")
            if mtype in ("lifespan.startup.complete", "lifespan.startup.failed"):
                startup_done.set()
            elif mtype == "lifespan.shutdown.complete":
                self._lifespan_done.set()

        self._shutdown_event = shutdown_requested
        try:
            await self.app(
                {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}, "state": {}},
                receive, send)
        except Exception as e:  # pragma: no cover
            logger.exception(f"ASGI lifespan crashed: {e}")
        else:
            # Lifespan supported: wait for the shutdown request before the task ends.
            await shutdown_requested.wait()

    async def _shutdown(self):
        ev = self._shutdown_event
        if ev is not None:
            ev.set()
        for _ in range(400):
            if self._lifespan_done.is_set():
                break
            await asyncio.sleep(0.05)

    # ------------------------------------------------------------------ HTTP

    def call_http(self, method: str, path_and_query: str, headers: dict | None = None,
                  body: bytes = b"", timeout: float = 120.0):
        """Call the app as one HTTP request. Returns (status, headers_list, body_bytes)."""
        loop = self.loop
        if loop is None:
            raise RuntimeError("ASGI host is not running")
        fut = asyncio.run_coroutine_threadsafe(
            self._call_http(method, path_and_query, headers or {}, body), loop)
        return fut.result(timeout)

    async def _call_http(self, method, path_and_query, headers, body):
        parts = urlsplit(path_and_query)
        raw_headers = []
        for k, v in headers.items():
            raw_headers.append((str(k).lower().encode("latin-1"), str(v).encode("latin-1")))
        if not any(k == b"host" for k, _ in raw_headers):
            raw_headers.append((b"host", LOCAL_HOST.encode("latin-1")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "https",
            "path": parts.path or "/",
            "raw_path": (parts.path or "/").encode("latin-1"),
            "query_string": parts.query.encode("latin-1"),
            "root_path": "",
            "headers": raw_headers,
            "client": LOCAL_CLIENT,
            "server": (LOCAL_HOST, 443),
            "state": {},
        }

        body_sent = False

        async def receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            # After the body, wait quietly: the app only asks again while streaming.
            await asyncio.sleep(3600)
            return {"type": "http.disconnect"}

        result = {"status": 500, "headers": [], "body": bytearray()}

        async def send(message):
            mtype = message.get("type")
            if mtype == "http.response.start":
                result["status"] = int(message.get("status", 200))
                result["headers"] = [
                    (k.decode("latin-1"), v.decode("latin-1"))
                    for k, v in message.get("headers", [])
                ]
            elif mtype == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    result["body"].extend(chunk)

        try:
            await self.app(scope, receive, send)
        except Exception as e:
            logger.exception(f"ASGI call failed for {method} {path_and_query}: {e}")
            return 500, [("content-type", "text/plain")], str(e).encode("utf-8")
        return result["status"], result["headers"], bytes(result["body"])
