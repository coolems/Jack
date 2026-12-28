"""Tests for the pyexec-abort registry and its HTTP endpoint.

Layers covered (the UI Abort button chain, minus the JS):
  * CLIENT/app/chat_bus/pyexec_abort.py - the threading.Event registry:
    register / abort / unregister semantics, including idempotency and the
    no-live-call (False) path that the endpoint turns into a 404.
  * CLIENT/app/routers/agent/python_exec_approval.py - POST
    /api/pyexec-abort/{conv_id}/{call_id}: 200 when a live call was signalled,
    404 when no such call is live.

The endpoint module resolves the registry through `from app.chat_bus import
pyexec_abort` at request time, so the fixture injects the REAL registry module
under that package path - the test exercises the same import the server hits.
"""

import threading

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

# Autouse fixture: CLIENT modules are imported as `app` (see _client_imports for why).
from _client_imports import load_module


@pytest.fixture
def registry():
    """The real CLIENT abort registry, importable as app.chat_bus.pyexec_abort."""
    mod = load_module("CLIENT/app/chat_bus/pyexec_abort.py", "app.chat_bus.pyexec_abort")
    yield mod
    # Defensive cleanup: never leak events between tests on key collisions.
    with mod._lock:
        mod._events.clear()


@pytest.fixture
def guard(monkeypatch):
    """Ownership-gate stub: a conv_id passes unless it is 'foreign' or 'unknown'."""
    import sys
    from types import ModuleType

    from fastapi import HTTPException

    def authorize_workspace(conv_id, current_ip, surface="http"):
        if conv_id == "foreign":
            raise HTTPException(status_code=403, detail="This workspace belongs to another client")
        if conv_id == "unknown":
            raise HTTPException(status_code=404, detail="Conversation not found")
        return None

    helpers = ModuleType("app.helpers")
    helpers.get_client_ip = lambda request: "10.0.0.7"
    monkeypatch.setitem(sys.modules, "app.helpers", helpers)

    access = ModuleType("app.workspace_access")
    access.authorize_workspace = authorize_workspace
    monkeypatch.setitem(sys.modules, "app.workspace_access", access)


@pytest.fixture
def client(monkeypatch, registry, guard):
    """The abort endpoint on a bare router, wired to the real registry module."""
    import sys
    from types import ModuleType

    bus_pkg = ModuleType("app.chat_bus")
    bus_pkg.pyexec_abort = registry
    monkeypatch.setitem(sys.modules, "app.chat_bus", bus_pkg)

    module = load_module("CLIENT/app/routers/agent/python_exec_approval.py",
                         "app.routers.agent._pyexec_abort_test")
    router = APIRouter()
    module.register(router, provider=None, model_name="test", api_timeout=1,
                    agent=None, stop_events={})
    # Mount on a real FastAPI app. FastAPI >= 0.14x reads the per-request
    # AsyncExitStack from scope["fastapi_middleware_astack"], a key that only its
    # own middleware stack sets - a bare APIRouter handed straight to TestClient
    # never installs it and every call fails the assertion in routing.py.
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


# ---------------------------------------------------------------- registry --

def test_register_returns_event_and_abort_signals_it(registry):
    ev = registry.register("c1", "call-1")
    assert isinstance(ev, threading.Event)
    assert not ev.is_set()
    assert registry.abort("c1", "call-1") is True
    assert ev.is_set()


def test_abort_unknown_call_returns_false(registry):
    assert registry.abort("nope", "missing") is False


def test_unregister_removes_entry_and_is_idempotent(registry):
    registry.register("c2", "call-2")
    registry.unregister("c2", "call-2")
    assert registry.abort("c2", "call-2") is False
    registry.unregister("c2", "call-2")  # second call must not raise


def test_register_same_key_replaces_event(registry):
    old = registry.register("c3", "call-3")
    new = registry.register("c3", "call-3")
    assert registry.abort("c3", "call-3") is True
    assert new.is_set()
    assert not old.is_set()  # only the live (latest) call is signalled


def test_keys_are_scoped_per_conversation(registry):
    registry.register("cA", "same-id")
    assert registry.abort("cB", "same-id") is False
    assert registry.abort("cA", "same-id") is True


# ---------------------------------------------------------------- endpoint --

def test_endpoint_200_when_call_is_live(client, registry):
    ev = registry.register("conv-x", "call-9")
    resp = client.post("/api/pyexec-abort/conv-x/call-9")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert ev.is_set()


def test_endpoint_404_when_no_live_call(client, registry):
    resp = client.post("/api/pyexec-abort/conv-x/call-unknown")
    assert resp.status_code == 404
    assert resp.json()["status"] == "error"


def test_endpoint_404_after_call_finished(client, registry):
    registry.register("conv-y", "call-done")
    registry.unregister("conv-y", "call-done")
    resp = client.post("/api/pyexec-abort/conv-y/call-done")
    assert resp.status_code == 404


def _post_raw_encoded_path(app, path):
    """POST *path* AS-IS (percent-encoded, not decoded) into the ASGI app.

    Same scope shell/app_host.py builds for the Windows in-process host:
    scope["path"] = urlsplit(path).path stays percent-encoded (uvicorn unquotes it).
    Starlette matches the route on that string and hands the raw "%3A" to the endpoint."""
    import asyncio

    async def run():
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "POST", "scheme": "https",
            "path": path, "raw_path": path.encode("latin-1"), "query_string": b"",
            "root_path": "", "state": {},
            "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 0), "server": ("127.0.0.1", 443),
        }
        sent = {"body": False}

        async def receive():
            if not sent["body"]:
                sent["body"] = True
                return {"type": "http.request", "body": b"{}", "more_body": False}
            return {"type": "http.disconnect"}

        out = {"status": None, "body": b""}

        async def send(message):
            if message["type"] == "http.response.start":
                out["status"] = message["status"]
            elif message["type"] == "http.response.body":
                out["body"] += message.get("body", b"")

        await app(scope, receive, send)
        return out

    return asyncio.run(run())


def test_endpoint_finds_live_call_when_call_id_is_percent_encoded(client, registry):
    """The UI URL-encodes the call id: the ':' of "<conv8>:<hex8>" travels as %3A.

    On the Windows desktop shell the in-process ASGI host does not unquote scope["path"]
    (shell/app_host.py), so the endpoint saw "abcd1234%3Adeadbeef" instead of the
    registered "abcd1234:deadbeef" -> 404 -> the Abort button read "finished" and the
    call kept running (2026-12-18). The endpoint unquotes before the registry lookup."""
    ev = registry.register("conv-z", "abcd1234:deadbeef")
    res = _post_raw_encoded_path(client.app, "/api/pyexec-abort/conv-z/abcd1234%3Adeadbeef")
    assert res["status"] == 200
    assert b'"ok"' in res["body"]
    assert ev.is_set()


# ---------------------------------------------------------------- ownership --

def test_endpoint_refuses_foreign_workspace_before_aborting(client, registry, guard):
    ev = registry.register("foreign", "call-9")
    resp = client.post("/api/pyexec-abort/foreign/call-9")
    assert resp.status_code == 403
    assert not ev.is_set()          # refused before the registry was touched


def test_endpoint_unknown_workspace_is_404(client, guard):
    resp = client.post("/api/pyexec-abort/unknown/call-9")
    assert resp.status_code == 404
