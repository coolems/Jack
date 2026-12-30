"""CLIENT-owned sources for the tool loader: shared modules, tool sources, constants.

Everything the loader needs is read from the CLIENT's own disk - no code arrives over
the network. The SERVER only ships policy (allowed tool names, python_exec blocked-libs).

    get_shared_sources()   -> {key: source} for the shared tools.* modules
    get_tool_bundle(name)  -> {source_code, shared_deps, manifest} for one tool
    get_config_constants() -> constants injected into tool exec globals
"""

import json
import logging
import os

from .scanner import builtin_tools_dir
from .scanner.same_package_imports import _find_same_package_imports

logger = logging.getLogger("COOLEMS.Tools.Remote.LocalSources")

#: Shared modules read from ``CLIENT/tools/builtin`` in install order.
#: ORDER MATTERS: parents before children, and ssrf_guard BEFORE ssrf_defense (the shim
#: imports it at exec time); download_db before download_jobs_utils.
_SHARED_FILES = (
    ("utils", "utils.py"),
    ("path_guard", "path_guard.py"),
    ("ssrf_guard", "ssrf_guard.py"),
    ("ssrf_defense", "ssrf_defense.py"),
    ("tool_bootstrap", "tool_bootstrap.py"),
    ("tool_bootstrap.setup_progress", "tool_bootstrap/setup_progress.py"),
    ("tool_bootstrap.pip_parse", "tool_bootstrap/pip_parse.py"),
    ("tool_bootstrap.streaming", "tool_bootstrap/streaming.py"),
    ("tool_bootstrap.runtime_paths", "tool_bootstrap/runtime_paths.py"),
    ("tool_bootstrap.bootstrap", "tool_bootstrap/bootstrap.py"),
    ("web_interact", "web_interact/__init__.py"),
    ("web_interact.shared_instance", "web_interact/shared_instance.py"),
    # The download subfolder modules are keyed under their real package name;
    # the tool file itself stays flat in exec_tools/ (scanner is one level deep).
    ("exec_tools.download.download_db", "exec_tools/download/download_db.py"),
    ("exec_tools.download.download_jobs_utils", "exec_tools/download/download_jobs_utils.py"),
    ("exec_tools.download.bg_download_worker", "exec_tools/download/bg_download_worker.py"),
)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def get_shared_sources() -> dict:
    """Read the shared module sources from the CLIENT builtin tree (ordered dict)."""
    tools_dir = builtin_tools_dir()
    sources = {}
    for key, rel in _SHARED_FILES:
        path = os.path.join(tools_dir, *rel.split("/"))
        if os.path.exists(path):
            sources[key] = _read_text(path)
        else:
            logger.warning("Shared module source missing on disk: %s", path)
    return sources


def get_config_constants() -> dict:
    """Config constants injected into tool exec globals (local client_config values)."""
    from client_config.tool_constants import get_tool_config_constants
    return get_tool_config_constants()


def locate_tool_file(tool_name: str):
    """Find ``builtin/<category>/<tool_name>.py``. Returns (path, folder) or (None, None)."""
    tools_dir = builtin_tools_dir()
    for item in sorted(os.listdir(tools_dir)):
        folder_path = os.path.join(tools_dir, item)
        if not os.path.isdir(folder_path) or item == "__pycache__":
            continue
        file_path = os.path.join(folder_path, f"{tool_name}.py")
        if os.path.exists(file_path):
            return file_path, folder_path
    return None, None


def _load_tool_manifest(tool_dir: str, tool_name: str):
    """Load ``<tool_dir>/tool_manifest.json`` when present (self-unpacking tools)."""
    mpath = os.path.join(tool_dir, "tool_manifest.json")
    if not os.path.exists(mpath):
        return None
    try:
        with open(mpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception as e:
        logger.warning("Could not read tool_manifest.json for '%s': %s", tool_name, e)
    return None


def get_tool_bundle(tool_name: str) -> dict:
    """Read one tool's source + same-folder dependency sources + manifest from disk.

    Returns ``{"source_code": None}`` when the tool file does not exist.
    """
    result = {"source_code": None, "shared_deps": {}, "manifest": None}
    tool_path, tool_dir = locate_tool_file(tool_name)
    if not tool_path:
        return result

    source = _read_text(tool_path)
    result["source_code"] = source
    result["manifest"] = _load_tool_manifest(tool_dir, tool_name)

    deps = _find_same_package_imports(source, tool_name)
    for dep_mod in deps:
        # Dotted deps (e.g. 'download.download_jobs_utils') live in nested folders
        # below the tool file -- walk the path segments, then the file itself.
        parts = dep_mod.split(".")
        dep_path = os.path.join(tool_dir, *parts[:-1],
                                "__init__.py" if parts[-1] == "__init__" else parts[-1] + ".py")
        if os.path.exists(dep_path):
            result["shared_deps"][dep_mod] = _read_text(dep_path)
        else:
            logger.warning("Dependency file for '%s' not found under %s", dep_mod, tool_dir)
    return result
