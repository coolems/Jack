"""Shared plumbing for the background download system: enqueue a job, keep the worker alive.

The database is the ONLY store (see download_db). This module is what the tool
(tools/web_interact/download_file.py) calls to add a row and make sure a detached worker
process is watching it:

    enqueue_job(url, filename, dest_dir) -> job row (status='queued')
    ensure_worker_running()              -> pid of the running worker
    job_start_state(job_id)              -> (status, queue_position, error) - no claim window

Worker liveness is a database fact: the single ``download_worker`` row holds its pid and a
heartbeat that the worker refreshes every couple of seconds (and deletes when it exits).

Delivered copies: shipped to CLIENTs as shared source 'web_interact.download_jobs_utils',
where __file__ is synthetic ('<remote_...>'), so the worker script is located through the
candidate roots below instead of this module's own path.
"""

import os
import subprocess
import sys
import time
import uuid

from .download_db import (connect, ensure_schema, resolve_db_path)

WORKER_SCRIPT_NAME = "bg_download_worker.py"
HB_STALE_S = 15.0        # a heartbeat older than this means the worker is gone
SPAWN_TIMEOUT_S = 12.0   # how long to wait for a freshly spawned worker to prove itself


def _heartbeat_age(conn) -> float:
    """Seconds since the worker last beat, or infinity when nobody is registered."""
    rec = conn.execute("SELECT heartbeat_at FROM download_worker WHERE id=1").fetchone()
    if rec is None or rec[0] is None:
        return float("inf")
    return time.time() - float(rec[0])


def enqueue_job(url: str, filename: str, dest_dir: str) -> dict:
    """Insert one queued job row and return it (a dict with every column of the row)."""
    db_path = resolve_db_path()
    job = {
        "id": uuid.uuid4().hex[:12],
        "url": url,
        "filename": filename,
        "dir": dest_dir,
        "status": "queued",
        "created_at": time.time(),
        "updated_at": time.time(),
        "attempt": 1,
        "pid": None,
        "downloaded_bytes": 0,
        "total_bytes": None,
        "speed_bps": 0,
        "eta_s": None,
        "error": None,
        "started_at": None,
        "finished_at": None,
    }
    conn = connect(db_path)
    try:
        ensure_schema(conn)
        conn.execute(
            "INSERT INTO download_jobs (id, url, filename, dir, status, created_at,"
            " updated_at, attempt, pid, downloaded_bytes, total_bytes, speed_bps, eta_s,"
            " error, started_at, finished_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            tuple(job[col] for col in (
                "id", "url", "filename", "dir", "status", "created_at", "updated_at",
                "attempt", "pid", "downloaded_bytes", "total_bytes", "speed_bps", "eta_s",
                "error", "started_at", "finished_at")))
        conn.commit()
    finally:
        conn.close()
    return job


