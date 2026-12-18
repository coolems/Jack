import contextvars

# ---------------------------------------------------------------------------
# Per-turn attached-image registry (2026-08-26)
#
# Lets delivered tool code use the CURRENT TURN's uploaded image bytes DIRECTLY
# without a disk round-trip -- exactly the same pixels that ride on the user
# message for vision. The CLIENT registers them once per turn in logic/agentic.py.
#
# LIFETIME: set at the start of every chat turn and CLEARED when the turn ends
# (set_current_turn_attachments() with empty values). A stale image from an older
# turn must never be transcribed by mistake, so lookups return {} for any filename
# that was not registered on the CURRENT turn.
# ---------------------------------------------------------------------------

# PER-TASK ISOLATION (2026-12-15 M7): this used to be a module-level dict shared by the
# whole process, so two concurrent turns (or a sub-agent) overwrote each other's images.
# It is now a ContextVar, published by AgentTurnContext.activate() with reset tokens.
# Tools run in copied contexts (asyncio tasks / to_thread), so each turn sees ONLY its own.
_current_turn_attachments_ctx = contextvars.ContextVar(
    "_current_turn_attachments", default=None
)


def build_turn_attachments(image_data=None, image_paths=None) -> dict:
    """Build the {saved_filename: base64} map for one turn's uploaded images."""
    mapping = {}
    if image_data and image_paths:
        for b64, path in zip(image_data, image_paths):
            if not isinstance(b64, str) or len(b64) < 100:
                continue
            name = (path or '').split('/')[-1]
            if name:
                mapping[name] = b64
    return mapping


def turn_attachments_scope(mapping) -> contextvars.Token:
    """Set this task's attachment map and return the token for reset (M7)."""
    return _current_turn_attachments_ctx.set(dict(mapping or {}))


def reset_turn_attachments_scope(token) -> None:
    """Restore the previous task attachment map (paired with turn_attachments_scope)."""
    _current_turn_attachments_ctx.reset(token)


def set_current_turn_attachments(image_data=None, image_paths=None) -> None:
    """Register the images attached to the CURRENT task/turn (base64 + saved name).

    image_data is a list of raw base64 strings and image_paths a parallel list of
    '/files/<savedname>' entries (both come from process_media_files()). Passing
    empty/None values clears THIS task's registry only (other tasks unaffected).

    Args:
        image_data: Optional[list[str]] - raw base64 strings, no MIME prefix.
        image_paths: Optional[list[str]] - '/files/<name>' entries matching image_data order.
    """
    _current_turn_attachments_ctx.set(build_turn_attachments(image_data, image_paths))


def get_current_turn_attachments() -> dict:
    """Return {saved_filename: base64} for the images attached to the CURRENT task/turn.

    Used by transcribe_image(): when a model asks to transcribe an image that was
    just uploaded, its pixels are already in memory -- use them directly instead of
    re-reading the file from disk (same bytes, zero I/O). Returns {} for filenames
    not registered in this context.
    """
    return dict(_current_turn_attachments_ctx.get() or {})

"""Shared utilities module for all COOLEMS tools.

This is the SINGLE SOURCE of truth for utility functions used by tool code.
On SERVER: imported normally via sys.modules['tools.utils'].
On CLIENT: sent as source text and installed in-memory by dynamic_loader.

Contains:
  - Path resolution & validation helpers (delegates to path_guard where needed)
  - File type detection (text vs image extensions)  
  - Image encoding utilities
  - Working root management
  - User role management for tool security guardrails
  - Size limits constants
"""

import base64
import contextvars
import logging
import os
import re
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants used by tools
# ---------------------------------------------------------------------------

