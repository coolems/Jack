"""Shared helpers for file router endpoints.

Every files-router endpoint operates on ONE workspace folder, and that folder is decided
here, per request, by the router-level dependency ``resolve_file_working_root``:

    conversation_id (query) or X-Conversation-Id (header)
        -> ownership verdict        (app.workspace_access.require_workspace_access)
        -> that workspace's folder  (published to _file_request_working_root)

There is NO fallback folder: a request without a workspace scope, for an unknown
workspace, for a workspace the caller does not own, or for a workspace whose folder has
vanished is refused and reported as a security event. The process-global working root is
deliberately NOT consulted for file requests - it is whatever workspace was activated last
by ANY client, so using it here would hand out another workspace's files to a caller that
simply omits the id.
"""

import contextvars
import os
from datetime import datetime
import logging

from fastapi import HTTPException, Request

from app import security_events

logger = logging.getLogger("COOLEMS")

MISSING_SCOPE_DETAIL = "conversation_id is required - file access is scoped to one workspace"

_file_request_working_root = contextvars.ContextVar("file_request_working_root", default=None)
_file_request_workspace_id = contextvars.ContextVar("file_request_workspace_id", default=None)
# The workspace's stored folder when it no longer exists (repair route only), so the UI can
# show the real value instead of a stale one.
_file_request_folder_missing = contextvars.ContextVar("file_request_folder_missing", default=None)

# Routes that REPLACE or REPORT the workspace folder: they must stay reachable while that
# folder is broken, otherwise a workspace whose folder was renamed/deleted can never be
# pointed at a valid one again (the guard would block its own repair).
_FOLDER_REPAIR_PATHS = {"/api/working_root"}


def _request_facts(request) -> dict:
    """Method + path of the request being judged, for the security event."""
    return {
        "method": getattr(request, "method", None),
        "path": getattr(getattr(request, "url", None), "path", None),
    }


async def resolve_file_working_root(request: Request) -> None:
    """Authorize this request's workspace, then publish that workspace's folder.

    Reads ``conversation_id`` from the query string first, then the
    ``x-conversation-id`` header (set by the UI fetch override in static/ui/api-key.js).

    Refuses (before any endpoint body runs, so read, write, delete, zip, run-python and
    open-folder are all covered):
        400 - no workspace id claimed
        404 - not a workspace id, or no such workspace
        403 - the workspace belongs to another client
        409 - the workspace's stored folder no longer exists

    Kept ``async`` on purpose: a SYNC (def) dependency runs in the threadpool, and a
    ContextVar written there would not be visible to the endpoint - the folder would
    silently be None for every request.
    """
    claimed = (
        request.query_params.get("conversation_id")
        or request.headers.get("x-conversation-id")
        or ""
    ).strip()

    from app.helpers import get_client_ip

    client_ip = get_client_ip(request)

    if not claimed:
        security_events.record(
            "workspace_scope_missing", client_ip=client_ip, **_request_facts(request)
        )
        raise HTTPException(status_code=400, detail=MISSING_SCOPE_DETAIL)

    # Imported here: the router is built during app assembly, before the DB manager exists.
    from app.db_manager import get_db_connection, close_db_connection
    from app.utils.common import WorkspaceFolderMissing, resolve_working_root_from_row
    from app.workspace_access import require_workspace_access

    conn = get_db_connection()
    try:
        _, stored_root = require_workspace_access(
            conn.cursor(), claimed, client_ip, surface="files"
        )
    finally:
        close_db_connection(conn)

    try:
        # One query answered both questions: may this client touch the workspace, and
        # which folder is it.
        root = resolve_working_root_from_row(stored_root, claimed)
    except WorkspaceFolderMissing as missing:
        security_events.record(
            "workspace_folder_missing",
            client_ip=client_ip,
            workspace=claimed,
            working_root=str(missing),
            **_request_facts(request),
        )
        request_path = (getattr(getattr(request, "url", None), "path", "") or "").rstrip("/").lower()
        if request_path in _FOLDER_REPAIR_PATHS:
            # Repair route: the caller is replacing (or asking about) this workspace's folder,
            # so the vanished value is published instead of refused - it is the value to fix.
            _file_request_folder_missing.set(str(missing))
            _file_request_workspace_id.set(claimed)
            return
        raise HTTPException(status_code=409, detail=f"Workspace folder does not exist: {missing}")

    _file_request_working_root.set(root)
    _file_request_workspace_id.set(claimed)


