"""Background download jobs API (/api/downloads/*).

Endpoints: GET /state, POST /{id}/cancel|pause|resume|retry|restart, DELETE /{id}
(erase entry; ?erase_file=true sends the file to the OS recycle bin), DELETE /history.

THE DATABASE IS THE ONLY STORE. One table (chat_history.db -> download_jobs) holds every
job with ALL of its information and is the single source of truth: there is no state file,
no heartbeat file and no log file. The detached worker (tools/web_interact/
bg_download_worker.py, stdlib-only process) writes its progress straight into that row, so
the panel always renders database facts - live progress, speed, ETA, percentage and final
status included. The worker's own liveness lives in the download_worker table (single row:
pid + heartbeat), which is how the UI knows whether a run is still going.

The status column is also the control channel: the worker stops a transfer as soon as its
row says paused/cancelled or has been deleted, and resumes when the row goes back to
'queued'. No flag files, no side channels.

Self-repair on every poll: a row still marked running under a pid that is not the live
worker was orphaned by a crash/restart -> set back to 'queued' and start a worker, so an
abandoned transfer revives without manual intervention.

NOTE: routers/downloads.py serves /api/setup/* (tool setup progress) - a different feature.
"""

import logging
import os
import sqlite3
import subprocess
import sys
import time

from fastapi import APIRouter, HTTPException

from app.database import DOWNLOAD_JOB_COLUMNS
from app.db_manager import get_db_connection, get_db_path

logger = logging.getLogger("COOLEMS")

FINISHED_STATUSES = {"done", "error", "cancelled"}
ACTIVE_STATUSES = {"queued", "running", "paused"}
WORKER_SCRIPT_REL = os.path.join("tools", "web_interact", "bg_download_worker.py")
HB_STALE_S = 15.0          # heartbeat older than this means the worker is gone


# --- store access -------------------------------------------------------------

def _conn() -> sqlite3.Connection:
    """A connection to the store. Raises (never falls back to anything else)."""
    return get_db_connection()


def _all_rows(conn: sqlite3.Connection) -> list:
    cur = conn.execute(
        f"SELECT {', '.join(DOWNLOAD_JOB_COLUMNS)} FROM download_jobs"
        " ORDER BY created_at DESC")
    return [dict(zip(DOWNLOAD_JOB_COLUMNS, rec)) for rec in cur.fetchall()]


def _get_row(conn: sqlite3.Connection, job_id: str):
    cur = conn.execute(
        f"SELECT {', '.join(DOWNLOAD_JOB_COLUMNS)} FROM download_jobs WHERE id=?",
        (job_id,))
    rec = cur.fetchone()
    return dict(zip(DOWNLOAD_JOB_COLUMNS, rec)) if rec is not None else None


def _update(conn: sqlite3.Connection, job_id: str, **fields) -> None:
    fields["updated_at"] = time.time()
    assignments = ", ".join(f"{name}=?" for name in fields)
    conn.execute(f"UPDATE download_jobs SET {assignments} WHERE id=?",
                 (*fields.values(), job_id))
    conn.commit()


def _file_paths(row: dict) -> tuple:
    """(final path, .part path) of a job, or ('', '') when the row is incomplete."""
    dest_dir = row.get("dir") or ""
    filename = row.get("filename") or ""
    if not dest_dir or not filename:
        return "", ""
    return os.path.join(dest_dir, filename), os.path.join(dest_dir, filename + ".part")


def _has_file(row: dict) -> bool:
    final_path, part_path = _file_paths(row)
    if not final_path:
        return False
    try:
        return os.path.isfile(final_path) or os.path.isfile(part_path)
    except OSError:
        return False


def _worker_row(conn: sqlite3.Connection):
    """(pid, heartbeat_at) of the registered worker, or (None, 0.0)."""
    try:
        rec = conn.execute(
            "SELECT pid, heartbeat_at FROM download_worker WHERE id=1").fetchone()
    except sqlite3.Error:
        return None, 0.0
    if rec is None:
        return None, 0.0
    return (int(rec[0]) if rec[0] else None), float(rec[1] or 0.0)