# UNIT CONTRACT (2026-11-14, code-review B2): these are the SERVER-side tool
# limits. MAX_FILE_SIZE / MAX_WRITE_SIZE are BYTE counts (f.read(n),
# len(content)); MAX_TEXT_CONTENT_SIZE is a CHARACTER count - it is passed as
# read_text_file(max_chars=...) and applied to the decoded string, so it is
# deliberately NOT a byte limit and must not be compared with os.path.getsize.
#
# CLIENT-side twin: CLIENT/app/utils/common/file_io.py exposes the same names
# with BYTE units (FILE_MAX_SIZE_BYTES 100MB upload cap,
# FILE_MAX_TEXT_CONTENT_BYTES 500KB, FILE_MAX_WRITE_BYTES 10MB). The value
# differences are intentional: the agent tool path keeps payloads small (10MB
# read / 10MB write), while the UI upload path accepts larger bodies (100MB).
MAX_FILE_SIZE: int = 10 * 1024 * 1024              # 10 MB max file read size (BYTES)
MAX_TEXT_CONTENT_SIZE: int = 500_000                # Max chars for text content extraction (CHARS)
MAX_WRITE_SIZE: int = 10 * 1024 * 1024             # 10 MB max write size (BYTES)

TEXT_EXTENSIONS: set = {
    '.txt', '.md', '.py', '.js', '.ts', '.html', '.css', '.json', '.xml',
    '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.sh', '.bat',
    '.ps1', '.sql', '.csv', '.log', '.env', '.gitignore', '.dockerfile',
    '.rst', '.tex', '.c', '.cpp', '.h', '.hpp', '.java', '.go', '.rs',
    '.rb', '.php', '.swift', '.kt', '.scala', '.lua', '.r', '.m',
}

IMAGE_EXTENSIONS: set = {
    '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp', '.svg', '.tiff', '.tif',
}

EXCLUDED_FOLDERS: set = {
    '__pycache__', 'node_modules', '.git', '.venv', 'venv', 'env',
    '.vscode', '.idea', '.pytest_cache', '.mypy_cache',
}


# ---------------------------------------------------------------------------
# LINE-ENDING POLICY (2026-10-23)
#
# The repository ships .gitattributes with "* text=auto eol=lf"; GitHub stores LF.
# Tools that write text used to preserve whatever mix the model supplied, and on
# Windows text-mode writes translated "\n" to CRLF (and "\r\n" to "\r\r\n"). The
# result was noisy/full-file diffs and at least one corrupted source file.
#
# Policy:
#   * every text file is normalized to LF before it is written;
#   * .bat/.cmd are the ONLY exception -- cmd.exe needs CRLF, matching .gitattributes;
#   * "\r\r\n" is treated as one newline (it is a double-translation artifact), so
#     the normalizer also repairs files that were already corrupted.
# ---------------------------------------------------------------------------

CRLF_LINE_ENDING_SUFFIXES = (".bat", ".cmd")


def normalize_line_endings(text, filename: str = "") -> str:
    """Return *text* with the repository's line-ending policy applied.

    Args:
        text: The text to normalize. Non-str input is returned unchanged.
        filename: Optional target file name; a .bat/.cmd suffix selects CRLF.

    Returns:
        The normalized text. Files without any newline are returned byte-identical.
    """
    if not isinstance(text, str) or ("\n" not in text and "\r" not in text):
        return text
    # Collapse CR runs before LF FIRST: "\r\r\n" is a double-translation artifact,
    # not two line breaks. Then any remaining lone CR becomes a line break.
    text = re.sub(r"\r+\n", "\n", text)
    text = text.replace("\r", "\n")
    lowered = (filename or "").lower()
    if lowered.endswith(CRLF_LINE_ENDING_SUFFIXES):
        text = text.replace("\n", "\r\n")
    return text


def line_ending_name(filename: str = "") -> str:
    """Return 'CRLF' or 'LF' for the policy that applies to *filename*."""
    return "CRLF" if (filename or "").lower().endswith(CRLF_LINE_ENDING_SUFFIXES) else "LF"


# NOTE (2026-08-19): the Windows extended-length prefix helper that used to live here was
# deleted together with the inline fallback security checks -- it now lives ONLY in the
# canonical module tools/path_guard.py (_strip_extended_length_prefix), which every path check
# delegates to. Keeping a second copy here is how the two implementations drifted.


