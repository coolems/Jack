"""Scan Tools - Dynamic Entry Point

Bulk directory scanning inside working_root (pure Python, no external binary):
`scan_files` walks a tree with os.scandir and can list paths, count bytes/lines, or
syntax-check Python files with CPython's compile() - split across worker processes.

Import policy: this module imports ONLY stdlib. A bare 'from. import X' would be shipped
to the CLIENT as a '__init__' shared_dep and exec'd without the tool's own globals, so keep
it import-free (the same shape as tools/search_tools/__init__.py).
"""

import logging
import os
import importlib
from typing import Dict, Callable

logger = logging.getLogger("COOLEMS.Tools.Scan")


class ScanTools:
    """Bulk file scan: list paths, stats (bytes/lines), Python syntax check."""

    def __init__(self):
        self._tools: Dict[str, Callable] = {}
        self._discover_tools()
        logger.info(f"ScanTools initialized with {len(self._tools)} tools")

    def _discover_tools(self) -> None:
        """Auto-discover all tool functions in this directory.

        Underscore-prefixed modules ('_scan_core') are shared logic, not tools, so they
        are skipped here - the tool module imports them directly. The SERVER scanner
        skips them the same way by requiring a __tool_description__ / matching def.
        """
        current_dir = os.path.dirname(os.path.abspath(__file__))

        for filename in os.listdir(current_dir):
            if not filename.endswith('.py'):
                continue
            if filename == '__init__.py' or filename.startswith('_'):
                continue

            tool_name = filename[:-3]
            module_path = f"tools.scan_tools.{tool_name}"

            try:
                module = importlib.import_module(module_path)
                tool_func = getattr(module, tool_name, None)

                if tool_func and callable(tool_func):
                    self._tools[tool_name] = tool_func
                    logger.debug(f"Discovered scan_tool: {tool_name}")

            except Exception as e:
                logger.error(f"Failed to load scan_tool '{tool_name}': {e}")

    def get_all_tools(self) -> Dict[str, Callable]:
        """Return all discovered tools"""
        return self._tools.copy()

    def get_tool_count(self) -> int:
        return len(self._tools)

    def __getattr__(self, name: str) -> Callable:
        if name in self._tools:
            return self._tools[name]
        raise AttributeError(f"ScanTools has no tool named '{name}'")
