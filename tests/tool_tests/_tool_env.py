"""Load CLIENT-owned builtin tool modules under the CLIENT import root.

The CLIENT loader compiles a tool from its local file and injects the shared modules
as ``tools.<name>`` in sys.modules. A test that imports the on-disk module directly
(e.g. ``tools.builtin.utils``) still needs the same runtime names for tool code that
resolves them by name - ``from tools.utils import ...`` /
``sys.modules['tools.utils']``. ``load_shared`` imports the on-disk builtin module and
aliases it under ``tools.<name>`` so test and tool share ONE module object (and its
state, e.g. the published working root).

Call these while the CLIENT import root is active - the autouse ``client_app_scope``
fixture in ``tests/tool_tests/conftest.py`` does that for every test in this folder.
"""

import importlib
import sys


def load_shared(*names: str) -> dict:
    """Import CLIENT builtin shared modules and alias them as ``tools.<name>``.

    ``load_shared("utils", "path_guard")`` -> {"utils": <tools.builtin.utils>,
    "path_guard": <tools.builtin.path_guard>}, with sys.modules['tools.utils'] and
    sys.modules['tools.path_guard'] pointing at the same module objects.
    """
    loaded = {}
    for name in names:
        module = importlib.import_module(f"tools.builtin.{name}")
        sys.modules.setdefault(f"tools.{name}", module)
        loaded[name] = module
    return loaded
