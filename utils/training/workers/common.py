"""Shared helpers for training/export worker subprocesses.

A worker is spawned as ``<python> <worker_script> --job-dir <jobs>/<id>``. It reads the
job config, writes events + status through the jobs module, polls the STOP marker, and
never raises out of ``main`` - a failure is recorded in status.json and the process exits
non-zero so the manager can surface it.
"""

import argparse

# Exit code a worker returns after a clean cooperative stop. ``mark_stopped()`` already
# recorded "stopped" in status.json, so ``main()`` must NOT follow it with ``mark_done()``
# (which would overwrite "stopped" with "done") and the process exits 0 (not a failure).
STOPPED_EXIT = 2

from ..jobs import (
    append_event,
    job_dir,
    read_config,
    set_stop,
    stop_requested,
    update_status,
)


def parse_job_dir_arg() -> str:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--job-dir", required=True, help="Absolute path to the job directory")
    args = parser.parse_args()
    return args.job_dir


def job_id_from_dir(d: str) -> str:
    import os
    return os.path.basename(os.path.normpath(d))


def _log_path(d: str, name: str) -> str:
    import os
    return os.path.join(d, "logs", name)


def open_log(job_dir_path: str, name: str):
    import os
    os.makedirs(os.path.join(job_dir_path, "logs"), exist_ok=True)
    return open(_log_path(job_dir_path, name), "a", encoding="utf-8", buffering=1)


def fail(job_id: str, message: str, code: int = 1) -> int:
    """Record a failure (with finish time + exit code) and return the process exit code."""
    import time
    update_status(job_id, state="failed", error=message, finished_at=time.time(),
                  exit_code=code)
    append_event(job_id, {"type": "error", "message": message})
    return code


def mark_running(job_id: str, pid: int) -> None:
    import time
    update_status(job_id, state="running", pid=pid, started_at=time.time(), error=None)


def mark_done(job_id: str, output_dir: str = None) -> None:
    import time
    update_status(job_id, state="done", finished_at=time.time(), error=None,
                  output_dir=output_dir, exit_code=0)


def emit(job_id: str, type_: str, **fields) -> None:
    append_event(job_id, {"type": type_, **fields})


def should_stop(job_id: str) -> bool:
    return stop_requested(job_id)


def mark_stopped(job_id: str) -> None:
    import time
    update_status(job_id, state="stopped", finished_at=time.time(), exit_code=STOPPED_EXIT)
    emit(job_id, "stopped")


# Re-exported so workers can import from one module.
__all__ = [
    "parse_job_dir_arg", "job_id_from_dir", "open_log", "fail", "mark_running",
    "mark_done", "emit", "should_stop", "mark_stopped", "read_config", "job_dir",
    "update_status", "append_event", "set_stop", "stop_requested", "STOPPED_EXIT",
]
