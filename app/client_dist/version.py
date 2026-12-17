"""CLIENT version stamp: ONE hash of the files the SERVER owns in CLIENT/.

At every startup the SERVER walks its own CLIENT folder, hashes each owned file and
combines the per-file hashes into one final hash:

    final = sha256("\\n".join(f"{relpath}:{file_sha256}" for sorted relpaths))

That final hash is written into CLIENT/client_version.txt (it travels with the CLIENT
copy) and the sorted owned-file list into CLIENT/client_files.txt (the paths an update
wipes, streams and rewrites). Both are kept in memory for the auth handshake.

The CLIENT never hashes anything: it reads the stamp and presents it in the auth frame.
The SERVER compares it here (version_status) and every answer carries:
    client_update_required - the presented stamp differs from the SERVER's own hash
                             (a missing stamp counts as different)
    client_hash            - the SERVER's own final hash

Never hashed / never sent / never deleted (user + runtime data, by construction):
  - directories: venv, any 'runtimes' dir (tools/runtimes), __pycache__, .temp, logs,
    certs, caches (.pytest_cache/.ruff_cache/.mypy_cache), .git, node_modules,
    client_updater (the frozen updater), webview_data (the desktop shell's WebView2 profile)
  - files: user config (settings.json, .api_client_keys.json, addons.json,
    mcp_servers.json, search_engines.json), the stamp/list files themselves,
    pending.json, databases and logs (*.db, *.db-wal, *.db-shm, *.db-journal,
    *.sqlite*), compiled/temp files (*.pyc, *.pyo, *.log, *.tmp)
"""

import hashlib
import logging
import os

logger = logging.getLogger("COOLEMS.ClientDist")

VERSION_FILENAME = "client_version.txt"
FILES_FILENAME = "client_files.txt"

# Directory names that are never part of the SERVER-owned set (any depth).
EXCLUDED_DIR_NAMES = frozenset({
    "venv",
    "__pycache__",
    ".temp",
    "logs",
    "certs",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".git",
    "node_modules",
    "client_updater",   # the frozen updater: never hashed, never sent, never wiped
    "runtimes",         # tools/runtimes (shipped separately, per machine)
    "webview_data",     # WebView2 profile of the desktop shell (desktop.py storage_path):
                        # runtime data, locked while the client runs - never hashed/sent/wiped
})

# User/runtime files that must survive an update (compared lowercase).
EXCLUDED_FILE_NAMES = frozenset({
    "settings.json",
    ".api_client_keys.json",
    "addons.json",
    "mcp_servers.json",
    "search_engines.json",
    VERSION_FILENAME,
    FILES_FILENAME,
    "pending.json",
})

EXCLUDED_SUFFIXES = (
    ".db", ".db-wal", ".db-shm", ".db-journal", ".sqlite", ".sqlite3",
    ".pyc", ".pyo", ".log", ".tmp",
)

# Process-wide state: the folder the SERVER owns, its final hash and the owned-file list.
_state = {"client_dir": None, "hash": "", "files": []}


def client_dir() -> str:
    """CLIENT folder the SERVER owns (default: <repo root>/CLIENT)."""
    if _state["client_dir"]:
        return _state["client_dir"]
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(repo_root, "CLIENT")


def set_client_dir(path: str) -> None:
    """Point at another CLIENT folder (tests / non-default layout) and drop cached state."""
    _state["client_dir"] = path
    _state["hash"] = ""
    _state["files"] = []


def reset_for_tests() -> None:
    """Forget the cached hash and the folder override."""
    _state["client_dir"] = None
    _state["hash"] = ""
    _state["files"] = []


def _is_owned(filename: str) -> bool:
    """True when *filename* belongs to the SERVER-owned set (see module docstring)."""
    low = filename.lower()
    if low in EXCLUDED_FILE_NAMES:
        return False
    return not low.endswith(EXCLUDED_SUFFIXES)


def managed_files(root: str) -> list[str]:
    """Sorted POSIX-style relative paths of every file the SERVER owns under *root*."""
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIR_NAMES)
        for name in filenames:
            if not _is_owned(name):
                continue
            full = os.path.join(dirpath, name)
            files.append(os.path.relpath(full, root).replace(os.sep, "/"))
    files.sort()
    return files


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_client_hash(root: str) -> tuple[str, list[str]]:
    """(final_hash, owned relative paths) for the CLIENT folder at *root*."""
    files = managed_files(root)
    lines = []
    for rel in files:
        lines.append(f"{rel}:{_sha256_file(os.path.join(root, rel))}")
    final = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    return final, files


def refresh_client_version(root: str | None = None) -> str:
    """Recompute the version, write the two stamp files, keep the result in memory.

    Called once at SERVER startup. Returns the final hash. When the SERVER has no CLIENT
    folder to distribute (the SERVER UI replaced the local CLIENT), the hash stays empty:
    version_status() then never flags clients as outdated.
    """
    root = root or client_dir()
    if not os.path.isdir(root):
        logger.info("[CLIENT-DIST] no CLIENT folder at %s - client update checking disabled", root)
        _state["client_dir"] = root
        _state["hash"] = ""
        _state["files"] = []
        return ""
    final, files = compute_client_hash(root)
    try:
        with open(os.path.join(root, VERSION_FILENAME), "w", encoding="utf-8", newline="\n") as f:
            f.write(final + "\n")
        with open(os.path.join(root, FILES_FILENAME), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(files) + ("\n" if files else ""))
    except OSError as e:
        logger.error("[CLIENT-DIST] Could not write the version files into %s: %s", root, e)
    _state["client_dir"] = root
    _state["hash"] = final
    _state["files"] = list(files)
    logger.info("[CLIENT-DIST] CLIENT version %s (%d file(s))", final[:16], len(files))
    return final


def current_hash() -> str:
    """The SERVER's final hash (computed once and kept; lazy on first use)."""
    if not _state["hash"]:
        try:
            refresh_client_version()
        except OSError as e:
            logger.error("[CLIENT-DIST] Cannot hash the CLIENT folder: %s", e)
            return ""
    return _state["hash"]


def current_files() -> list[str]:
    """The SERVER-owned relative paths that produced the current hash."""
    current_hash()
    return list(_state["files"])


def version_status(presented_hash: str | None) -> dict:
    """Compare the CLIENT's stamp with the SERVER's own hash.

    Returns the two fields every answer carries (auth_ok / client_version_response).
    A missing SERVER hash means there is no CLIENT folder to compare against -> never
    flag clients as outdated.
    """
    server = current_hash()
    if not server:
        return {"client_update_required": False, "client_hash": ""}
    return {
        "client_update_required": (presented_hash or "") != server,
        "client_hash": server,
    }


def version_response(presented_hash: str | None, req_id: str | None = None) -> dict:
    """The full 'client_version_response' frame for the client_version_check request."""
    frame = {"type": "client_version_response"}
    if req_id is not None:
        frame["req_id"] = req_id
    frame.update(version_status(presented_hash))
    return frame
