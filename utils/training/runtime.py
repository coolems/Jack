"""Automatic detection + self-install of the training runtime (SERVER side).

The server interpreter normally has no torch/unsloth/trl, so a training job would fail
with "missing: torch, ...". This module detects that and builds a dedicated venv ONCE,
reusing the proven self-unpacking bootstrap of tools/tool_bootstrap (the exact
machinery the image tool uses): dedicated venv, streamed pip install with live
per-package progress, idempotent reuse via a .deps_installed marker.

Layout (server process, via resolve_runtime_dir): <working_root>/tools/train_tool/
    venv/                  the training interpreter (auto-detected by resolve_training_python)
    requirements.txt       generated from RUNTIME_MANIFEST - edit for other platforms,
                           the install marker invalidates automatically
    .deps_installed        requirements hash of the last successful install
    .setup_progress.json   live venv/pip stage state (runtime_status() surfaces it)

COOLEMS_TRAINING_PYTHON still wins over the auto runtime (manual override), and the
whole auto-setup is best-effort: a failure is recorded in runtime_status() and never
breaks the WS health/job traffic that triggered it.
"""

import logging
import os
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("COOLEMS.Training.Runtime")

RUNTIME_NAME = "train_tool"

#: Single source of truth for what a working training runtime needs. torch is pinned
#: to the same cu128 build the image tool uses (shared pip wheel cache on this machine);
#: unsloth pulls transformers/accelerate and installs its prebuilt CUDA kernels itself.
RUNTIME_MANIFEST: Dict[str, Any] = {
    "name": "training",
    "version": 1,
    "runtime_name": RUNTIME_NAME,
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
    "notes": "Self-unpacking training runtime: first use creates tools/train_tool/venv "
             "and pip-installs the requirements below (multi-GB, one-time). Edit "
             "requirements.txt in the runtime folder for other CUDA versions.",
}

#: Packages whose absence means "cannot train yet".
REQUIRED_PACKAGES = ("torch", "datasets", "trl", "peft", "unsloth")

_PROBE_TTL_SEC = 30.0
_probe_cache: Dict[str, Any] = {"ts": 0.0, "python": None, "missing": None}

_setup_lock = threading.Lock()
_setup_state: Dict[str, Any] = {"thread": None, "started_at": None, "error": None,
                                "finished_at": None, "trigger": None}


def _client_builtin_dir() -> str:
    """CLIENT-owned builtin tools folder (the self-unpacking bootstrap lives there)."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "CLIENT", "tools", "builtin")


def _tb():
    """Import the CLIENT-owned tool_bootstrap package (shared self-unpacking machinery).

    The SERVER has no top-level tools/ package: the builtin folder is registered on the
    'tools' namespace package so the existing 'tools.tool_bootstrap' imports resolve here.
    """
    import importlib
    import sys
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
    """This runtime's folder (same resolution rule as every self-unpacking tool)."""
    return _tb_sub("runtime_paths").resolve_runtime_dir(RUNTIME_NAME)


def runtime_python() -> Optional[str]:
    """The auto-runtime's venv python, or None when it does not (fully) exist."""
    try:
        py = _tb_sub("runtime_paths")._venv_python(runtime_dir())
    except Exception:
        return None
    return py if os.path.isfile(py) else None


def resolve_training_python() -> str:
    """Interpreter training jobs must run on: manual override > auto venv > server python."""
    override = os.environ.get("COOLEMS_TRAINING_PYTHON", "").strip()
    if override:
        return override
    auto = runtime_python()
    return auto or sys.executable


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


# --- auto setup ----------------------------------------------------------------

def _progress_state() -> Dict[str, Any]:
    """Live stage state written by the bootstrap (.setup_progress.json), or {}."""
    try:
        return _tb().SetupProgress(runtime_dir()).load().get("stages") or {}
    except Exception:
        return {}


def _setup_worker(trigger: str) -> None:
    """Background body: run the shared bootstrap, record the outcome in _setup_state."""
    try:
        ensure_tool_runtime = _tb().ensure_tool_runtime
        logger.info("[training-runtime] building runtime (trigger=%s) - first run "
                    "downloads several GB, this can take a while", trigger)
        result = ensure_tool_runtime(RUNTIME_MANIFEST, bootstrap_timeout=10800)
        _probe_cache.update(ts=0.0)  # force a fresh probe next time
        with _setup_lock:
            _setup_state["error"] = None
            _setup_state["finished_at"] = time.time()
        logger.info("[training-runtime] runtime ready at %s (python=%s)",
                    result.get("runtime_dir"), result.get("python_exe"))
    except Exception as exc:
        logger.exception("[training-runtime] setup failed")
        with _setup_lock:
            _setup_state["error"] = str(exc)[:500]
            _setup_state["finished_at"] = time.time()


def ensure_setup(auto: bool = False) -> Dict[str, Any]:
    """Start the one-time runtime build in a background thread (idempotent).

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
    try:
        rd = runtime_dir()
    except Exception:
        rd = ""
    return {
        "python": python,
        "auto_venv": runtime_python() is not None,
        "runtime_dir": rd,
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


__all__ = ["RUNTIME_NAME", "RUNTIME_MANIFEST", "REQUIRED_PACKAGES", "runtime_dir",
           "runtime_python", "resolve_training_python", "probe_missing", "ensure_setup",
           "status", "maybe_autostart"]
