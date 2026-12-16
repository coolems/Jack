"""Console panel endpoints (2026-12-16).

Workspace-scoped console history (the shell commands the USER ran from the console
prompt) + a prompt that runs shell commands in the console's current directory:

    GET    /api/console/history?conversation_id=...&limit=...
    POST   /api/console/run        {"conversation_id": ..., "command": ..., "timeout": ...}
    POST   /api/console/stop       {"conversation_id": ..., "id": <console row id>}
    DELETE /api/console/history?conversation_id=...

A command has no timeout unless one is passed: it runs until it exits or the user stops it
(/stop kills its process tree, like Ctrl+C in a normal console).

The console is a real shell: it starts in the workspace folder, but its directory is
tracked per workspace (console_store.current_cwd = the last `cd` the user typed), so
commands may run anywhere on disk.

The workspace is authorized with the same ownership guard the files router uses
(app.workspace_access.require_workspace_access -> conversations.working_root), so a
caller cannot read another workspace's console history.
/api/console/run is gated by app.keys.is_subprocess_allowed() like /api/run-file.
"""

import logging

from fastapi import APIRouter, HTTPException, Query, Request

from app import console_store
from app.helpers import get_client_ip
from app.keys import is_subprocess_allowed

logger = logging.getLogger("COOLEMS")


def _scope(request: Request, explicit=None) -> str:
    """Workspace id: explicit body/query value first, else the X-Conversation-Id header.

    The explicit value wins on purpose: the UI keeps polling the workspace it is
    rendering even while the user is switching to another one, and the global fetch
    override would already carry the NEW workspace's header on that request.
    Authorization (require_workspace_access) still guards the claimed id.
    """
    claimed = str(explicit or "").strip() or str(request.headers.get("x-conversation-id") or "").strip()
    if not claimed:
        raise HTTPException(
            status_code=400,
            detail="conversation_id is required - console history is scoped to one workspace",
        )
    return claimed


def _authorize_workspace(request: Request, conv_id: str):
    """Ownership check; returns the RAW stored working_root value of the workspace."""
    from app.db_manager import close_db_connection, get_db_connection
    from app.workspace_access import require_workspace_access

    conn = get_db_connection()
    try:
        _, stored_root = require_workspace_access(
            conn.cursor(), conv_id, get_client_ip(request), surface="console"
        )
    finally:
        close_db_connection(conn)
    return stored_root


def _default_console_dir(conv_id: str, stored_root):
    """Workspace folder the console starts in (None when that folder vanished).

    Only the FIRST command of a workspace starts here; after that the console directory
    is whatever the user's last `cd` left it in (console_store.current_cwd).
    """
    from app.utils.common import WorkspaceFolderMissing, resolve_working_root_from_row

    try:
        return resolve_working_root_from_row(stored_root, conv_id)
    except WorkspaceFolderMissing:
        return None


def _console_cwd(request: Request, conv_id: str, stored_root):
    """Current console directory of an authorized workspace (None when nothing is usable)."""
    return console_store.current_cwd(conv_id, _default_console_dir(conv_id, stored_root))


def create_console_router() -> APIRouter:
    """Factory (same pattern as the other route modules) - no global state."""
    router = APIRouter(prefix="/api/console", tags=["console"])

    @router.get("/history")
    async def console_history(request: Request, limit: int = Query(200)):
        """User commands of the current workspace (oldest first) + the console's directory."""
        conv_id = _scope(request, request.query_params.get("conversation_id"))
        stored_root = _authorize_workspace(request, conv_id)
        entries = console_store.list_entries(conv_id, limit=limit)
        return {"conversation_id": conv_id, "entries": entries,
                "cwd": _console_cwd(request, conv_id, stored_root)}

    @router.post("/run")
    async def console_run(request: Request, data: dict):
        """Run one shell command in the console's current directory and record it."""
        data = data if isinstance(data, dict) else {}
        conv_id = _scope(request, data.get("conversation_id"))
        command = data.get("command")
        if not isinstance(command, str) or not command.strip():
            raise HTTPException(status_code=400, detail="command is required")
        if len(command) > console_store.COMMAND_MAX_CHARS:
            raise HTTPException(status_code=413, detail="command is too long")

        allowed, reason = is_subprocess_allowed()
        if not allowed:
            raise HTTPException(status_code=403, detail=reason)

        stored_root = _authorize_workspace(request, conv_id)
        cwd = _console_cwd(request, conv_id, stored_root)
        if not cwd:
            raise HTTPException(status_code=409, detail="Console directory does not exist")
        entry_id = console_store.start_command(conv_id, cwd, command, timeout=data.get("timeout"))
        if entry_id is None:
            raise HTTPException(status_code=503, detail="Console history store is unavailable")
        logger.info("[CONSOLE] command started (conv=%s, entry=%s)", conv_id[:8], entry_id)
        return {"id": entry_id, "status": "running", "cwd": cwd}

    @router.post("/stop")
    async def console_stop(request: Request, data: dict):
        """Stop a running console command of this workspace (like Ctrl+C)."""
        data = data if isinstance(data, dict) else {}
        conv_id = _scope(request, data.get("conversation_id"))
        try:
            entry_id = int(data.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="id is required")
        _authorize_workspace(request, conv_id)
        if not console_store.entry_belongs_to(entry_id, conv_id):
            raise HTTPException(status_code=404, detail="Console entry not found")
        stopped = console_store.stop_command(entry_id)
        return {"id": entry_id, "stopped": stopped}

    @router.delete("/history")
    async def console_clear(request: Request, conversation_id: str = Query("")):
        """Clear the console history of ONE workspace (the panel's clear button)."""
        conv_id = _scope(request, conversation_id)
        _authorize_workspace(request, conv_id)
        deleted = console_store.clear_entries(conv_id)
        return {"deleted": deleted}

    return router
