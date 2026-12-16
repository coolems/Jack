"""Job directory model: one job = one folder under TRAINING_JOBS_DIR.

    jobs/<YYYYMMDD>_<job_name>_<8hex>/
      config.json        the requested job config (kind + hyper-params + provenance)
      requirements.txt   this job's pip requirements (base manifest + job extras)
      status.json        {state, pid, created_at, started_at, finished_at, exit_code,
                          error, output_dir, ...}
      events.jsonl       one JSON object per line: machine-readable job timeline
                         (queued, log, progress {step,total_steps,percent,...}, result,
                          error, stopped)
      STOP               marker file - worker polls it and exits cleanly
      logs/worker.log    raw worker stdout/stderr

The worker subprocess owns writes to status.json + events.jsonl; the manager owns
config.json, requirements.txt and STOP. Reads are plain JSON/line reads so no lock is
required (atomic enough for a single producer + many readers).

``job_summary`` / ``list_jobs`` return the enriched row the UI reads: timings,
exit_code, the last event and the latest structured progress of the job. The full
readable log is the tail of events.jsonl plus the worker.log tail (``read_events``
with ``tail=`` and ``read_worker_log``).
"""

import json
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from .config import (
    TRAINING_EVENTS_TAIL_DEFAULT,
    TRAINING_JOBS_DIR,
    TRAINING_WORKER_LOG_TAIL_BYTES,
    ensure_dirs,
)
from .runtime import RUNTIME_MANIFEST

STATES = ("queued", "running", "done", "failed", "stopped")

JOB_NAME_MAX = 32
_JOB_ID_RE = re.compile(r"^\d{8}_[a-z0-9][a-z0-9-]{0,31}_[0-9a-f]{8}$")
_REDACTED = "***"


def _now() -> float:
    return time.time()


def slugify_job_name(job_name: str) -> str:
    """Lowercase [a-z0-9-] slug (max 32 chars) used inside the job folder name."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(job_name or "").strip().lower())
    slug = slug[:JOB_NAME_MAX].strip("-")
    return slug or "job"


def new_job_id(job_name: str = "job") -> str:
    """<YYYYMMDD>_<job_name slug>_<8 hex identifier>."""
    return f"{time.strftime('%Y%m%d')}_{slugify_job_name(job_name)}_{uuid.uuid4().hex[:8]}"


def job_dir(job_id: str) -> str:
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
        raise ValueError("Invalid job ID")
    path = os.path.join(TRAINING_JOBS_DIR, job_id)
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(TRAINING_JOBS_DIR):
        raise ValueError("Invalid job directory")
    return path


def base_requirements() -> List[str]:
    """The shared training venv's base requirements (runtime manifest)."""
    return list(RUNTIME_MANIFEST["requirements"])


def _extra_requirements(config: Dict[str, Any]) -> List[str]:
    """Validated job extras from config['requirements'] (list of one-line pip specifiers)."""
    raw = (config or {}).get("requirements")
    if raw in (None, "", []):
        return []
    if not isinstance(raw, list):
        raise ValueError("requirements must be a list of pip specifiers")
    out: List[str] = []
    for item in raw:
        if (not isinstance(item, str) or not item.strip()
                or "\n" in item or "\r" in item):
            raise ValueError(f"Invalid requirement entry: {item!r}")
        out.append(item.strip())
    return out


