"""SQLite schema initialization and migrations for COOLEMS CLIENT.

Creates the conversations/messages tables on first run (anchored to
config.DB_PATH) and applies additive column migrations (file_contents,
ip_address, color, parent_id, workspace_note). All connections go through
app.db_manager (WAL mode, busy timeout, foreign keys enabled).
"""

import logging

from client_config import MODEL_NAME
from app.db_manager import get_db_connection, init_db_manager
from app.workspace_tree import migrate_workspace_ids

logger = logging.getLogger("COOLEMS.Database")


TURN_LOG_SCHEMA = """
                CREATE TABLE IF NOT EXISTS turn_log (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    message_id TEXT DEFAULT NULL,
                    payload TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (conversation_id) REFERENCES conversations (id)
                )
            """


def _create_turn_log_table(cursor) -> None:
    """Create the cycle-history table and its lookup index (idempotent).

    turn_log is a CHILD of conversations: one row per agentic turn, holding the
    collapsed cycle block the UI renders on reload. Because app/db_manager enforces
    foreign keys on every connection, deleting a workspace must clear these rows
    first - see app/websocket/turn_ops.delete_conversation_rows().
    """
    cursor.execute(TURN_LOG_SCHEMA)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_turn_log_conversation ON turn_log (conversation_id)"
    )


def _safe_sql_literal(value: str) -> str:
    """Wrap a string in single quotes, escaping embedded single quotes by doubling.

    SQLite has no parameter binding for DDL DEFAULT values, so this is the only
    safe way to interpolate a dynamic default (e.g. MODEL_NAME) into CREATE TABLE.
    Only single quotes are escaped - slashes, colons and backslashes need no
    escaping inside a SQL string literal.
    """
    return "'" + value.replace("'", "''") + "'"


DOWNLOAD_JOBS_SCHEMA = """
                CREATE TABLE IF NOT EXISTS download_jobs (
                    id TEXT PRIMARY KEY,
                    url TEXT,
                    filename TEXT,
                    dir TEXT,
                    status TEXT DEFAULT 'queued',
                    created_at REAL,
                    updated_at REAL,
                    attempt INTEGER DEFAULT 1,
                    pid INTEGER,
                    downloaded_bytes INTEGER DEFAULT 0,
                    total_bytes INTEGER,
                    speed_bps INTEGER DEFAULT 0,
                    eta_s REAL,
                    error TEXT,
                    started_at REAL,
                    finished_at REAL,
                    owner_ip TEXT
                )
            """

# Single row (id=1) describing the detached download worker: its pid and a heartbeat it
# refreshes every couple of seconds. Worker liveness is therefore a database fact instead
# of a heartbeat file on disk.
DOWNLOAD_WORKER_SCHEMA = """
                CREATE TABLE IF NOT EXISTS download_worker (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    pid INTEGER,
                    started_at REAL,
                    heartbeat_at REAL
                )
            """

# Canonical column order of download_jobs - shared with the downloads router so the SELECT
# list and the row dicts can never drift apart.
DOWNLOAD_JOB_COLUMNS = (
    "id", "url", "filename", "dir", "status", "created_at", "updated_at", "attempt",
    "pid", "downloaded_bytes", "total_bytes", "speed_bps", "eta_s", "error",
    "started_at", "finished_at", "owner_ip",
)

# Console-panel history store (2026-12-16): one row per shell command the USER typed in
# the Console prompt (source = 'command'), keyed by workspace (conversation_id).
# working_root = directory the command RAN in (shown in the prompt line);
# cwd_after    = directory the shell was left in when it finished (NULL when unknown),
#                which is where the NEXT console command starts.
CONSOLE_LOG_SCHEMA = """
                CREATE TABLE IF NOT EXISTS console_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL DEFAULT '',
                    working_root TEXT,
                    cwd_after TEXT,
                    source TEXT NOT NULL DEFAULT 'command',
                    command TEXT,
                    output TEXT,
                    status TEXT NOT NULL DEFAULT 'running',
                    exit_code INTEGER,
                    started_at REAL,
                    finished_at REAL
                )
            """
CONSOLE_LOG_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_console_log_conv ON console_log (conversation_id, id)"
)
CONSOLE_LOG_COLUMNS = (
    "id", "conversation_id", "working_root", "cwd_after", "source", "command", "output",
    "status", "exit_code", "started_at", "finished_at",
)


