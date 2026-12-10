"""Regression coverage for the sidebar "Access Time" sort (2026-06, user request).

The sort is a FLAT recency list of the workspaces this client actually WORKED in:

  * FLAT - the parent/child hierarchy is ignored: no branch rollup, no grouping. The rows
    appear in one list, ordered by their own activity.
  * by WORK, not by clicks - the key is the newest message stored in the workspace
    (messages.timestamp). Opening a row only to look at it never moves it, which is why the
    old conversations.last_accessed click stamp is gone (column dropped, GET /{id}/messages
    and POST /{id}/seen no longer write any recency value).
  * a workspace with no messages yet sorts LAST in both directions.

The frontend renders exactly the order the API returns (conversation-manager.js draws the
accessed list flat, without indentation or collapse toggles).
"""
import asyncio
import sqlite3
import sys
import types
from pathlib import Path
from types import ModuleType

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Autouse fixture: CLIENT modules are imported as `app` (see _client_imports for why).
from tools.test_tools._client_imports import client_app_scope, load_module  # noqa: F401

OWN_IP = "10.0.0.7"

CONV_SCHEMA = """
CREATE TABLE conversations (
    id TEXT PRIMARY KEY,
    title TEXT,
    model TEXT,
    system_prompt TEXT DEFAULT 'You are an AI assistant.',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    ip_address TEXT,
    working_root TEXT,
    color TEXT,
    parent_id TEXT,
    unread_finished INTEGER DEFAULT 0,
    workspace_note TEXT DEFAULT NULL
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
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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

    monkeypatch.setitem(sys.modules, "app.workspace_tree", app.workspace_tree)
    monkeypatch.setitem(sys.modules, "app.workspace_access", app.workspace_access)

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
    turn_ops.delete_conversation_rows = lambda cursor, conv_id: {"turn_log": 0, "messages": 0, "conversations": 0}
    turn_ops.truncate_turn_logs = lambda *a, **k: 0
    turn_ops.load_turn_logs = lambda conv_id: []
    ws_pkg.turn_ops = turn_ops
    monkeypatch.setitem(sys.modules, "app.websocket", ws_pkg)
    monkeypatch.setitem(sys.modules, "app.websocket.turn_ops", turn_ops)

    conversations = load_module("CLIENT/app/routers/conversations.py", "_conversations_access_test")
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


def _db_with(*rows):
    """In-memory DB holding the new schemas plus the given workspaces.

    rows: (workspace_id, last_message_timestamp_or_None[, parent_id]). A timestamp inserts
    one message for that workspace, so the workspace counts as WORKED IN at that moment.
    """
    db = sqlite3.connect(":memory:")
    db.execute(CONV_SCHEMA)
    db.execute(MESSAGES_SCHEMA)
    for row in rows:
        conv_id, message_ts = row[0], row[1]
        parent = row[2] if len(row) > 2 else None
        db.execute(
            "INSERT INTO conversations (id, title, ip_address, parent_id) VALUES (?, ?, ?, ?)",
            (conv_id, conv_id, OWN_IP, parent),
        )
        if message_ts:
            db.execute(
                "INSERT INTO messages (id, conversation_id, role, content, timestamp) "
                "VALUES (?, ?, 'user', 'hi', ?)",
                (f"msg-{conv_id}-{message_ts}", conv_id, message_ts),
            )
    db.commit()
    return db


def _list_ids(monkeypatch, db, sort_by="accessed", sort_order="desc"):
    _, router = _load_conversations(monkeypatch, db)
    route = _route(router, "/api/conversations", "GET")
    result = asyncio.run(route.endpoint(_FakeRequest(), sort_by=sort_by, sort_order=sort_order))
    return [c["id"] for c in result["conversations"]]


def _insert_message(db, conv_id, ts):
    db.execute(
        "INSERT INTO messages (id, conversation_id, role, content, timestamp) "
        "VALUES (?, ?, 'user', 'more', ?)",
        (f"m-{conv_id}-{ts}", conv_id, ts),
    )
    db.commit()


# ===== flat, work-based order =====


def test_accessed_sort_desc_newest_work_first_never_used_last(monkeypatch, quiet_security):
    db = _db_with(
        ("newest", "2026-02-01 10:00:00"),
        ("neverused", None),
        ("older", "2026-01-30 09:00:00"),
    )
    assert _list_ids(monkeypatch, db) == ["newest", "older", "neverused"]
    db.close()


def test_accessed_sort_asc_oldest_work_first_never_used_still_last(monkeypatch, quiet_security):
    """Never-used (no messages) sinks to the bottom in BOTH directions - the pinned NULL key."""
    db = _db_with(
        ("newest", "2026-02-01 10:00:00"),
        ("neverused", None),
        ("older", "2026-01-30 09:00:00"),
    )
    assert _list_ids(monkeypatch, db, sort_order="asc") == ["older", "newest", "neverused"]
    db.close()


def test_accessed_sort_is_flat_no_branch_rollup(monkeypatch, quiet_security):
    """A busy CHILD no longer lifts its parent: every workspace is placed by its OWN last
    activity, so the flat list interleaves parents and children freely."""
    db = _db_with(
        ("roota", "2026-01-02 08:00:00"),
        ("leafa1", "2026-02-01 12:00:00", "roota"),
        ("rootb", "2026-01-20 08:00:00"),
    )
    assert _list_ids(monkeypatch, db) == ["leafa1", "rootb", "roota"]
    assert _list_ids(monkeypatch, db, sort_order="asc") == ["roota", "rootb", "leafa1"]
    db.close()


def test_accessed_sort_uses_newest_message_of_a_workspace(monkeypatch, quiet_security):
    """Ordering looks at the LAST message, not the first: more work keeps a workspace on top."""
    db = _db_with(
        ("chatty", "2026-01-01 08:00:00"),
        ("quiet", "2026-01-05 08:00:00"),
    )
    assert _list_ids(monkeypatch, db) == ["quiet", "chatty"]
    _insert_message(db, "chatty", "2026-02-02 08:00:00")
    assert _list_ids(monkeypatch, db) == ["chatty", "quiet"]
    db.close()


def test_accessed_sort_asc_and_desc_differ_on_equal_timestamps(monkeypatch, quiet_security):
    """Same-second work must still flip between asc and desc (created_at then id tie-break)."""
    db = _db_with(
        ("wsone", "2026-02-01 10:00:00"),
        ("wstwo", "2026-02-01 10:00:00"),
    )
    desc = _list_ids(monkeypatch, db)
    asc = _list_ids(monkeypatch, db, sort_order="asc")
    assert desc == list(reversed(asc)) and desc != asc
    db.close()


def test_created_sort_still_uses_created_at(monkeypatch, quiet_security):
    """The flat recency order must not disturb the default sort."""
    db = _db_with(("aaa", "2026-02-01 10:00:00"), ("bbb", None))
    assert sorted(_list_ids(monkeypatch, db, sort_by="created")) == ["aaa", "bbb"]
    db.close()


# ===== a click is not work =====


def test_opening_and_marking_seen_do_not_move_a_workspace(monkeypatch, quiet_security):
    """Looking at a workspace must not reorder the list: neither GET /{id}/messages nor
    POST /{id}/seen writes any recency value any more."""
    db = _db_with(
        ("worked", "2026-02-01 10:00:00"),
        ("browsed", "2026-01-01 10:00:00"),
    )
    db.execute("UPDATE conversations SET unread_finished = 1 WHERE id = 'browsed'")
    db.commit()

    _, router = _load_conversations(monkeypatch, db)
    asyncio.run(_route(router, "/messages", "GET").endpoint("browsed", _FakeRequest()))
    asyncio.run(_route(router, "/seen", "POST").endpoint("browsed", _FakeRequest()))

    # the visit cleared the glow ...
    assert db.execute("SELECT unread_finished FROM conversations WHERE id='browsed'").fetchone()[0] == 0
    # ... and moved nothing: the order is unchanged.
    assert _list_ids(monkeypatch, db) == ["worked", "browsed"]
    db.close()


# ===== schema: the click stamp is gone =====


def _stub_db_manager(monkeypatch, path):
    manager = ModuleType("app.db_manager")
    manager.init_db_manager = lambda p: None
    manager.get_db_connection = lambda: sqlite3.connect(str(path))
    manager.close_db_connection = lambda conn: conn.close()
    monkeypatch.setitem(sys.modules, "app.db_manager", manager)

    tree = ModuleType("app.workspace_tree")
    tree.migrate_workspace_ids = lambda cursor: None
    monkeypatch.setitem(sys.modules, "app.workspace_tree", tree)

    cfg = ModuleType("client_config")
    cfg.MODEL_NAME = "test-model"
    monkeypatch.setitem(sys.modules, "client_config", cfg)


def test_fresh_schema_has_no_last_accessed_and_indexes_messages(tmp_path, monkeypatch):
    db_path = tmp_path / "fresh.db"
    _stub_db_manager(monkeypatch, db_path)

    database = load_module("CLIENT/app/database.py", "_database_access_test")
    database.init_db(str(db_path))

    check = sqlite3.connect(str(db_path))
    try:
        cols = [r[1] for r in check.execute("PRAGMA table_info(conversations)").fetchall()]
        assert "last_accessed" not in cols
        indexes = {r[1] for r in check.execute("PRAGMA index_list(messages)").fetchall()}
        assert "idx_messages_conversation" in indexes
    finally:
        check.close()


def test_migration_drops_legacy_last_accessed(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(str(db_path))
    legacy.execute(
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT, ip_address TEXT, "
        "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, last_accessed TIMESTAMP DEFAULT NULL)"
    )
    legacy.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT)")
    legacy.execute("INSERT INTO conversations (id, title, ip_address) VALUES ('oldwsac', 'Old', '1.2.3.4')")
    legacy.commit()
    legacy.close()

    _stub_db_manager(monkeypatch, db_path)
    database = load_module("CLIENT/app/database.py", "_database_access_test")
    database.init_db(str(db_path))

    check = sqlite3.connect(str(db_path))
    try:
        cols = [r[1] for r in check.execute("PRAGMA table_info(conversations)").fetchall()]
        assert "last_accessed" not in cols
        # the workspace itself survives the upgrade
        assert check.execute("SELECT title FROM conversations WHERE id='oldwsac'").fetchone()[0] == "Old"
        indexes = {r[1] for r in check.execute("PRAGMA index_list(messages)").fetchall()}
        assert "idx_messages_conversation" in indexes
    finally:
        check.close()


# ===== static contract =====


def test_static_contracts():
    controls = (_REPO_ROOT / "CLIENT/static/ui/workspace-sidebar-controls.js").read_text(encoding="utf-8")
    assert '<option value="accessed">' in controls
    assert "Access Time" in controls

    conv = (_REPO_ROOT / "CLIENT/app/routers/conversations.py").read_text(encoding="utf-8")
    assert "accessed" in conv
    assert "last_used" in conv
    assert "last_accessed" not in conv

    # the accessed list is drawn FLAT: one branch call carrying the whole conversation list
    manager = (_REPO_ROOT / "CLIENT/static/ui/conversation-manager.js").read_text(encoding="utf-8")
    assert "this._renderBranch(null, this.container, 1, conversations)" in manager
    assert "flat ? '0px'" in manager
    assert "_scheduleSortRefresh() {" in manager   # the deferred re-sort helper exists
    assert "ACCESS_REFRESH_DELAY" not in manager    # the click-driven refresh is gone

    # a send (real work) is what triggers the re-sort
    message = (_REPO_ROOT / "CLIENT/static/ui/message.js").read_text(encoding="utf-8")
    assert "_scheduleSortRefresh" in message
