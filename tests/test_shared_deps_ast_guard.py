"""CLIENT loader: same-package shared_deps pass the AST guard before they are exec'd.

The tool source was validated with validate_source_code(source, tool_name) and hash-checked
before exec; its same-package deps went straight to transform -> exec with no check at all.
A dep is the SAME tool's code in a sibling file, so it is validated with the SAME call --
the tool's own policy. A rejected dep is reported in `failed` and never exec'd; when the
tool imports it, the existing required-dep gate in compile_tool raises ToolCompilationError.

The builtin tools live on the CLIENT (CLIENT/tools/builtin); the catalog is scanned locally.
"""

import importlib
import sys
import types

import pytest

from _client_imports import REPO, client_import_root

_LOADER_DIR = REPO / "CLIENT" / "tools" / "remote_tools" / "loader"
_PKG = "cloader_depguard_test"


def _load_loader():
    """Import CLIENT's loader modules under a synthetic package (no CLIENT 'tools' import)."""
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_LOADER_DIR)]
        sys.modules[_PKG] = pkg
    return {
        "gb": importlib.import_module(_PKG + ".globals_builder"),
        "loader": importlib.import_module(_PKG + ".loader"),
        "policy": importlib.import_module(_PKG + ".policy"),
        "errors": importlib.import_module(_PKG + ".errors"),
        "ast_guard": importlib.import_module(_PKG + ".ast_guard"),
    }


def _client_catalog():
    """CLIENT scanner + local sources bound to the builtin tree."""
    with client_import_root():
        from tools.remote_tools import local_sources
        from tools.remote_tools.scanner import scan_tool_definitions
    return local_sources, scan_tool_definitions


@pytest.fixture(autouse=True)
def _cleanup_modules():
    """install_shared_deps registers tools.<dep> in sys.modules - drop what a test added."""
    before = set(sys.modules)
    yield
    for name in list(sys.modules):
        if name not in before:
            sys.modules.pop(name, None)


def _exec_globals(tool_name="tool_x"):
    return {"__name__": "tools." + tool_name, "__package__": "tools",
            "__builtins__": __builtins__}


def test_dep_with_blocked_import_is_rejected_and_never_exec(tmp_path):
    gb = _load_loader()["gb"]
    marker = tmp_path / "executed.txt"
    dep_source = (
        "import subprocess\n"
        f"open({repr(str(marker))}, 'w').write('ran')\n"
        "LEAK = 1\n"
    )
    exec_globals = _exec_globals()

    installed, failed = gb.install_shared_deps("tool_x", {"_evil": dep_source}, exec_globals, None)

    assert installed == 0
    assert len(failed) == 1
    assert failed[0].startswith("_evil:")
    assert "Import of dangerous module 'subprocess' blocked" in failed[0]
    assert not marker.exists(), "a rejected dep must never be exec'd"
    assert "LEAK" not in exec_globals
    assert "tools._evil" not in sys.modules


def test_allowed_dep_still_installs_and_runs():
    gb = _load_loader()["gb"]
    exec_globals = _exec_globals()
    dep_source = "import json\n\ndef helper():\n    return json.dumps({'a': 1})\n"

    installed, failed = gb.install_shared_deps("tool_x", {"_helper": dep_source}, exec_globals, None)

    assert (installed, failed) == (1, [])
    assert exec_globals["helper"]() == '{"a": 1}'
    assert "tools._helper" in sys.modules


def test_required_dep_rejected_raises_compilation_error():
    mods = _load_loader()
    loader = mods["loader"].DynamicModuleLoader()
    source = "from ._dep import VALUE\n\ndef tool_x():\n    return VALUE\n"
    dep_source = "import subprocess\n\nVALUE = 1\n"

    with pytest.raises(mods["errors"].ToolCompilationError) as excinfo:
        loader.compile_tool("tool_x", source, shared_deps={"_dep": dep_source})

    message = str(excinfo.value)
    assert "_dep" in message
    assert "source validation failed" in message


def test_cua_tools_allow_ctypes_and_other_tools_do_not():
    policy = _load_loader()["policy"]
    _sources, scan = _client_catalog()

    _defs, allowed, _cats = scan(str(REPO / "CLIENT" / "tools" / "builtin"))
    cua_tools = sorted(name for name in allowed if name.startswith("cua_"))
    assert len(cua_tools) == 16
    for name in cua_tools:
        assert "ctypes" in policy.allowed_imports_for(name), name
    assert "ctypes" not in policy.allowed_imports_for("read_file")


def test_download_file_policy_covers_its_worker_dep():
    policy = _load_loader()["policy"]
    assert "subprocess" in policy.allowed_imports_for("download_file")
    assert {"subprocess.run", "subprocess.Popen"} <= policy.allowed_calls_for("download_file")


def test_connect_dep_no_longer_calls_dunder_import():
    sources, _scan = _client_catalog()

    bundle = sources.get_tool_bundle("connect")
    init_source = bundle["shared_deps"].get("__init__")
    assert init_source
    assert "__import__" not in init_source


def test_every_catalog_tool_and_its_delivered_deps_pass_the_guard():
    mods = _load_loader()
    validate = mods["ast_guard"].validate_source_code
    sources, scan = _client_catalog()

    _defs, allowed, _cats = scan(str(REPO / "CLIENT" / "tools" / "builtin"))
    assert allowed
    problems = []
    checked_deps = 0
    for name in allowed:
        bundle = sources.get_tool_bundle(name)
        assert bundle["source_code"], name
        tool_errors = validate(bundle["source_code"], name)
        if tool_errors:
            problems.append((name, "<tool>", tool_errors))
        for dep_name, dep_source in bundle["shared_deps"].items():
            checked_deps += 1
            dep_errors = validate(dep_source, name)
            if dep_errors:
                problems.append((name, dep_name, dep_errors))

    assert checked_deps > 0
    assert problems == [], problems
