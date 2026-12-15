"""Task 17 (L4): tools/__init__.py is LAZY, and the dead legacy orchestrator is gone.

Before: importing the package auto-imported every folder and every tool file, so a plain
`import tools.utils` (SERVER boot via app.dna.core, strata manifest, tests) pulled in every
tool and their heavy third-party deps (comtypes/pywin32, aiohttp/bs4/lxml): ~550 modules,
~1.07 s per process - for class names and an ALL_TOOLS dict nobody consumed.

Now: PEP 562 __getattr__ imports a tool folder only when its class is first accessed, and
ALL_TOOLS is built on first access. `tools/tool_orchestrator.py` (legacy in-process
orchestrator, never instantiated anywhere) is deleted.
"""

import json
import subprocess
import sys

from _client_imports import REPO

_TOOLS = REPO / "tools"


def _run(code: str) -> str:
    r = subprocess.run([sys.executable, "-c", code], cwd=str(REPO),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_importing_tools_utils_loads_no_tool_module_and_no_heavy_dep():
    code = (
        "import sys, json\n"
        "import tools.utils\n"
        "mods = sorted(m for m in sys.modules if m.startswith('tools.'))\n"
        "heavy = {n: n in sys.modules for n in ('comtypes', 'aiohttp', 'bs4', 'lxml', 'requests')}\n"
        "print(json.dumps({'mods': mods, 'heavy': heavy, 'count': len(sys.modules)}))\n"
    )
    out = json.loads(_run(code))
    assert out["mods"] == ["tools.utils"]
    assert not any(out["heavy"].values()), out["heavy"]
    assert out["count"] < 120, f"{out['count']} modules loaded for import tools.utils"


def test_class_attribute_is_imported_lazily_and_cached():
    code = (
        "import sys, json\n"
        "import tools\n"
        "names = dir(tools)\n"
        "before = sorted(m for m in sys.modules if m.startswith('tools.'))\n"
        "cls = tools.FileTools\n"
        "after = sorted(m for m in sys.modules if m.startswith('tools.'))\n"
        "print(json.dumps({'has_name': 'FileTools' in names and 'WebInteract' in names,\n"
        "                  'before': before, 'after': after,\n"
        "                  'cls': cls.__name__, 'again': cls is tools.FileTools}))\n"
    )
    out = json.loads(_run(code))
    assert out["has_name"] is True, "dir(tools) lists class names without importing them"
    assert out["before"] == ["tools.utils"]  # the package body imports EXCLUDED_FOLDERS only
    assert out["cls"] == "FileTools" and out["again"] is True
    assert "tools.file_tools" in out["after"]
    assert not any(m.startswith(("tools.web_interact", "tools.computer_use", "tools.generate_tool"))
                   for m in out["after"])


def test_all_tools_is_built_once_on_first_access_and_matches_disk():
    code = (
        "import sys, json\n"
        "import tools\n"
        "first = tools.ALL_TOOLS\n"
        "second = tools.ALL_TOOLS\n"
        "print(json.dumps({'n': len(first), 'cached': first is second,\n"
        "                  'has_read_file': 'read_file' in first,\n"
        "                  'keys': sorted(first)[:3]}))\n"
    )
    out = json.loads(_run(code))
    assert out["n"] > 40 and out["cached"] is True and out["has_read_file"] is True


def test_unknown_attribute_raises_attribute_error():
    code = (
        "import tools\n"
        "try:\n"
        "    tools.DefinitelyNotATool\n"
        "except AttributeError as e:\n"
        "    print('ok', e)\n"
    )
    assert _run(code).startswith("ok")


def test_legacy_tool_orchestrator_file_is_gone():
    assert not (_TOOLS / "tool_orchestrator.py").exists()
    for path in list((REPO / "app").rglob("*.py")) + list(_TOOLS.rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "tools.tool_orchestrator" not in text, path
        assert "from tools.tool_orchestrator" not in text, path


def test_scanner_skip_files_no_longer_names_the_deleted_module():
    from app.providers.coolems.tool_scanner.constants import SKIP_FILES

    assert "tool_orchestrator" not in SKIP_FILES


def test_scanner_still_finds_every_tool():
    from app.providers.coolems.tool_scanner.scan import scan_tool_definitions

    _defs, allowed, categories = scan_tool_definitions(str(_TOOLS))
    assert len(allowed) >= 45
    assert categories  # category index still built
