"""Shared plumbing for the background download system: enqueue a job, keep the worker alive.

The database is the ONLY store (see download_db). This module is what the tool
(tools/exec_tools/download_file.py) calls to add a row and make sure a detached worker
process is watching it:

    enqueue_job(url, filename, dest_dir) -> job row (status='queued')
    ensure_worker_running()              -> pid of the running worker
    job_start_state(job_id)              -> (status, queue_position, error) - no claim window

Worker liveness is a database fact: the single ``download_worker`` row holds its pid and a
heartbeat that the worker refreshes every couple of seconds (and deletes when it exits).

Delivered copies: shipped to CLIENTs as shared source 'exec_tools.download.download_jobs_utils',
where __file__ is synthetic ('<remote_...>'), so the worker script is located through the
candidate roots below instead of this module's own path.
"""

import os
import subprocess
import sys
import time
import uuid
import logging

from .download_db import (connect, ensure_schema, resolve_db_path)

logger = logging.getLogger("COOLEMS.Tools.Exec")

WORKER_SCRIPT_NAME = "bg_download_worker.py"
WORKER_MODULE_KEY = "exec_tools.download.bg_download_worker"
HB_STALE_S = 15.0        # a heartbeat older than this means the worker is gone
SPAWN_TIMEOUT_S = 12.0   # how long to wait for a freshly spawned worker to prove itself


def _heartbeat_age(conn) -> float:
    """Seconds since the worker last beat, or infinity when nobody is registered."""
    rec = conn.execute("SELECT heartbeat_at FROM download_worker WHERE id=1").fetchone()
    if rec is None or rec[0] is None:
        return float("inf")
    return time.time() - float(rec[0])


def _current_owner_ip():
    """Owner client IP published for this turn (tools.utils ContextVar), or None."""
    try:
        from tools.utils import get_current_owner_ip
        return get_current_owner_ip()
    except Exception:
        pass
    try:
        from ...utils import get_current_owner_ip
        return get_current_owner_ip()
    except Exception:
        return None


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
        # the workspace owner this turn runs for (None outside a turn -> legacy row)
        "owner_ip": _current_owner_ip(),
    }
    conn = connect(db_path)
    try:
        ensure_schema(conn)
        conn.execute(
            "INSERT INTO download_jobs (id, url, filename, dir, status, created_at,"
            " updated_at, attempt, pid, downloaded_bytes, total_bytes, speed_bps, eta_s,"
            " error, started_at, finished_at, owner_ip)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            tuple(job[col] for col in (
                "id", "url", "filename", "dir", "status", "created_at", "updated_at",
                "attempt", "pid", "downloaded_bytes", "total_bytes", "speed_bps", "eta_s",
                "error", "started_at", "finished_at", "owner_ip")))
        conn.commit()
    finally:
        conn.close()
    return job


def _candidate_roots() -> list:
    """Directories that may hold tools/exec_tools/download/bg_download_worker.py, best first."""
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
        from ...utils import get_working_root  # server-side package-relative import
        add(get_working_root())
    except Exception:
        pass
    # This module is two levels deeper than before (exec_tools/download/); the
    # distribution root is six levels up, not four: .../download -> exec_tools ->
    # builtin -> tools -> CLIENT -> repo root.
    add(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))))
    add(os.getcwd())
    return roots


def _materialize_worker_from_delivered() -> str | None:
    """Write the builtin worker source to a real file; return its path or None.

    The installed builtin copy of
    bg_download_worker.py (installed in sys.modules with its source kept on
    ``__remote_source__``) is the ONLY copy available when working_root is not the
    SERVER repo. It is unfolded into <COOLEMS_CLIENT_ROOT>/tools/download_worker/ -
    internal to the client, never into the user's working folder - and refreshed
    whenever the delivered source changes (an upgrade must not run a stale worker).
    """
    import sys as _sys
    mod = _sys.modules.get("tools." + WORKER_MODULE_KEY)
    source = getattr(mod, "__remote_source__", None) if mod is not None else None
    if not source:
        return None
    client_root = os.environ.get("COOLEMS_CLIENT_ROOT", "").strip()
    if not client_root:
        return None
    dest_dir = os.path.normpath(os.path.join(client_root, "tools", "download_worker"))
    dest = os.path.join(dest_dir, WORKER_SCRIPT_NAME)
    try:
        try:
            with open(dest, "r", encoding="utf-8") as fh:
                if fh.read() == source:
                    return dest          # already up to date
        except OSError:
            pass
        os.makedirs(dest_dir, exist_ok=True)
        tmp = dest + ".new"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(source)
        os.replace(tmp, dest)            # atomic: a spawn never sees a half-written file
        return dest
    except OSError:
        return None


