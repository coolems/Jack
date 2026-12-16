"""Shared training venv + per-job requirements (SERVER side).

Every training job runs on ONE shared venv at <TRAINING_ROOT>/venv (TRAINING_ROOT is
<repo>/.temp/ai_training unless COOLEMS_TRAINING_ROOT overrides it). Each job folder
carries its own requirements.txt (the base manifest + job extras); a requirements set is
installed once per venv and recorded as venv/.job_reqs/<hash>.done. The markers live
inside the venv, so a lost venv is rebuilt by the next job start, which then installs its
own requirements again.

Layout:
    <TRAINING_ROOT>/venv/                  shared interpreter (resolve_training_python)
    <TRAINING_ROOT>/venv/.job_reqs/        <hash>.done marker per installed requirements set
    <TRAINING_ROOT>/requirements.txt       base manifest requirements (auto-setup)
    <TRAINING_ROOT>/.setup_progress.json   live venv/pip stage state (status()['stages'])
    <TRAINING_ROOT>/cache/                 HF/torch/xdg/triton/pip caches (cache_env())

COOLEMS_TRAINING_PYTHON still wins over the shared venv (manual override), and the whole
auto-setup is best-effort: a failure is recorded in status() and never breaks the WS
health/job traffic that triggered it.
"""

import logging
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("COOLEMS.Training.Runtime")

#: Single source of truth for what a working training runtime needs. torch is pinned
#: to the same cu128 build the image tool uses; unsloth pulls transformers/accelerate
#: and installs its prebuilt CUDA kernels itself.
RUNTIME_MANIFEST: Dict[str, Any] = {
    "name": "training",
    "version": 2,
    "requirements": [
        "torch==2.9.1+cu128",
        "unsloth",
        "trl",
        "datasets",
        "peft",
        "bitsandbytes",
    ],
    "extra_index_urls": [
        "https://download.pytorch.org/whl/cu128",
    ],
    "notes": "Shared training venv at <repo>/.temp/ai_training/venv: created on first use, "
             "then each job's requirements.txt (base manifest + job extras) is installed "
             "once and marked under venv/.job_reqs/.",
}

#: Packages whose absence means "cannot train yet".
REQUIRED_PACKAGES = ("torch", "datasets", "trl", "peft", "unsloth")

_PIP_TIMEOUT_SEC = 10800            # multi-GB first install
_BASE_REQS_FILENAME = "requirements.txt"
_MARKER_DIR = ".job_reqs"

_PROBE_TTL_SEC = 30.0
_probe_cache: Dict[str, Any] = {"ts": 0.0, "python": None, "missing": None}

_setup_lock = threading.Lock()
_setup_state: Dict[str, Any] = {"thread": None, "started_at": None, "error": None,
                                "finished_at": None, "trigger": None}


def _cfg():
    """utils.training.config, imported lazily (config imports runtime at module load)."""
    from . import config
    return config


def _client_builtin_dir() -> str:
    """CLIENT-owned builtin tools folder (the shared bootstrap helpers live there)."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "CLIENT", "tools", "builtin")


def _tb():
    """Import the CLIENT-owned tool_bootstrap package (shared pip/progress helpers).

    The SERVER has no top-level tools/ package: the builtin folder is registered on the
    'tools' namespace package so the existing 'tools.tool_bootstrap' imports resolve here.
    """
    import importlib
    import types

    builtin = _client_builtin_dir()
    pkg = sys.modules.get("tools")
    if pkg is None:
        pkg = types.ModuleType("tools")
        pkg.__path__ = [builtin]
        pkg.__package__ = "tools"
        sys.modules["tools"] = pkg
    else:
        paths = list(getattr(pkg, "__path__", None) or [])
        if builtin not in paths:
            pkg.__path__ = paths + [builtin]
    return importlib.import_module("tools.tool_bootstrap")


def _tb_sub(name: str):
    """One tool_bootstrap submodule (after _tb() registered the namespace path)."""
    import importlib
    _tb()
    return importlib.import_module(f"tools.tool_bootstrap.{name}")


# --- paths -------------------------------------------------------------------

def runtime_dir() -> str:
    """The training root (all training artefacts live under it)."""
    return _cfg().TRAINING_ROOT


def venv_dir() -> str:
    """The shared training venv folder."""
    return _cfg().TRAINING_VENV_DIR


def _venv_python_path() -> str:
    base = venv_dir()
    if os.name == "nt":
        return os.path.join(base, "Scripts", "python.exe")
    return os.path.join(base, "bin", "python")


def venv_python() -> Optional[str]:
    """The shared venv's python executable, or None when the venv does not exist."""
    py = _venv_python_path()
    return py if os.path.isfile(py) else None


