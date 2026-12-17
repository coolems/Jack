"""The builtin tools package (CLIENT/tools/builtin) is LAZY, and the legacy orchestrator is gone.

The tool tree moved from <root>/tools to CLIENT/tools/builtin. Importing the package must
NOT import any tool folder: PEP 562 __getattr__ imports a tool folder only when its class
is first accessed, and ALL_TOOLS is built on first access. `tool_orchestrator.py` (legacy
in-process orchestrator, never instantiated anywhere) stays deleted.
"""

import json
import subprocess
import sys

from _client_imports import REPO, client_import_root

_CLIENT = REPO / "CLIENT"
_BUILTIN = _CLIENT / "tools" / "builtin"


def _run(code: str) -> str:
    r = subprocess.run([sys.executable, "-c", code], cwd=str(_CLIENT),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_importing_the_builtin_package_loads_no_tool_module_and_no_heavy_dep():
    code = (
        "import sys, json\n"
        "import tools.builtin as tb\n"
        "mods = sorted(m for m in sys.modules if m.startswith('tools.builtin.'))\n"
        "heavy = {n: n in sys.modules for n in ('comtypes', 'aiohttp', 'bs4', 'lxml', 'requests')}\n"
        "print(json.dumps({'mods': mods, 'heavy': heavy}))\n"
    )
    out = json.loads(_run(code))
    assert out["mods"] == ["tools.builtin.utils"]
    assert not any(out["heavy"].values()), out["heavy"]


def test_class_attribute_is_imported_lazily_and_cached():
    code = (
        "import sys, json\n"
        "import tools.builtin as tb\n"
        "names = dir(tb)\n"
        "before = sorted(m for m in sys.modules if m.startswith('tools.builtin.'))\n"
        "cls = tb.FileTools\n"
        "after = sorted(m for m in sys.modules if m.startswith('tools.builtin.'))\n"
        "print(json.dumps({'has_name': 'FileTools' in names and 'WebInteract' in names,\n"
        "                  'before': before, 'after': after,\n"
        "                  'cls': cls.__name__, 'again': cls is tb.FileTools}))\n"
    )
    out = json.loads(_run(code))
    assert out["has_name"] is True, "dir() lists class names without importing them"
    assert out["before"] == ["tools.builtin.utils"]  # package body imports EXCLUDED_FOLDERS only
    assert out["cls"] == "FileTools" and out["again"] is True
    assert "tools.builtin.file_tools" in out["after"]
    assert not any(m.startswith(("tools.builtin.web_interact", "tools.builtin.computer_use",
                                 "tools.builtin.generate_tool"))
                   for m in out["after"])


def test_all_tools_is_built_once_on_first_access():
    """ALL_TOOLS is a legacy convenience dict, built lazily once and cached.

    Tool execution on the CLIENT goes through the loader (tools need the injected
    globals: tools.utils, config constants), so plain-imported modules that require those
    globals are not part of it - only the self-contained ones import cleanly."""
    code = (
        "import json\n"
        "import tools.builtin as tb\n"
        "first = tb.ALL_TOOLS\n"
        "second = tb.ALL_TOOLS\n"
        "print(json.dumps({'n': len(first), 'cached': first is second}))\n"
    )
    out = json.loads(_run(code))
    assert out["n"] > 0 and out["cached"] is True


def test_unknown_attribute_raises_attribute_error():
    code = (
        "import tools.builtin as tb\n"
        "try:\n"
        "    tb.DefinitelyNotATool\n"
        "except AttributeError as e:\n"
        "    print('ok', e)\n"
    )
    assert _run(code).startswith("ok")


def test_legacy_tool_orchestrator_file_is_gone():
    assert not (_BUILTIN / "tool_orchestrator.py").exists()
    for path in list((_CLIENT / "app").rglob("*.py")) + list((_CLIENT / "tools").rglob("*.py")):
        if "builtin" in path.parts and path.name.startswith("test_"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "tools.tool_orchestrator" not in text, path


def test_scanner_skip_files_does_not_name_a_tool_module():
    with client_import_root():
        from tools.remote_tools.scanner.scan import SKIP_FILES

        assert "tool_orchestrator" not in SKIP_FILES


def test_scanner_still_finds_every_tool():
    with client_import_root():
        from tools.remote_tools.scanner import scan_tool_definitions

        _defs, allowed, categories = scan_tool_definitions(str(_BUILTIN))
        assert len(allowed) >= 45
        assert categories  # category index still built