# ---------------------------------------------------------------------------
# Working root management - PER-WORKSPACE, database as source of truth (2026-10-09)
#
# The old design kept ONE .working_root.json file for the whole process; switching
# workspaces in the UI overwrote it and every other workspace's tools silently broke.
# Now:
#   * Each conversation ("workspace") has its own working_root column in the CLIENT
#     database (conversations.working_root). The CLIENT resolves the active value per
#     turn from that row (app/utils/common/working_root.py) and publishes it here via
#     set_current_working_root() - a contextvars.ContextVar, so concurrent workspaces
#     never see each other's folder.
#   * Fallback: when nothing is set for the current context (no active turn / legacy
#     caller), get_working_root() returns the CLIENT start folder (COOLEMS_CLIENT_ROOT,
#     published by desktop.py at startup) - never the repo root - and on the SERVER
#     (no such variable) the repo containing this tools/ directory. A valid, stable
#     default instead of a crash.
# This module never reads or writes .working_root.json anymore; that file no longer
# exists.

def _working_root_fallback() -> str:
    """Fallback used only when no per-turn root has been published for this context.

    On the CLIENT the start folder is published as COOLEMS_CLIENT_ROOT by desktop.py
    at startup, so that (the folder the client was started from) is the default. On the
    SERVER (no such variable) the repo containing this tools/ directory is used.
    """
    client_root = os.environ.get("COOLEMS_CLIENT_ROOT", "").strip()
    if client_root:
        return os.path.normpath(client_root)
    # This file lives at <repo>/CLIENT/tools/builtin/utils.py: four levels up is <repo>.
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

_working_root_ctx = contextvars.ContextVar("_current_working_root", default=None)


def set_current_working_root(path) -> None:
    """Publish *path* as the working root for the CURRENT turn/context (None clears it).

    Called once per chat turn by CLIENT logic/agentic_mode() with the value resolved
    from that conversation's DB row. contextvars carry it into asyncio.to_thread() and
    create_task(), so every tool executed during the turn - sync or async - resolves
    exactly this workspace's folder, even when several workspaces run concurrently.

    Args:
        path: Absolute directory to use for this turn, or None to clear back to fallback.
    """
    resolved = os.path.normpath(os.path.abspath(path)) if path else None
    _working_root_ctx.set(resolved)

def working_root_scope(path) -> contextvars.Token:
    """Publish *path* for the current task and return the token for reset (M7).

    Unlike set_current_working_root() this can be nested: reset_working_root_scope(token)
    restores the parent turn's root instead of clearing it to the fallback.
    """
    resolved = os.path.normpath(os.path.abspath(path)) if path else None
    return _working_root_ctx.set(resolved)


def reset_working_root_scope(token) -> None:
    """Restore the previous task working root (paired with working_root_scope)."""
    _working_root_ctx.reset(token)


def get_published_working_root() -> Optional[str]:
    """Return the working root PUBLISHED for the current context, or None.

    Deliberately has NO fallback: a None result means "no root was published for
    this turn" and is a different fact from "a root was substituted". Callers
    that must fail loudly instead of guessing (run_tests root resolution) use
    this; callers that need a usable default keep using get_working_root().
    """
    return _working_root_ctx.get()


# ---------------------------------------------------------------------------
# Workspace owner ip - per-turn ContextVar (2026-12-18)
#
# The workspace's owner client IP (conversations.ip_address) is published for the
# duration of a turn the same way the working root is. Rows a turn creates OUTSIDE any
# request context (background download jobs) are stamped with it, so the downloads
# router can tell whose job a row is. None = nothing was published for this context.
# ---------------------------------------------------------------------------

_owner_ip_ctx = contextvars.ContextVar("_current_owner_ip", default=None)


def owner_ip_scope(owner_ip) -> contextvars.Token:
    """Publish the workspace owner's client IP for the current task (nested-safe)."""
    return _owner_ip_ctx.set(str(owner_ip) if owner_ip else None)


def reset_owner_ip_scope(token) -> None:
    """Restore the previous owner ip (paired with owner_ip_scope)."""
    _owner_ip_ctx.reset(token)


def get_current_owner_ip() -> Optional[str]:
    """Owner client IP published for this turn, or None when none was published."""
    return _owner_ip_ctx.get()


