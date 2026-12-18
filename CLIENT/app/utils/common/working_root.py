"""Working root management - PER-WORKSPACE, database as source of truth.

CONTRACT (rewritten):
  * The ONLY persistence for working roots is the CLIENT database: each conversation
    ("workspace") has its own ``conversations.working_root`` column.
  * Resolution per conversation: :func:`resolve_working_root_for_conv` returns the row's
    stored path when it still exists as a directory, otherwise the CLIENT folder itself -
    the directory the client was started from - a valid default until the user sets that
    workspace's own folder in the UI ("Working Folder" chip). The parent of CLIENT/ is
    never used: it silently handed the whole repository tree to the file tools.
  * There is exactly ONE in-memory variable holding the ACTIVE value per process:
    ``_WORKING_ROOT_CACHE``. It mirrors whichever workspace the UI has open right now, so
    HTTP file endpoints (which have no conversation context) operate on the folder of the
    currently viewed workspace. No other module may keep its own copy - they must call
    func:`get_working_root`.
  * Tools never read this cache: agentic_mode resolves the active turn's conversation
    row and publishes it via tools.utils.set_current_working_root (a ContextVar), so
    concurrent workspaces execute against their OWN folders.

"""

import logging
import os

logger = logging.getLogger("COOLEMS.Tools")


# This module sits at CLIENT/app/utils/common/ -> three levels up reach <CLIENT>.
_CLIENT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

# Fallback for workspaces without a stored value: the CLIENT folder itself. desktop.py
# chdir()s here before any project import, so this is exactly the folder the client was
# started from - never its parent (that default donated the whole repository to the tools).
_DEFAULT_ROOT = _CLIENT_DIR

# The ONE in-memory variable holding the ACTIVE working root (the workspace open in the UI).
_WORKING_ROOT_CACHE: str | None = None


class WorkspaceFolderMissing(RuntimeError):
    """A workspace's stored folder is gone; the caller must refuse, not substitute."""

    def __init__(self, path):
        super().__init__(path)
        self.path = path

    def __str__(self):
        return str(self.path)


def _default_root() -> str:
    """Start folder of this client (CLIENT/) - default for workspaces with no folder of their own."""
    return _DEFAULT_ROOT if os.path.isdir(_DEFAULT_ROOT) else os.getcwd()


# ---------------------------------------------------------------------------
# Database access (per-workspace rows)
# ---------------------------------------------------------------------------

def _write_conversation_working_root(conv_id: str, path: str | None) -> bool:
    """Write *path* onto the conversation row (None = clear). Returns True on success.

    Never raises - bookkeeping must not break the working-root change itself.
    A missing row is REFUSED: workspaces are created by POST /api/conversations with their
    owner stamped, and inventing an ownerless row here would leave a workspace no sidebar
    lists yet every client could reach.
    """
    if not conv_id or not str(conv_id).strip():
        return False
    try:
        from app.db_manager import get_db_connection, close_db_connection
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM conversations WHERE id = ?", (str(conv_id),))
            if cursor.fetchone() is None:
                logger.warning(
                    "Conversation %s missing in DB - refusing to create an ownerless row for its working_root",
                    str(conv_id)[:8],
                )
                return False
            cursor.execute(
                "UPDATE conversations SET working_root = ? WHERE id = ?",
                (path, str(conv_id)),
            )
            conn.commit()
            return True
        finally:
            close_db_connection(conn)
    except Exception as e:
        logger.warning(f"Could not persist working_root for conversation {conv_id}: {e}")
        return False


def _effective_stored_root(stored: str | None, conv_id: str | None = None) -> str | None:
    """Turn a stored conversations.working_root value into a usable folder, or None.

    None covers every unusable case - no value, blank, or a folder that has since vanished -
    so the caller decides the fallback. Logging is why conv_id is optional.
    """
    if stored is None:
        return None
    saved_path = str(stored).strip()
    if not saved_path:
        return None
    resolved = os.path.abspath(saved_path)
    if not os.path.isdir(resolved):
        logger.warning(
            "Stored working root for conversation %s does not exist: %s - falling back to the client start folder",
            str(conv_id)[:8] if conv_id else "-", resolved,
        )
        return None
    return resolved


def get_stored_working_root_value(conv_id: str | None) -> str | None:
    """The RAW ``conversations.working_root`` value of one workspace (no validation).

    Unlike :func:`get_conversation_working_root` this does NOT check that the folder still
    exists, so callers can tell "this workspace never chose a folder" (NULL/empty) apart
    from "the chosen folder is gone" - only the second case must be reported as broken.
    Never raises.
    """
    if not conv_id or not str(conv_id).strip():
        return None
    try:
        from app.db_manager import get_db_connection, close_db_connection
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT working_root FROM conversations WHERE id = ?", (str(conv_id).strip(),)
            )
            row = cursor.fetchone()
        finally:
            close_db_connection(conn)
    except Exception as e:
        logger.debug(f"Could not read working_root for conversation {conv_id}: {e}")
        return None

    if not row or row[0] is None:
        return None
    return str(row[0]).strip() or None


def get_conversation_working_root(conv_id: str | None) -> str | None:
    """Return the stored working root of one conversation, or None.

    Returns the absolute path only when the row has a value AND it still exists as a
    directory; every other case (no conv_id, missing row, NULL/empty value, vanished
    folder) yields None so callers can fall back to the client start folder. Never raises.
    """
    return _effective_stored_root(get_stored_working_root_value(conv_id), conv_id)


