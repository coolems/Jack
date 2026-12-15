"""Import-root isolation for tests that touch the CLIENT tree.

The repo ships TWO import roots that share top-level package names: ``<repo>/app`` +
``<repo>/utils`` (SERVER) and ``<repo>/CLIENT/app`` + ``<repo>/CLIENT/utils`` (CLIENT).
A CLIENT-side test puts ``<repo>/CLIENT`` first on ``sys.path`` to import its tree - and a
bare ``sys.path.insert`` / ``import app`` stays in the interpreter for the rest of the pytest
process, so every later SERVER test module resolves ``app``/``utils`` to the CLIENT tree.

``ClientImportScope`` snapshots sys.path + sys.modules and, on exit, restores sys.path and
removes the CLIENT / synthetic modules created inside the scope (and puts back any
pre-existing module entry that a CLIENT import replaced). ``client_import_root`` is the
explicit per-test block for a test that wants the CLIENT tree; ``tests/conftest.py`` uses
the scope automatically around every test-module import and every test protocol.
"""

import contextlib
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CLIENT_DIR = (REPO / "CLIENT").resolve()

#: Top-level package names that exist in BOTH trees (plus CLIENT-only modules a CLIENT
#: test pulls in) - evicted when a test switches the import root to CLIENT.
SHARED_TOP_LEVEL = ("app", "utils", "tools", "logic", "client_config")


def is_client_or_synthetic(mod) -> bool:
    """True for a module living under CLIENT (or a synthetic module with no file)."""
    if mod is None:
        return False
    f = getattr(mod, "__file__", None)
    if not f:
        # Synthetic/namespace module (e.g. the fake `logic` package built by a test).
        return True
    try:
        return Path(f).resolve().is_relative_to(CLIENT_DIR)
    except (OSError, ValueError):
        return False


class ClientImportScope:
    """Snapshot sys.path/sys.modules; on exit undo CLIENT-tree imports made inside."""

    def __enter__(self):
        self._path = list(sys.path)
        self._modules = dict(sys.modules)
        return self

    def __exit__(self, *exc_info):
        sys.path[:] = self._path
        for name, mod in list(sys.modules.items()):
            if name not in self._modules and is_client_or_synthetic(mod):
                del sys.modules[name]
        for name, mod in self._modules.items():
            cur = sys.modules.get(name)
            if cur is mod:
                continue
            # The entry was removed or swapped for a CLIENT module inside the scope.
            if cur is None or is_client_or_synthetic(cur):
                sys.modules[name] = mod
        return False


@contextlib.contextmanager
def client_import_root():
    """Make <repo>/CLIENT the import root for `app`/`utils`/`tools` inside the block.

    Any SERVER modules already cached under those names are evicted for the duration and
    put back on exit (restored by ClientImportScope)."""
    with ClientImportScope():
        for name in list(sys.modules):
            if name.split(".")[0] in SHARED_TOP_LEVEL:
                del sys.modules[name]
        if str(CLIENT_DIR) in sys.path:
            sys.path.remove(str(CLIENT_DIR))
        sys.path.insert(0, str(CLIENT_DIR))
        yield
