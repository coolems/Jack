"""Background download worker - its OWN detached OS process, talking straight to the DB.

Usage: python bg_download_worker.py --db <chat_history.db> [--log <file>]

The database IS the queue. This process claims a row from ``download_jobs`` with an atomic
``UPDATE ... WHERE status='queued'``, streams the body to ``<dir>/<filename>.part`` and
writes progress (bytes, speed, ETA, status) back into that same row about once a second.
Nothing else is stored on disk: no state file, no heartbeat file, no log (--log is off
unless the caller explicitly asks for one).

Why a separate process: a detached worker survives client/server/UI crashes, so a running
transfer can never be killed by the app dying. Because it is stdlib-only it cannot import
the application; the DB path is handed to it on the command line.

The ``status`` column is the only control channel:
    queued    -> claimable (the UI sets it on Retry / Restart / Resume)
    running   -> this worker is working on it
    paused    -> the UI parked it mid-transfer; the .part file is kept for a Range resume
    cancelled -> the UI cancelled it; the .part file is removed
    done/error-> finished
A DELETED row means the job was erased: the worker aborts and removes its .part.
"""

import argparse
import logging
import os
import socket
import sqlite3
import sys
import time
import traceback
from urllib.parse import urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger("coolems.download.worker")

# Same complete Chrome UA contract as tools/web_interact/download_file.py BROWSER_HEADERS
# (truncated UAs ending at AppleWebKit/537.36 are a known bot signature). Duplicated on
# purpose: standalone process, stdlib only.
BROWSER_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
    'Accept': '*/*',
    'Accept-Language': 'en-US,en;q=0.9',
    # identity: no transparent compression, so Content-Length and the .part size describe the
    # SAME bytes and a Range resume can never mix a compressed and an uncompressed body.
    'Accept-Encoding': 'identity',
}

CHUNK_BYTES = 256 * 1024                 # streamed chunk - nothing buffered whole in RAM
PROGRESS_INTERVAL_S = 1.0                # how often progress is written to the row
MAX_TRANSFER_RETRIES = 20                # attempts per job (each resumes the .part file)
RETRY_BASE_S = 5.0                       # first backoff delay, doubled per attempt...
RETRY_MAX_DELAY_S = 300.0                # ...capped here
BEAT_INTERVAL_S = 2.0                    # how often worker liveness is refreshed
IDLE_EXIT_AFTER_S = 30.0                 # exit after this long with nothing to do
IDLE_SLEEP_S = 1.0
SPEED_EWMA_ALPHA = 0.3
MAX_CONSECUTIVE_DB_ERRORS = 30
WORKER_SLOT_STALE_S = 10.0               # another worker beating within this window wins

_ROW_KEYS = ("id", "url", "filename", "dir", "status", "attempt",
             "downloaded_bytes", "total_bytes")


# --- database helpers ---------------------------------------------------------

def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _beat(conn: sqlite3.Connection) -> bool:
    """Publish 'this worker is alive' in the single download_worker row.

    Returns False when ANOTHER worker with a fresh heartbeat owns the slot: a stale
    heartbeat means the predecessor is gone and the row is taken over. This is what stops
    the process spam on a bad connection - a frozen predecessor stops beating, so the fresh
    replacement legitimately takes over, and the frozen one then loses its slot and exits
    instead of fighting back with its own INSERT OR REPLACE.
    """
    now = time.time()
    me = os.getpid()
    rec = conn.execute("SELECT pid, heartbeat_at FROM download_worker WHERE id=1").fetchone()
    if rec is None:
        conn.execute("INSERT OR REPLACE INTO download_worker"
                     " (id, pid, started_at, heartbeat_at) VALUES (1, ?, ?, ?)",
                     (me, now, now))
        conn.commit()
        return True
    owner, beat = int(rec[0] or 0), float(rec[1] or 0)
    if owner == me:
        conn.execute("UPDATE download_worker SET heartbeat_at=? WHERE id=1", (now,))
        conn.commit()
        return True
    if (now - beat) <= WORKER_SLOT_STALE_S:
        return False        # another live worker owns the slot - never steal it
    conn.execute("INSERT OR REPLACE INTO download_worker"
                 " (id, pid, started_at, heartbeat_at) VALUES (1, ?, ?, ?)",
                 (me, now, now))
    conn.commit()
    return True