def cache_env() -> Dict[str, str]:
    """Env overrides placing every model/download cache inside TRAINING_CACHE_DIR."""
    cfg = _cfg()
    out: Dict[str, str] = {}
    for sub, var in cfg.TRAINING_CACHE_ENV.items():
        path = os.path.join(cfg.TRAINING_CACHE_DIR, sub)
        os.makedirs(path, exist_ok=True)
        out[var] = path
    return out


def resolve_training_python() -> str:
    """Interpreter training jobs run on: manual override > shared venv > server python."""
    override = os.environ.get("COOLEMS_TRAINING_PYTHON", "").strip()
    if override:
        return override
    return venv_python() or sys.executable


# --- requirements ------------------------------------------------------------

def job_requirements(job_dir: str) -> List[str]:
    """Requirements lines of a job (its requirements.txt), or [] when missing."""
    path = os.path.join(job_dir, "requirements.txt")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]
    except OSError:
        return []


def requirements_hash(reqs: List[str]) -> str:
    """Marker key for a requirements set (16 hex chars)."""
    return _tb_sub("setup_progress").sha256_prefix("\n".join(reqs) + "\n")


def _marker_path(reqs: List[str]) -> str:
    return os.path.join(venv_dir(), _MARKER_DIR, requirements_hash(reqs) + ".done")


def is_requirements_installed(reqs: List[str]) -> bool:
    """True when this venv exists and already has this exact requirements set installed."""
    if not reqs or venv_python() is None:
        return False
    return os.path.isfile(_marker_path(reqs))


def mark_installed(reqs: List[str]) -> None:
    marker = _marker_path(reqs)
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    with open(marker, "w", encoding="utf-8") as f:
        f.write(str(int(time.time())) + "\n")


# --- probing ------------------------------------------------------------------

def probe_missing(python: Optional[str] = None) -> List[str]:
    """Which REQUIRED_PACKAGES the interpreter lacks (cheap find_spec probe, cached)."""
    python = python or resolve_training_python()
    now = time.time()
    if (_probe_cache["python"] == python and now - _probe_cache["ts"] < _PROBE_TTL_SEC
            and _probe_cache["missing"] is not None):
        return list(_probe_cache["missing"])
    code = (
        "import importlib.util as u;"
        f"print(','.join(m for m in {list(REQUIRED_PACKAGES)!r} "
        "if u.find_spec(m) is None))"
    )
    missing: List[str] = []
    try:
        out = subprocess.run([python, "-c", code], capture_output=True, text=True,
                             timeout=30, encoding="utf-8", errors="replace")
        if out.returncode == 0:
            missing = [m for m in out.stdout.strip().split(",") if m]
        else:
            missing = list(REQUIRED_PACKAGES)
    except Exception:
        missing = list(REQUIRED_PACKAGES)
    _probe_cache.update(ts=now, python=python, missing=list(missing))
    return missing


# --- progress + requirement install (implementation in venv_build.py) ----------

def _progress_state() -> Dict[str, Any]:
    """Live stage state written to .setup_progress.json, or {}."""
    try:
        return _tb().SetupProgress(runtime_dir()).load().get("stages") or {}
    except Exception:
        return {}


def _progress():
    return _tb().SetupProgress(runtime_dir())


