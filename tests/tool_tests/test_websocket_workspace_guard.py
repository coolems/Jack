"""Ownership gate on the chat WebSocket + identity parity between HTTP and WS.

The HTTP routers authorize every conv_id through app.workspace_access. The chat socket
(/ws/chat/{conv_id}) must apply the SAME rule before accept/register/attach:

  * own workspace            -> accepted, no error frame
  * another client's         -> error frame 403, close 1008, never registered
  * unknown (no row)         -> error frame 404, close 1008, never registered
  * legacy unowned ('unknown') -> reachable (documented legacy contract) + workspace_unowned event

Also pinned: get_ws_client_ip and get_client_ip return the SAME identity
(TRUST_PROXY_HEADERS decides whether X-Forwarded-For is read), because the owner is
stamped by the HTTP create route and compared by the socket.
"""

import asyncio
import json
import sqlite3
import sys
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import WebSocketDisconnect

from _client_imports import load_module

OWN_IP = "10.0.0.7"
OTHER_IP = "10.0.0.99"
OWN_WS = "ownwsaa"
OTHER_WS = "othwsbb"
NOBODY_WS = "gmwsccc"


class _Headers(dict):
    """Case-insensitive header view (Starlette Headers.get is case-insensitive)."""

    def __init__(self, values=None):
        super().__init__()
        for key, value in (values or {}).items():
            self[str(key).lower()] = value

    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


class _FakeWS:
    """Minimum WebSocket surface _authenticate_and_setup / websocket_chat touch."""

    def __init__(self, host=OWN_IP, headers=None):
        self.query_params = {}
        self.headers = _Headers(headers)
        self.client = SimpleNamespace(host=host)
        self.state = SimpleNamespace()
        self.accepted = False
        self.sent = []
        self.closed = None

    async def accept(self):
        self.accepted = True

    async def send_text(self, data):
        self.sent.append(json.loads(data))

    async def close(self, code=1000, reason=None):
        self.closed = code

    async def receive_text(self):
        raise WebSocketDisconnect(code=1000)


def _db(*rows):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, ip_address TEXT, working_root TEXT)")
    db.executemany("INSERT INTO conversations VALUES (?, ?, ?)", rows)
    db.commit()
    return db


@pytest.fixture
def events(monkeypatch):
    from app import security_events

    security_events.clear()
    monkeypatch.setattr(security_events, "_write", lambda event: None)
    yield security_events
    security_events.clear()


