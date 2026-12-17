"""POSIX (Linux / Raspberry Pi, macOS) bootstrap for the unified desktop.py entry point.

Desktop CLIENT runs inside a native WebView2 window - Windows only. POSIX has no
WebView2, so desktop.py serves the same FastAPI app over HTTP (uvicorn) and the UI is
opened in any browser. This module prepares the runtime for that headless path:
CLIENT/venv plus the pinned dependency subset below.

It runs BEFORE any project import, under whatever interpreter started desktop.py, so
it uses the standard library only.

    1. ensure_python_312()    - Python 3.12+ floor (Raspberry Pi OS Bookworm ships 3.11):
                                re-execs python3.12 from PATH when one exists.
    2. ensure_posix_runtime() - creates CLIENT/venv on first run, installs
                                POSIX_REQUIREMENTS, then re-execs desktop.py inside
                                CLIENT/venv/bin/python (COOLEMS_HEADLESS_VENV=1 marks the
                                done state, so the bootstrap runs once).
"""

import os
import shutil
import subprocess
import sys

#: Interpreter floor - same contract as desktop.py (Python 3.12+ only).
_MIN_PY = (3, 12)

#: Set in the child process after the venv re-exec so the bootstrap runs once.
_VENV_ENV = "COOLEMS_HEADLESS_VENV"

#: Interpreters looked up on PATH when the running one is older than _MIN_PY.
_NEWER_PYTHON_NAMES = ("python3.12", "python3.13", "python3")

# Pinned subset of CLIENT/requirements.txt that boots the headless web client on
# Linux/aarch64 (and macOS). Excluded on purpose: pywebview + comtypes + pyautogui
# (Windows shell / UI Automation), playwright (browser binaries), pytest/httpx2
# (tests), supertonic/soundfile/faster-whisper/ctranslate2/av (voice addons -
# optional at runtime, see app/addons/). Keep versions in sync with requirements.txt.
POSIX_REQUIREMENTS = [
    "aiohttp==3.14.3",
    "beautifulsoup4==4.12.2",
    "ddgs==9.16.0",
    "fastapi==0.141.1",
    "httpx==0.27.0",
    "jinja2==3.1.6",
    "markupsafe==3.0.3",
    "pillow==12.3.0",
    "pydantic==2.13.3",
    "python-multipart==0.0.32",
    "pytz==2024.1",
    "requests==2.31.0",
    "starlette==1.6.0",
    "urllib3==2.6.3",
    "uvicorn[standard]==0.50.1",   # pin from the SERVER requirements.txt
    "websockets==12.0",
]


def _client_dir() -> str:
    """CLIENT root (shell/ -> CLIENT)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _venv_dir() -> str:
    """venv root folder: CLIENT/venv (POSIX layout, interpreter at venv/bin/python)."""
    return os.path.join(_client_dir(), "venv")


def _venv_python() -> str:
    """venv interpreter path (POSIX layout: venv/bin/python)."""
    return os.path.join(_venv_dir(), "bin", "python")


def _reexec(exe: str, env_extra: dict | None = None) -> None:
    """Replace this process with *exe* running desktop.py (same argv tail)."""
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    entry = os.path.join(_client_dir(), "desktop.py")
    os.execve(exe, [exe, entry, *sys.argv[1:]], env)


def ensure_python_312() -> None:
    """Return when running 3.12+; else re-exec a newer interpreter from PATH or exit."""
    if sys.version_info >= _MIN_PY:
        return
    for name in _NEWER_PYTHON_NAMES:
        candidate = shutil.which(name)
        if candidate and os.path.realpath(candidate) != os.path.realpath(sys.executable):
            _reexec(candidate)
    sys.exit(
        f"COOLEMS needs Python 3.12 or newer - this launcher is running "
        f"{sys.version.split()[0]} ({sys.executable}).\n"
        f"  Install a 3.12 interpreter first (Raspberry Pi OS Bookworm ships 3.11: pyenv, or\n"
        f"  Ubuntu 24.04 / Debian trixie 'python3.12' packages), then run desktop.py again."
    )


def ensure_posix_runtime() -> None:
    """Create CLIENT/venv + install POSIX_REQUIREMENTS, then re-exec into it. Never returns."""
    if os.environ.get(_VENV_ENV) == "1":
        return          # already running inside CLIENT/venv

    py = _venv_python()
    installed = False
    if not os.path.exists(py):
        if os.path.isdir(_venv_dir()):
            # A venv folder without bin/python cannot run here: the Windows venv that came
            # along when the CLIENT folder was copied from a PC (venv/Scripts/python.exe),
            # or a half-built one from an interrupted first run. Remove it, then rebuild.
            print(f"[CLIENT] Removing unusable virtual environment (no bin/python): {_venv_dir()}")
            shutil.rmtree(_venv_dir(), ignore_errors=True)
        print(f"[CLIENT] Creating virtual environment: {_venv_dir()}")
        subprocess.check_call([sys.executable, "-m", "venv", _venv_dir()])
        subprocess.check_call([py, "-m", "pip", "install", "--upgrade", "pip"])
    else:
        # Deps already present? Skip pip entirely on later runs.
        probe = subprocess.run(
            [py, "-c", "import fastapi, uvicorn, jinja2, websockets"],
            capture_output=True,
        )
        installed = probe.returncode == 0

    if not installed:
        print("[CLIENT] Installing dependencies (pinned headless subset of requirements.txt)...")
        subprocess.check_call([py, "-m", "pip", "install", *POSIX_REQUIREMENTS])
        print("[CLIENT] Dependencies installed.")

    _reexec(py, {_VENV_ENV: "1"})