def _create_download_jobs_table(cursor) -> None:
    """Create the background-download tables and their recency index (idempotent).

    download_jobs is the ONLY store of the download feature: one row per transfer holding
    url, target path, status, bytes, speed, ETA, attempt, pid, error and timestamps. It is
    the queue, the live progress store and the history at once - there is no state file.
    download_worker holds the detached worker's pid + heartbeat. No foreign key: job rows
    are global, not owned by a conversation/workspace - owner_ip (the client that queued
    the job) is what the downloads router checks per request.
    """
    cursor.execute(DOWNLOAD_JOBS_SCHEMA)
    cursor.execute(DOWNLOAD_WORKER_SCHEMA)
    cursor.execute("PRAGMA table_info(download_jobs)")
    job_cols = {row[1] for row in cursor.fetchall()}
    if "owner_ip" not in job_cols:
        # (2026-12-18) ownership column for the downloads router (existing databases)
        cursor.execute("ALTER TABLE download_jobs ADD COLUMN owner_ip TEXT")
        logger.info("Added owner_ip column to download_jobs")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_download_jobs_created ON download_jobs (created_at)"
    )


def _rebuild_console_log_table(cursor, existing_columns) -> None:
    """Rebuild a console_log table whose columns predate the current schema (2026-12-16).

    An earlier build created console_log as (id TEXT, conversation_id, kind, command,
    output, status, created_at, finished_at, duration_s). CREATE TABLE IF NOT EXISTS
    silently kept that table, so every console_store statement failed ("no such column:
    working_root") -> the panel showed "Console history store is unavailable" and an empty
    log. The rows are copied into the current table (id gets a new AUTOINCREMENT value,
    created_at -> started_at, kind -> source; columns the old table never had stay NULL).
    """
    cursor.execute("DROP INDEX IF EXISTS idx_console_log_conv")
    cursor.execute("DROP INDEX IF EXISTS idx_console_log_conversation")
    cursor.execute("ALTER TABLE console_log RENAME TO console_log_legacy")
    cursor.execute(CONSOLE_LOG_SCHEMA)
    select_exprs = [
        "conversation_id" if "conversation_id" in existing_columns else "''",
        "working_root" if "working_root" in existing_columns else "NULL",
        "cwd_after" if "cwd_after" in existing_columns else "NULL",
        "kind" if "kind" in existing_columns
        else ("source" if "source" in existing_columns else "'command'"),
        "command" if "command" in existing_columns else "''",
        "output" if "output" in existing_columns else "''",
        "status" if "status" in existing_columns else "'done'",
        "exit_code" if "exit_code" in existing_columns else "NULL",
        "created_at" if "created_at" in existing_columns
        else ("started_at" if "started_at" in existing_columns else "NULL"),
        "finished_at" if "finished_at" in existing_columns else "NULL",
    ]
    cursor.execute(
        "INSERT INTO console_log (conversation_id, working_root, cwd_after, source, command, "
        "output, status, exit_code, started_at, finished_at) SELECT " + ", ".join(select_exprs)
        + " FROM console_log_legacy ORDER BY rowid"
    )
    cursor.execute("DROP TABLE console_log_legacy")
    logger.info("Rebuilt legacy console_log table in the current schema")


def _create_console_log_table(cursor) -> None:
    """Create (or migrate) the Console-panel history table (idempotent, 2026-12-16).

    One row per console command, keyed by conversation_id so the UI shows the history of
    the workspace it is working in. No foreign key: rows are cleaned up with the workspace
    by turn_ops, and an orphan row must never block a workspace delete. An existing table
    with an older column set is rebuilt by _rebuild_console_log_table before the index is
    (re)created.
    """
    cursor.execute("PRAGMA table_info(console_log)")
    existing_columns = {row[1] for row in cursor.fetchall()}
    if existing_columns and existing_columns != set(CONSOLE_LOG_COLUMNS):
        _rebuild_console_log_table(cursor, existing_columns)
    cursor.execute(CONSOLE_LOG_SCHEMA)
    cursor.execute(CONSOLE_LOG_INDEX)


