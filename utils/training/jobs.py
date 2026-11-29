"""Job directory model: one job = one folder under TRAINING_JOBS_DIR.

    jobs/<job_id>/
      config.json    the requested job config (kind + hyper-params + provenance)
      status.json    {state, pid, started_at, finished_at, error, output_dir, ...}
      events.jsonl   one JSON object per line, appended by the worker (progress stream)
      STOP           marker file - worker polls it and exits cleanly
      logs/          worker stdout/stderr

The worker subprocess owns writes to status.json + events.jsonl; the manager owns
config.json and STOP. Reads are plain JSON/line reads so no lock is required (atomic
enough for a single producer + many readers).
"""

import json
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from .config import TRAINING_JOBS_DIR, ensure_dirs

STATES = ("queued", "running", "done", "failed", "stopped")


def _now() -> float:
    return time.time()


def new_job_id() -> str:
    return f"job_{int(_now())}_{uuid.uuid4().hex[:8]}"


def job_dir(job_id: str) -> str:
    if not isinstance(job_id, str) or not re.fullmatch(r"job_[0-9]+_[0-9a-f]{8}", job_id):
        raise ValueError("Invalid job ID")
    path = os.path.join(TRAINING_JOBS_DIR, job_id)
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(TRAINING_JOBS_DIR):
        raise ValueError("Invalid job directory")
    return path


def create_job(kind: str, config: Dict[str, Any]) -> str:
    """Create a job directory and write its config + initial status. Returns the id."""
    ensure_dirs()
    job_id = new_job_id()
    d = job_dir(job_id)
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    _write_json(os.path.join(d, "config.json"), {**config, "kind": kind, "job_id": job_id})
    _write_json(os.path.join(d, "status.json"), {
        "state": "queued",
        "kind": kind,
        "job_id": job_id,
        "pid": None,
        "started_at": None,
        "finished_at": None,
        "error": None,
        "output_dir": None,
    })
    return job_id


def _write_json(path: str, payload: Dict[str, Any]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def read_json(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return default


def read_config(job_id: str) -> Dict[str, Any]:
    return read_json(os.path.join(job_dir(job_id), "config.json"), {}) or {}


def read_status(job_id: str) -> Dict[str, Any]:
    return read_json(os.path.join(job_dir(job_id), "status.json"), {}) or {}


def update_status(job_id: str, **fields: Any) -> None:
    d = job_dir(job_id)
    status = read_status(job_id)
    status.update(fields)
    _write_json(os.path.join(d, "status.json"), status)


def append_event(job_id: str, event: Dict[str, Any]) -> None:
    event = dict(event)
    event.setdefault("ts", _now())
    with open(os.path.join(job_dir(job_id), "events.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def read_events(job_id: str, after: int = 0, limit: Optional[int] = None) -> Dict[str, Any]:
    """Return {events:[...], next_after:int} reading from line index *after* (0-based)."""
    path = os.path.join(job_dir(job_id), "events.jsonl")
    if not os.path.exists(path):
        return {"events": [], "next_after": after}
    events: List[Dict[str, Any]] = []
    idx = 0
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if idx < after:
                idx += 1
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
            idx += 1
            if limit is not None and len(events) >= limit:
                break
    return {"events": events, "next_after": idx}


def set_stop(job_id: str) -> None:
    open(os.path.join(job_dir(job_id), "STOP"), "w", encoding="utf-8").close()


def clear_stop(job_id: str) -> None:
    p = os.path.join(job_dir(job_id), "STOP")
    if os.path.exists(p):
        os.remove(p)


def stop_requested(job_id: str) -> bool:
    return os.path.exists(os.path.join(job_dir(job_id), "STOP"))


def list_jobs() -> List[Dict[str, Any]]:
    ensure_dirs()
    jobs: List[Dict[str, Any]] = []
    if not os.path.isdir(TRAINING_JOBS_DIR):
        return jobs
    for name in sorted(os.listdir(TRAINING_JOBS_DIR), reverse=True):
        d = os.path.join(TRAINING_JOBS_DIR, name)
        if not os.path.isdir(d):
            continue
        status = read_json(os.path.join(d, "status.json"), {}) or {}
        cfg = read_json(os.path.join(d, "config.json"), {}) or {}
        jobs.append({
            "job_id": name,
            "kind": status.get("kind") or cfg.get("kind"),
            "state": status.get("state", "unknown"),
            "started_at": status.get("started_at"),
            "finished_at": status.get("finished_at"),
            "error": status.get("error"),
            "output_dir": status.get("output_dir"),
            "method": cfg.get("method"),
            "base_model": cfg.get("base_model"),
        })
    return jobs


def delete_job(job_id: str) -> None:
    import shutil
    d = job_dir(job_id)
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