def _live_worker_pid(conn: sqlite3.Connection):
    """pid of a worker that is beating recently; None otherwise.

    Liveness comes from the HEARTBEAT, never from probing the process: on Windows
    os.kill(pid, 0) does not test for existence - it calls TerminateProcess, so a probe
    would kill the worker it was asking about.
    """
    pid, beat = _worker_row(conn)
    if pid and (time.time() - beat) <= HB_STALE_S:
        return pid
    return None


def _public_row(row: dict, live_pid) -> dict:
    """Add the two read-time facts the panel needs, without rewriting stored rows.

    status: a 'running' row whose owner is not the live worker is reported as 'interrupted'.
    has_file: whether the downloaded file or its .part exists right now - the panel uses
    it to decide whether 'Erase file' should render at all (nothing to erase, no button).
    """
    pub = {k: v for k, v in row.items() if not str(k).startswith("_")}
    if pub.get("status") == "running" and int(pub.get("pid") or 0) != int(live_pid or -1):
        pub["status"] = "interrupted"
    pub["has_file"] = _has_file(row)
    return pub


def _recycle_path(path: str) -> bool:
    """Move *path* to the OS recycle bin instead of hard-deleting it.

    Strategies, in order, none of which raises:
      1. SHFileOperationW via ctypes.windll.shell32 - the Win32 API Explorer itself uses
         (FOF_ALLOWUNDO | FOF_NOCONFIRMATION): silent, recoverable.
      2. send2trash if the package is installed.
      3. os.remove() as the last resort so the file is at least gone.
    Returns True when the path no longer exists afterwards.
    """
    try:
        if not os.path.exists(path):
            return True
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                class _SHFILEOPSTRUCTW(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", wintypes.HWND),
                        ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR),
                        ("pTo", wintypes.LPCWSTR),
                        ("fFlags", ctypes.c_uint16),
                        ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", wintypes.LPCWSTR),
                    ]

                FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION = 0x3, 0x40, 0x10
                op = _SHFILEOPSTRUCTW()
                op.wFunc = FO_DELETE
                op.pFrom = path + "\0\0"       # double-NUL terminated per MSDN
                op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION
                res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
                if int(res) == 0 and not os.path.exists(path):
                    return True
            except Exception as e:
                logger.debug(f"download jobs: shell recycle failed for {path} ({e})")
        try:
            from send2trash import send2trash
            send2trash(path)
            return True
        except ImportError:
            pass
        except Exception as e:
            logger.debug(f"download jobs: send2trash failed for {path} ({e})")
        os.remove(path)
        return True
    except Exception as e:
        logger.warning(f"download jobs: cannot remove {path} ({e})")
        return False


def _worker_script() -> str:
    """Absolute path of bg_download_worker.py, searched through the usual roots."""
    candidates = []
    client_root = os.environ.get("COOLEMS_CLIENT_ROOT", "").strip()
    if client_root:
        candidates.append(client_root)
    try:
        from app.utils.common import get_working_root
        root = get_working_root()
        if root:
            candidates.append(root)
    except Exception:
        pass
    candidates.append(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))      # <CLIENT>/..
    candidates.append(os.getcwd())
    for root in candidates:
        path = os.path.normpath(os.path.join(str(root), WORKER_SCRIPT_REL))
        if os.path.isfile(path):
            return path
    return ""


def _spawn_worker(conn: sqlite3.Connection) -> int | None:
    """Start the detached worker if none is running; return its pid (or None).

    It talks straight to the same database file, so there is no state handover: the row
    the caller just queued is all the worker needs.
    """
    live = _live_worker_pid(conn)
    if live:
        return live
    script = _worker_script()
    if not script:
        logger.warning("download jobs: cannot locate bg_download_worker.py")
        return None
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000008 | 0x00000200   # DETACHED | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(
            [sys.executable, "-u", script, "--db", get_db_path()],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, **kwargs)
    except OSError as e:
        logger.warning(f"download jobs: worker spawn failed ({e})")
        return None
    return None      # the worker registers itself in download_worker once it starts


