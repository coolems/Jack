"""TrainingManager - spawn/stop/observe training & export subprocesses (server-side).

The manager is process-local (one instance per SERVER process). It keeps a handle per
spawned job so ``stop_job``/``delete_job`` can act, but the authoritative state is always
the job directory on disk (status.json + events.jsonl) - the same shape the HTTP API
serves, so a SERVER restart never loses the record of a job.

Workers run as ``<training python> -m utils.training.workers.<kind> --job-dir <dir>`` with
the repo root on PYTHONPATH and every cache (HF_HOME, TORCH_HOME, XDG_CACHE_HOME,
TRITON_CACHE_DIR, PIP_CACHE_DIR) pointing inside <TRAINING_ROOT>/cache. The interpreter is
resolved live at every spawn (see runtime.py): manual override > shared venv at
<TRAINING_ROOT>/venv > SERVER python.

``start_job`` normalizes the config BEFORE the job folder exists: dataset/testset files
and adapter/full-model folders must exist (relative paths resolve inside the training
root, absolute paths are accepted for external drives), output paths are resolved, and
the job name defaults to <kind>-<model short>. The folder is
jobs/<YYYYMMDD>_<job_name>_<8hex>/ under the training root.

Every job gets a readable timeline: a ``queued`` event at creation, worker events
(log/progress/result/error/stopped), and ``error`` events appended by the manager when
the worker process dies unexpectedly or a job left behind by a previous SERVER process
is repaired on the next observation (``_reap_stale``). ``get_log(job_id)`` returns the
log tail (last events + worker.log) the UI renders.
"""

import os
import subprocess
import time
from typing import Any, Dict, List, Optional

from .config import (
    TRAINING_EVENTS_TAIL_DEFAULT,
    TRAINING_MAX_CONCURRENT_JOBS,
    get_training_python,
    ensure_dirs,
)
from . import jobs, runtime, storage
from .job_config import default_job_name as _default_job_name, normalize_config

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
#: A queued job with no worker pid older than this is treated as never started
#: (grace covers the create -> spawn gap of a live SERVER).
STALE_QUEUE_SECONDS = 120