def get_conversation_owner_ip(conv_id: str | None) -> str | None:
    """Owner client IP recorded on the workspace row, or None when it cannot be read.

    The owner is stamped at creation (POST /api/conversations). A turn publishes it for
    its duration (tools.utils.owner_ip_scope) so rows created outside a request context -
    background download jobs - belong to the client that owns the workspace. Never raises.
    """
    if not conv_id or not str(conv_id).strip():
        return None
    try:
        from app.db_manager import get_db_connection, close_db_connection
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT ip_address FROM conversations WHERE id = ?", (str(conv_id).strip(),)
            )
            row = cursor.fetchone()
        finally:
            close_db_connection(conn)
    except Exception as e:
        logger.debug(f"Could not read owner ip for conversation {conv_id}: {e}")
        return None
    if not row or row[0] is None:
        return None
    return str(row[0]).strip() or None


def resolve_working_root_for_conv(conv_id: str | None) -> str:
    """Resolve the effective working root for a conversation (workspace).

    The stored per-workspace value when valid, otherwise the client start folder (CLIENT/).
    This is what agentic_mode() publishes to tools.utils for each turn and what
    POST /api/working_root uses to "activate" a workspace's folder.
    """
    return get_conversation_working_root(conv_id) or _default_root()


def resolve_working_root_from_row(stored: str | None, conv_id: str | None = None) -> str:
    """Folder of an ALREADY-AUTHORIZED workspace, from its working_root value in hand.

    No database round-trip (the files router authorizes the workspace and resolves its
    folder from one query) and no silent substitution: the client start folder is returned
    only when the workspace never chose a folder. A stored folder that no longer exists raises
    WorkspaceFolderMissing, because swapping it for another directory would point deletes,
    uploads and run-python at files the user never picked.

    Raises:
        WorkspaceFolderMissing: the stored value is not an existing directory.
    """
    if stored is None or not str(stored).strip():
        return _default_root()
    resolved = os.path.abspath(str(stored).strip())
    if not os.path.isdir(resolved):
        logger.warning(
            "Stored working root for workspace %s does not exist: %s - refusing to substitute",
            str(conv_id)[:8] if conv_id else "-", resolved,
        )
        raise WorkspaceFolderMissing(resolved)
    return resolved


# ---------------------------------------------------------------------------
# Active (UI-visible) working root
# ---------------------------------------------------------------------------

def get_working_root() -> str:
    """Return the ACTIVE working root - the folder of the workspace open in the UI.

    Resolution order:
      1. ``_WORKING_ROOT_CACHE`` when it still points at an existing directory.
      2. Client start folder fallback (a fresh process before any workspace was activated).

    The returned path is ALWAYS a real, existing directory. Tools do NOT use this
    function for per-turn resolution - they read the ContextVar published by
    agentic_mode() from their own conversation row (see module docstring).
    """
    global _WORKING_ROOT_CACHE
    if _WORKING_ROOT_CACHE:
        try:
            if os.path.isdir(_WORKING_ROOT_CACHE):
                return _WORKING_ROOT_CACHE
        except Exception:
            pass
    fallback = _default_root()
    _WORKING_ROOT_CACHE = fallback
    logger.info("Working root not activated yet - using client start folder: %s", fallback)
    return _WORKING_ROOT_CACHE


def set_working_root(path: str, conv_id: str | None = None) -> str:
    """Activate *path* as the current working root (UI action).

    An explicit path is saved when *conv_id* is provided. Opening a workspace without
    a path only reads its saved setting and updates the active UI folder.

    Args:
        path: Directory path (absolute or relative to CWD). Must point at an existing
            directory, unless *conv_id* is given and *path* is empty - then the
            conversation's OWN stored value (or the client start folder) is activated
            instead, without changing the stored setting.

    Returns:
        The active working root after this call.

    Raises:
        ValueError: *path* is non-empty but does not exist as a directory.
        WorkspaceFolderMissing: *path* is empty and the workspace's SAVED folder is gone.
    """
    global _WORKING_ROOT_CACHE

    if path and str(path).strip():
        resolved = os.path.abspath(str(path))
        if not os.path.isdir(resolved):
            raise ValueError(f"Cannot set working root: directory does not exist: {resolved}")
    elif conv_id:
        # Activate the workspace's own stored value (client start folder for fresh ones).
        stored = get_stored_working_root_value(conv_id)
        if stored:
            candidate = os.path.abspath(stored)
            if not os.path.isdir(candidate):
                # The saved folder is gone. Activating the client start folder instead would
                # present a directory this workspace never chose as if it were its own and
                # hide the broken setting from the user who has to replace it.
                logger.warning(
                    "Workspace %s keeps a working folder that no longer exists: %s",
                    str(conv_id)[:8], candidate,
                )
                raise WorkspaceFolderMissing(candidate)
            resolved = candidate
        else:
            resolved = _default_root()
    else:
        raise ValueError("Cannot set working root: empty path and no conversation_id")

    if path and str(path).strip() and conv_id:
        if not _write_conversation_working_root(conv_id, resolved):
            raise RuntimeError("Could not save the working folder for this workspace")
    _WORKING_ROOT_CACHE = resolved
    logger.info(
        "Working root activated%s: %s",
        f" (conversation {str(conv_id)[:8]})" if conv_id else "",
        resolved,
    )
    return resolved


# ---------------------------------------------------------------------------
# Backward compatibility - allows ``from common import WORKING_ROOT`` style access
# ---------------------------------------------------------------------------

def __getattr__(name):
    if name == "WORKING_ROOT":
        return get_working_root()
    raise AttributeError("module %r has no attribute '%s'" % (__name__, name))
