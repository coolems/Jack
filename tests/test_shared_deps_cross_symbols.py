"""CLIENT loader: same-package deps of ONE tool can call each other's public helpers.

A multi-module tool is compiled with every ``from .other import name`` neutralized to
``pass`` (source_transform) and each dep is exec'd in its OWN globals dict. install_shared_deps
merges each dep's public names into the TOOL globals, but before 2026-12-15 a dep's own
globals never received its siblings' names - so a dep calling a helper of another dep died
with NameError at call time. _share_sibling_symbols (phase 2, after all deps are installed)
shares the PUBLIC names between the deps of the same tool.

Rules pinned here:
  * a dep sees a sibling's public function/constant;
  * private names (leading underscore) are never shared;
  * a dep's own definition always wins over a sibling's;
  * on a public-name collision between two siblings the one installed first wins;
  * single-dep installs behave exactly as before.
"""

import importlib
import sys
import types

import pytest

from _client_imports import REPO

_LOADER_DIR = REPO / "CLIENT" / "tools" / "remote_tools" / "loader"
_PKG = "cloader_cross_test"


def _load_globals_builder():
    """Import CLIENT's globals_builder under a synthetic package (no CLIENT 'tools' import)."""
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_LOADER_DIR)]
        sys.modules[_PKG] = pkg
    if _PKG + ".globals_builder" not in sys.modules:
        importlib.import_module(_PKG + ".globals_builder")
    return sys.modules[_PKG + ".globals_builder"]


@pytest.fixture(autouse=True)
def _cleanup_modules():
    """install_shared_deps registers tools.<dep> in sys.modules - drop what this test added."""
    before = set(sys.modules)
    yield
    for name in list(sys.modules):
        if name not in before:
            sys.modules.pop(name, None)


def _install(shared_deps, tool_name="tool_x"):
    gb = _load_globals_builder()
    exec_globals = {"__name__": "tools." + tool_name, "__package__": "tools"}
    installed, failed = gb.install_shared_deps(tool_name, shared_deps, exec_globals, None)
    return exec_globals, installed, failed


def test_dep_can_call_sibling_public_function():
    exec_globals, installed, failed = _install({
        "_alpha": "def alpha_value():\n    return beta_value() + 1\n",
        "_beta": "def beta_value():\n    return 41\n",
    })
    assert (installed, failed) == (2, [])
    assert exec_globals["alpha_value"]() == 42


def test_private_names_are_never_shared():
    exec_globals, installed, failed = _install({
        "_alpha": "def alpha_uses_secret():\n    return _beta_secret\n",
        "_beta": "def beta_value():\n    return 1\n\n_beta_secret = 'hidden'\n",
    })
    assert (installed, failed) == (2, [])
    assert "_beta_secret" not in exec_globals
    with pytest.raises(NameError):
        exec_globals["alpha_uses_secret"]()


def test_own_definition_wins_over_sibling():
    exec_globals, _, _ = _install({
        "_alpha": "shared_name = 'alpha'\n\ndef alpha_which():\n    return shared_name\n",
        "_beta": "shared_name = 'beta'\n\ndef beta_which():\n    return shared_name\n",
    })
    assert exec_globals["alpha_which"]() == "alpha"
    assert exec_globals["beta_which"]() == "beta"


def test_first_installed_sibling_wins_a_public_collision():
    exec_globals, _, _ = _install({
        "_alpha": "def alpha_read():\n    return helper_x\n",
        "_beta": "helper_x = 'from-beta'\n",
        "_gamma": "helper_x = 'from-gamma'\n",
    })
    assert exec_globals["alpha_read"]() == "from-beta"


def test_single_dep_behaviour_unchanged():
    exec_globals, installed, failed = _install({"_only": "VALUE = 7\n\ndef only():\n    return VALUE\n"})
    assert (installed, failed) == (1, [])
    assert exec_globals["only"]() == 7
    assert exec_globals["VALUE"] == 7


def test_three_level_chain_resolves_regardless_of_nesting():
    exec_globals, installed, failed = _install({
        "_a": "def a():\n    return b() + 1\n",
        "_b": "def b():\n    return c() * 2\n",
        "_c": "def c():\n    return 20\n",
    })
    assert (installed, failed) == (3, [])
    assert exec_globals["a"]() == 41