def get_working_root() -> str:
    """Return the working root for the CURRENT context.

    Resolution order
      1. The ContextVar of the current task/context - set per turn from the active
         workspace's conversations.working_root DB row (per-workspace isolation).
      2. Client start folder / repo-root fallback when no workspace context is active.

    An active workspace never falls back to a different directory.
    """
    ctx_wr = _working_root_ctx.get()
    if ctx_wr is not None:
        return ctx_wr
    fallback = _working_root_fallback()
    logger.debug(f"Working root not set for this context - using fallback: {fallback}")
    return fallback

def set_working_root(path) -> None:
    """Set the working root for the current context (tests / direct callers).

    The production writer is CLIENT-side: POST /api/working_root persists per-workspace
    values to the database and agentic_mode() publishes them via
    set_current_working_root(). This function only updates THIS process's context value
    it never touches disk.

    Raises:
        ValueError: if *path* is empty or not an existing directory.
    """
    if not path or not str(path).strip():
        raise ValueError("Cannot set working root: empty path")
    resolved = os.path.abspath(str(path))
    if not os.path.isdir(resolved):
        raise ValueError(f"Cannot set working root: directory does not exist: {resolved}")
    set_current_working_root(resolved)

# ---------------------------------------------------------------------------
# SCRATCH-FILE POLICY (2026-11-09, user request)
#
# The working_root TOP level is repo content. Nothing temporary may land there:
#   * plan files            -> <working_root>/.temp/plans/
#   * scratch/diagnostic    -> <working_root>/.temp/            (tmp_, temp_, scratch_, *.tmp)
#   * generated images      -> <working_root>/.temp/images/
#   * desktop/browser shots -> <working_root>/.temp/screenshots/
#   * capped tool output    -> <working_root>/.temp/spill/      (search_tools/_search_core)
#   * python_exec temp/logs -> <working_root>/.temp/            (exec_tools pins TEMP/TMPDIR)
#
# This section is the SINGLE SOURCE OF TRUTH for that classification. write_file
# redirects a scratch/plan name written at the root; the readers/editors fall back
# to the same home so a bare name ('plan_x.md') still resolves. Explicit `path`
# arguments always win - the redirect only applies to root-level writes.
# ---------------------------------------------------------------------------

TEMP_DIR_NAME: str = ".temp"
PLANS_DIR_NAME: str = "plans"
SCRATCH_IMAGES_DIR: str = ".temp/images"
SCRATCH_SCREENSHOTS_DIR: str = ".temp/screenshots"

PLAN_PREFIX: str = "plan_"
SCRATCH_PREFIXES: tuple = ("tmp_", "temp_", "scratch_")
SCRATCH_SUFFIXES: tuple = (".tmp",)


def _bare_name(filename) -> str:
    """Bare basename of *filename* (''), tolerant of None / a path being passed."""
    return os.path.basename(str(filename or "").strip())


def is_plan_filename(filename) -> bool:
    """True for a plan file name: 'plan_<stamp>.md' or 'plan_<stamp>_continue.md'.

    Only .md counts - 'plan_notes.txt' is a normal file, and a plan name nested in a
    path is matched on its basename.
    """
    name = _bare_name(filename)
    return name.startswith(PLAN_PREFIX) and name.lower().endswith(".md")


def is_scratch_filename(filename) -> bool:
    """True for a temporary/scratch name: tmp_, temp_, scratch_ prefixes or .tmp suffix.

    Deliberately narrow so real repo files are never redirected: 'temp.py' is a module,
    'temp_out.json' is scratch.
    """
    name = _bare_name(filename).lower()
    if not name:
        return False
    if name.endswith(SCRATCH_SUFFIXES):
        return True
    return name.startswith(SCRATCH_PREFIXES)


def temp_dir(working_root: Optional[str] = None) -> str:
    """<working_root>/.temp - the scratch home (created on demand by callers).

    The root is used as given (get_working_root() already returns a normalized
    absolute path); no abspath() here so a caller-supplied root never gets
    re-rooted against the process CWD.
    """
    root = working_root or get_working_root()
    return os.path.join(root, TEMP_DIR_NAME)


