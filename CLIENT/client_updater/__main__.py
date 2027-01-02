"""Entry: `python -m client_updater [client args]`.

No pending.json  -> start desktop.py (the desktop shell entry point) and wait for it.
pending.json     -> snapshot this package into .temp/updater_snapshot/ and re-exec
                    from there (so the original client_updater/ folder may be deleted
                    during the wipe and the updater keeps running), then run the
                    update with a progress UI, then start the NEW client and exit.
                    A failure keeps pending.json so the next launch re-runs it.

The snapshot is a real package: .temp/updater_snapshot/client_updater/, launched
with cwd=.temp/updater_snapshot so `-m client_updater` resolves to the snapshot,
never to the original folder. The snapshot child learns the real CLIENT root
from the COOLEMS_UPDATER_CLIENT_ROOT env var (its own __file__ would otherwise
point inside .temp, not CLIENT).
"""

import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))          # .../client_updater
CLIENT_ROOT = os.environ.get("COOLEMS_UPDATER_CLIENT_ROOT") or os.path.dirname(HERE)
PENDING = os.path.join(CLIENT_ROOT, "pending.json")
CODE_CLIENT = os.path.join(CLIENT_ROOT, "desktop.py")
SNAPSHOT_DIR = os.path.join(CLIENT_ROOT, ".temp", "updater_snapshot")
SNAPSHOT_PKG = os.path.join(SNAPSHOT_DIR, "client_updater")
SNAPSHOT_ENV = "COOLEMS_UPDATER_SNAPSHOT"
CLIENT_ROOT_ENV = "COOLEMS_UPDATER_CLIENT_ROOT"

_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)

# Set when this process spawned a snapshot child; main() waits on it so the
# child (cwd inside .temp/updater_snapshot) is not left orphaned mid-update.
_SNAPSHOT_CHILD = None


def _snapshot_and_reexec(argv) -> bool:
    """Copy this package to .temp/updater_snapshot/client_updater/ and re-exec there.

    Returns True when the parent process should exit (the snapshot child runs
    the update). Runs once per handoff; the env guard prevents a loop. On any
    failure returns False so the caller falls back to running in place.
    """
    global _SNAPSHOT_CHILD
    if os.environ.get(SNAPSHOT_ENV) == "1":
        return False
    try:
        if os.path.isdir(SNAPSHOT_DIR):
            shutil.rmtree(SNAPSHOT_DIR, ignore_errors=True)
        os.makedirs(SNAPSHOT_PKG, exist_ok=True)
        for name in os.listdir(HERE):
            if name == "__pycache__":
                continue
            src = os.path.join(HERE, name)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(SNAPSHOT_PKG, name))
        env = dict(os.environ)
        env[SNAPSHOT_ENV] = "1"
        env[CLIENT_ROOT_ENV] = CLIENT_ROOT
        _SNAPSHOT_CHILD = subprocess.Popen(
            [sys.executable, "-m", "client_updater", *argv],
            cwd=SNAPSHOT_DIR, env=env,
            creationflags=_NEW_CONSOLE if os.name == "nt" else 0,
        )
        return True
    except Exception:
        return False  # fall back to running in place


def launch_client(args, new_console: bool = False):
    """Start desktop.py. Returns the Popen (new console) or the exit code (waited)."""
    cmd = [sys.executable, CODE_CLIENT, *args]
    flags = _NEW_CONSOLE if (new_console and os.name == "nt") else 0
    child = subprocess.Popen(cmd, cwd=CLIENT_ROOT, creationflags=flags)
    if new_console:
        return child
    return child.wait()


def _wait_alive(child, seconds: float = 2.0) -> bool:
    """Poll the child for a few seconds; False when it exits immediately."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if child.poll() is not None:
            return False
        time.sleep(0.1)
    return child.poll() is None


def _run_update_with_ui():
    from .ui import run_with_ui
    from .updater import UpToDate, run_update

    def run_fn(root, log=print, progress=None):
        try:
            run_update(root, log=log, progress=progress)
        except UpToDate:
            # run_update already removed the stale pending.json; treat as success.
            return

    return run_with_ui(CLIENT_ROOT, run_fn)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not os.path.exists(PENDING):
        return launch_client(args, new_console=False)

    if _snapshot_and_reexec(args):
        # Wait for the child: its update may still be running when this
        # process exits, and its cwd lives inside the snapshot tree.
        # Mirror the child's exit code so callers can see the update failed.
        if _SNAPSHOT_CHILD is not None:
            return _SNAPSHOT_CHILD.wait()
        return 0

    code = _run_update_with_ui()
    if code != 0:
        print("[UPDATER] Update did not finish - pending.json is kept for the next start.")
        return 1
    child = launch_client(args, new_console=True)
    if not _wait_alive(child):
        print("[UPDATER] New client exited immediately - pending.json restored for retry.")
        try:
            with open(PENDING, "w", encoding="utf-8") as f:
                f.write('{"requested_at": "retry", "server_hash": ""}')
        except OSError:
            pass
        return 1
    print("[UPDATER] New client started. Closing the updater.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
