"""Logs tab backend - live ring buffer, log files, log verbosity mode.

    GET  /api/logs?since_seq=0     new records from the in-memory UiLogBuffer
    POST /api/logs/clear           clear the in-memory buffer
    GET  /api/logs/files           log files under logs/ (coolems.log, errors.log, ...)
    GET  /api/logs/file?name=&tail=   text tail of one log file
    GET  /api/logs/mode            current log mode (min | med | full)
    POST /api/logs/mode            change the log mode at runtime (+ persist in config.py)
"""

import os
import re

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.server_ui.store import CONFIG_PY_FILE

router = APIRouter(prefix="/api/logs", tags=["logs"])

LOGS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "logs"))
MODES = ("min", "med", "full")


class LogModeIn(BaseModel):
    mode: str = ""


class LogEmptyIn(BaseModel):
    name: str = ""


@router.get("")
def logs_snapshot(since_seq: int = 0):
    from app.ui_log_buffer import get_ui_log_buffer
    buf = get_ui_log_buffer()
    if buf is None:
        return {"seq": 0, "records": []}
    records, seq = buf.snapshot(int(since_seq or 0))
    return {"seq": seq, "records": records}


@router.post("/clear")
def logs_clear():
    from app.ui_log_buffer import get_ui_log_buffer
    buf = get_ui_log_buffer()
    if buf is not None:
        buf.clear()
    return {"ok": True}


def _log_files() -> list:
    """Every *.log under logs/, recursively (providers/basalt.log included).

    Names are relative to logs/ with forward slashes, e.g. 'coolems.log' or
    'providers/basalt.log'; the same name is accepted by GET /api/logs/file.
    """
    out = []
    try:
        for root, _dirs, files in os.walk(LOGS_DIR):
            for name in files:
                if not name.endswith(".log"):
                    continue
                full = os.path.join(root, name)
                rel = os.path.relpath(full, LOGS_DIR).replace(os.sep, "/")
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                out.append({"name": rel, "size": st.st_size, "mtime": int(st.st_mtime)})
    except OSError:
        pass
    out.sort(key=lambda f: f["name"])
    return out


@router.get("/files")
def logs_files():
    return {"ok": True, "dir": LOGS_DIR, "files": _log_files()}


@router.get("/file")
def logs_file(name: str = Query(...), tail: int = Query(300, ge=1, le=5000)):
    allowed = {f["name"] for f in _log_files()}
    if name not in allowed:
        raise HTTPException(status_code=404, detail="log file not found")
    full = os.path.join(LOGS_DIR, *name.split("/"))
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"ok": True, "name": name, "total_lines": len(lines),
            "lines": [ln.rstrip("\n") for ln in lines[-int(tail):]]}


@router.post("/file/empty")
def logs_file_empty(body: LogEmptyIn):
    """Truncate one log file to 0 bytes (the file stays, its content is deleted)."""
    allowed = {f["name"] for f in _log_files()}
    if body.name not in allowed:
        raise HTTPException(status_code=404, detail="log file not found")
    full = os.path.join(LOGS_DIR, *body.name.split("/"))
    try:
        with open(full, "w", encoding="utf-8"):
            pass
    except OSError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"ok": True, "name": body.name}


@router.get("/mode")
def get_log_mode():
    from app.logging_config import current_mode
    return {"ok": True, "mode": current_mode(), "modes": list(MODES)}


@router.post("/mode")
def set_log_mode(body: LogModeIn):
    mode = (body.mode or "").strip().lower()
    if mode not in MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {', '.join(MODES)}")
    from app.logging_config import setup_logging
    setup_logging(mode)
    try:
        with open(CONFIG_PY_FILE, "r", encoding="utf-8") as f:
            src = f.read()
        new_src, n = re.subn(r'^(LOG_MODE:\s*str\s*=\s*)"[^"]*"', rf'\g<1>"{mode}"',
                             src, count=1, flags=re.M)
        if n and new_src != src:
            with open(CONFIG_PY_FILE, "w", encoding="utf-8", newline="\n") as f:
                f.write(new_src)
    except OSError:
        pass
    return {"ok": True, "mode": mode}