def _claim_worker_slot(conn: sqlite3.Connection) -> bool:
    """Register as THE worker, or refuse when another one is already beating.

    Single-worker contract: two workers would fight over the same row (flapping status,
    two transfers writing the same .part), so a fresh process steps aside instead. A row
    whose heartbeat is stale belongs to a dead predecessor and is taken over.
    """
    now = time.time()
    me = os.getpid()
    rec = conn.execute("SELECT pid, heartbeat_at FROM download_worker WHERE id=1").fetchone()
    if rec is not None:
        other_pid, beat = int(rec[0] or 0), float(rec[1] or 0)
        if other_pid and other_pid != me and (now - beat) <= WORKER_SLOT_STALE_S:
            return False
    conn.execute("INSERT OR REPLACE INTO download_worker"
                 " (id, pid, started_at, heartbeat_at) VALUES (1, ?, ?, ?)",
                 (me, now, now))
    conn.commit()
    return True


def _deregister(conn: sqlite3.Connection) -> None:
    """Remove our own liveness row when the worker shuts down."""
    try:
        conn.execute("DELETE FROM download_worker WHERE id=1 AND pid=?", (os.getpid(),))
        conn.commit()
    except sqlite3.Error:
        pass


def _row(conn: sqlite3.Connection, job_id: str):
    rec = conn.execute(
        "SELECT " + ", ".join(_ROW_KEYS) + " FROM download_jobs WHERE id=?",
        (job_id,)).fetchone()
    return dict(zip(_ROW_KEYS, rec)) if rec is not None else None


def _claim_next(conn: sqlite3.Connection):
    """Atomically take the oldest queued job; None when the queue is empty."""
    now = time.time()
    rec = conn.execute(
        "SELECT id FROM download_jobs WHERE status='queued'"
        " ORDER BY COALESCE(created_at, 0) LIMIT 1").fetchone()
    if rec is None:
        return None
    job_id = rec[0]
    cur = conn.execute(
        "UPDATE download_jobs SET status='running', pid=?, started_at=?, updated_at=?,"
        " error=NULL WHERE id=? AND status='queued'",
        (os.getpid(), now, now, job_id))
    conn.commit()
    if cur.rowcount != 1:      # another worker won the race - try again next pass
        return None
    return _row(conn, job_id)


def _status_of(conn: sqlite3.Connection, job_id: str):
    """Current status, or None when the row was erased."""
    rec = conn.execute("SELECT status FROM download_jobs WHERE id=?", (job_id,)).fetchone()
    return rec[0] if rec is not None else None


def _progress(conn: sqlite3.Connection, job_id: str, **fields) -> bool:
    """Write progress fields into the job row. False means the row no longer exists."""
    fields["updated_at"] = time.time()
    assignments = ", ".join(f"{name}=?" for name in fields)
    cur = conn.execute(f"UPDATE download_jobs SET {assignments} WHERE id=?",
                       (*fields.values(), job_id))
    conn.commit()
    return cur.rowcount == 1


# --- transfer -----------------------------------------------------------------

