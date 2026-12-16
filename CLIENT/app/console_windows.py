"""Keep child processes windowless on Windows (desktop CLIENT runs without a console).

The desktop shell starts with pythonw.exe, so THIS process owns no console. On Windows
every console-subsystem child started WITHOUT ``CREATE_NO_WINDOW`` allocates a brand new
console window - it pops over the app and steals keyboard focus (the user's "windows
popping up and taking front" complaint). Most subprocess calls in the CLIENT (tools,
tests, pip bootstrap, git, ripgrep, ...) pass only pipes and never want a window.

``suppress_child_console_windows()`` wraps ``subprocess.Popen.__init__`` once per process
and ORs ``CREATE_NO_WINDOW`` into ``creationflags`` on Windows. Callers that explicitly
ask for a new console or a detached process keep their flags (e.g. the Files panel's
"run GUI app" launch in files/special_endpoints.py). No-op on non-Windows platforms.
"""

import os
import subprocess
import sys
import threading

_LOCK = threading.Lock()
_APPLIED = False

# Win32 process-creation flag values (kept as literals so this module works even while
# subprocess constants are unavailable on another platform).
_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_CONSOLE = 0x00000010


def _flag(name: str, default: int) -> int:
    return int(getattr(subprocess, name, default))


def suppress_child_console_windows() -> bool:
    """Make every console child process windowless on Windows. Idempotent.

    Returns True when the patch is active after this call (False on non-Windows).
    """
    global _APPLIED
    if os.name != "nt":
        return False
    with _LOCK:
        if _APPLIED:
            return True
        orig_init = subprocess.Popen.__init__
        no_window = _flag("CREATE_NO_WINDOW", _CREATE_NO_WINDOW)
        keep = _flag("DETACHED_PROCESS", _DETACHED_PROCESS) | _flag("CREATE_NEW_CONSOLE", _CREATE_NEW_CONSOLE)

        def _init(self, *args, **kwargs):
            # Popen.__init__(self, args, bufsize=-1, executable=None, stdin=None,
            # stdout=None, stderr=None, preexec_fn=None, close_fds=True, shell=False,
            # cwd=None, env=None, universal_newlines=None, startupinfo=None,
            # creationflags=0, ...) -> after self, creationflags is positional index 13.
            if len(args) > 13:
                flags = args[13] or 0
                if not (flags & keep):
                    args = args[:13] + (flags | no_window,) + args[14:]
            else:
                flags = kwargs.get("creationflags", 0) or 0
                if not (flags & keep):
                    kwargs["creationflags"] = flags | no_window
            return orig_init(self, *args, **kwargs)

        subprocess.Popen.__init__ = _init
        _APPLIED = True
        return True


def console_python_exe(exe: str | None = None) -> str:
    """Launcher for Python CHILD processes: pythonw*.exe -> its console sibling on Windows.

    pythonw.exe is a GUI-subsystem program: it never owns a console, so a console
    grandchild it starts (node, pytest, git, ...) gets a brand-new VISIBLE console window
    even when the pythonw child itself was spawned with CREATE_NO_WINDOW. The console
    subsystem sibling python.exe started with CREATE_NO_WINDOW owns a WINDOWLESS console
    that the whole descendant tree inherits - nothing ever appears on screen (measured:
    node, shell=True cmd and pytest->node all silent).
    """
    exe = exe or sys.executable or "python"
    if os.name != "nt":
        return exe
    base = os.path.basename(exe).lower()
    if not base.startswith("pythonw"):
        return exe
    candidate = os.path.join(os.path.dirname(exe), "python" + base[len("pythonw"):])
    return candidate if os.path.isfile(candidate) else exe