def ensure_requirements(reqs: List[str], requirements_path: str,
                        on_event: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Install a requirements set into the shared venv (see venv_build.ensure_requirements)."""
    from .venv_build import ensure_requirements as _impl
    return _impl(reqs, requirements_path, on_event=on_event)


def ensure_job_requirements(job_dir: str,
                            on_event: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Install a job's requirements.txt into the shared venv (see venv_build)."""
    from .venv_build import ensure_job_requirements as _impl
    return _impl(job_dir, on_event=on_event)


# --- setup (base manifest) ----------------------------------------------------

def _base_requirements_path() -> str:
    return os.path.join(runtime_dir(), _BASE_REQS_FILENAME)


def _setup_worker(trigger: str) -> None:
    """Background body: create the shared venv + install the base requirements."""
    try:
        logger.info("[training-runtime] building shared venv (trigger=%s) - the first run "
                    "downloads several GB, this can take a while", trigger)
        os.makedirs(runtime_dir(), exist_ok=True)
        reqs = list(RUNTIME_MANIFEST["requirements"])
        path = _base_requirements_path()
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(reqs) + "\n")
        result = ensure_requirements(reqs, path)
        with _setup_lock:
            _setup_state["error"] = None
            _setup_state["finished_at"] = time.time()
        logger.info("[training-runtime] shared venv ready at %s (python=%s, installed=%s)",
                    venv_dir(), venv_python(), result.get("installed"))
    except Exception as exc:
        logger.exception("[training-runtime] setup failed")
        with _setup_lock:
            _setup_state["error"] = str(exc)[:500]
            _setup_state["finished_at"] = time.time()


def ensure_setup(auto: bool = False) -> Dict[str, Any]:
    """Start the base runtime build in a background thread (idempotent).

    auto=True marks a detection-triggered start (from /health); the lock makes both
    paths share one in-flight build. Returns the current setup snapshot.
    """
    with _setup_lock:
        th = _setup_state["thread"]
        if th is not None and th.is_alive():
            return {"started": False, "running": True, "trigger": _setup_state["trigger"]}
        th = threading.Thread(target=_setup_worker, args=("auto" if auto else "manual",),
                              name="training-runtime-setup", daemon=True)
        _setup_state.update(thread=th, started_at=time.time(), error=None,
                            finished_at=None, trigger="auto" if auto else "manual")
        th.start()
    return {"started": True, "running": True, "trigger": "auto" if auto else "manual"}


def status() -> Dict[str, Any]:
    """Everything the training panel needs about the runtime (never raises)."""
    python = resolve_training_python()
    missing = probe_missing(python)
    with _setup_lock:
        th = _setup_state["thread"]
        running = th is not None and th.is_alive()
        setup = {
            "running": running,
            "trigger": _setup_state["trigger"],
            "started_at": _setup_state["started_at"],
            "finished_at": _setup_state["finished_at"],
            "error": _setup_state["error"],
        }
    cfg = _cfg()
    return {
        "python": python,
        "auto_venv": venv_python() is not None,
        "runtime_dir": runtime_dir(),
        "venv_dir": venv_dir(),
        "cache_dir": cfg.TRAINING_CACHE_DIR,
        "available": not missing,
        "missing": missing,
        "setup": setup,
        "stages": _progress_state(),
        "requirements": list(RUNTIME_MANIFEST["requirements"]),
    }


def maybe_autostart(missing: Optional[List[str]] = None) -> None:
    """Detection hook: if the runtime cannot train, kick off the build (once)."""
    try:
        if os.environ.get("COOLEMS_TRAINING_PYTHON", "").strip():
            return  # operator pinned an interpreter - never build another one behind it
        if missing is None:
            missing = probe_missing()
        if not missing:
            return
        with _setup_lock:
            th = _setup_state["thread"]
            already_running = th is not None and th.is_alive()
            # one retry after a failure per process lifetime is enough; the panel
            # offers a manual button for further attempts
            if already_running or (_setup_state["error"] is not None
                                   and _setup_state["finished_at"] is not None):
                return
        ensure_setup(auto=True)
        logger.info("[training-runtime] missing %s - auto-setup started", ", ".join(missing))
    except Exception:
        logger.exception("[training-runtime] auto-setup trigger failed (ignored)")


__all__ = ["RUNTIME_MANIFEST", "REQUIRED_PACKAGES", "runtime_dir", "venv_dir", "venv_python",
           "cache_env", "resolve_training_python", "job_requirements", "requirements_hash",
           "is_requirements_installed", "mark_installed", "probe_missing",
           "ensure_requirements", "ensure_job_requirements", "ensure_setup", "status",
           "maybe_autostart"]
