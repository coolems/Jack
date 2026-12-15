"""Automatic import-root isolation for the whole tests/ suite.

CLIENT-side test modules legitimately put ``<repo>/CLIENT`` first on ``sys.path`` to import
their tree, but a bare ``sys.path.insert`` / ``import app`` stays in the interpreter for the
rest of the pytest process - every later SERVER-side test module (test_parallel_slots,
test_training, ...) then resolves ``app``/``utils`` to the CLIENT tree and fails at import.

Each test-module import and each test protocol is wrapped in a ``ClientImportScope``
(see _client_imports.py): sys.path is restored and CLIENT/synthetic modules created inside
the scope are dropped (pre-existing entries are put back). A test that needs the CLIENT
tree opens ``client_import_root()`` explicitly for its own block.
"""

import pytest

from _client_imports import ClientImportScope


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    """Restore the import state right after a test module was imported."""
    if isinstance(collector, pytest.Module):
        with ClientImportScope():
            yield
    else:
        yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """Restore the import state after each test (setup + call + teardown)."""
    with ClientImportScope():
        yield