def _host_is_private(host: str) -> bool:
    """Inline SSRF floor: reject literal private/reserved targets and DNS names that
    resolve into them. The full fail-closed gate ran in download_file() before the job
    was queued; this second check covers DNS re-binding between enqueue and transfer.
    Stdlib only - no tools.ssrf_guard import is possible in this process."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False   # unresolvable host - let the request itself report the error
    for info in infos:
        ip = info[4][0]
        try:
            if socket.inet_pton(socket.AF_INET6, ip):
                if ip.startswith(("fe80", "fc", "fd")) or ip == "::1":
                    return True
                continue
            octets = [int(o) for o in ip.split(".")]
        except (ValueError, OSError):
            continue
        if len(octets) != 4:
            continue
        first, second = octets[0], octets[1]
        if (first in (0, 10, 127) or (first == 169 and second == 254)
                or (first == 172 and 16 <= second <= 31)
                or (first == 192 and second in (0, 168))):
            return True
    return False


def _window_speed(prev_speed: float, delta_bytes: int, elapsed: float) -> float:
    """EWMA-blended transfer speed for one measurement window, in bytes/second.

    Speed is sampled once per progress window (bytes written since the last flush divided
    by the elapsed wall time), NOT per read: a single buffered read completes in
    microseconds and would report tens of GB/s. A degenerate window (no time passed) keeps
    the previous value instead of inventing a number.
    """
    if elapsed <= 0 or delta_bytes < 0:
        return prev_speed
    sample = delta_bytes / elapsed
    if prev_speed <= 0:
        return sample
    return prev_speed * (1 - SPEED_EWMA_ALPHA) + sample * SPEED_EWMA_ALPHA


def _eta_s(total, downloaded, speed):
    if not total or speed <= 0 or total <= downloaded:
        return None
    seconds = (total - downloaded) / speed
    return int(seconds) if 0 <= seconds <= 86400 * 7 else None


def _discard(path: str) -> None:
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


class _RowGone(Exception):
    """The job row was erased (or parked/cancelled) - stop, do not record a failure."""


class _SlotLost(Exception):
    """Another worker owns the download_worker slot - this process must exit quietly.

    Two workers on one slot means two transfers writing the same .part file, so the loser
    always steps aside; the replacement (spawned after this one stopped beating) wins.
    """


def _is_transient(error: Exception) -> bool:
    """True when the same request may succeed on a later attempt, resuming the .part file.

    Network blips (reset, timeout, dropped connection, DNS hiccup) and the temporary HTTP
    statuses are transient. A 4xx answer, a full disk or a read-only folder is NOT: retrying
    would only repeat the same failure.
    """
    import errno as _errno
    from urllib.error import HTTPError, URLError

    if isinstance(error, HTTPError):
        return error.code in (408, 425, 429, 500, 502, 503, 504)
    if isinstance(error, OSError):
        if error.errno in (_errno.ENOSPC, _errno.EACCES, _errno.EROFS, _errno.EPERM):
            return False
        return True
    return isinstance(error, URLError)


def _wait_before_retry(conn: sqlite3.Connection, row: dict, delay: float) -> None:
    """Sleep *delay* seconds while keeping the worker alive and watching the control row.

    Raises _SlotLost when the worker slot passes to another process: on a bad connection a
    retry wait is the longest stretch without a transfer, so it must not hold a slot that a
    replacement already took over.
    """
    deadline = time.monotonic() + max(0.0, delay)
    while time.monotonic() < deadline:
        status = _status_of(conn, row["id"])
        if status is None or status in ("cancelled", "paused"):
            raise _RowGone()
        if not _beat(conn):
            raise _SlotLost()
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _stream_once(conn: sqlite3.Connection, row: dict) -> str:
    """One transfer attempt. Returns 'done' | 'gone' | 'cancel' | 'paused'.

    Raises on any transfer error - the caller decides whether to retry.
    """
    job_id = row["id"]
    dest_dir = row["dir"] or ""
    filename = row["filename"] or ""
    if not dest_dir or not filename:
        raise RuntimeError("job row has no target directory/filename")
    os.makedirs(dest_dir, exist_ok=True)
    part_path = os.path.join(dest_dir, filename + ".part")
    final_path = os.path.join(dest_dir, filename)

    headers = dict(BROWSER_HEADERS)
    resume_from = 0
    if os.path.isfile(part_path):
        resume_from = os.path.getsize(part_path)
        if resume_from > 0:
            headers["Range"] = f"bytes={resume_from}-"

    req = Request(row["url"], headers=headers)
    aborted = None
    downloaded = resume_from
    total = None

    with urlopen(req, timeout=60) as resp:   # noqa: S310 - scheme validated at enqueue
        code = getattr(resp, "status", resp.getcode())
        if code == 206 and resume_from > 0:
            mode = "ab"        # server accepted the Range - append to the partial file
        else:
            mode = "wb"        # full body (200) or Range ignored - start over
            resume_from = 0
            downloaded = 0
        declared = resp.headers.get("Content-Length")
        if declared:
            try:
                total = int(declared) + (resume_from if code == 206 else 0)
            except ValueError:
                total = None

        # SPEED IS MEASURED PER PROGRESS WINDOW, never per chunk. A single resp.read()
        # often returns from urllib's internal buffer in microseconds, which made the old
        # per-chunk 'len(chunk) / dt' sample read as tens of GB/s. Bytes over the elapsed
        # time since the previous flush is what actually happened.
        speed = 0.0
        now0 = time.monotonic()
        window_start = now0        # start of the current measurement window
        window_bytes = downloaded  # bytes already counted at window_start
        last_flush = now0
        last_beat = now0

        with open(part_path, mode) as out:
            while True:
                # The job row is the control channel: while it says 'running' we stream;
                # 'paused' / 'cancelled' / a deleted row stop us between chunks, so the
                # open handle is always closed before any cleanup happens (on Windows
                # removing a file that is still open raises PermissionError).
                status = _status_of(conn, job_id)
                if status is None:
                    aborted = "gone"        # erased from the UI - drop everything
                    break
                if status == "cancelled":
                    aborted = "cancel"
                    break
                if status == "paused":
                    aborted = "paused"      # parked: .part stays, Resume re-queues it
                    break
                chunk = resp.read(CHUNK_BYTES)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if now - last_flush >= PROGRESS_INTERVAL_S:
                    speed = _window_speed(speed, downloaded - window_bytes,
                                          now - window_start)
                    window_start, window_bytes = now, downloaded
                    last_flush = now
                    _progress(conn, job_id, downloaded_bytes=downloaded,
                              total_bytes=total, speed_bps=int(speed),
                              eta_s=_eta_s(total, downloaded, speed))
                if now - last_beat >= BEAT_INTERVAL_S:
                    last_beat = now
                    if not _beat(conn):
                        raise _SlotLost()

    if aborted == "gone":
        _discard(part_path)
        return "gone"
    if aborted == "cancel":
        _discard(part_path)
        _progress(conn, job_id, status="cancelled", speed_bps=0, eta_s=None,
                  finished_at=time.time())
        return "cancel"
    if aborted == "paused":
        _progress(conn, job_id, status="paused", downloaded_bytes=downloaded,
                  total_bytes=total, speed_bps=0, eta_s=None)
        return "paused"

    # A body that ends short of its declared length is a broken transfer, not a success.
    on_disk = os.path.getsize(part_path)
    if total is not None and on_disk < total:
        raise ConnectionError(
            f"body ended early: {on_disk:,} of {total:,} bytes (resumable)")

    os.replace(part_path, final_path)
    _progress(conn, job_id, status="done", downloaded_bytes=on_disk,
              total_bytes=on_disk, speed_bps=0, eta_s=None, error=None,
              finished_at=time.time())
    return "done"


def _run_job(conn: sqlite3.Connection, row: dict) -> None:
    """Drive one job to disk, retrying transient failures by RESUMING the .part file.

    One call is enough to finish a big transfer: a dropped connection, a reset or a 5xx
    answer is retried with exponential backoff (5s -> 10s -> ... capped), each attempt
    continuing from the bytes already on disk via HTTP Range. The job only ends in 'error'
    when the failure is permanent (4xx, full disk), the retry budget is spent, or the local
    user cancelled it.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            outcome = _stream_once(conn, row)
        except (_RowGone, _SlotLost):
            return
        except Exception as e:
            if not _is_transient(e) or attempt >= MAX_TRANSFER_RETRIES:
                raise
            delay = min(RETRY_BASE_S * (2 ** (attempt - 1)), RETRY_MAX_DELAY_S)
            logger.debug("job %s attempt %d failed (%r) - retrying in %.0fs",
                         row["id"], attempt, e, delay)
            try:
                _progress(conn, row["id"], error=f"retrying after: {str(e)[:200]}")
                _wait_before_retry(conn, row, delay)
            except (_RowGone, _SlotLost):
                return
            continue

        if outcome != "done":
            return   # gone / cancel / paused: already recorded by _stream_once
        return