def _worker_script_path() -> str:
    """Absolute path of bg_download_worker.py on disk.

    Disk candidates first (SERVER repo layout / dev), then the delivered-source
    materialization so the tool works from ANY working root on a CLIENT that has no
    tools/ folder on disk. Raises FileNotFoundError naming every place that was tried.
    """
    here = os.path.dirname(os.path.abspath(__file__)) \
        if not str(__file__).startswith("<") else ""
    candidates = []
    if here:
        candidates.append(os.path.join(here, WORKER_SCRIPT_NAME))
    for root in _candidate_roots():
        # New home first; the old locations stay as fallbacks for distributions
        # that have not moved the worker yet. The builtin home is under
        # CLIENT/tools/builtin/ - a root that is the repo root needs that prefix,
        # a root that is already CLIENT/ needs only tools/builtin/.
        candidates.append(os.path.normpath(
            os.path.join(root, "CLIENT", "tools", "builtin", "exec_tools", "download",
                         WORKER_SCRIPT_NAME)))
        candidates.append(os.path.normpath(
            os.path.join(root, "tools", "builtin", "exec_tools", "download",
                         WORKER_SCRIPT_NAME)))
        candidates.append(os.path.normpath(
            os.path.join(root, "tools", "exec_tools", "download", WORKER_SCRIPT_NAME)))
        candidates.append(os.path.normpath(
            os.path.join(root, "tools", "exec_tools", WORKER_SCRIPT_NAME)))
        candidates.append(os.path.normpath(
            os.path.join(root, "tools", "web_interact", WORKER_SCRIPT_NAME)))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    materialized = _materialize_worker_from_delivered()
    if materialized:
        return materialized
    raise FileNotFoundError(f"{WORKER_SCRIPT_NAME} not found in {candidates} "
                            f"and no delivered copy is available to materialize")


def worker_script_path() -> str:
    """Public resolver used by the CLIENT downloads router as its last-resort fallback."""
    return _worker_script_path()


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


def _terminate_pid(pid: int) -> None:
    """Ask a leftover worker process to exit; never raises.

    A worker frozen in a stalled socket read (the bad-connection case) stops beating but
    stays alive, so the replacement must close it instead of piling up processes. On
    Windows TerminateProcess is the only reliable stop for a detached process; on POSIX
    SIGTERM lets the worker deregister cleanly first.
    """
    if not pid or pid <= 0:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10.0, check=False)
        else:
            os.kill(pid, 15)
    except Exception as e:
        logger.debug(f"could not terminate leftover download worker pid {pid}: {e!r}")


def _clear_worker_row(db_path: str, pid: int) -> None:
    """Remove the registered worker row when it still names *pid* (never raises)."""
    try:
        conn = connect(db_path)
    except Exception:
        return
    try:
        conn.execute("DELETE FROM download_worker WHERE id=1 AND pid=?", (pid,))
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def _kill_registered_worker(db_path: str) -> None:
    """Close the worker registered in the slot (alive or frozen) before spawning a new one.

    Without this a stalled predecessor - one stuck in a hung read on a bad connection, so
    its heartbeat went stale but the process is still there - is left in the air and every
    retry adds ANOTHER python process. Killing it first keeps the single-worker contract
    true in the OS, not only in the database.
    """
    pid, _beat = _worker_row(db_path)
    if not pid:
        return
    _terminate_pid(pid)
    _clear_worker_row(db_path, pid)


def _spawn_detached(script: str, db_path: str) -> subprocess.Popen:
    """Start the worker with NO console window and no focus stealing.

    DETACHED_PROCESS keeps it out of the parent's console, CREATE_NO_WINDOW suppresses
    the console window Windows would otherwise allocate for a python.exe child (the
    window that used to pop up and grab focus on every retry), and
    CREATE_NEW_PROCESS_GROUP keeps Ctrl+C/Break away from it.
    """
    kwargs = {}
    if sys.platform == "win32":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_NO_WINDOW = 0x08000000
        kwargs["creationflags"] = (DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                                   | CREATE_NO_WINDOW)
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


def mark_job_error(job_id: str, message: str) -> None:
    """Record a permanent failure on a queued job row (never raises).

    Used when the job was enqueued but the worker could not be started: without this
    the row would sit 'queued' forever and the Downloads panel would show a job that
    can never run.
    """
    try:
        db_path = resolve_db_path()
        conn = connect(db_path)
        try:
            conn.execute(
                "UPDATE download_jobs SET status='error', error=?, updated_at=?,"
                " finished_at=? WHERE id=? AND status='queued'",
                (str(message)[:500], time.time(), time.time(), job_id))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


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

    Reuse rule: a worker whose heartbeat is fresh IS our worker (single-worker contract) -
    never spawn a second one. A worker whose heartbeat went stale is treated as DEAD even
    when its process is still there (frozen in a hung read on a bad connection), so it is
    terminated and its row cleared BEFORE the replacement is spawned - otherwise every
    retry leaves another python process in the air. On a failed spawn the exception carries
    the real reason instead of pretending success.
    """
    db_path = resolve_db_path()
    pid = _live_worker_pid(db_path)
    if pid:
        return pid

    # The slot is registered but not beating: close the leftover process first.
    _kill_registered_worker(db_path)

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
        # This attempt produced nothing: close whatever it left registered so the next
        # attempt starts from a clean slot instead of stacking processes.
        _kill_registered_worker(db_path)
        time.sleep(0.5)
        before_pid, before_beat = _worker_row(db_path)
    raise RuntimeError(f"background download worker failed to start ({last_error})")