def _pid_alive(pid: Any) -> bool:
    """True when *pid* is a live (non-zombie) process. Only queries, never signals it."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        import psutil
        if not psutil.pid_exists(pid):
            return False
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except Exception:
        return False

_WORKER_MODULES = {
    "train": "utils.training.workers.train_worker",
    "export": "utils.training.workers.export_worker",
    "generate": "utils.training.workers.generate_worker",
    "compare": "utils.training.workers.compare_worker",
    "vision_train": "utils.training.workers.vision_train_worker",
    "vision_run": "utils.training.workers.vision_run_worker",
}
_KINDS_LABEL = "|".join(_WORKER_MODULES)
_VISION_KINDS = ("vision_train", "vision_run")


def _export_needs_runtime(config: Dict[str, Any]) -> bool:
    """True when an export worker will import torch/unsloth (merge or quantize).

    "adapter" is a plain ``shutil.copytree`` and "merged" with a ``full_model_dir``
    (an FFT job) is also just a copy, so neither needs the heavy runtime - this mirrors
    the early-return branches in export_worker.run().
    """
    method = (config.get("method") or "gguf").strip().lower()
    if method == "adapter":
        return False
    if method == "merged" and config.get("full_model_dir"):
        return False
    return True


class TrainingManager:
    def __init__(self):
        ensure_dirs()
        self._procs: Dict[str, subprocess.Popen] = {}

    # --- spawning ------------------------------------------------------------

    def _worker_module(self, kind: str) -> str:
        mod = _WORKER_MODULES.get(kind)
        if mod is None:
            raise ValueError(f"Unknown job kind '{kind}' (expected {_KINDS_LABEL})")
        return mod

    def _spawn(self, job_id: str, kind: str) -> subprocess.Popen:
        job_dir = jobs.job_dir(job_id)
        env = os.environ.copy()
        env["PYTHONPATH"] = _REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        env.update(runtime.cache_env())
        # Re-read every spawn: a venv built while the server runs is used immediately.
        python = get_training_python()
        cmd = [python, "-m", self._worker_module(kind), "--job-dir", job_dir]
        # cwd = the job folder: anything a library drops in the working directory (e.g.
        # unsloth_compiled_cache) stays inside the job, never in the repo root.
        with open(os.path.join(job_dir, "logs", "worker.log"), "a", encoding="utf-8") as log_file:
            return subprocess.Popen(cmd, cwd=job_dir, env=env, stdout=log_file, stderr=subprocess.STDOUT)

    def _normalize_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve + validate job paths before the job folder is created."""
        return normalize_config(config)

    def start_job(self, kind: str, config: Dict[str, Any]) -> str:
        """Create + spawn a job. Raises ValueError on a bad job kind / method / runtime."""
        kind = (kind or "train").strip().lower()
        if kind not in _WORKER_MODULES:
            raise ValueError(f"Unknown job kind '{kind}' (expected {_KINDS_LABEL})")

        self._reap()
        if kind == "train" and (config or {}).get("method", "qlora") not in ("qlora", "lora", "fft"):
            raise ValueError("Unknown training method (expected qlora, lora or fft)")
        # Runtime gate: heavy jobs need the shared training venv. If it is missing, kick
        # the auto-setup (idempotent) and tell the caller what is happening. Export is
        # only gated when it will actually import torch/unsloth (merge/quantize); adapter
        # (and a merged FFT copy) is a plain copy that must work without the heavy runtime.
        if (kind == "train" or kind in _VISION_KINDS
                or (kind == "export" and _export_needs_runtime(config or {}))):
            missing = runtime.probe_missing()
            if missing:
                runtime.maybe_autostart(missing)
                raise ValueError(
                    "Training runtime not ready (missing: " + ", ".join(missing) + "). "
                    "The server is installing it now in the background - watch the "
                    "Runtime row in the training panel and start again when it shows ready."
                )
        running = [j for j in jobs.list_jobs() if j["state"] in ("running", "queued")]
        if len(running) >= TRAINING_MAX_CONCURRENT_JOBS:
            raise ValueError(
                "Another training job is already running. Wait for it to finish or stop it first."
            )

        cfg = self._normalize_config(config)
        if kind in _VISION_KINDS:
            extras = list(cfg.get("requirements") or [])
            if "ultralytics" not in extras:
                extras.append("ultralytics")
            cfg["requirements"] = extras
        job_name = str(cfg.get("job_name") or "").strip() or _default_job_name(kind, cfg)
        job_id = jobs.create_job(kind, cfg, job_name=job_name)
        label = " · ".join(p for p in (kind, str(cfg.get("method") or ""),
                                       jobs.job_subject(kind, cfg)) if p)
        jobs.append_event(job_id, {"type": "queued", "message": f"Job created: {label}"})
        try:
            self._procs[job_id] = self._spawn(job_id, kind)
        except Exception:
            msg = "Failed to spawn worker subprocess"
            jobs.update_status(job_id, state="failed", error=msg, finished_at=time.time(),
                               exit_code=None)
            jobs.append_event(job_id, {"type": "error", "message": msg})
            raise
        return job_id

    # --- control -------------------------------------------------------------

    def stop_job(self, job_id: str) -> Dict[str, Any]:
        status = jobs.read_status(job_id)
        if not status:
            raise ValueError("Unknown job")
        if status.get("state") not in ("running", "queued"):
            return status

        # Cooperative stop first: the STOP marker lets a worker that polls it (generate/
        # compare) finish cleanly and record "stopped" itself.
        jobs.set_stop(job_id)

        proc = self._procs.get(job_id)
        if proc is None:
            # The worker was spawned by a previous SERVER process (or otherwise detached),
            # so we cannot signal it directly. The STOP marker still gives a live worker
            # that polls it a chance to exit; record the stop so the panel no longer shows
            # the job as running forever.
            jobs.update_status(job_id, state="stopped", finished_at=time.time())
            jobs.append_event(job_id, {
                "type": "stopped",
                "message": "Stop requested (worker not owned by this SERVER process)",
            })
            return jobs.read_status(job_id)

        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        jobs.update_status(job_id, state="stopped", finished_at=time.time())
        self._reap()
        return jobs.read_status(job_id)

    def delete_job(self, job_id: str) -> Dict[str, Any]:
        status = jobs.read_status(job_id)
        if status.get("state") in ("running", "queued"):
            raise ValueError("Cannot delete a running job - stop it first")
        proc = self._procs.pop(job_id, None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
        jobs.delete_job(job_id)
        return {"job_id": job_id, "deleted": True}

    # --- observe -------------------------------------------------------------

    def _reap(self) -> None:
        for job_id, proc in list(self._procs.items()):
            if proc.poll() is not None:
                if jobs.read_status(job_id).get("state") in ("running", "queued"):
                    code = proc.returncode
                    msg = f"Worker exited ({code}); check worker.log"
                    jobs.update_status(job_id, state="failed", error=msg,
                                       finished_at=time.time(), exit_code=code)
                    jobs.append_event(job_id, {"type": "error", "message": msg})
                del self._procs[job_id]
        self._reap_stale()

    def _reap_stale(self) -> None:
        """Repair jobs left 'running'/'queued' on disk by a previous SERVER process/crash.

        A job not tracked by this process is checked against its recorded pid: a dead
        pid marks the job failed (with an error event); a queued job with no pid is given
        STALE_QUEUE_SECONDS of grace before it is marked as never started.
        """
        if not os.path.isdir(jobs.TRAINING_JOBS_DIR):
            return
        now = time.time()
        for name in os.listdir(jobs.TRAINING_JOBS_DIR):
            if name in self._procs:
                continue
            folder = os.path.join(jobs.TRAINING_JOBS_DIR, name)
            if not os.path.isdir(folder):
                continue
            status = jobs.read_json(os.path.join(folder, "status.json"), {}) or {}
            state = status.get("state")
            if state not in ("running", "queued"):
                continue
            try:
                if state == "running":
                    if _pid_alive(status.get("pid")):
                        continue
                    msg = ("Worker process is no longer running (SERVER restarted or crashed); "
                           "see worker log")
                    jobs.update_status(name, state="failed", error=msg, finished_at=now,
                                       exit_code=status.get("exit_code"))
                else:
                    created = status.get("created_at")
                    if created and now - float(created) < STALE_QUEUE_SECONDS:
                        continue
                    msg = "Job was never started (SERVER stopped before the worker spawned)"
                    jobs.update_status(name, state="failed", error=msg, finished_at=now)
                jobs.append_event(name, {"type": "error", "message": msg})
            except ValueError:
                continue  # folder name is not a job id - leave it alone

    def get_job(self, job_id: str) -> Dict[str, Any]:
        self._reap()
        status = jobs.read_status(job_id)
        if not status:
            return {"job_id": job_id, "state": "missing"}
        cfg = jobs.read_config(job_id)
        events = jobs.read_events(job_id, tail=TRAINING_EVENTS_TAIL_DEFAULT)
        summary = jobs.job_summary(job_id)
        status["config"] = jobs.redact_config(cfg)
        status["events"] = events["events"]
        status["total_events"] = events.get("total_events", len(events["events"]))
        for key in ("created_at", "duration_s", "exit_code", "last_event", "progress", "subject"):
            status[key] = summary.get(key)
        status["alive"] = job_id in self._procs and self._procs[job_id].poll() is None
        return status

    def get_log(self, job_id: str, tail: Optional[int] = None) -> Dict[str, Any]:
        """Readable log of one job: summary + last events + worker.log tail."""
        self._reap()
        if not os.path.isdir(jobs.job_dir(job_id)):
            raise ValueError("Unknown job")
        n = int(tail or 0) or TRAINING_EVENTS_TAIL_DEFAULT
        summary = jobs.job_summary(job_id)
        events = jobs.read_events(job_id, tail=n)
        return {
            "job_id": job_id,
            "state": summary.get("state"),
            "summary": summary,
            "total_events": events.get("total_events", len(events["events"])),
            "events": events["events"],
            "worker_log": jobs.read_worker_log(job_id),
        }

    def list_jobs(self) -> List[Dict[str, Any]]:
        self._reap()
        return jobs.list_jobs()

    def get_events(self, job_id: str, after: int = 0, limit: Optional[int] = None) -> Dict[str, Any]:
        return jobs.read_events(job_id, after=after, limit=limit)

    # --- runtime probe -------------------------------------------------------

    def training_available(self) -> Dict[str, Any]:
        """Runtime state for the panel: interpreter, missing packages, live setup stages.

        Thin delegate to utils.training.runtime.status() so the panel and the manager
        always report the same thing (shared venv detection + background build progress).
        """
        return runtime.status()


_manager: Optional[TrainingManager] = None


def get_manager() -> TrainingManager:
    global _manager
    if _manager is None:
        _manager = TrainingManager()
    return _manager