def _record_failure(conn: sqlite3.Connection, row: dict, error: Exception) -> None:
    """Store the final failure on the job row; keep the .part only when it is resumable."""
    job_id = row["id"]
    part_path = os.path.join(row.get("dir") or "", (row.get("filename") or "") + ".part")
    current = _status_of(conn, job_id)
    if current is None:
        _discard(part_path)        # erased while failing - nothing may be left behind
        return
    if current in ("paused", "cancelled"):
        if current == "cancelled":
            _discard(part_path)
        return
    _progress(conn, job_id, status="error", error=str(error)[:500], speed_bps=0,
              eta_s=None, finished_at=time.time())
    if not _is_transient(error):    # permanent (4xx, no space...) -> drop the partial file
        _discard(part_path)


def _setup_logging(path: str) -> None:
    """Optional debug log. Default: silent - the database row carries the real state."""
    logger.setLevel(logging.DEBUG)
    if path:
        try:
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(handler)
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Detached background download worker")
    parser.add_argument("--db", required=True, help="path to chat_history.db")
    parser.add_argument("--log", default="", help="optional debug log file")
    args = parser.parse_args()
    _setup_logging(args.log)

    if not os.path.isfile(args.db):
        logger.error(f"database not found: {args.db}")
        return 2
    conn = _connect(args.db)
    if not _claim_worker_slot(conn):
        logger.debug("another download worker is already running - exiting")
        return 0

    idle_since = None
    db_errors = 0
    while True:
        try:
            if not _beat(conn):
                # Another worker took the slot while we were stalled (bad connection):
                # exit quietly instead of fighting over the same .part file.
                logger.debug("lost the download worker slot - exiting")
                return 0
            row = _claim_next(conn)
            db_errors = 0
        except sqlite3.Error as e:
            db_errors += 1
            logger.debug(f"database error {db_errors}/{MAX_CONSECUTIVE_DB_ERRORS}: {e}")
            if db_errors >= MAX_CONSECUTIVE_DB_ERRORS:
                return 1
            time.sleep(2.0)
            continue

        if row is None:
            if idle_since is None:
                idle_since = time.time()
            elif time.time() - idle_since >= IDLE_EXIT_AFTER_S:
                _deregister(conn)
                return 0
            time.sleep(IDLE_SLEEP_S)
            continue

        idle_since = None
        try:
            host = (urlparse(row["url"]).hostname or "").lower()
            if host and _host_is_private(host):
                raise RuntimeError("blocked by SSRF floor: target resolves to a private range")
            _run_job(conn, row)
        except _SlotLost:
            logger.debug("lost the download worker slot mid-job - exiting")
            return 0
        except Exception as e:
            logger.debug(f"job {row['id']} failed: {e}\n{traceback.format_exc()}")
            try:
                _record_failure(conn, row, e)
            except sqlite3.Error:
                pass


if __name__ == "__main__":
    sys.exit(main())
