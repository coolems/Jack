"""CLIENT-tree environment for the ported tool/backend suite.

Every test module in this folder runs against the CLIENT tree (``CLIENT/app``,
``CLIENT/logic``, ``CLIENT/tools``). The autouse fixture makes ``<repo>/CLIENT`` the
import root for the duration of each test; ``tests/conftest.py`` restores sys.path and
sys.modules afterwards (``ClientImportScope``), so the SERVER-side tests in ``tests/``
keep resolving ``app``/``utils`` to the SERVER tree.

Tests that need the shared tool modules (``tools.utils``, ``tools.ssrf_guard`` ...) -
which the CLIENT loader installs into sys.modules from its own builtin tree at runtime -
call ``install_shared_tools()`` from the test (it loads only the modules the test uses).
"""

import pytest

from _client_imports import client_import_root


@pytest.fixture(autouse=True)
def client_app_scope():
    """Run the test with the CLIENT tree as the import root (and undo it afterwards)."""
    with client_import_root():
        yield
