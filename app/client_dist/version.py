"""CLIENT version stamp: ONE hash of the files the SERVER owns in CLIENT/.

At every startup the SERVER walks its own CLIENT folder, hashes each owned file and
combines the per-file hashes into one final hash:

    final = sha256("\\n".join(f"{relpath}:{file_sha256}" for sorted relpaths))

That final hash is written into CLIENT/client_version.txt (it travels with the CLIENT
copy) and kept in memory (with the sorted owned-file list) for the auth handshake and
the update stream. The update also carries keep_spec(): the small set of dir names,
file names and suffixes the CLIENT must keep - the frozen updater wipes everything
else in the CLIENT folder before pulling the new files.

The CLIENT never hashes anything: it reads the stamp and presents it in the auth frame.
The SERVER compares it here (version_status) and every answer carries:
    client_update_required - the presented stamp differs from the SERVER's own hash
                             (a missing stamp counts as different)
    client_hash            - the SERVER's own final hash

Never hashed / never sent / never deleted (user + runtime data, by construction):
  - directories: venv, any 'runtimes' dir (tools/runtimes), __pycache__, .temp, logs,
    certs, caches (.pytest_cache/.ruff_cache/.mypy_cache), .git, node_modules,
    client_updater (the frozen updater)
  - prefixes: providers/llama (OCR runtime DLLs ~800 MiB, provisioned separately)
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
    "webview_data",     # WebView2 runtime cache (per machine, recreated by the shell)
})

# User/runtime files that must survive an update (compared lowercase).
EXCLUDED_FILE_NAMES = frozenset({
    "settings.json",
    ".api_client_keys.json",
    "addons.json",
    "mcp_servers.json",
    "search_engines.json",
    VERSION_FILENAME,
    "pending.json",
    "client_files.txt",  # legacy wipe list (older SERVERs): never hashed/sent again
})

EXCLUDED_SUFFIXES = (
    ".db", ".db-wal", ".db-shm", ".db-journal", ".sqlite", ".sqlite3",
    ".pyc", ".pyo", ".log", ".tmp",
)

# Exact POSIX relative prefixes never part of the SERVER-owned set (any depth below
# the prefix). The OCR llama runtime DLLs (~800 MiB) are per-machine payload
# provisioned separately and chunked - they must never enter the hash or the
# one-frame-per-file update stream (WS cap is 10 MiB).
EXCLUDED_PREFIXES = ("providers/llama",)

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


def _is_excluded_prefix(rel: str) -> bool:
    """True when the POSIX relative path is inside an exact EXCLUDED_PREFIXES prefix."""
    return any(rel == prefix or rel.startswith(prefix + "/") for prefix in EXCLUDED_PREFIXES)


def managed_files(root: str) -> list[str]:
    """Sorted POSIX-style relative paths of every file the SERVER owns under *root*."""
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in EXCLUDED_DIR_NAMES)
        for name in filenames:
            if not _is_owned(name):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if _is_excluded_prefix(rel):
                continue
            files.append(rel)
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


def keep_spec() -> dict:
    """What the CLIENT keeps when the frozen updater wipes the rest of its folder.

    Sent inside the client_update_started frame: {'dirs': [...], 'names': [...],
    'suffixes': [...]}. Exactly the exclusions that define the SERVER-owned set, so
    a CLIENT update keeps user config, databases, logs, caches and the updater.
    """
    return {
        "dirs": sorted(EXCLUDED_DIR_NAMES),
        "names": sorted(EXCLUDED_FILE_NAMES),
        "suffixes": list(EXCLUDED_SUFFIXES),
        "prefixes": sorted(EXCLUDED_PREFIXES),
    }


def refresh_client_version(root: str | None = None) -> str:
    """Recompute the version, write the stamp file, keep the result in memory.

    Called once at SERVER startup. Returns the final hash.
    """
    root = root or client_dir()
    final, files = compute_client_hash(root)
    try:
        with open(os.path.join(root, VERSION_FILENAME), "w", encoding="utf-8", newline="\n") as f:
            f.write(final + "\n")
    except OSError as e:
        logger.error("[CLIENT-DIST] Could not write the version file into %s: %s", root, e)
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