def _repair_orphaned_rows(conn: sqlite3.Connection) -> None:
    """Revive jobs abandoned by a dead worker (called on every poll).

    Ownership rule: a row belongs to the live worker only while its recorded pid is the
    registered one. Anything still marked running under another pid was orphaned by a
    crash or restart -> set back to 'queued' and make sure a worker is running, so an
    abandoned transfer resumes by itself (HTTP Range from the .part file).
    """
    try:
        rows = conn.execute(
            "SELECT id, pid FROM download_jobs WHERE status='running'").fetchall()
    except sqlite3.Error as e:
        logger.debug(f"download jobs: orphan scan skipped ({e})")
        return
    if not rows:
        return
    try:
        live = _live_worker_pid(conn)
        revived = []
        for job_id, pid in rows:
            if pid is None:
                continue
            if live and int(pid) == live:
                continue
            revived.append(job_id)
        if revived:
            placeholders = ",".join("?" * len(revived))
            conn.execute(
                f"UPDATE download_jobs SET status='queued', speed_bps=0, eta_s=NULL,"
                f" pid=NULL, updated_at=? WHERE id IN ({placeholders})",
                (time.time(), *revived))
            conn.commit()
            logger.info(f"download jobs: revived {len(revived)} orphaned job(s)")
            _spawn_worker(conn)
    except sqlite3.Error as e:
        logger.debug(f"download jobs: orphan repair skipped ({e})")


def _requeue(conn: sqlite3.Connection, row: dict, restart: bool) -> None:
    """Put a job back in the queue (Retry / Resume / Restart) and start a worker."""
    fields = {"status": "queued", "error": None, "speed_bps": 0, "eta_s": None,
              "pid": None, "finished_at": None,
              "attempt": int(row.get("attempt") or 1) + 1}
    if restart:
        fields.update(downloaded_bytes=0, total_bytes=None, started_at=None)
        for path in _file_paths(row):
            if path and os.path.isfile(path):
                try:
                    os.remove(path)      # fresh transfer: no stale bytes, no stale .part
                except OSError as e:
                    logger.warning(f"download jobs: cannot remove {path} ({e})")
    _update(conn, row["id"], **fields)
    _spawn_worker(conn)