def plans_dir(working_root: Optional[str] = None) -> str:
    """<working_root>/.temp/plans - where every plan file belongs."""
    return os.path.join(temp_dir(working_root), PLANS_DIR_NAME)


def scratch_dir_for(filename, working_root: Optional[str] = None) -> Optional[str]:
    """Directory a scratch file belongs in, or None when it is ordinary repo content."""
    if is_plan_filename(filename):
        return plans_dir(working_root)
    if is_scratch_filename(filename):
        return temp_dir(working_root)
    return None


def locate_scratch_file(filename, working_root: Optional[str] = None) -> Optional[str]:
    """Find a bare plan/scratch name inside its .temp home, or None.

    Lets read_file/edit_file/delete_file resolve 'plan_x.md' after write_file
    redirected it. Never returns a path outside working_root.
    """
    home = scratch_dir_for(filename, working_root)
    if not home:
        return None
    candidate = os.path.normpath(os.path.join(home, _bare_name(filename)))
    return candidate if os.path.isfile(candidate) else None


def locate_scratch_image(filename, working_root: Optional[str] = None) -> Optional[str]:
    """Find a bare image name in .temp/images then .temp/screenshots, or None."""
    root = working_root or get_working_root()
    name = _bare_name(filename)
    if not name:
        return None
    for sub in (SCRATCH_IMAGES_DIR, SCRATCH_SCREENSHOTS_DIR):
        candidate = os.path.normpath(os.path.join(root, sub, name))
        if os.path.isfile(candidate):
            return candidate
    return None


def is_root_level_path(path: str) -> bool:
    """True when *path* means the working_root itself ('' / '.' / 'root')."""
    cleaned = (path or "").strip()
    return not cleaned or cleaned == "." or cleaned.lower() == "root"


# ---------------------------------------------------------------------------
# User role store (ContextVar + legacy global)
#
# FIX (2026-05-28): Added to resolve admin role correctly in python_exec tool.
# Previously missing, causing all users to default to "user" role and get
# blocked by security guardrails even when authenticated as admin.
#
# CURRENT ARCHITECTURE (verified 2026-08-28): the SERVER is a just relay -- it
# never executes tools; every tool runs in the CLIENT sandbox, where the profile
# role arrives as the injected global CURRENT_USER_ROLE (shipped in
# tools_response.config_constants). This store therefore has NO live production
# consumer: it exists for tests and direct callers that need an isolated,
# per-task role value.
#
# FIX (2026-08-19) - PER-TASK ISOLATION via contextvars:
#   The old design kept ONE module-level value for the whole process, so with two
#   concurrent clients the LAST authenticated identity silently applied to
#   EVERYONE's tool execution. A contextvars.ContextVar carries the value along
#   with the calling task/context instead -- concurrent contexts get isolated
#   values automatically. The module-level global is kept as a LEGACY FALLBACK
#   ONLY: it still serves non-async callers and existing tests that set it
#   directly from a plain thread.
# ---------------------------------------------------------------------------

_current_user_role_ctx = contextvars.ContextVar("_current_user_role", default=None)
# LEGACY FALLBACK (see header): last value written process-wide; consulted only when
# the current asyncio context has no role of its own. Never a source for async callers.
_current_user_role: Optional[str] = None


def set_current_user_role(role: str) -> None:
    """Store a user role in this store (see header).

        Writes BOTH the per-task ContextVar AND the legacy module global. In the live
        architecture no production code path calls this: CLIENT-side tools read their
        role from the injected CURRENT_USER_ROLE global. Kept for tests and direct
        callers that need a per-task isolated role value.

    Args:
        role: The user's role string (e.g., 'admin', 'power_user', 'user')
    """
    global _current_user_role
    _current_user_role_ctx.set(role)
    _current_user_role = role  # legacy fallback for non-async callers/tests
    logger.debug(f"Current user role set to: {role}")