def _candidate_roots() -> list:
    """Directories that may hold tools/web_interact/bg_download_worker.py, best first."""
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

    for env_name in ("COOLEMS_CLIENT_ROOT",):
        value = os.environ.get(env_name, "").strip()
        if value:
            add(value)
    try:
        from tools.utils import get_working_root
        add(get_working_root())
    except Exception:
        pass
    try:
        from ..utils import get_working_root  # server-side package-relative import
        add(get_working_root())
    except Exception:
        pass
    add(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    add(os.getcwd())
    return roots


def _worker_script_path() -> str:
    """Absolute path of bg_download_worker.py on disk."""
    here = os.path.dirname(os.path.abspath(__file__)) \
        if not str(__file__).startswith("<") else ""
    candidates = []
    if here:
        candidates.append(os.path.join(here, WORKER_SCRIPT_NAME))
    for root in _candidate_roots():
        candidates.append(os.path.normpath(
            os.path.join(root, "tools", "web_interact", WORKER_SCRIPT_NAME)))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError(f"{WORKER_SCRIPT_NAME} not found in {candidates}")


def _worker_row(db_path: str):
    """(pid, heartbeat_at) of the registered worker, or (None, 0.0)."""
    try:
        conn = connect(db_path)
    except Exception:
        return None, 0.0
    try:
        rec = conn.execute(
            "SELECT pid, heartbeat_at FROM download_worker WHERE id=1").fetchone()
    except Exception:
        return None, 0.0
    finally:
        conn.close()
    if rec is None:
        return None, 0.0
    return (int(rec[0]) if rec[0] else None), float(rec[1] or 0.0)


def _live_worker_pid(db_path: str):
    """pid of a worker that is beating recently; None otherwise.

    Liveness is proven by the HEARTBEAT, never by probing the process: on Windows
    os.kill(pid, 0) does not test for existence - it calls TerminateProcess and would kill
    the very worker we are checking.
    """
    pid, beat = _worker_row(db_path)
    if pid and (time.time() - beat) <= HB_STALE_S:
        return pid
    return None


def _spawn_detached(script: str, db_path: str) -> subprocess.Popen:
    kwargs = {}
    if sys.platform == "win32":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(
        [sys.executable, "-u", script, "--db", db_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, **kwargs)


def _wait_for_worker(db_path: str, before_pid, before_beat) -> "int | None":
    """Wait until the download_worker row shows a NEW worker beating - proof it is looping.

    The Popen pid cannot identify the worker (the launcher may exit while the interpreter
    it started keeps running) and the process cannot be probed safely on Windows, so the
    database heartbeat is the witness: a worker that died on startup never writes a second
    beat.
    """
    deadline = time.monotonic() + SPAWN_TIMEOUT_S
    seen_beats = 0
    last_beat = before_beat
    while time.monotonic() < deadline:
        pid, beat = _worker_row(db_path)
        if pid and beat > before_beat:
            if beat != last_beat:
                last_beat = beat
                seen_beats += 1
                if seen_beats >= 2:
                    return pid
        time.sleep(0.2)
    return None


def job_row(job_id: str) -> "dict | None":
    """Current row of one job (all columns), or None when it was erased."""
    try:
        db_path = resolve_db_path()
        conn = connect(db_path)
    except Exception:
        return None
    try:
        cur = conn.execute("SELECT * FROM download_jobs WHERE id=?", (job_id,))
        rec = cur.fetchone()
        if rec is None:
            return None
        return dict(zip([col[0] for col in cur.description], rec))
    except Exception:
        return None
    finally:
        conn.close()


def _queue_position(job_id: str) -> int:
    """1-based place of a queued job among active jobs (running + queued), FIFO by created_at.

    The worker claims jobs oldest-first, so the position is the number of active jobs
    created before this one, plus one. 0 when the job is not waiting (running / finished /
    the row is gone) or the store is unreadable.
    """
    try:
        db_path = resolve_db_path()
        conn = connect(db_path)
    except Exception:
        return 0
    try:
        rec = conn.execute(
            "SELECT created_at FROM download_jobs WHERE id=?", (job_id,)).fetchone()
        if rec is None:
            return 0
        mine = rec[0] or 0.0
        ahead = conn.execute(
            "SELECT COUNT(*) FROM download_jobs"
            " WHERE status IN ('running','queued') AND (created_at < ? OR (created_at = ? AND id < ?))",
            (mine, mine, job_id)).fetchone()[0]
        return int(ahead) + 1
    except Exception:
        return 0
    finally:
        conn.close()


def job_start_state(job_id: str, settle_s: float = 3.0):
    """Report what the queue is doing with a freshly enqueued job - NO claim window.

    A job that is still 'queued' when this returns is WAITING ITS TURN, a legitimate
    outcome, never a failure: the old contract ("the worker must claim the row within N
    seconds or the download is broken") is gone. The short settle loop only gives an
    immediately-claimable job time to flip to 'running', so the caller can honestly say
    "started" instead of "queued". The row is read AT LEAST ONCE, so settle_s=0 reports the
    job's CURRENT state instead of a make-believe "row unreadable".

    Returns (status, queue_position, error):
      status          'running' | 'done' | 'error' | 'cancelled' | 'paused' | 'queued'
                      | None (the row disappeared)
      queue_position  0 unless status == 'queued' (1-based place in the active queue)
      error           message for 'error' / None, otherwise ''
    """
    deadline = time.monotonic() + max(0.0, float(settle_s))
    while True:
        row = job_row(job_id)
        if row is None:
            return None, 0, "the job row disappeared from the download store"
        status = str(row.get("status") or "")
        if status in ("running", "done", "error", "cancelled", "paused"):
            return status, 0, (str(row.get("error") or "") if status == "error" else "")
        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    return "queued", _queue_position(job_id), ""


def ensure_worker_running() -> "int | None":
    """Return the pid of a live worker, spawning a detached one when needed.

    Reuse rule: a worker whose pid is alive AND whose heartbeat is fresh IS our worker
    (single-worker contract) - never spawn a second one. On a failed spawn the exception
    carries the real reason instead of pretending success.
    """
    db_path = resolve_db_path()
    pid = _live_worker_pid(db_path)
    if pid:
        return pid

    script = _worker_script_path()
    before_pid, before_beat = _worker_row(db_path)
    last_error = "unknown"
    for attempt in (1, 2):
        proc = _spawn_detached(script, db_path)
        pid = _wait_for_worker(db_path, before_pid, before_beat)
        if pid:
            return pid
        last_error = (f"attempt {attempt}: no heartbeat from the spawned worker "
                      f"(launched pid {proc.pid}) within {SPAWN_TIMEOUT_S:.0f}s")
        try:
            proc.kill()
        except Exception:
            pass
        # A previous worker may have been starting up all along - reuse it if so.
        pid = _live_worker_pid(db_path)
        if pid:
            return pid
        time.sleep(0.5)
        before_pid, before_beat = _worker_row(db_path)
    raise RuntimeError(f"background download worker failed to start ({last_error})")