def create_download_jobs_router() -> APIRouter:
    """Factory (same pattern as the other route modules) - no global state."""
    router = APIRouter(prefix="/api/downloads", tags=["downloads"])

    @router.get("/state")
    async def get_state():
        """Every download job straight from the database, newest first."""
        conn = _conn()
        try:
            _repair_orphaned_rows(conn)
            live = _live_worker_pid(conn)
            rows = [_public_row(r, live) for r in _all_rows(conn)]
        finally:
            conn.close()
        active = sum(1 for r in rows if r.get("status") in ACTIVE_STATUSES)
        return {"jobs": rows, "active_count": active, "source": "database"}

    @router.post("/{job_id}/cancel")
    async def cancel_job(job_id: str):
        """Stop a transfer. The worker notices the status between chunks and drops the .part."""
        conn = _conn()
        try:
            row = _get_row(conn, job_id)
            if row is None:
                raise HTTPException(status_code=404, detail="download job not found")
            if row.get("status") in FINISHED_STATUSES:
                return {"ok": True, "already_finished": True}
            _update(conn, job_id, status="cancelled", speed_bps=0, eta_s=None,
                    finished_at=time.time())
            live = _live_worker_pid(conn)
            if not (live and int(row.get("pid") or 0) == live):
                # Nobody is moving this file right now: drop the partial ourselves.
                _, part_path = _file_paths(row)
                if part_path and os.path.isfile(part_path):
                    try:
                        os.remove(part_path)
                    except OSError as e:
                        logger.warning(f"download jobs: cannot remove {part_path} ({e})")
            return {"ok": True}
        finally:
            conn.close()

    @router.post("/{job_id}/pause")
    async def pause_job(job_id: str):
        """Park an active download between chunks; the .part file is kept for a resume."""
        conn = _conn()
        try:
            row = _get_row(conn, job_id)
            if row is None:
                raise HTTPException(status_code=404, detail="download job not found")
            status = row.get("status")
            if status == "paused":
                return {"ok": True, "already_paused": True}
            if status in FINISHED_STATUSES:
                raise HTTPException(status_code=409, detail=f"cannot pause a {status} job")
            _update(conn, job_id, status="paused", speed_bps=0, eta_s=None)
            return {"ok": True}
        finally:
            conn.close()

    @router.post("/{job_id}/resume")
    async def resume_job(job_id: str):
        """Re-queue a paused job; the worker continues from the .part via HTTP Range."""
        conn = _conn()
        try:
            row = _get_row(conn, job_id)
            if row is None:
                raise HTTPException(status_code=404, detail="download job not found")
            if row.get("status") != "paused":
                return {"ok": True, "not_paused": True}
            _requeue(conn, row, restart=False)
            return {"ok": True}
        finally:
            conn.close()

    @router.post("/{job_id}/retry")
    async def retry_job(job_id: str):
        """Re-queue a failed/interrupted/cancelled job (Range resume from the .part)."""
        conn = _conn()
        try:
            row = _get_row(conn, job_id)
            if row is None:
                raise HTTPException(status_code=404, detail="download job not found")
            if row.get("status") in ("queued", "running"):
                return {"ok": True, "already_active": True}
            _requeue(conn, row, restart=False)
            return {"ok": True}
        finally:
            conn.close()

    @router.post("/{job_id}/restart")
    async def restart_job(job_id: str):
        """Re-download from scratch: remove the files on disk, reset progress, re-queue."""
        conn = _conn()
        try:
            row = _get_row(conn, job_id)
            if row is None:
                raise HTTPException(status_code=404, detail="download job not found")
            _requeue(conn, row, restart=True)
            return {"ok": True}
        finally:
            conn.close()

    @router.delete("/{job_id}")
    async def erase_job(job_id: str, erase_file: bool = False):
        """Two independent actions on one job row.

        erase_file=false ('Erase job'): the row is deleted from the database, so the entry
        leaves the list. The file on disk is not touched.

        erase_file=true  ('Erase file'): ONLY the files (final + .part) go to the OS
        recycle bin. The job row STAYS in the database, so its history remains in the
        list; since nothing is on disk any more, has_file is false and the panel stops
        rendering the 'Erase file' button by itself.
        """
        conn = _conn()
        try:
            row = _get_row(conn, job_id)
            if row is None:
                raise HTTPException(status_code=404, detail="download job not found")
            if not erase_file:
                conn.execute("DELETE FROM download_jobs WHERE id=?", (job_id,))
                conn.commit()
                return {"ok": True, "erased": "job", "erased_file": False,
                        "kept_job": False}
            live = _live_worker_pid(conn)
            # "Being transferred" is a fact about THIS job, not about the worker: the row
            # keeps the worker's pid after it finishes, and one worker serves every job, so
            # a done row owned by a worker that is busy with ANOTHER job is not being
            # written. Only a running row whose owner is the live worker is off limits.
            if (row.get("status") == "running"
                    and live and int(row.get("pid") or 0) == live):
                # The transfer is being written right now: never pull the file out from
                # under the worker. The panel hides the button in this state anyway.
                raise HTTPException(
                    status_code=409,
                    detail=f"cannot erase the file of a job that is being transferred"
                           f" (status: {row.get('status')})")
            removed = False
            for path in _file_paths(row):
                if path and os.path.exists(path) and _recycle_path(path):
                    removed = True
            if not removed and _has_file(row):
                raise HTTPException(status_code=500,
                                    detail="could not move the file to the recycle bin")
            return {"ok": True, "erased": "file", "erased_file": removed,
                    "kept_job": True}
        finally:
            conn.close()

    @router.delete("/history")
    async def clear_history():
        """Delete every finished row. Files on disk are never touched here."""
        conn = _conn()
        try:
            rows = _all_rows(conn)
            live = _live_worker_pid(conn)
            finished = []
            for row in rows:
                status = row.get("status")
                orphaned = status == "running" and int(row.get("pid") or 0) != int(live or -1)
                if status in FINISHED_STATUSES or orphaned:
                    finished.append(row["id"])
            if finished:
                placeholders = ",".join("?" * len(finished))
                conn.execute(
                    f"DELETE FROM download_jobs WHERE id IN ({placeholders})", finished)
                conn.commit()
            return {"ok": True, "dropped": len(finished)}
        finally:
            conn.close()

    return router
