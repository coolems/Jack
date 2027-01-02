"""Hand the process over to the frozen updater when the user accepts an update.

Called from POST /api/client/update/start: the response goes out first, then this
task stops every live generation, writes pending.json and starts `python -m
client_updater` in its own visible console; finally the CLIENT process exits.
The frozen updater pulls the SERVER-owned files and starts the new client.
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
import time

logger = logging.getLogger("COOLEMS")

CLIENT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PENDING_FILE = "pending.json"


def pending_path(root: str | None = None) -> str:
    return os.path.join(root or CLIENT_ROOT, PENDING_FILE)


def write_pending(root: str | None = None, server_hash: str = "") -> str:
    """The marker that routes the next start to the updater (removed by the updater)."""
    path = pending_path(root)
    payload = {"requested_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "server_hash": server_hash}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    return path


def spawn_updater(root: str | None = None) -> subprocess.Popen:
    """Start `python -m client_updater` in a new visible console (Windows) and return it."""
    base = root or CLIENT_ROOT
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if os.name == "nt" else 0
    return subprocess.Popen([sys.executable, "-m", "client_updater"], cwd=base, creationflags=flags)


async def begin_update_handoff(chat_bus, root: str | None = None, delay: float = 0.5,
                               exit_process: bool = True) -> None:
    """Stop live work, mark pending, start the updater, exit this process."""
    base = root or CLIENT_ROOT
    try:
        await chat_bus.stop_all(reason="client-update")
    except Exception as e:  # pragma: no cover - stopping must never block the handoff
        logger.warning(f"[UPDATE] stop_all before update failed (continuing): {e}")
    await asyncio.sleep(delay)          # let the HTTP response reach the browser
    from client_config import client_version
    snap = client_version.snapshot()
    write_pending(base, server_hash=str(snap.get("server_hash") or ""))
    try:
        spawn_updater(base)
    except Exception as e:
        # Never exit without the updater running: the client stays up and the
        # user can retry. pending.json stays too, so the next start re-runs it.
        logger.error(f"[UPDATE] Could not spawn client_updater ({e}) - staying up, "
                     f"pending.json kept for the next start")
        return
    logger.info("[UPDATE] Handoff to client_updater - exiting the CLIENT process")
    if exit_process:
        os._exit(0)