# ---------------------------------------------------------------------------
# python_exec blocked-libs set store (per-profile constraints shipped from SERVER)
    # FIX (2026-08-20): profiles.json references a blocked-libs JSON file per role.
    # The SERVER loads it and ships the list with tools_response
    # ("python_exec_blocked_libs"); on the CLIENT -- where python_exec actually
    # executes -- the value arrives as the injected global PYTHON_EXEC_BLOCKED_LIBS
    # (dynamic_loader compiles tools with config_constants in globals()).
    # CURRENT ARCHITECTURE (verified 2026-08-28): the SERVER never executes tools, so
    # this store has NO live production consumer; it exists for tests and direct
    # callers. The broken path-scope-guard sibling of these functions was removed on
    # 2026-08-28 (its ContextVar/global were never defined -> NameError on every
    # call, and no profile key or injection ever fed it).
#
# FIX (2026-08-19) - PER-CONNECTION ISOLATION via contextvars:
#   Same treatment as the role store above. The per-task ContextVar is the value
#   async callers read (isolated per WS connection); the module-level global stays
#   only as a legacy fallback for non-async callers/tests. Without this, one
#   client's profile set (e.g. an admin's EMPTY allow-all list) would leak into
#   every other concurrent client's python_exec guardrails.
# ---------------------------------------------------------------------------

_current_python_exec_blocked_libs_ctx = contextvars.ContextVar(
    "_current_python_exec_blocked_libs", default=None
)
# LEGACY FALLBACK (see header): last value written process-wide; consulted only when
# the current asyncio context has no set of its own. Never a source for async callers.
_current_python_exec_blocked_libs: Optional[list] = None


def _clean_blocked_libs(modules) -> list:
    """Normalize a blocked-libs input to a clean list of module-name strings."""
    return [str(m).strip() for m in modules if isinstance(m, str) and m.strip()]


def set_python_exec_blocked_libs(modules) -> None:
    """Store a python_exec blocked-libs list in this store (see header).

        Writes BOTH the per-task ContextVar (what async callers read) AND the legacy
        module global, mirroring set_current_user_role().

        Accepts a list of module names; an EMPTY list is meaningful -- it means "no
        restrictions at all" and is stored as-is. Pass None to clear back to the
        built-in defaults. Live CLIENT tools read their set from the injected
        PYTHON_EXEC_BLOCKED_LIBS global, not from this store.
    """
    global _current_python_exec_blocked_libs
    if modules is None:
        cleaned = None
    else:
        cleaned = _clean_blocked_libs(modules)
    _current_python_exec_blocked_libs_ctx.set(cleaned)
    _current_python_exec_blocked_libs = cleaned  # legacy fallback for non-async callers/tests
    logger.debug(f"python_exec blocked-libs set updated: {len(_current_python_exec_blocked_libs or [])} module(s)")


def get_python_exec_blocked_libs():
    """Return the stored python_exec blocked-libs list, or None for built-in defaults.

        Resolution order (FIX): ContextVar of the current task first
        (per-connection isolation), then the legacy module global, then None.

        Returns:
            list -- module names to block on import (empty list = allow everything)
            None -- no per-profile set available -> caller uses its built-in default blocklist
    """
    stored = _current_python_exec_blocked_libs_ctx.get()
    if stored is not None:
        return stored
    return _current_python_exec_blocked_libs

# NOTE (2026-08-28): the former set/get_python_exec_path_scope_guard() pair was
    # removed -- its ContextVar and module global were never defined in this module,
    # so both functions raised NameError on every call. Nothing ever wired them up:
    # no profile key exists, no tools_response field ships such a flag, and the
    # CLIENT injects no PYTHON_EXEC_PATH_SCOPE_GUARD global. The path-scope guardrail
    # is gated by the per-profile blocked-libs set alone (see python_exec.py).

# ---------------------------------------------------------------------------