def _wire_handler(monkeypatch, db):
    """Load handler.py with its heavy collaborators stubbed; return websocket_chat."""
    import app.workspace_access as access  # real guard
    import app.workspace_tree as tree      # real is_workspace_id

    monkeypatch.setitem(sys.modules, "app.workspace_access", access)
    monkeypatch.setitem(sys.modules, "app.workspace_tree", tree)

    # db_manager -> the in-memory DB the guard reads
    manager = ModuleType("app.db_manager")
    manager.get_db_connection = lambda: db
    manager.close_db_connection = lambda conn: None
    monkeypatch.setitem(sys.modules, "app.db_manager", manager)

    # helpers: the real module, with a client_config whose flag is off
    cfg = ModuleType("client_config")
    cfg.TRUST_PROXY_HEADERS = False
    cfg.load_search_engines = lambda: {}
    monkeypatch.setitem(sys.modules, "client_config", cfg)
    helpers = load_module("CLIENT/app/helpers.py", "_helpers_ws_gate_test")
    monkeypatch.setitem(sys.modules, "app.helpers", helpers)

    # synthetic app.websocket package so the real __init__ (imports handler) never runs
    ws_pkg = ModuleType("app.websocket")
    ws_pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "app.websocket", ws_pkg)

    providers = ModuleType("app.providers")
    providers.TokenStats = type("TokenStats", (), {})
    monkeypatch.setitem(sys.modules, "app.providers", providers)
    message_types = load_module("CLIENT/app/websocket/message_types.py", "app.websocket.message_types")
    monkeypatch.setitem(sys.modules, "app.websocket.message_types", message_types)

    db_ops = ModuleType("app.websocket.db_ops")
    db_ops.save_user_message = lambda *a, **k: "msg"
    monkeypatch.setitem(sys.modules, "app.websocket.db_ops", db_ops)

    file_handler = ModuleType("app.websocket.file_handler")
    file_handler.process_media_files = lambda *a, **k: ("", None, None, None)
    monkeypatch.setitem(sys.modules, "app.websocket.file_handler", file_handler)

    search_handler = ModuleType("app.websocket.search_handler")
    search_handler.handle_search_command = None
    monkeypatch.setitem(sys.modules, "app.websocket.search_handler", search_handler)

    registrations = []
    connections = ModuleType("app.websocket.connections")
    connections.register_connection = lambda ws, client_ip="", conv_id="": registrations.append(
        ("register", client_ip, conv_id)
    )
    connections.unregister_connection = lambda ws, client_ip="", conv_id="": registrations.append(
        ("unregister", client_ip, conv_id)
    )
    monkeypatch.setitem(sys.modules, "app.websocket.connections", connections)
    ws_pkg.connections = connections

    prompts = ModuleType("app.prompts")
    prompts.get_chat_prompt = lambda: ""
    prompts.get_system_prompt = lambda: ""
    prompts.with_response_language_tag = lambda text: text
    prompts.with_show_images_rule = lambda text: text
    monkeypatch.setitem(sys.modules, "app.prompts", prompts)

    schemas = ModuleType("app.schemas")
    schemas.WebSocketChatMessage = object
    monkeypatch.setitem(sys.modules, "app.schemas", schemas)

    auth = ModuleType("app.auth")

    async def authenticate_websocket(websocket):
        # mirrors the real function: it ACCEPTS the socket, then reports the verdict
        await websocket.accept()
        return True, "test-key", "session-1"

    auth.authenticate_websocket = authenticate_websocket
    auth.release_websocket_session = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "app.auth", auth)

    keys = ModuleType("app.keys")
    keys.get_key_role = lambda: "user"
    monkeypatch.setitem(sys.modules, "app.keys", keys)

    chat_bus_pkg = ModuleType("app.chat_bus")
    chat_bus_pkg.__path__ = []
    exec_approval = ModuleType("app.chat_bus.exec_approval")
    exec_approval.handle_decision_frame = lambda *a, **k: {"type": "ack"}
    chat_bus_pkg.exec_approval = exec_approval
    monkeypatch.setitem(sys.modules, "app.chat_bus", chat_bus_pkg)
    monkeypatch.setitem(sys.modules, "app.chat_bus.exec_approval", exec_approval)

    utils_pkg = ModuleType("utils")
    utils_pkg.__path__ = []
    history = ModuleType("utils.history_manager")
    history.load_conversation_history = lambda *a, **k: []
    history.count_messages_for_conv = lambda conv_id: 0
    history.max_history_tokens = lambda: 1000
    utils_pkg.history_manager = history
    monkeypatch.setitem(sys.modules, "utils", utils_pkg)
    monkeypatch.setitem(sys.modules, "utils.history_manager", history)

    handler = load_module("CLIENT/app/websocket/handler.py", "_ws_handler_under_test")
    websocket_chat = handler.create_websocket_handler(
        db_path=":memory:", provider=None, model_name="m", api_timeout=1,
        agent=None, tool_orchestrator=None, stop_events={}, bus=None,
    )
    return websocket_chat, registrations


def _run_gate(monkeypatch, db, conv_id, host=OWN_IP):
    websocket_chat, registrations = _wire_handler(monkeypatch, db)
    ws = _FakeWS(host=host)
    asyncio.run(websocket_chat(ws, conv_id))
    return ws, registrations


def test_foreign_workspace_socket_is_refused_before_attach(monkeypatch, events):
    db = _db((OTHER_WS, OTHER_IP, None))
    ws, registrations = _run_gate(monkeypatch, db, OTHER_WS)

    assert ws.accepted and ws.closed == 1008
    error = next(f for f in ws.sent if f["type"] == "error")
    assert error["code"] == 403
    assert registrations == []                 # never registered on the client registry
    assert "workspace_foreign" in events.summary()["by_kind"]
    event = events.recent(5)[0]
    assert event["surface"] == "websocket" and event["client_ip"] == OWN_IP
    db.close()