def init_db(db_path: str):
    """Initialize the database with required tables."""
    logger.info("Initializing database...")

    init_db_manager(db_path)

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")

        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='messages'")
        table_exists = cursor.fetchone()

        if not table_exists:
            model_default = _safe_sql_literal(MODEL_NAME)
            cursor.execute(f"""
                CREATE TABLE conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT,
                    model TEXT DEFAULT {model_default},
                    system_prompt TEXT DEFAULT 'You are an AI assistant.',
                    ip_address TEXT DEFAULT 'unknown',
                    working_root TEXT DEFAULT NULL,
                    color TEXT DEFAULT NULL,
                    parent_id TEXT REFERENCES conversations(id) ON DELETE RESTRICT,
                    unread_finished INTEGER NOT NULL DEFAULT 0,
                    workspace_note TEXT DEFAULT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute("""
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
            """)
            _create_turn_log_table(cursor)
            _create_download_jobs_table(cursor)
            _create_console_log_table(cursor)   # Console panel history (2026-12-16)
            logger.info("Created fresh database tables")
        else:
            cursor.execute("PRAGMA table_info(messages)")
            cols = [c[1] for c in cursor.fetchall()]
            if "file_contents" not in cols:
                cursor.execute("ALTER TABLE messages ADD COLUMN file_contents TEXT")
                logger.info("Added file_contents column to messages")
            # (2026-11-08, user request) steering messages are LOOP WORK, not chat messages.
            # The flag is what lets the UI skip those rows on a reload and show them inside
            # the turn's loop-history block instead. Legacy rows stay 0 (real prompts).
            if "is_steer" not in cols:
                cursor.execute("ALTER TABLE messages ADD COLUMN is_steer INTEGER DEFAULT 0")
                logger.info("Added is_steer column to messages")
            cursor.execute("PRAGMA table_info(conversations)")
            conv_cols = [c[1] for c in cursor.fetchall()]
            # Legacy per-conversation agent mode was removed (2026-08-24): it is now a
            # global UI toggle, so drop the old column from pre-existing databases.
            if "agent_mode" in conv_cols:
                cursor.execute("ALTER TABLE conversations DROP COLUMN agent_mode")
                logger.info("Dropped legacy per-conversation agent_mode column (now a global UI toggle)")
            if "ip_address" not in conv_cols:
                cursor.execute("ALTER TABLE conversations ADD COLUMN ip_address TEXT DEFAULT 'unknown'")
                logger.info("Added ip_address column to conversations")
            # Per-chat working root (2026-08-29): stores which working folder was used for this chat.
            # NULL = legacy chat -> clicking it keeps the currently active working root (no-op).
            if "working_root" not in conv_cols:
                cursor.execute("ALTER TABLE conversations ADD COLUMN working_root TEXT DEFAULT NULL")
                logger.info("Added working_root column to conversations")
            if "color" not in conv_cols:
                cursor.execute("ALTER TABLE conversations ADD COLUMN color TEXT DEFAULT NULL")
                logger.info("Added color column to conversations")
            # Cycle history for pre-existing databases (added 2026-12-04).
            _create_turn_log_table(cursor)
            # Background download jobs store (added 2026-12-08, user request): every
            # transfer queued through tools/web_interact/download_file.py is mirrored here
            # by the downloads router so the panel serves live data from the database and
            # history survives restarts. Idempotent - safe on existing databases.
            _create_download_jobs_table(cursor)
            # Console panel history (2026-12-16): idempotent, safe on existing databases.
            _create_console_log_table(cursor)
            if "parent_id" not in conv_cols:
                cursor.execute(
                    "ALTER TABLE conversations ADD COLUMN parent_id TEXT "
                    "REFERENCES conversations(id) ON DELETE RESTRICT"
                )
            # (2026-11-24) persistent "finished & unread" flag: the sidebar glows a
            # workspace whose task ended until the user opens it. Legacy rows default to 0
            # (no surprise glow after upgrading).
            if "unread_finished" not in conv_cols:
                cursor.execute(
                    "ALTER TABLE conversations ADD COLUMN unread_finished INTEGER NOT NULL DEFAULT 0"
                )
                logger.info("Added unread_finished column to conversations")
            # (2026-11-27, user request) free-text "workspace info" note. It is a column of the
            # workspace ROW on purpose: the note is then deleted together with the workspace by
            # the plain DELETE in turn_ops.delete_conversation_rows - no child row to orphan.
            # Legacy rows stay NULL (the UI reads NULL as an empty note).
            if "workspace_note" not in conv_cols:
                cursor.execute("ALTER TABLE conversations ADD COLUMN workspace_note TEXT DEFAULT NULL")
                logger.info("Added workspace_note column to conversations")
            # Sidebar "Access Time" sort: it now orders by the newest MESSAGE of a
            # workspace (see routers/conversations.py), so the click stamp this column
            # held is gone. Drop it from upgraded databases - nothing reads it anymore.
            if "last_accessed" in conv_cols:
                cursor.execute("ALTER TABLE conversations DROP COLUMN last_accessed")
                logger.info("Dropped last_accessed column from conversations")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_conversations_parent ON conversations(parent_id)")
        # The workspace list resolves each workspace's last-use moment with a correlated
        # MAX(messages.timestamp) lookup; without this index that is a full scan per row.
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id)"
        )
        # (2026-12-15) the history loader walks the newest messages first
        # (ORDER BY timestamp DESC, rowid DESC LIMIT n); this composite index serves
        # that order directly instead of sorting the whole conversation. A legacy
        # messages table without a timestamp column has nothing to order by - skip it.
        cursor.execute("PRAGMA table_info(messages)")
        message_columns = [column[1] for column in cursor.fetchall()]
        if "timestamp" in message_columns:
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_conversation_ts "
                "ON messages(conversation_id, timestamp)"
            )
        migrate_workspace_ids(cursor)
        conn.commit()
        logger.info("Database initialized successfully")
    except Exception as e:
        logger.error(f"Database initialization failed: {e}")
        raise
    finally:
        conn.close()