def validate_filename(filename: str, label: str = "Filename") -> None:
    """Validate that a filename contains no path traversal or separators.

    Args:
        filename: The filename to validate.
        label: Label for error messages.

    Raises:
        ValueError: If the filename is invalid.
    """
    if not filename or not filename.strip():
        raise ValueError(f"{label} cannot be empty")
    
    # Strip whitespace
    cleaned = filename.strip()
    
    # Check for path separators (prevent directory traversal)
    if os.sep in cleaned:
        raise ValueError(f"{label} must not contain path separators: {filename!r}")
    if '/' in cleaned:
        raise ValueError(f"{label} must not contain forward slashes: {filename!r}")
    
    # Check for .. traversal
    if '..' in cleaned.split(os.sep):
        raise ValueError(f"{label} must not contain '..': {filename!r}")
    
    # Reject null bytes and control characters
    if '\x00' in cleaned:
        raise ValueError(f"{label} contains null byte")


def resolve_path_to_dir(working_root: str, path: str = "") -> str:
    """Resolve *path* to a directory inside *working_root*.

    Delegates to path_guard.resolve_path_to_dir for security validation.

    Args:
        working_root: The base allowed directory.
        path: Relative or absolute path to resolve. Empty string means working_root itself.

    Returns:
        Resolved absolute directory path.

    Raises:
        ValueError: If the resolved path escapes working_root.
    """
    try:
        from tools.path_guard import resolve_path_to_dir as _pg_resolve
        return _pg_resolve(working_root, path)
    except ImportError:
        # FAIL-CLOSED (2026-08-19): no inline re-implementation. A weaker second copy of the
        # containment check would silently drift from the canonical one in tools/path_guard.py
        # (this exact divergence already happened: this fallback lacked _has_leading_drive_letter
        # and returned un-normalized paths). path_guard is delivered to the CLIENT via
        # shared_sources, so a missing module means a broken deployment -- refuse loudly.
        raise RuntimeError(
            "path security module 'tools.path_guard' is unavailable - refusing to resolve "
            f"path {path!r} without canonical validation (fail-closed). Check that shared "
            "modules were delivered/installed correctly."
        )

def guard_path_inside_working_root(
    filepath: str,
    working_root: Optional[str] = None,
    label: str = "File path",
) -> None:
    """Ensure *filepath* is inside *working_root*. Raises ``ValueError`` if not.

    Delegates to path_guard.guard_path_inside_working_root for security validation.
    """
    wr = working_root or get_working_root()
    try:
        from tools.path_guard import guard_path_inside_working_root as _pg_guard
        _pg_guard(filepath, wr, label)
    except ImportError:
        # FAIL-CLOSED (2026-08-19): see resolve_path_to_dir above -- no weaker inline copy.
        raise RuntimeError(
            "path security module 'tools.path_guard' is unavailable - refusing to validate "
            f"{label} {filepath!r} without canonical validation (fail-closed)."
        )


# ---------------------------------------------------------------------------
# File type detection
# ---------------------------------------------------------------------------

def is_text_file(filepath: str) -> bool:
    """Check if a file has a text-like extension."""
    ext = os.path.splitext(filepath)[1].lower()
    return ext in TEXT_EXTENSIONS


def is_image_file(filepath: str) -> bool:
    """Return True when *filepath* looks like an image.

    Extension is the fast, primary signal; when the extension is unknown (e.g. a
    '.bin' blob whose mime was not mapped) the first bytes are sniffed so a file
    that is actually PNG/JPEG/GIF/BMP still counts as an image.
    """
    ext = os.path.splitext(filepath)[1].lower()
    if ext in IMAGE_EXTENSIONS:
        return True
    return _sniff_image_magic(filepath)


#: Magic-number signatures checked only when a file's extension is unknown (a blob
#: saved as '.bin'). Kept in a tuple so the sniff stays dependency-free.
_IMAGE_MAGIC_BYTES = (
    (b"\x89PNG\r\n\x1a\n",),
    (b"\xff\xd8\xff",),
    (b"GIF87a",),
    (b"GIF89a",),
    (b"BM",),
)


def _sniff_image_magic(filepath: str) -> bool:
    """Best-effort magic-byte sniff for images without a known extension."""
    try:
        if not os.path.isfile(filepath):
            return False
        with open(filepath, "rb") as f:
            head = f.read(16)
    except OSError:
        return False
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    return any(head.startswith(sig) for (sig,) in _IMAGE_MAGIC_BYTES)


