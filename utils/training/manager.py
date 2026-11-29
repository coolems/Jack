"""TrainingManager - spawn/stop/observe training & export subprocesses (server-side).

The manager is process-local (one instance per SERVER process). It keeps a handle per
spawned job so ``stop_job``/``delete_job`` can act, but the authoritative state is always
the job directory on disk (status.json + events.jsonl) - the same shape the HTTP API
serves, so a SERVER restart never loses the record of a job.

Workers run as ``<training python> -m utils.training.workers.<kind> --job-dir <dir>`` with
the repo root on PYTHONPATH. The interpreter is resolved live at every spawn (see
runtime.py): manual override > auto-built venv at tools/train_tool/venv > SERVER python.
A train/export start while the runtime is missing triggers the background auto-install.
"""

import os
import subprocess
from typing import Any, Dict, List, Optional

from .config import (
    TRAINING_MAX_CONCURRENT_JOBS,
    get_training_python,
    ensure_dirs,
)
from . import jobs, runtime

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_WORKER_MODULES = {
    "haru": "utils.training.workers.haru_worker",
    "train": "utils.training.workers.train_worker",
    "export": "utils.training.workers.export_worker",
    "generate": "utils.training.workers.generate_worker",
    "compare": "utils.training.workers.compare_worker",
}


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
            raise ValueError(f"Unknown job kind '{kind}' (expected train|export|generate|compare)")
        return mod

    def _spawn(self, job_id: str, kind: str) -> subprocess.Popen:
        job_dir = jobs.job_dir(job_id)
        env = os.environ.copy()
        env["PYTHONPATH"] = _REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        # Re-read every spawn: a runtime built while the server runs is used immediately.
        python = os.environ["COOLEMS_HARU_PYTHON"] if kind == "haru" else get_training_python()
        cmd = [python, "-m", self._worker_module(kind), "--job-dir", job_dir]
        with open(os.path.join(job_dir, "logs", "worker.log"), "a", encoding="utf-8") as log_file:
            return subprocess.Popen(cmd, cwd=_REPO_ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT)

    def start_job(self, kind: str, config: Dict[str, Any]) -> str:
        """Create + spawn a job. Raises ValueError on a bad job kind / method / runtime."""
        kind = (kind or "train").strip().lower()
        if kind not in _WORKER_MODULES:
            raise ValueError(f"Unknown job kind '{kind}' (expected train|export|generate|compare)")

        self._reap()
        if kind == "haru":
            if not os.path.isfile(os.environ.get("COOLEMS_HARU_PYTHON", "")) or not os.path.isfile(os.path.join(os.environ.get("COOLEMS_HARU_BASE", ""), "model.safetensors")):
                raise ValueError("Set COOLEMS_HARU_PYTHON and COOLEMS_HARU_BASE on the server; see v_006_ro/to_do.md")
        if kind == "train" and config.get("method", "qlora") not in ("qlora", "lora", "fft"):
            raise ValueError("Unknown training method (expected qlora, lora or fft)")
        # Runtime gate: heavy jobs need the training venv. If it is missing, kick the
        # auto-setup (idempotent) and tell the caller what is happening. Export is only
        # gated when it will actually import torch/unsloth (merge/quantize); adapter (and
        # a merged FFT copy) is a plain copy that must work without the heavy runtime.
        if kind == "train" or (kind == "export" and _export_needs_runtime(config)):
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

        job_id = jobs.create_job(kind, config)
        try:
            self._procs[job_id] = self._spawn(job_id, kind)
        except Exception:
            jobs.update_status(job_id, state="failed", error="Failed to spawn worker subprocess")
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
            jobs.update_status(job_id, state="stopped")
            return jobs.read_status(job_id)

        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        jobs.update_status(job_id, state="stopped")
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
                    jobs.update_status(job_id, state="failed", error=f"Worker exited ({proc.returncode}); check worker.log")
                del self._procs[job_id]

    def get_job(self, job_id: str) -> Dict[str, Any]:
        self._reap()
        status = jobs.read_status(job_id)
        if not status:
            return {"job_id": job_id, "state": "missing"}
        cfg = jobs.read_config(job_id)
        events = jobs.read_events(job_id, after=0, limit=200)
        status["config"] = cfg
        status["events"] = events["events"]
        status["alive"] = job_id in self._procs and self._procs[job_id].poll() is None
        return status

    def list_jobs(self) -> List[Dict[str, Any]]:
        self._reap()
        return jobs.list_jobs()

    def get_events(self, job_id: str, after: int = 0, limit: Optional[int] = None) -> Dict[str, Any]:
        return jobs.read_events(job_id, after=after, limit=limit)

    # --- runtime probe -------------------------------------------------------

    def training_available(self) -> Dict[str, Any]:
        """Runtime state for the panel: interpreter, missing packages, live setup stages.

        Thin delegate to utils.training.runtime.status() so the panel and the manager
        always report the same thing (auto venv detection + background build progress).
        """
        return runtime.status()


_manager: Optional[TrainingManager] = None


def get_manager() -> TrainingManager:
    global _manager
    if _manager is None:
        _manager = TrainingManager()
    return _manager
