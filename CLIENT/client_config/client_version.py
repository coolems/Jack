"""CLIENT version stamp (read-only on the CLIENT side).

The SERVER hashes its own CLIENT folder at every startup and writes the final hash into
CLIENT/client_version.txt - that stamp travels with the CLIENT copy. This module never
computes a hash: it reads the stamp, builds the auth frame every connection presents
(direct, relay, control channel, chat channel, bootstrap, training, OCR), and stores
what the SERVER answered (auth_ok in direct mode, client_version_response otherwise).
"""

import asyncio
import logging
import os

logger = logging.getLogger("COOLEMS.ClientVersion")

# CLIENT root = parent of this client_config package.
CLIENT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION_FILE = os.path.join(CLIENT_ROOT, "client_version.txt")

_state = {"update_required": False, "server_hash": "", "checked": False}


def read_stamp() -> str:
    """The stamp that travelled with this CLIENT copy ('' when the file is missing)."""
    try:
        with open(VERSION_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def auth_frame(api_key: str) -> dict:
    """The ONE auth frame shape every connection sends.

    client_hash = the stamp this copy carries; the SERVER compares it with the hash of
    its own CLIENT folder and answers client_update_required (+ its own client_hash).
    """
    return {
        "type": "auth",
        "api_key": api_key,
        "role_type": "client",
        "client_hash": read_stamp(),
    }


def record_server(status: dict) -> bool:
    """Store the SERVER's verdict.

    Returns True only on the transition to 'update required' (so the caller pushes the
    change to the UI once). Frames without either version field (a relay auth_ok) leave
    the state untouched.
    """
    if not isinstance(status, dict):
        return False
    if "client_update_required" not in status and "client_hash" not in status:
        return False
    was = _state["update_required"]
    if "client_update_required" in status:
        _state["update_required"] = bool(status.get("client_update_required"))
    if "client_hash" in status:
        _state["server_hash"] = str(status.get("client_hash") or "")
    _state["checked"] = True
    if _state["update_required"] and not was:
        logger.warning(
            "[CLIENT] SERVER has a different CLIENT version (server=%s, this copy=%s) - update required",
            (_state["server_hash"] or "?")[:16], (read_stamp() or "none")[:16],
        )
    return _state["update_required"] and not was


def snapshot() -> dict:
    """Read-only state for GET /api/client/update/status and the UI push."""
    return {
        "update_required": bool(_state["update_required"]),
        "client_hash": read_stamp(),
        "server_hash": _state["server_hash"],
        "checked": _state["checked"],
    }


def reset() -> None:
    """Drop the in-memory verdict (tests / explicit re-check)."""
    _state.update({"update_required": False, "server_hash": "", "checked": False})


def notify_ui() -> None:
    """Push the current state to every open browser UI socket (best effort, never raises)."""
    try:
        from app.websocket.connections import broadcast
        asyncio.get_running_loop().create_task(
            broadcast({"type": "client_update_status", **snapshot()})
        )
    except Exception as e:
        logger.debug("[CLIENT] client_update_status UI push skipped: %s", e)
