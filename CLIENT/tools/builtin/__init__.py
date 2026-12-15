"""Tools package for COOLEMS - LAZY discovery (2026-12-15, L4).

Importing this package does NOT import any tool module. It used to auto-import every
folder and every tool file at package import, so a plain ``import tools.utils`` pulled
in every tool and their heavy third-party deps (comtypes/pywin32 for computer_use,
aiohttp/bs4/lxml for web_interact) - ~550 modules and ~1 s per process, for names
nobody consumed.

Instead, PEP 562 ``__getattr__`` resolves on first attribute access:
    tools.FileTools     -> imports tools.builtin.file_tools, returns its class
    tools.ALL_TOOLS     -> builds and caches {tool_name: function} on first access
Both are cached in the module dict afterwards; ``dir(tools)`` lists them.

At runtime the loader (tools.remote_tools.loader) compiles a tool from its local file
and installs the shared modules under their runtime names (tools.utils ...); this
package is the plain on-disk view of the same tree. The test suite is not shipped in
this folder: it lives in the repo's tests/ tree (tests/tool_tests/ for this suite).
"""

import os
import logging
import importlib
from typing import Dict, Any

logger = logging.getLogger(__name__)

_current_dir = os.path.dirname(os.path.abspath(__file__))

# The only name this package body consumes from utils; utils.py itself is stdlib-only
# at module level, so importing it does not drag tool modules in.
from .utils import EXCLUDED_FOLDERS


def _discover_tool_folders():
    """Auto-discover all subdirectories that contain tool files"""
    folders = []
    excluded = EXCLUDED_FOLDERS

    for item in os.listdir(_current_dir):
        item_path = os.path.join(_current_dir, item)
        if os.path.isdir(item_path) and item not in excluded:
            py_files = [f for f in os.listdir(item_path)
                        if f.endswith('.py') and f != '__init__.py']
            if py_files:
                folders.append(item)
    return folders


def _get_class_name(folder_name):
    """Convert 'web_tools' -> 'WebTools'"""
    return ''.join(word.capitalize() for word in folder_name.split('_'))


_CLASS_TO_FOLDER: Dict[str, str] = {}


def _class_to_folder() -> Dict[str, str]:
    """ClassName -> folder map, built once on first lookup (os.listdir only, no imports)."""
    if not _CLASS_TO_FOLDER:
        _CLASS_TO_FOLDER.update(
            {_get_class_name(folder): folder for folder in _discover_tool_folders()}
        )
    return _CLASS_TO_FOLDER


def _build_all_tools() -> Dict[str, Any]:
    """Import every tool file and collect {tool_name: callable}. Built lazily on demand."""
    all_tools: Dict[str, Any] = {}
    for folder in _discover_tool_folders():
        folder_path = os.path.join(_current_dir, folder)
        for file in os.listdir(folder_path):
            if not file.endswith('.py') or file == '__init__.py':
                continue
            tool_name = file[:-3]
            try:
                module = importlib.import_module(f'.{folder}.{tool_name}', package=__name__)
                func = getattr(module, tool_name, None)
                if func and callable(func):
                    all_tools[tool_name] = func
            except Exception as e:
                logger.debug("Non-critical exception caught in tools.ALL_TOOLS discovery - %s", e)
    return all_tools


def __getattr__(name: str):
    """PEP 562 lazy attribute: tool class by name, or ALL_TOOLS (built on first access)."""
    if name == 'ALL_TOOLS':
        all_tools = _build_all_tools()
        globals()['ALL_TOOLS'] = all_tools
        return all_tools

    folder = _class_to_folder().get(name)
    if folder is not None:
        try:
            module = importlib.import_module(f'.{folder}', package=__name__)
        except Exception as e:
            logger.debug("Non-critical exception caught in tools.%s lazy import - %s", folder, e)
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from e
        tool_class = getattr(module, name, None)
        if tool_class is not None:
            globals()[name] = tool_class
            return tool_class

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | set(_class_to_folder()) | {'ALL_TOOLS'})
