"""Shared-venv creation + pip installs for the training runtime (SERVER side).

Implements the install half of utils/training/runtime.py: create the shared venv at
<TRAINING_ROOT>/venv when its python is missing, then pip-install a requirements file
into it with live progress (SetupProgress at TRAINING_ROOT + optional on_event callbacks).
A requirements set is recorded as venv/.job_reqs/<hash>.done - the markers live inside
the venv, so a lost venv is rebuilt and the next job re-installs its own requirements.
"""

import logging
import os
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import runtime as _rt

logger = logging.getLogger("COOLEMS.Training.Runtime")


def _failure_detail(exc: Exception) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        text = exc.stderr or exc.stdout or ""
        return text.strip() if isinstance(text, str) else str(exc)
    return str(exc)


def _ensure_venv(progress) -> Tuple[str, bool]:
    """Create the shared venv when its python is missing. Returns (python, created)."""
    py = _rt.venv_python()
    if py:
        return py, False
    base = _rt.venv_dir()
    os.makedirs(base, exist_ok=True)
    logger.info("[training-runtime] creating shared venv at %s", base)
    progress.reset(stages=["venv"])
    progress.set_stage("venv", status="running")
    try:
        subprocess.run([sys.executable, "-m", "venv", base], capture_output=True, text=True,
                       timeout=600, encoding="utf-8", errors="replace", check=True)
    except Exception as exc:
        detail = _failure_detail(exc)[:300]
        progress.set_stage("venv", status="error", detail=detail)
        raise RuntimeError(f"venv creation failed: {detail}")
    py = _rt.venv_python()
    if not py:
        detail = f"venv python missing after creation: {_rt._venv_python_path()}"
        progress.set_stage("venv", status="error", detail=detail)
        raise RuntimeError(detail)
    progress.set_stage("venv", status="done")
    return py, True


def _pip_install(requirements_path: str, progress,
                 on_event: Optional[Callable[[str], None]] = None) -> None:
    """pip-install one requirements file into the shared venv with live progress."""
    pip_parse = _rt._tb_sub("pip_parse")
    pip_cmd = [_rt.venv_python(), "-m", "pip", "install", "--disable-pip-version-check"]
    for url in (_rt.RUNTIME_MANIFEST.get("extra_index_urls") or []):
        pip_cmd += ["--extra-index-url", str(url)]
    pip_cmd += ["-r", requirements_path]

    pip_state: Dict[str, Any] = {"status": "running"}
    progress.reset(stages=["pip"])
    progress.set_stage("pip", **pip_state)

    def _notify(message: str) -> None:
        if on_event is not None:
            try:
                on_event(message)
            except Exception:
                pass

    def _on_pip_line(line: str) -> None:
        prog = pip_parse.parse_pip_progress_line(line)
        if prog is not None:
            pip_parse._apply_pip_progress(pip_state, prog)
            now = time.time()
            if now - getattr(_on_pip_line, "_last_write", 0.0) > 0.5:
                _on_pip_line._last_write = now
                progress.set_stage("pip", **pip_parse._public_pip_snapshot(pip_state))
            return
        ev = pip_parse.parse_pip_line(line)
        if not ev:
            return
        pip_parse.apply_pip_event(pip_state, ev)
        if ev.get("kind") in ("download", "success", "install_start"):
            _notify("pip: " + (ev.get("name") or ev.get("file") or ev.get("kind") or "install"))
        now = time.time()
        changed = ev.get("kind") in ("download", "success", "install_start") \
            or (ev.get("kind") == "collect" and len(pip_state.get("packages", {})) <= 1)
        if changed or now - getattr(_on_pip_line, "_last_write", 0.0) > 0.5:
            _on_pip_line._last_write = now
            progress.set_stage("pip", **pip_parse._public_pip_snapshot(pip_state))

    env = {**os.environ, **_rt.cache_env()}
    try:
        rc, out_lines, err_text = _rt._tb_sub("streaming").run_streaming(
            pip_cmd, timeout=_rt._PIP_TIMEOUT_SEC, env=env, on_line=_on_pip_line)
    except subprocess.TimeoutExpired:
        pip_parse._strip_internal_markers(pip_state)
        progress.set_stage("pip", status="error",
                           detail=f"timed out after {_rt._PIP_TIMEOUT_SEC}s",
                           packages=pip_state.get("packages"))
        raise RuntimeError(f"pip install timed out after {_rt._PIP_TIMEOUT_SEC} s")
    if rc != 0:
        detail = ((err_text or "\n".join(out_lines[-5:]) or "").strip())[-500:]
        pip_parse._strip_internal_markers(pip_state)
        progress.set_stage("pip", status="error", detail=detail,
                           packages=pip_state.get("packages"))
        raise RuntimeError(f"pip install failed (exit {rc}): {detail}")
    for p in pip_state.get("packages", {}).values():
        if p.get("status") != "done":
            p["status"] = "done"
        for k in ("percent", "speed_bps", "eta_sec"):
            p.pop(k, None)
    pip_parse._strip_internal_markers(pip_state)
    progress.set_stage("pip", status="done", packages=pip_state.get("packages"), line=None)


def ensure_requirements(reqs: List[str], requirements_path: str,
                        on_event: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Make *reqs* installed in the shared venv (venv created first when missing).

    A requirements set already marked under venv/.job_reqs/ is a no-op. Returns
    {"installed": bool, "reason": "installed"|"already-installed", "venv_created": bool}.
    """
    if not reqs:
        raise RuntimeError(f"Empty requirements set: {requirements_path}")
    progress = _rt._progress()
    _py, venv_created = _ensure_venv(progress)
    if _rt.is_requirements_installed(reqs):
        return {"installed": False, "reason": "already-installed", "venv_created": venv_created}
    if on_event is not None:
        try:
            on_event(f"Installing {len(reqs)} requirement(s) into the shared training venv")
        except Exception:
            pass
    _pip_install(requirements_path, progress, on_event=on_event)
    _rt.mark_installed(reqs)
    _rt._probe_cache.update(ts=0.0)  # force a fresh probe next time
    return {"installed": True, "reason": "installed", "venv_created": venv_created}


def ensure_job_requirements(job_dir: str,
                            on_event: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Install this job's requirements.txt into the shared venv (no-op when marked).

    A pinned interpreter (COOLEMS_TRAINING_PYTHON) is the operator's own environment: the
    shared venv is then neither created nor populated.
    """
    if os.environ.get("COOLEMS_TRAINING_PYTHON", "").strip():
        return {"installed": False, "reason": "pinned-interpreter", "venv_created": False}
    reqs = _rt.job_requirements(job_dir)
    if not reqs:
        raise RuntimeError(f"Job requirements.txt missing or empty: {job_dir}")
    os.makedirs(_rt.runtime_dir(), exist_ok=True)
    return ensure_requirements(reqs, os.path.join(job_dir, "requirements.txt"), on_event=on_event)
