"""Entry: `python -m client_updater [client args]`.

No pending.json  -> start code_client.py (same console) and wait for it.
pending.json     -> run the update, then start the NEW client in its own visible
                    console and exit. A failure keeps pending.json so the next
                    launch re-runs the whole update.
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))          # CLIENT/client_updater
CLIENT_ROOT = os.path.dirname(HERE)                        # CLIENT
PENDING = os.path.join(CLIENT_ROOT, "pending.json")
CODE_CLIENT = os.path.join(CLIENT_ROOT, "code_client.py")

_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)


def launch_client(args, new_console: bool = False):
    """Start code_client.py. Returns the Popen (new console) or the exit code (waited)."""
    cmd = [sys.executable, CODE_CLIENT, *args]
    flags = _NEW_CONSOLE if (new_console and os.name == "nt") else 0
    child = subprocess.Popen(cmd, cwd=CLIENT_ROOT, creationflags=flags)
    if new_console:
        return child
    return child.wait()


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not os.path.exists(PENDING):
        return launch_client(args, new_console=False)

    from .updater import UpdateError, clear_staging, run_update
    try:
        run_update(CLIENT_ROOT)
    except UpdateError as e:
        print(f"[UPDATER] Update FAILED: {e}")
        print("[UPDATER] Old files were wiped - the next start will download everything again.")
        clear_staging(CLIENT_ROOT)
        return 1
    except Exception as e:  # noqa: BLE001 - the frozen launcher must report, never crash silently
        print(f"[UPDATER] Update FAILED unexpectedly: {type(e).__name__}: {e}")
        clear_staging(CLIENT_ROOT)
        return 1

    launch_client(args, new_console=True)
    print("[UPDATER] New client started. Closing the updater.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