def create_job(kind: str, config: Dict[str, Any], job_name: Optional[str] = None) -> str:
    """Create a job directory and write config, requirements + initial status. Returns the id."""
    ensure_dirs()
    config = dict(config or {})
    extras = _extra_requirements(config)
    display_name = str(job_name or config.get("job_name") or f"{kind} job").strip()
    for _ in range(5):
        job_id = new_job_id(display_name)
        d = job_dir(job_id)
        if not os.path.exists(d):
            break
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    with open(os.path.join(d, "requirements.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(base_requirements() + extras) + "\n")
    _write_json(os.path.join(d, "config.json"), {
        **config,
        "kind": kind,
        "job_id": job_id,
        "job_name": display_name,
    })
    _write_json(os.path.join(d, "status.json"), {
        "state": "queued",
        "kind": kind,
        "job_id": job_id,
        "job_name": display_name,
        "pid": None,
        "created_at": _now(),
        "started_at": None,
        "finished_at": None,
        "exit_code": None,
        "error": None,
        "output_dir": None,
    })
    return job_id


def redact_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Copy of a job config with API keys masked for display (disk keeps the real value)."""
    out = dict(cfg or {})
    if out.get("teacher_api_key"):
        out["teacher_api_key"] = _REDACTED
    models = out.get("models")
    if isinstance(models, list):
        masked = []
        for model in models:
            if isinstance(model, dict):
                model = dict(model)
                if model.get("api_key"):
                    model["api_key"] = _REDACTED
            masked.append(model)
        out["models"] = masked
    return out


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


def _parse_events(path: str) -> List[Dict[str, Any]]:
    """Every parseable event line of an events.jsonl file ([] when absent/unreadable)."""
    if not os.path.isfile(path):
        return []
    parsed: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    except OSError:
        return []
    return parsed


def read_events(job_id: str, after: int = 0, limit: Optional[int] = None,
                tail: Optional[int] = None) -> Dict[str, Any]:
    """Read events.jsonl.

    Default: from line index *after*, at most *limit* lines -> {events, next_after}.
    ``tail=N``: parse the whole file and return the LAST N events plus the total line
    count (next_after = total), so a long job shows its recent history instead of its
    first lines.
    """
    path = os.path.join(job_dir(job_id), "events.jsonl")
    if tail is not None:
        parsed = _parse_events(path)
        n = int(tail)
        events = parsed[-n:] if n > 0 else []
        return {"events": events, "next_after": len(parsed), "total_events": len(parsed)}
    if not os.path.exists(path):
        return {"events": [], "next_after": after}
    events = []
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


def read_worker_log(job_id: str, max_bytes: Optional[int] = None) -> str:
    """Tail of logs/worker.log (raw worker stdout/stderr); '' when the file is missing."""
    path = os.path.join(job_dir(job_id), "logs", "worker.log")
    if not os.path.isfile(path):
        return ""
    limit = int(max_bytes or TRAINING_WORKER_LOG_TAIL_BYTES)
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > limit:
                f.seek(size - limit)
            data = f.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def set_stop(job_id: str) -> None:
    open(os.path.join(job_dir(job_id), "STOP"), "w", encoding="utf-8").close()


def clear_stop(job_id: str) -> None:
    p = os.path.join(job_dir(job_id), "STOP")
    if os.path.exists(p):
        os.remove(p)


def stop_requested(job_id: str) -> bool:
    return os.path.exists(os.path.join(job_dir(job_id), "STOP"))


def job_subject(kind: Optional[str], config: Dict[str, Any]) -> str:
    """Short human label of what the job works on (teacher / compared models / base model)."""
    kind = (kind or "").lower()
    cfg = config or {}
    if kind == "generate":
        return str(cfg.get("teacher_model") or cfg.get("teacher_endpoint") or "teacher")
    if kind == "compare":
        names = []
        for model in cfg.get("models") or []:
            if isinstance(model, dict):
                names.append(str(model.get("name") or model.get("model") or "model"))
        return ", ".join(names) or "compare"
    if kind == "vision_train":
        ref = str(cfg.get("reference_dir") or "").replace("\\", "/").rstrip("/")
        return ref.split("/")[-1] or "vision"
    if kind == "vision_run":
        return str(cfg.get("vision_job") or cfg.get("video_path") or "vision")
    return str(cfg.get("base_model") or cfg.get("method") or kind or "")


_PROGRESS_KEYS = ("step", "total_steps", "percent", "produced", "total", "skipped",
                  "model_index", "models", "prompt_index", "prompts",
                  "frame", "total_frames", "epoch", "epochs")


def _progress_from_events(events: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Fields of the latest structured progress event (None when the job has none)."""
    for ev in reversed(events):
        if ev.get("type") != "progress":
            continue
        fields = {k: ev[k] for k in _PROGRESS_KEYS if ev.get(k) is not None}
        if fields:
            return fields
    return None


def _last_event(events: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not events:
        return None
    ev = events[-1]
    return {"ts": ev.get("ts"), "type": ev.get("type"),
            "message": ev.get("message") or ev.get("type") or ""}


def _duration_s(status: Dict[str, Any]) -> Optional[float]:
    started = status.get("started_at")
    if not started:
        return None
    finished = status.get("finished_at")
    if finished:
        return round(max(0.0, float(finished) - float(started)), 1)
    if status.get("state") == "running":
        return round(max(0.0, _now() - float(started)), 1)
    return None


def _summary_row(name: str, folder: str, status: Dict[str, Any],
                 cfg: Dict[str, Any]) -> Dict[str, Any]:
    events = _parse_events(os.path.join(folder, "events.jsonl"))
    tail = events[-TRAINING_EVENTS_TAIL_DEFAULT:]
    kind = status.get("kind") or cfg.get("kind")
    created = status.get("created_at") or status.get("started_at")
    if not created:
        try:
            created = os.path.getmtime(os.path.join(folder, "status.json"))
        except OSError:
            created = None
    return {
        "job_id": name,
        "job_name": cfg.get("job_name") or status.get("job_name"),
        "kind": kind,
        "state": status.get("state", "unknown"),
        "created_at": created,
        "started_at": status.get("started_at"),
        "finished_at": status.get("finished_at"),
        "duration_s": _duration_s(status),
        "exit_code": status.get("exit_code"),
        "error": status.get("error"),
        "output_dir": status.get("output_dir"),
        "method": cfg.get("method"),
        "base_model": cfg.get("base_model"),
        "subject": job_subject(kind, cfg),
        "last_event": _last_event(events),
        "progress": _progress_from_events(tail),
        "total_events": len(events),
    }


def job_summary(job_id: str) -> Dict[str, Any]:
    """The enriched list row for one job (same shape as list_jobs entries)."""
    folder = job_dir(job_id)
    status = read_json(os.path.join(folder, "status.json"), {}) or {}
    cfg = read_json(os.path.join(folder, "config.json"), {}) or {}
    return _summary_row(job_id, folder, status, cfg)


def list_jobs() -> List[Dict[str, Any]]:
    """Every job folder under TRAINING_JOBS_DIR with its timing, last event and progress."""
    ensure_dirs()
    rows: List[Dict[str, Any]] = []
    if not os.path.isdir(TRAINING_JOBS_DIR):
        return rows
    for name in os.listdir(TRAINING_JOBS_DIR):
        folder = os.path.join(TRAINING_JOBS_DIR, name)
        if not os.path.isdir(folder):
            continue
        status = read_json(os.path.join(folder, "status.json"), {}) or {}
        cfg = read_json(os.path.join(folder, "config.json"), {}) or {}
        rows.append(_summary_row(name, folder, status, cfg))
    rows.sort(key=lambda row: (row.get("created_at") or 0, row["job_id"]), reverse=True)
    return rows


def delete_job(job_id: str) -> None:
    import shutil
    d = job_dir(job_id)
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
