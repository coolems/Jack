"""Regression coverage for "Duplicate" workspace (sidebar row menu, right-click).

POST /api/conversations/{id}/duplicate clones a workspace under a FRESH workspace id:
its settings (title marked " (copy)", model, system_prompt, color, working_root,
workspace_note, parent) AND its full chat history (messages + turn_log rows).

Covered here:
  * the copy gets a new 7-letter id and every setting of the source;
  * messages are cloned with new ids, same role/content/timestamp;
  * turn_log rows are cloned with new row ids, message_id remapped to the cloned message
    and payload.turn_id replaced (the UI refuses a turn_id owned by another workspace);
  * unread_finished is 0 on the copy, the source rows are untouched;
  * a parent owned by another client is NOT copied (the copy lands at Root);
  * ownership guard: 403 foreign, 404 unknown, and nothing is written on refusal;
  * UI static contract: the menu entry, the method and the endpoint URL.
"""
import asyncio
import json
import re
import sqlite3
import sys
import types
from pathlib import Path
from types import ModuleType

import pytest
from fastapi import HTTPException

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Autouse fixture: CLIENT modules are imported as `app` (see _client_imports for why).
from _client_imports import load_module

OWN_IP = "10.0.0.7"
OTHER_IP = "10.0.0.99"

CONV_SCHEMA = """
CREATE TABLE conversations (
    id TEXT PRIMARY KEY,
    title TEXT,
    model TEXT,
    system_prompt TEXT,
    ip_address TEXT,
    working_root TEXT,
    color TEXT,
    parent_id TEXT REFERENCES conversations(id) ON DELETE RESTRICT,
    unread_finished INTEGER NOT NULL DEFAULT 0,
    workspace_note TEXT DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""

MESSAGES_SCHEMA = """
CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT,
    role TEXT,
    content TEXT,
    media_urls TEXT,
    file_contents TEXT,
    is_steer INTEGER DEFAULT 0,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (conversation_id) REFERENCES conversations (id)
)
"""

TURN_LOG_SCHEMA = """
CREATE TABLE turn_log (
    id TEXT PRIMARY KEY,
    conversation_id TEXT,
    message_id TEXT DEFAULT NULL,
    payload TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (conversation_id) REFERENCES conversations (id)
)
"""


@pytest.fixture
def quiet_security(monkeypatch):
    """Real security_events module with the JSONL write stubbed (no test pollution)."""
    from app import security_events

    security_events.clear()
    monkeypatch.setattr(security_events, "_write", lambda event: None)
    yield security_events
    security_events.clear()


def _load_conversations(monkeypatch, db):
    """Load conversations.py with db/helpers/turn_ops stubbed; keep the real ownership guard."""
    import app.workspace_tree  # real (under client_app_scope)
    import app.workspace_access  # real
    import app.workspace_duplicate  # real

    monkeypatch.setitem(sys.modules, "app.workspace_tree", app.workspace_tree)
    monkeypatch.setitem(sys.modules, "app.workspace_access", app.workspace_access)
    monkeypatch.setitem(sys.modules, "app.workspace_duplicate", app.workspace_duplicate)

    manager = ModuleType("app.db_manager")
    manager.get_db_connection = lambda: db
    manager.close_db_connection = lambda conn: None
    monkeypatch.setitem(sys.modules, "app.db_manager", manager)

    helpers = ModuleType("app.helpers")
    helpers.get_client_ip = lambda request: OWN_IP
    monkeypatch.setitem(sys.modules, "app.helpers", helpers)

    # Avoid importing the heavy real app.websocket package (its __init__ pulls the handler).
    ws_pkg = ModuleType("app.websocket")
    ws_pkg.__path__ = []
    turn_ops = ModuleType("app.websocket.turn_ops")
    turn_ops.delete_conversation_rows = lambda cursor, conv_id: {
        "turn_log": 0, "messages": 0, "conversations": 0
    }
    turn_ops.truncate_turn_logs = lambda *a, **k: 0
    turn_ops.load_turn_logs = lambda conv_id: []
    ws_pkg.turn_ops = turn_ops
    monkeypatch.setitem(sys.modules, "app.websocket", ws_pkg)
    monkeypatch.setitem(sys.modules, "app.websocket.turn_ops", turn_ops)

    conversations = load_module("CLIENT/app/routers/conversations.py", "_conversations_dup_test")
    agent = types.SimpleNamespace(get_name=lambda: "Jack")
    router = conversations.create_conversations_router(":memory:", "test-model", agent)
    return conversations, router


class _FakeRequest:
    pass


def _route(router, path_suffix, method):
    for r in router.routes:
        if not getattr(r, "path", "").endswith(path_suffix):
            continue
        if method in (getattr(r, "methods", None) or set()):
            return r
    raise AssertionError(f"route not found: {path_suffix} {method}")


def _db():
    """In-memory DB with the real FK constraints ON (children must be inserted after the parent)."""
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys = ON")
    db.execute(CONV_SCHEMA)
    db.execute(MESSAGES_SCHEMA)
    db.execute(TURN_LOG_SCHEMA)
    return db


def _insert_workspace(db, conv_id, title, ip, **extra):
    cols = {"id": conv_id, "title": title, "ip_address": ip}
    cols.update(extra)
    placeholders = ", ".join("?" * len(cols))
    db.execute(
        f"INSERT INTO conversations ({', '.join(cols)}) VALUES ({placeholders})",
        tuple(cols.values()),
    )


def _source_with_history(db):
    """Source workspace 'sourcea' with a parent, 2 messages and 2 turn_log rows."""
    _insert_workspace(
        db, "parenta", "Parent", OWN_IP,
        model="m-parent", system_prompt="be brief", color="blue",
        working_root="/work/parent", workspace_note="parent note",
    )
    _insert_workspace(
        db, "sourcea", "Docs site", OWN_IP,
        model="m-source", system_prompt="you are docs bot", color="red",
        parent_id="parenta", working_root="/work/docs", workspace_note="run make docs",
        unread_finished=1,
    )
    db.execute(
        "INSERT INTO messages (id, conversation_id, role, content, media_urls, file_contents, "
        "is_steer, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("msg-user-1", "sourcea", "user", "hello", None, None, 0, "2026-12-01 10:00:00"),
    )
    db.execute(
        "INSERT INTO messages (id, conversation_id, role, content, media_urls, file_contents, "
        "is_steer, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("msg-ai-1", "sourcea", "assistant", "hi there", '["/img/a.png"]',
         json.dumps([{"name": "a.py", "content": "print(1)"}]), 0, "2026-12-01 10:00:05"),
    )
    payload = {"turn_id": "turn-src-1", "steps": [{"step_no": 1}], "final": {"text": "hi there"}}
    db.execute(
        "INSERT INTO turn_log (id, conversation_id, message_id, payload, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("tl-1", "sourcea", "msg-ai-1", json.dumps(payload), "2026-12-01 10:00:06"),
    )
    db.execute(
        "INSERT INTO turn_log (id, conversation_id, message_id, payload, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("tl-orphan", "sourcea", None, json.dumps({"turn_id": "turn-src-2"}), "2026-12-01 10:01:00"),
    )
    db.commit()


def _duplicate(router, conv_id):
    route = _route(router, "/{conv_id}/duplicate", "POST")
    return asyncio.run(route.endpoint(conv_id, _FakeRequest()))


# ===== the happy path =====


def test_duplicate_clones_settings_history_and_fresh_ids(monkeypatch, quiet_security):
    db = _db()
    _source_with_history(db)
    _, router = _load_conversations(monkeypatch, db)

    result = _duplicate(router, "sourcea")

    new_id = result["id"]
    assert re.fullmatch(r"[a-z]{7}", new_id)
    assert new_id != "sourcea"
    assert result["title"] == "Docs site (copy)"
    assert result["duplicated_messages"] == 2
    assert result["duplicated_turn_logs"] == 2

    row = db.execute(
        "SELECT title, model, system_prompt, ip_address, working_root, color, parent_id, "
        "unread_finished, workspace_note FROM conversations WHERE id = ?", (new_id,)
    ).fetchone()
    assert row == ("Docs site (copy)", "m-source", "you are docs bot", OWN_IP,
                   "/work/docs", "red", "parenta", 0, "run make docs")

    # Messages: cloned with NEW ids, content/timestamp verbatim.
    cloned = db.execute(
        "SELECT id, role, content, media_urls, file_contents, is_steer, timestamp "
        "FROM messages WHERE conversation_id = ? ORDER BY timestamp, rowid", (new_id,)
    ).fetchall()
    assert len(cloned) == 2
    assert cloned[0][0] != "msg-user-1" and cloned[1][0] != "msg-ai-1"
    assert cloned[0][0] != cloned[1][0]
    assert cloned[0][1:4] == ("user", "hello", None)
    assert cloned[0][6] == "2026-12-01 10:00:00"
    assert cloned[1][1] == "assistant" and cloned[1][2] == "hi there"
    assert cloned[1][3] == '["/img/a.png"]'
    assert json.loads(cloned[1][4])[0]["name"] == "a.py"
    assert cloned[1][6] == "2026-12-01 10:00:05"

    # turn_log rows: new ids, message_id remapped to the CLONED answer, fresh turn_id.
    turns = db.execute(
        "SELECT id, message_id, payload, created_at FROM turn_log "
        "WHERE conversation_id = ? ORDER BY created_at, rowid", (new_id,)
    ).fetchall()
    assert len(turns) == 2
    assert turns[0][0] not in ("tl-1", "tl-orphan") and turns[1][0] not in ("tl-1", "tl-orphan")
    assert turns[0][1] == cloned[1][0]            # linked to the copy's own message row
    assert turns[1][1] is None                    # orphan turn stays orphan
    first_payload = json.loads(turns[0][2])
    assert first_payload["turn_id"] != "turn-src-1"
    assert first_payload["steps"] == [{"step_no": 1}]
    assert first_payload["final"] == {"text": "hi there"}
    assert json.loads(turns[1][2])["turn_id"] != "turn-src-2"
    assert first_payload["turn_id"] != json.loads(turns[1][2])["turn_id"]

    # The source workspace and its history are untouched.
    assert db.execute("SELECT COUNT(*) FROM messages WHERE conversation_id='sourcea'").fetchone()[0] == 2
    assert db.execute("SELECT COUNT(*) FROM turn_log WHERE conversation_id='sourcea'").fetchone()[0] == 2
    assert db.execute("SELECT unread_finished FROM conversations WHERE id='sourcea'").fetchone()[0] == 1
    assert db.execute(
        "SELECT message_id FROM turn_log WHERE id='tl-1'"
    ).fetchone()[0] == "msg-ai-1"
    db.close()


def test_duplicate_into_empty_workspace_copies_no_history(monkeypatch, quiet_security):
    db = _db()
    _insert_workspace(db, "emptyws", "Empty", OWN_IP, model="m1")
    db.commit()
    _, router = _load_conversations(monkeypatch, db)

    result = _duplicate(router, "emptyws")

    assert result["title"] == "Empty (copy)"
    assert result["duplicated_messages"] == 0
    assert result["duplicated_turn_logs"] == 0
    row = db.execute(
        "SELECT parent_id, unread_finished FROM conversations WHERE id = ?", (result["id"],)
    ).fetchone()
    assert row == (None, 0)
    db.close()


def test_duplicate_of_foreign_parent_lands_at_root(monkeypatch, quiet_security):
    db = _db()
    _insert_workspace(db, "extparw", "Other client's parent", OTHER_IP)
    _insert_workspace(db, "sourceb", "Mine", OWN_IP, parent_id="extparw")
    db.commit()
    _, router = _load_conversations(monkeypatch, db)

    result = _duplicate(router, "sourceb")

    parent = db.execute(
        "SELECT parent_id FROM conversations WHERE id = ?", (result["id"],)
    ).fetchone()[0]
    assert parent is None       # a parent of another client is never linked to the copy
    db.close()


# ===== ownership guard =====


def test_duplicate_guards_foreign_and_unknown(monkeypatch, quiet_security):
    db = _db()
    _insert_workspace(db, "foreign", "Other", OTHER_IP)
    db.commit()
    _, router = _load_conversations(monkeypatch, db)

    with pytest.raises(HTTPException) as err:
        _duplicate(router, "foreign")
    assert err.value.status_code == 403

    with pytest.raises(HTTPException) as err:
        _duplicate(router, "nosuchw")
    assert err.value.status_code == 404

    with pytest.raises(HTTPException) as err:
        _duplicate(router, "not-an-id")
    assert err.value.status_code == 404

    # Nothing was written by the refused calls.
    assert db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
    db.close()


# ===== UI static contract =====


def test_static_contracts():
    cm = (_REPO_ROOT / "CLIENT/static/ui/conversation-manager.js").read_text(encoding="utf-8")
    assert "['Duplicate', false, '', () => this.duplicateWorkspace(id)]" in cm
    assert "async duplicateWorkspace(id)" in cm
    assert "/duplicate`" in cm                          # POST target
    assert "await this._reloadConversations();" in cm   # the copy shows up in the sidebar

    conv = (_REPO_ROOT / "CLIENT/app/routers/conversations.py").read_text(encoding="utf-8")
    assert '/{conv_id}/duplicate' in conv
    assert "duplicate_workspace(" in conv

    dup = (_REPO_ROOT / "CLIENT/app/workspace_duplicate.py").read_text(encoding="utf-8")
    assert "allocate_workspace_id(cursor)" in dup
    assert 'data["turn_id"] = str(uuid.uuid4())' in dup
