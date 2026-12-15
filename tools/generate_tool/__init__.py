"""Generate Tool - Dynamic Entry Point

Self-unpacking image generation tool. generate_image.py holds __tool_description__ and the
public generate_image() function; the _gi_* modules are same-package shared logic that the
SERVER ships as shared_deps (the CLIENT loader installs them and shares their public names,
so generate_image() calls them as plain globals).

Import policy: this module imports ONLY stdlib plus generate_image.py (via discovery). A bare
'from . import X' would be shipped to the CLIENT as a '__init__' shared_dep and exec'd without
the tool's own globals, so keep it import-free.
"""

import logging
import os
import importlib
from typing import Dict, Callable

logger = logging.getLogger("COOLEMS.Tools.GenerateTool")


class GenerateTool:
    """Image generation: one tool module (generate_image.py); everything _gi_* is logic."""

    def __init__(self) -> None:
        self._tools: Dict[str, Callable] = {}
        self._discover_tools()
        logger.info(f"GenerateTool initialized with {len(self._tools)} tools: {list(self._tools.keys())}")

    def _discover_tools(self) -> None:
        """Auto-discover all tool functions in this directory.

        Underscore-prefixed modules (_gi_tiers, _gi_model_cache, ...) are shared logic, not
        tools, so they are skipped here - generate_image.py imports them directly.
        """
        current_dir = os.path.dirname(os.path.abspath(__file__))

        for filename in os.listdir(current_dir):
            if not filename.endswith('.py'):
                continue
            if filename == '__init__.py' or filename.startswith('_'):
                continue

            tool_name = filename[:-3]
            module_path = f"tools.generate_tool.{tool_name}"

            try:
                module = importlib.import_module(module_path)
                tool_func = getattr(module, tool_name, None)

                if tool_func and callable(tool_func):
                    self._tools[tool_name] = tool_func
                    logger.debug(f"Discovered generate_tool: {tool_name}")

            except Exception as e:
                logger.error(f"Failed to load generate_tool '{tool_name}': {e}")

    def get_all_tools(self) -> Dict[str, Callable]:
        """Return all discovered tools"""
        return self._tools.copy()

    def get_tool_count(self) -> int:
        return len(self._tools)

    def __getattr__(self, name: str) -> Callable:
        if name in self._tools:
            return self._tools[name]
        raise AttributeError(f"GenerateTool has no tool named '{name}'")
