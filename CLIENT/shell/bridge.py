"""JS <-> Python bridge (pywebview js_api) for the COOLEMS desktop shell.

Exposed to the page as window.pywebview.api.* (see static/ui/bridge-transport.js):

    fetch(req)           {method, path, headers, body_b64} -> {status, headers, body_b64}
    ws_open(id, path)    open a /ws/chat/<conv> session on the in-process ASGI app
    ws_send(id, text)    send one client frame
    ws_close(id, code, reason)
    logs_snapshot(seq)   -> {seq, records:[{seq, ts, level, logger, msg}, ...]}
    logs_clear()
    open_external(url)   system browser (non-coolems.local links)
    page_ready()         the page finished loading (starts the push pump)

Python -> JS push: a pump thread batches websocket events + new log records and calls
window.__coolemsNative._deliver(payload) through window.run_js.

IMPORTANT: every instance attribute is underscore-private. pywebview's js_api
introspection walks public attributes recursively (get_functions in webview/util.py),
which must see methods only.
"""

import asyncio
import base64
import json
import logging
import threading
import webbrowser
from collections import deque

from shell.ws_session import WsSession

logger = logging.getLogger("COOLEMS.Shell")

_PUMP_INTERVAL = 0.06


class Bridge:
    def __init__(self, host):
        self._host = host
        self._window = None
        self._page_ready = threading.Event()
        self._ws = {}
        self._ws_lock = threading.Lock()
        self._events = deque()
        self._events_lock = threading.Lock()
        self._log_seq = 0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._pump_thread = None

    # ------------------------------------------------------------------ setup

    def _attach_window(self, window):
        self._window = window
        self._pump_thread = threading.Thread(target=self._pump_loop, name="coolems-push",
                                             daemon=True)
        self._pump_thread.start()

    def _stop_pump(self):
        self._stop.set()
        self._wake.set()

    # ------------------------------------------------------------------ HTTP

    def fetch(self, req):
        """One HTTP call to the in-process ASGI app (any method, streamed body as base64)."""
        req = req or {}
        method = str(req.get("method") or "GET").upper()
        path = str(req.get("path") or "/")
        headers = req.get("headers") or {}
        if not isinstance(headers, dict):
            headers = {}
        body_b64 = req.get("body_b64")
        body = base64.b64decode(body_b64) if body_b64 else b""

        status, hdrs, out = self._host.call_http(method, path, headers, body, timeout=600.0)
        return {
            "status": status,
            "headers": [[k, v] for k, v in hdrs],
            "body_b64": base64.b64encode(out).decode("ascii"),
        }

    # ------------------------------------------------------------------ WebSocket

    def ws_open(self, ws_id, path):
        sess = WsSession(self._host, str(path), {})
        sess.on_open = lambda: self._emit({"id": ws_id, "kind": "open"})
        sess.on_message = lambda text: self._emit({"id": ws_id, "kind": "message", "data": text})
        sess.on_close = lambda code, reason: self._ws_closed(ws_id, code, reason)
        with self._ws_lock:
            self._ws[str(ws_id)] = sess
        asyncio.run_coroutine_threadsafe(sess.run(), self._host.loop)
        return {"ok": True}

    def ws_send(self, ws_id, text):
        sess = self._ws.get(str(ws_id))
        if sess is not None:
            sess.send_text(str(text))
        return True

    def ws_close(self, ws_id, code=1000, reason=""):
        sess = self._ws.get(str(ws_id))
        if sess is not None:
            sess.close(int(code or 1000), str(reason or ""))
        return True

    def _ws_closed(self, ws_id, code, reason):
        with self._ws_lock:
            self._ws.pop(str(ws_id), None)
        self._emit({"id": ws_id, "kind": "close", "code": int(code or 1000),
                    "reason": reason or ""})

    def _emit(self, event):
        with self._events_lock:
            self._events.append(event)
        self._wake.set()

    # ------------------------------------------------------------------ logs

    def logs_snapshot(self, since_seq=0):
        from app.ui_log_buffer import get_ui_log_buffer
        buf = get_ui_log_buffer()
        if buf is None:
            return {"seq": 0, "records": []}
        records, seq = buf.snapshot(int(since_seq or 0))
        return {"seq": seq, "records": records}

    def logs_clear(self):
        from app.ui_log_buffer import get_ui_log_buffer
        buf = get_ui_log_buffer()
        if buf is not None:
            buf.clear()
        return True

    # ------------------------------------------------------------------ misc

    def open_external(self, url):
        url = str(url or "")
        if not url.lower().startswith(("http://", "https://")):
            return False
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        return True

    def page_ready(self):
        self._page_ready.set()
        self._wake.set()
        return True

    # ------------------------------------------------------------------ pump

    def _pump_loop(self):
        while not self._stop.is_set():
            self._wake.wait(_PUMP_INTERVAL)
            self._wake.clear()
            if not self._page_ready.is_set():
                continue
            payload = {}
            with self._events_lock:
                if self._events:
                    payload["ws"] = list(self._events)
                    self._events.clear()
            records = self._take_logs()
            if records:
                payload["logs"] = records
            if payload:
                self._deliver(payload)

    def _take_logs(self):
        try:
            from app.ui_log_buffer import get_ui_log_buffer
            buf = get_ui_log_buffer()
            if buf is None:
                return []
            records, seq = buf.snapshot(self._log_seq)
        except Exception as e:  # pragma: no cover - the pump must never die
            logger.debug(f"log pump skipped: {e}")
            return []
        if records:
            self._log_seq = records[-1]["seq"]
        return records

    def _deliver(self, payload):
        wnd = self._window
        if wnd is None:
            return
        try:
            js = ("window.__coolemsNative && window.__coolemsNative._deliver("
                  + json.dumps(payload, ensure_ascii=True) + ");")
            wnd.run_js(js)
        except Exception as e:
            logger.debug(f"push failed (page may be unloading): {e}")