def request_workspace_id():
    """The workspace id the dependency authorized for the current request, or None."""
    return _file_request_workspace_id.get()


def request_folder_missing():
    """The stored folder of the workspace when it no longer exists, else None.

    Only ever set for the folder-repair routes (_FOLDER_REPAIR_PATHS); every other endpoint
    is refused with 409 long before it could read this.
    """
    return _file_request_folder_missing.get()


def _safe_relative_path(base: str, rel: str):
    """Compute a safe full path under base, rejecting traversal escapes.

    Uses realpath to resolve symlinks and .. sequences before the containment check.
    Returns None if the resolved path escapes *base* - and records the attempt, because a
    relative path that leaves the workspace folder is never a legitimate request.

    An empty (or whitespace-only) *rel* returns *base* itself, not None: that is intentional
    for listings and root uploads. Destructive endpoints (delete, move, rename) must use
    ``_require_strict_child()`` instead - it refuses a target that resolves to the workspace
    root, because containment alone includes the base.
    """
    if not rel:
        return base
    full = os.path.realpath(os.path.join(base, rel))
    base_real = os.path.realpath(base)
    if not (full.startswith(base_real + os.sep) or full == base_real):
        security_events.record("path_escape", requested=rel, base=base)
        return None
    return full


def _is_working_root_base(base: str, candidate: str) -> bool:
    """True when *candidate* resolves to *base* itself, not to something inside it.

    _safe_relative_path() guarantees containment, and containment INCLUDES the base
    which is right for listings and uploads, but never for a destructive target: wiping
    the whole working root must be impossible. realpath() on both sides also catches the
    spellings that look like children but are not ('.', './', 'app/..', whitespace-only
    values, trailing spaces/dots that Windows realpath strips) and symlinks pointing back
    at the root. normcase() keeps the compare correct on case-insensitive drives.
    """
    return os.path.normcase(os.path.realpath(candidate)) == os.path.normcase(os.path.realpath(base))


def _require_strict_child(base: str, rel: str):
    """Resolve *rel* under *base*, refusing anything that is NOT a strict child.

    Destructive endpoints (delete/move/rename targets) MUST use this instead of the
    _safe_relative_path() + _is_working_root_base() pair: one call makes the unsafe
    combination structurally impossible instead of merely discouraged.

    Returns None - and records why - when the path escapes *base* ('path_escape') or
    resolves to *base* itself ('working_root_target_blocked'): '', '.', './', 'app/..',
    whitespace-only values and symlinks pointing back at the root all land there. A real
    child resolves normally.
    """
    full = _safe_relative_path(base, rel)
    if full is None:
        return None
    if _is_working_root_base(base, full):
        security_events.record("working_root_target_blocked", requested=rel, base=base)
        return None
    return full


def _get_working_root_dir():
    """Return the workspace folder the dependency authorized for THIS request.

    No fallback: every files endpoint runs behind resolve_file_working_root, so an empty
    ContextVar means the endpoint was reached without authorization - a programming error
    or an attempt to bypass the router dependency. Both are recorded and refused.
    """
    working_root = _file_request_working_root.get()
    if not working_root:
        security_events.record("working_root_unscoped")
        raise RuntimeError(
            "Working root was not resolved for this request - the files router "
            "dependency did not authorize a workspace"
        )
    if not os.path.isdir(working_root):
        security_events.record("workspace_folder_missing", working_root=working_root)
        raise RuntimeError(f"working_root is not a valid directory: {working_root!r}")
    return working_root


def _format_datetime(timestamp):
    """Format a file modification timestamp."""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
