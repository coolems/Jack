"""scan_files tool: discovery, policy, AST guard, validation and end-to-end modes.

The tool is pure Python: scan_files.py (the tool + the only subprocess.run) and
_scan_core.py (walk / worker protocol / formatting). End-to-end tests call the real
function against a tmp working root - in-process (workers=1) and with real worker
processes (workers=N) - and compare the two paths.
"""

import importlib
import os
import sys
import types

import pytest

from _client_imports import REPO
from _tool_env import load_shared

_LOADER_DIR = REPO / "CLIENT" / "tools" / "remote_tools" / "loader"
_PKG = "scan_files_loader_test"
_SCAN_DIR = REPO / "CLIENT" / "tools" / "builtin" / "scan_tools"


def _load_loader():
    """Import CLIENT's loader ast_guard + policy under a synthetic package."""
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_LOADER_DIR)]
        sys.modules[_PKG] = pkg
    return {
        "ast_guard": importlib.import_module(_PKG + ".ast_guard"),
        "policy": importlib.import_module(_PKG + ".policy"),
    }


@pytest.fixture(autouse=True)
def _scan_env(client_app_scope):
    """Import the CLIENT-owned scan modules; restore the working root afterwards."""
    shared = load_shared("utils", "path_guard")
    utils = shared["utils"]
    sf = importlib.import_module("tools.builtin.scan_tools.scan_files")
    old_root = utils.get_published_working_root()
    try:
        yield types.SimpleNamespace(utils=utils, sf=sf)
    finally:
        utils.set_current_working_root(old_root)


@pytest.fixture
def workspace(tmp_path):
    """Tiny tree: 3 .py (one broken) + 1 .txt in a subfolder (LF bytes, same on every OS)."""
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "a.py").write_bytes(b"x = 1\nprint(x)\n")           # 15 bytes, 2 lines
    (ws / "bad.py").write_bytes(b"def f(:\n    pass\n")       # 17 bytes, 2 lines
    (ws / "data.txt").write_bytes(b"a\nb\nc\n")
    (ws / "sub" / "c.py").write_bytes(b"y = 2\n")             # 6 bytes, 1 line
    return ws


def _norm(line):
    return line.replace("\\", "/")


# ----------------------------------------------------------------- discovery / guard

def test_tool_is_discovered_in_scan_tools_category():
    from tools.remote_tools.scanner import scan_tool_definitions

    defs, names, cats = scan_tool_definitions(str(REPO / "CLIENT" / "tools" / "builtin"))
    assert "scan_files" in names
    assert cats["scan_files"] == "scan_tools"
    assert "_scan_core" not in names
    schema = next(d for d in defs if d["function"]["name"] == "scan_files")
    props = schema["function"]["parameters"]["properties"]
    assert {"mode", "path", "pattern", "workers", "max_results", "max_file_bytes"} <= set(props)


def test_policy_allows_only_subprocess_run_for_scan_files():
    policy = _load_loader()["policy"]
    assert "subprocess" in policy.allowed_imports_for("scan_files")
    assert policy.allowed_calls_for("scan_files") == {"subprocess.run"}


def test_tool_and_dep_pass_the_ast_guard():
    validate = _load_loader()["ast_guard"].validate_source_code
    tool_src = (_SCAN_DIR / "scan_files.py").read_text(encoding="utf-8")
    dep_src = (_SCAN_DIR / "_scan_core.py").read_text(encoding="utf-8")
    assert validate(tool_src, "scan_files") == []
    assert validate(dep_src, "scan_files") == []


# ----------------------------------------------------------------- end-to-end modes

def test_list_mode_lists_sorted_relative_paths(_scan_env, workspace):
    _scan_env.utils.set_current_working_root(str(workspace))
    out = _scan_env.sf.scan_files(mode="list")
    assert out.splitlines()[0].startswith("Found 4 file(s)")
    rows = [_norm(line) for line in out.splitlines()[1:5]]
    assert rows == ["a.py", "bad.py", "data.txt", "sub/c.py"]
    out_py = _scan_env.sf.scan_files(mode="list", pattern="*.py")
    assert "Found 3 file(s) matching '*.py'" in out_py


def test_stats_mode_counts_bytes_and_lines(_scan_env, workspace):
    _scan_env.utils.set_current_working_root(str(workspace))
    out = _scan_env.sf.scan_files(mode="stats", pattern="*.py")
    assert "Scanned 3 file(s) matching '*.py': 38 bytes, 5 lines" in out
    assert "15 bytes  a.py" in out


def test_check_mode_in_process_and_workers_agree(_scan_env, workspace):
    _scan_env.utils.set_current_working_root(str(workspace))
    one = _scan_env.sf.scan_files(mode="check", workers=1)
    many = _scan_env.sf.scan_files(mode="check", workers=3)
    for out in (one, many):
        assert "Checked 3 file(s) matching '*.py': 2 ok, 1 with errors, 0 skipped" in out
        assert "bad.py:1:7: invalid syntax" in out


def test_max_file_bytes_skips_after_stat(_scan_env, workspace):
    _scan_env.utils.set_current_working_root(str(workspace))
    out = _scan_env.sf.scan_files(mode="check", max_file_bytes=16)
    assert "Checked 3 file(s) matching '*.py': 2 ok, 0 with errors, 1 skipped" in out
    assert "Skipped over max_file_bytes: bad.py (17 bytes)" in out


def test_max_file_bytes_zero_or_negative_falls_back_to_default(_scan_env, workspace, monkeypatch):
    # 0 must NOT disable the size guard: non-positive values fall back to
    # DEFAULT_CHECK_MAX_BYTES (patched small here so a skip is observable).
    _scan_env.utils.set_current_working_root(str(workspace))
    monkeypatch.setattr(_scan_env.sf, "DEFAULT_CHECK_MAX_BYTES", 16)
    for value in (0, -1):
        out = _scan_env.sf.scan_files(mode="check", max_file_bytes=value)
        assert "Checked 3 file(s) matching '*.py': 2 ok, 0 with errors, 1 skipped" in out
        assert "Skipped over max_file_bytes: bad.py (17 bytes)" in out


def test_cap_spills_full_result(_scan_env, workspace):
    _scan_env.utils.set_current_working_root(str(workspace))
    out = _scan_env.sf.scan_files(mode="list", max_results=2)
    assert "Capped at 2 of 4 files" in out
    assert "Full result saved to .temp" in out
    spill_dir = workspace / ".temp" / "spill"
    assert spill_dir.is_dir() and any(spill_dir.iterdir())


# ----------------------------------------------------------------- validation

def test_validation_errors(_scan_env, workspace):
    _scan_env.utils.set_current_working_root(str(workspace))
    sf = _scan_env.sf
    assert sf.scan_files(mode="nope").startswith("Error: mode")
    assert sf.scan_files(mode="list", path="..").startswith("Error:")
    assert sf.scan_files(mode="list", path="missing-dir").startswith("Error:")
    assert sf.scan_files(mode="list", pattern="a/b").startswith("Error: pattern")
    assert sf.scan_files(mode="list", workers=-1).startswith("Error: workers")


def test_choose_workers_auto_and_explicit():
    sc = importlib.import_module("tools.builtin.scan_tools._scan_core")
    assert sc.choose_workers(1, 5000) == 1
    assert sc.choose_workers(8, 5000) == 8
    assert sc.choose_workers(0, 5000) == min(os.cpu_count() or 4, sc.MAX_AUTO_WORKERS)
    assert sc.choose_workers(0, 10) == 1           # small job -> in-process
    assert sc.choose_workers(3, 4) == 3            # explicit is honored up to file count
