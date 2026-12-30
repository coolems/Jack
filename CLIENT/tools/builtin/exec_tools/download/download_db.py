"""The ONE store of the background download system: the CLIENT database (stdlib only).

Every part of the feature talks to this module and nothing else:

    * ``download_jobs``   - one row per download holding EVERYTHING about it (url, target
      path, status, bytes, speed, ETA, attempt, pid, error, timestamps). It is the queue,
      the live progress store and the history at once: the ``status`` column is also the
      only control channel - a worker stops when its row is erased (deleted), parked
      (``paused``) or cancelled (``cancelled``) by the UI, and resumes when the UI puts it
      back to ``queued``.
    * ``download_worker`` - single row (id=1) with the detached worker's pid + heartbeat,
      so worker liveness is a database fact instead of a heartbeat file.

There are no side files: no state.json, no worker_heartbeat.json, no worker.log. The only
files this feature ever writes are the downloaded file itself and its ``.part`` while the
transfer runs.

DB path resolution is a RESOLUTION CHAIN, not a guess: the first candidate that EXISTS on
disk wins, in this order -

    1. ``$COOLEMS_DOWNLOAD_DB``            - explicit override (tests / unusual layouts)
    2. ``app.db_manager.get_db_path()``    - the exact file this process already has open
    3. ``client_config.config.DB_PATH``    - the CLIENT's configured database
    4. ``$COOLEMS_CLIENT_ROOT/chat_history.db`` and the workspace roots that may hold a
       CLIENT distribution (``<root>/chat_history.db``, ``<root>/CLIENT/chat_history.db``)

Nothing is created when no candidate exists: a missing database raises, because writing to
a brand-new empty database would split the store in two - exactly the failure this module
exists to prevent.

Delivered copies: shipped to CLIENTs as shared source ``exec_tools.download.download_db``, so it
must stay stdlib-only and must never import ``tools.*`` or ``app.*`` at module level.
"""

import os
import sqlite3

ENV_DB = "COOLEMS_DOWNLOAD_DB"
ENV_CLIENT_ROOT = "COOLEMS_CLIENT_ROOT"
DB_FILENAME = "chat_history.db"

# Where a download lands when the caller did not pick a directory (inside working_root).
DOWNLOADS_DIRNAME = ".temp"
DOWNLOADS_SUBDIR = "downloads"

# Canonical column order of download_jobs. app/database.py declares the same set.
JOB_COLUMNS = (
    "id", "url", "filename", "dir", "status", "created_at", "updated_at", "attempt",
    "pid", "downloaded_bytes", "total_bytes", "speed_bps", "eta_s", "error",
    "started_at", "finished_at", "owner_ip",
)

JOBS_DDL = """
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

WORKER_DDL = """
    CREATE TABLE IF NOT EXISTS download_worker (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        pid INTEGER,
        started_at REAL,
        heartbeat_at REAL
    )
"""

# Columns a pre-existing database may lack - ensure_schema adds them.
_MISSING_JOB_COLUMNS = {
    "started_at": "REAL",
    "owner_ip": "TEXT",
}


def _workspace_roots() -> list:
    """Candidate workspace folders for THIS process (never raises)."""
    roots = []

    def add(value):
        if not value:
            return
        try:
            path = os.path.normpath(str(value))
        except Exception:
            return
        if path and path not in roots:
            roots.append(path)

    try:
        from tools.utils import get_published_working_root
        add(get_published_working_root())
    except Exception:
        pass
    try:
        from tools.utils import get_working_root
        add(get_working_root())
    except Exception:
        pass
    try:
        from app.utils.common import get_working_root as _app_root
        add(_app_root())
    except Exception:
        pass
    # The folder containing tools/exec_tools/download -> the distribution root of
    # this copy (six levels up, not four: .../download -> exec_tools -> builtin ->
    # tools -> CLIENT -> repo root).
    add(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))))
    add(os.getcwd())
    return roots


def candidate_db_paths() -> list:
    """Absolute database paths this process may use, best first."""
    out = []

    def add(value):
        try:
            path = os.path.normpath(str(value))
        except Exception:
            return
        if path and path not in out:
            out.append(path)

    override = os.environ.get(ENV_DB, "").strip()
    if override:
        add(override)
    try:
        from app.db_manager import get_db_path
        add(get_db_path())
    except Exception:
        pass
    try:
        from client_config.config import DB_PATH
        add(DB_PATH)
    except Exception:
        pass
    client_root = os.environ.get(ENV_CLIENT_ROOT, "").strip()
    if client_root:
        add(os.path.join(client_root, DB_FILENAME))
    for root in _workspace_roots():
        add(os.path.join(root, DB_FILENAME))
        add(os.path.join(root, "CLIENT", DB_FILENAME))
    return out


def resolve_db_path() -> str:
    """Absolute path of the EXISTING download store database.

    Raises RuntimeError when no candidate exists - never creates one, because a fresh
    empty database elsewhere would silently split the store (the panel would read a
    different file than the worker writes).
    """
    candidates = candidate_db_paths()
    for path in candidates:
        try:
            if os.path.isfile(path):
                return path
        except OSError:
            continue
    raise RuntimeError(
        "download store database not found (looked for: "
        + ", ".join(candidates or ["<nothing>"]) + ")")


def connect(db_path: str) -> sqlite3.Connection:
    """Open the store with the settings a concurrent writer needs."""
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create both tables and add any column a legacy database is missing (idempotent)."""
    conn.execute(JOBS_DDL)
    conn.execute(WORKER_DDL)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(download_jobs)")}
    for name, definition in _MISSING_JOB_COLUMNS.items():
        if name not in existing:
            conn.execute(f'ALTER TABLE download_jobs ADD COLUMN "{name}" {definition}')
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_download_jobs_created ON download_jobs (created_at)")
    conn.commit()


def default_download_dir(working_root: str) -> str:
    """Default landing folder for downloads: <working_root>/.temp/downloads."""
    return os.path.join(working_root, DOWNLOADS_DIRNAME, DOWNLOADS_SUBDIR)
