"""COOLEMS CLIENT - legacy entry point (kept as a forwarder).

CLIENT_UPDATE has no HTML server: the UI is the native WebView2 window started by
desktop.py (see desktop.py / shell/). This file stays only because the updater and
several file lists still name it - running it executes desktop.py in THIS module's
namespace (so sys.modules['__main__'].tool_orchestrator keeps working).
"""

import os
import sys

CLIENT_DIR = os.path.dirname(os.path.abspath(__file__))


def _handoff_to_updater() -> None:
    """pending.json = an update was started but not finished: the frozen updater re-runs
    the full pull. Checked HERE because the updater writes this file back in place first,
    while desktop.py (the next hop) may already be wiped after a failed pull."""
    import subprocess
    sys.exit(subprocess.call([sys.executable, "-m", "client_updater"], cwd=CLIENT_DIR))


if __name__ == "__main__":
    if os.path.exists(os.path.join(CLIENT_DIR, "pending.json")):
        _handoff_to_updater()
    _desktop = os.path.join(CLIENT_DIR, "desktop.py")
    sys.argv[0] = _desktop
    with open(_desktop, "r", encoding="utf-8") as _f:
        exec(compile(_f.read(), _desktop, "exec"), globals())  # noqa: S102 - forwarder