# ---------------------------------------------------------------------------
# Image utilities
# ---------------------------------------------------------------------------

def encode_image_to_base64(image_path: str) -> Optional[str]:
    """Read an image file and return its base64-encoded string.

    Args:
        image_path: Absolute path to the image file.

    Returns:
        Base64 encoded string of the file content, or None on failure.
    """
    try:
        with open(image_path, 'rb') as f:
            data = f.read(MAX_FILE_SIZE)
        return base64.b64encode(data).decode('ascii')
    except Exception as e:
        logger.error(f"Failed to encode image {image_path}: {e}")
        return None


def read_text_file(filepath: str, max_chars: int = MAX_TEXT_CONTENT_SIZE) -> Optional[str]:
    """Read a text file with size limit.

    Args:
        filepath: Absolute path to the text file.
        max_chars: Maximum characters to read (default 500k).

    Returns:
        File content as string, or None on failure.
    """
    try:
        with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
            content = f.read(max_chars)
        return content
    except Exception as e:
        logger.error(f"Failed to read text file {filepath}: {e}")
        return None


def get_file_info(filepath: str) -> dict:
    """Get basic file metadata.

    Returns a dict with keys: name, ext, size_bytes, is_text, is_image.
    """
    stat = os.stat(filepath) if os.path.exists(filepath) else None
    
    return {
        'name': os.path.basename(filepath),
        'ext': os.path.splitext(filepath)[1].lower(),
        'size_bytes': stat.st_size if stat else 0,
        'is_text': is_text_file(filepath),
        'is_image': is_image_file(filepath),
    }


# ---------------------------------------------------------------------------
# File search (delegates to path_guard.secure_find_file)
# ---------------------------------------------------------------------------

def find_file(
    filename: str,
    working_root: Optional[str] = None,
    project_root: Optional[str] = None,
) -> Optional[str]:
    """Search for *filename* inside allowed directories.

    Delegates to path_guard.secure_find_file which never returns paths outside
    the allowed directories (defense in depth).

    Args:
        filename: Name of the file to find (may include relative subpath).
        working_root: Base directory for search. Uses global if None.
        project_root: Secondary search directory (optional).

    Returns:
        Absolute path to found file, or None if not found.
    """
    wr = working_root or get_working_root()
    
    try:
        from tools.path_guard import secure_find_file as _pg_find
        return _pg_find(filename, wr, project_root)
    except ImportError:
        # FAIL-CLOSED (2026-08-19): see resolve_path_to_dir above -- no weaker inline copy.
        raise RuntimeError(
            "path security module 'tools.path_guard' is unavailable - refusing to search for "
            f"file {filename!r} without canonical validation (fail-closed)."
        )


# ---------------------------------------------------------------------------
# File access validation (delegates to path_guard.validate_file_access)
# ---------------------------------------------------------------------------

def validate_file_access(
    filepath: str,
    working_root: Optional[str] = None,
    label: str = "File",
) -> str:
    """Validate that a file EXISTS and can be safely accessed.
    Delegates to path_guard.validate_file_access for security validation.
    path_guard.validate_file_access ALWAYS requires existence, so ``must_exist=False``
    callers would still get FileNotFoundError. The parameter is removed rather than
    implemented - no caller in the repo ever passed it, and a "validate a path that may not
    exist" mode would need a different function (containment-only), not a flag that lies
    about behaviour.
    """
    wr = working_root or get_working_root()
    
    try:
        from tools.path_guard import validate_file_access as _pg_validate
        # path_guard.validate_file_access takes (filepath, working_root, label)
        # It ALWAYS checks existence internally, so must_exist is handled by the guard itself
        return _pg_validate(filepath, wr, label)
    except ImportError:
        # FAIL-CLOSED (2026-08-19): see resolve_path_to_dir above -- no weaker inline copy.
        raise RuntimeError(
            "path security module 'tools.path_guard' is unavailable - refusing to validate "
            f"{label} {filepath!r} without canonical validation (fail-closed)."
        )