def test_unknown_workspace_socket_is_refused(monkeypatch, events):
    db = _db((OWN_WS, OWN_IP, None))
    ws, registrations = _run_gate(monkeypatch, db, NOBODY_WS)

    assert ws.accepted and ws.closed == 1008
    error = next(f for f in ws.sent if f["type"] == "error")
    assert error["code"] == 404
    assert registrations == []
    assert "workspace_unknown" in events.summary()["by_kind"]
    db.close()


def test_own_workspace_socket_is_accepted(monkeypatch, events):
    db = _db((OWN_WS, OWN_IP, None))
    ws, registrations = _run_gate(monkeypatch, db, OWN_WS)

    assert ws.accepted and ws.closed is None
    assert [f for f in ws.sent if f["type"] == "error"] == []
    # registered on accept, unregistered when the fake socket disconnects (receive_text)
    assert registrations == [("register", OWN_IP, OWN_WS), ("unregister", OWN_IP, OWN_WS)]
    assert events.summary()["total"] == 0
    db.close()


def test_legacy_unowned_workspace_stays_reachable_and_is_reported(monkeypatch, events):
    """'unknown' rows keep the documented legacy contract - now on the socket too."""
    db = _db((OWN_WS, "unknown", None))
    ws, _ = _run_gate(monkeypatch, db, OWN_WS)

    assert ws.accepted and ws.closed is None
    assert "workspace_unowned" in events.summary()["by_kind"]
    assert events.recent(5)[0]["surface"] == "websocket"
    db.close()


# ===== identity parity: HTTP create vs WS gate =====


def _load_helpers(monkeypatch, trust_proxy):
    cfg = ModuleType("client_config")
    cfg.TRUST_PROXY_HEADERS = trust_proxy
    monkeypatch.setitem(sys.modules, "client_config", cfg)
    return load_module("CLIENT/app/helpers.py", f"_helpers_parity_{trust_proxy}")


def test_ws_and_http_ip_helpers_agree_without_proxy(monkeypatch):
    helpers = _load_helpers(monkeypatch, trust_proxy=False)
    request = SimpleNamespace(headers=_Headers({"X-Forwarded-For": "1.2.3.4"}), client=SimpleNamespace(host=OWN_IP))
    ws = _FakeWS(host=OWN_IP, headers={"X-Forwarded-For": "1.2.3.4"})

    assert helpers.get_client_ip(request) == OWN_IP
    assert helpers.get_ws_client_ip(ws) == OWN_IP


def test_ws_and_http_ip_helpers_agree_behind_trusted_proxy(monkeypatch):
    helpers = _load_helpers(monkeypatch, trust_proxy=True)
    request = SimpleNamespace(
        headers=_Headers({"X-Forwarded-For": "1.2.3.4, 10.0.0.1"}), client=SimpleNamespace(host="127.0.0.1")
    )
    ws = _FakeWS(host="127.0.0.1", headers={"X-Forwarded-For": "1.2.3.4, 10.0.0.1"})

    assert helpers.get_client_ip(request) == "1.2.3.4"
    assert helpers.get_ws_client_ip(ws) == "1.2.3.4"


# ===== no ownerless rows are manufactured on the message-save path =====


def test_db_ops_refuses_to_create_an_ownerless_workspace(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT)")
    manager = ModuleType("app.db_manager")
    manager.get_db_connection = lambda: db
    manager.close_db_connection = lambda conn: None
    monkeypatch.setitem(sys.modules, "app.db_manager", manager)

    db_ops = load_module("CLIENT/app/websocket/db_ops.py", "_db_ops_no_create_test")
    cursor = db.cursor()

    with pytest.raises(RuntimeError):
        db_ops._ensure_conversation_exists(cursor, OWN_WS)
    assert db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0

    db.execute("INSERT INTO conversations (id, title) VALUES (?, 'x')", (OWN_WS,))
    db_ops._ensure_conversation_exists(cursor, OWN_WS)   # existing row -> no-op
    db.close()
