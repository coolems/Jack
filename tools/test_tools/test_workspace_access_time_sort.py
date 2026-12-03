"""Regression coverage for the sidebar "Access Time" sort (2026-02, user request).

The sort dropdown gains a fourth category: order workspaces by when they were LAST OPENED,
so the user can see the access order at a glance. The single source of truth is
conversations.last_accessed:

  * database.py adds the column (fresh schema + legacy migration, NULL for old rows);
  * GET /{id}/messages stamps it with CURRENT_TIMESTAMP - opening a workspace IS the
    access event, and every open goes through that route;
  * GET /api/conversations accepts sort_by=accessed and orders by that column
    (NULL = never opened sorts last in DESC via "last_accessed IS NULL" first-key).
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
    last_accessed TIMESTAMP DEFAULT NULL,
    ip_address TEXT,
    working_root TEXT,
    color TEXT,
    parent_id TEXT,
    unread_finished INTEGER DEFAULT 0,
    workspace_note TEXT DEFAULT NULL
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
    """In-memory DB holding CONV_SCHEMA plus the given (id, last_accessed) rows.

    Optional keyword-style rows: pass a 4th element for parent_id.
    """
    db = sqlite3.connect(":memory:")
    db.execute(CONV_SCHEMA)
    db.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, "
               "content TEXT, media_urls TEXT, file_contents TEXT, is_steer INTEGER DEFAULT 0, "
               "timestamp TIMESTAMP)")
    for row in rows:
        conv_id, last_accessed = row[0], row[1]
        parent = row[2] if len(row) > 2 else None
        db.execute(
            "INSERT INTO conversations (id, title, ip_address, last_accessed, parent_id) VALUES (?, ?, ?, ?, ?)",
            (conv_id, conv_id, OWN_IP, last_accessed, parent),
        )
    db.commit()
    return db


# ===== migration =====


def test_migration_adds_last_accessed_to_legacy_db(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(str(db_path))
    legacy.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT, ip_address TEXT)")
    legacy.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT)")
    legacy.execute("INSERT INTO conversations (id, title, ip_address) VALUES ('oldwsac', 'Old', '1.2.3.4')")
    legacy.commit()
    legacy.close()

    manager = ModuleType("app.db_manager")
    manager.init_db_manager = lambda path: None
    manager.get_db_connection = lambda: sqlite3.connect(str(db_path))
    manager.close_db_connection = lambda conn: conn.close()
    monkeypatch.setitem(sys.modules, "app.db_manager", manager)

    tree = ModuleType("app.workspace_tree")
    tree.migrate_workspace_ids = lambda cursor: None
    monkeypatch.setitem(sys.modules, "app.workspace_tree", tree)

    cfg = ModuleType("client_config")
    cfg.MODEL_NAME = "test-model"
    monkeypatch.setitem(sys.modules, "client_config", cfg)

    database = load_module("CLIENT/app/database.py", "_database_access_test")
    database.init_db(str(db_path))

    check = sqlite3.connect(str(db_path))
    try:
        cols = [r[1] for r in check.execute("PRAGMA table_info(conversations)").fetchall()]
        assert "last_accessed" in cols
        # A workspace from before the upgrade stays NULL (never opened -> sorts last).
        assert check.execute("SELECT last_accessed FROM conversations WHERE id='oldwsac'").fetchone()[0] is None
    finally:
        check.close()


# ===== GET /api/conversations?sort_by=accessed =====


def _list_ids(monkeypatch, db, sort_by, sort_order):
    _, router = _load_conversations(monkeypatch, db)
    route = _route(router, "/api/conversations", "GET")
    result = asyncio.run(route.endpoint(_FakeRequest(), sort_by=sort_by, sort_order=sort_order))
    return [c["id"] for c in result["conversations"]]


def test_accessed_sort_desc_newest_first_never_opened_last(monkeypatch, quiet_security):
    db = _db_with(
        ("newest", "2026-02-01 10:00:00"),
        ("neverope", None),
        ("olderacc", "2026-01-30 09:00:00"),
    )
    assert _list_ids(monkeypatch, db, "accessed", "desc") == ["newest", "olderacc", "neverope"]
    db.close()


def test_accessed_sort_asc_oldest_first_never_opened_still_last(monkeypatch, quiet_security):
    """Never-opened (NULL) sinks to the bottom in BOTH directions - the pinned NULL key."""
    db = _db_with(
        ("newest", "2026-02-01 10:00:00"),
        ("neverope", None),
        ("olderacc", "2026-01-30 09:00:00"),
    )
    assert _list_ids(monkeypatch, db, "accessed", "asc") == ["olderacc", "newest", "neverope"]
    db.close()


def test_created_sort_still_uses_created_at(monkeypatch, quiet_security):
    """The new option must not disturb the default: created stays on created_at."""
    db = _db_with(("aaa", "2026-02-01 10:00:00"), ("bbb", None))
    # created_at is the INSERT-time CURRENT_TIMESTAMP (identical second); desc on equal
    # values is stable enough for this contract - both ids must simply come back.
    assert sorted(_list_ids(monkeypatch, db, "created", "desc")) == ["aaa", "bbb"]
    db.close()


# ===== subtree rollup: opening a leaf floats its whole branch =====


def _roots_in_order(monkeypatch, db, sort_order):
    """Root rows in the order the frontend tree builder would see them."""
    _, router = _load_conversations(monkeypatch, db)
    route = _route(router, "/api/conversations", "GET")
    result = asyncio.run(route.endpoint(_FakeRequest(), sort_by="accessed", sort_order=sort_order))
    convs = result["conversations"]
    ids = {c["id"] for c in convs}
    return [c["id"] for c in convs if c["parent_id"] not in ids]


def test_accessed_sort_leaf_access_floats_whole_branch(monkeypatch, quiet_security):
    """rootA itself was opened long ago, but its leaf was opened most recently:
    the ENTIRE rootA branch must sit above rootB (newest-in-branch decides)."""
    db = _db_with(
        ("roota", "2026-01-02 08:00:00"),
        ("leafa1", "2026-02-01 12:00:00", "roota"),
        ("rootb", "2026-01-20 08:00:00"),
    )
    assert _roots_in_order(monkeypatch, db, "desc") == ["roota", "rootb"]
    assert _roots_in_order(monkeypatch, db, "asc") == ["rootb", "roota"]
    db.close()


def test_accessed_sort_never_opened_branch_sinks_under_opened_sibling(monkeypatch, quiet_security):
    """Within one parent's children, a never-opened child sorts after opened siblings
    in BOTH directions (it lands at the tail of the flat list)."""
    db = _db_with(
        ("parentr", "2026-01-01 08:00:00"),
        ("kidopen", "2026-01-05 08:00:00", "parentr"),
        ("kidnever", None, "parentr"),
    )
    _, router = _load_conversations(monkeypatch, db)
    route = _route(router, "/api/conversations", "GET")
    for order in ("desc", "asc"):
        result = asyncio.run(route.endpoint(_FakeRequest(), sort_by="accessed", sort_order=order))
        kids = [c["id"] for c in result["conversations"] if c["parent_id"] == "parentr"]
        assert kids[-1] == "kidnever", f"{order}: {kids}"
    db.close()


def test_accessed_sort_asc_and_desc_differ_on_equal_timestamps(monkeypatch, quiet_security):
    """Same-second last_accessed must still flip between asc and desc (tie-breaks)."""
    db = _db_with(
        ("wsone", "2026-02-01 10:00:00"),
        ("wstwo", "2026-02-01 10:00:00"),
    )
    desc = _roots_in_order(monkeypatch, db, "desc")
    asc = _roots_in_order(monkeypatch, db, "asc")
    assert desc == list(reversed(asc)) and desc != asc
    db.close()


# ===== opening a workspace stamps last_accessed =====


def test_get_messages_stamps_last_accessed(monkeypatch, quiet_security):
    db = _db_with(("ownwsac", None))

    _, router = _load_conversations(monkeypatch, db)
    route = _route(router, "/messages", "GET")
    asyncio.run(route.endpoint("ownwsac", _FakeRequest()))

    stamped = db.execute("SELECT last_accessed FROM conversations WHERE id='ownwsac'").fetchone()[0]
    assert stamped is not None
    db.close()


# ===== static contract =====


def test_static_contracts():
    controls = (_REPO_ROOT / "CLIENT/static/ui/workspace-sidebar-controls.js").read_text(encoding="utf-8")
    assert '<option value="accessed">' in controls
    assert "Access Time" in controls

    conv = (_REPO_ROOT / "CLIENT/app/routers/conversations.py").read_text(encoding="utf-8")
    assert "accessed" in conv
    assert "last_accessed" in conv

    database = (_REPO_ROOT / "CLIENT/app/database.py").read_text(encoding="utf-8")
    assert "last_accessed" in database


def test_seen_post_never_rerenders_inside_the_double_click_window():
    """Renaming a workspace is a double-click on the row title (ConversationManager binds
    'dblclick' -> startRename). Opening a workspace POSTs /seen and that POST stamps
    last_accessed, so the sidebar wants a refresh - but rendering it immediately replaces
    every row node, the second click lands on a NEW element and the rename never opens.
    The refresh must therefore be deferred past the double-click window and cancelled by
    startRename."""
    import re

    manager = (_REPO_ROOT / "CLIENT/static/ui/conversation-manager.js").read_text(encoding="utf-8")

    # The immediate reload after the seen POST is the regression: it must be gone.
    assert ".then(() => { if (typeof loadConversations === 'function') loadConversations(); })" not in manager
    assert "this._scheduleAccessRefresh()" in manager

    delay = re.search(r"ConversationManager\.ACCESS_REFRESH_DELAY = (\d+)", manager)
    assert delay, "deferred refresh delay must be defined"
    assert int(delay.group(1)) > 500, "delay must outlive the OS double-click threshold"

    # Starting a rename drops any pending refresh.
    dblclick_block = manager.split("title.addEventListener('dblclick'", 1)[1].split("});", 1)[0]
    assert "_cancelAccessRefresh()" in dblclick_block
    assert "startRename" in dblclick_block

    # And a refresh never fires while a rename input is on screen.
    schedule = manager.split("_scheduleAccessRefresh() {", 1)[1].split("_cancelAccessRefresh() {", 1)[0]
    assert "chat-rename-input" in schedule
