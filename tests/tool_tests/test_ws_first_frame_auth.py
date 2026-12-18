"""The chat WebSocket authenticates from its FIRST FRAME, never from the URL.

CLIENT/app/auth.authenticate_websocket used to read ?api_key=&email= from the query
string, so the master key leaked into browser history, access logs and crash dumps.
It now accepts the socket and requires the first text frame to be
    {"type": "auth", "api_key": ..., "email": ...}
(same handshake shape the SERVER's direct WS already uses).
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import WebSocketDisconnect

from _client_imports import load_module

OWN_IP = "10.0.0.7"
CLIENT = Path(__file__).resolve().parents[2] / "CLIENT"


class _Headers(dict):
    def __init__(self, values=None):
        super().__init__()
        for key, value in (values or {}).items():
            self[str(key).lower()] = value

    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


class _WS:
    """Minimal WebSocket surface authenticate_websocket touches."""

    def __init__(self, frames=None, host=OWN_IP, headers=None):
        self.queue = list(frames or [])
        self.accepted = False
        self.closed = None
        self.close_reason = ""
        self.state = SimpleNamespace()
        self.headers = _Headers(headers or {"host": "127.0.0.1"})
        self.client = SimpleNamespace(host=host)
        # a URL credential is ignored now - kept populated to prove it
        self.query_params = {"api_key": "good-key", "email": "a@b.c"}

    async def accept(self):
        self.accepted = True

    async def close(self, code=1000, reason=None):
        self.closed = code
        self.close_reason = reason or ""

    async def receive_text(self):
        if self.queue:
            item = self.queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        await asyncio.sleep(3600)    # no frame at all -> wait_for timeout


@pytest.fixture
def auth(monkeypatch):
    """The real CLIENT auth module with a known key set ('good-key' is valid)."""
    module = load_module("CLIENT/app/auth.py", "_auth_first_frame_test")
    monkeypatch.setattr(module, "_is_local_mode", lambda: False)
    monkeypatch.setattr(module, "is_api_key_valid", lambda key: key == "good-key")
    monkeypatch.setattr(module, "get_key_role", lambda: "user")
    return module


def _auth_frame(key="good-key", email="a@b.c"):
    return json.dumps({"type": "auth", "api_key": key, "email": email})


def test_valid_auth_frame_authenticates(auth):
    ws = _WS([_auth_frame()])
    ok, key, session_id = asyncio.run(auth.authenticate_websocket(ws))

    assert ok is True and key == "good-key" and session_id
    assert ws.accepted is True and ws.closed is None
    assert ws.state.api_key == "good-key"


def test_url_credentials_are_no_longer_accepted(auth):
    """A chat message first (with ?api_key= sitting in the URL) must be refused."""
    ws = _WS([json.dumps({"message": "hi", "model": "m"})])
    ok, key, _sid = asyncio.run(auth.authenticate_websocket(ws))

    assert ok is False and key is None
    assert ws.accepted is True
    assert ws.closed == 4001


def test_non_auth_first_frame_is_rejected(auth):
    ws = _WS([json.dumps({"type": "request", "api_key": "good-key", "email": "a@b.c"})])
    ok, _key, _sid = asyncio.run(auth.authenticate_websocket(ws))
    assert ok is False and ws.closed == 4001


def test_invalid_key_is_rejected(auth):
    ws = _WS([_auth_frame(key="wrong-key")])
    ok, _key, _sid = asyncio.run(auth.authenticate_websocket(ws))
    assert ok is False and ws.closed == 4001


@pytest.mark.parametrize("email", ["", "   "])
def test_missing_email_is_rejected(auth, email):
    ws = _WS([_auth_frame(email=email)])
    ok, _key, _sid = asyncio.run(auth.authenticate_websocket(ws))
    assert ok is False and ws.closed == 4001


def test_timeout_without_auth_frame_closes_socket(auth, monkeypatch):
    monkeypatch.setattr(auth, "WS_AUTH_FRAME_TIMEOUT_SEC", 0.05)
    ws = _WS([])
    ok, _key, _sid = asyncio.run(auth.authenticate_websocket(ws))

    assert ok is False
    assert ws.accepted is True and ws.closed == 4001


def test_disconnect_before_auth_frame_returns_rejected(auth):
    ws = _WS([WebSocketDisconnect(code=1000)])
    ok, _key, _sid = asyncio.run(auth.authenticate_websocket(ws))
    assert ok is False and ws.closed is None


def test_setup_mode_refuses_after_accept(auth, monkeypatch):
    monkeypatch.setattr(auth, "_is_local_mode", lambda: True)

    local = _WS([], host="127.0.0.1", headers={"host": "127.0.0.1:8000"})
    ok, _key, _sid = asyncio.run(auth.authenticate_websocket(local))
    assert ok is False and local.accepted and local.closed == 4001

    remote = _WS([], host="10.0.0.99", headers={"host": "10.0.0.99:8000"})
    ok, _key, _sid = asyncio.run(auth.authenticate_websocket(remote))
    assert ok is False and remote.accepted and remote.closed == 4003


def test_ui_sends_credentials_in_the_first_frame_not_the_url():
    """Static guard on the frontend: no ?api_key= on the WS URL, auth frame on open."""
    api_key_js = (CLIENT / "static/ui/api-key.js").read_text(encoding="utf-8")
    pool_js = (CLIENT / "static/ui/chat-socket-pool.js").read_text(encoding="utf-8")

    assert "api_key=' + encodeURIComponent" not in api_key_js
    assert "getWebSocketUrlWithKey" not in api_key_js
    assert "buildWebSocketAuthFrame" in api_key_js
    assert "ws.send(buildWebSocketAuthFrame())" in pool_js
