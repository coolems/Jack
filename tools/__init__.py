"""Tools module for COOLEMS - COMPLETELY DYNAMIC auto-discovery

ZERO hardcoded lists. Everything is discovered at runtime.
"""

import os
import logging
import importlib
from typing import Dict, Any

logger = logging.getLogger(__name__)

_current_dir = os.path.dirname(os.path.abspath(__file__))

# ===== Core infrastructure (explicit imports - these are not tools) =====
# EXCLUDED_FOLDERS is the only name this package body actually consumes
# (_discover_tool_folders() below). Everything else in tools/utils.py is imported
# by the consumers that need it (``from tools.utils import ...``) - the CLIENT
# sandbox never sees this file at all: shared_modules.py builds a synthetic
# 'tools' namespace package instead of executing tools/__init__.py, and the
# shared-source list ships utils.py itself.
from .utils import EXCLUDED_FOLDERS
# NOTE: tool discovery is category-based and lives on the CLIENT side only: the SERVER
# ships the category index (tool_scanner/catalog.py) and the CLIENT's model pulls the
# categories/tools it needs with request_tools / request_tools_categories. The old
# regex-based intent detection was removed entirely (2026-12-05).


# ===== COMPLETELY DYNAMIC TOOL DISCOVERY =====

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


# Auto-import all tool classes from all discovered folders
for folder in _discover_tool_folders():
    class_name = _get_class_name(folder)
    try:
        module = importlib.import_module(f'.{folder}', package='tools')
        tool_class = getattr(module, class_name, None)
        if tool_class:
            globals()[class_name] = tool_class
    except Exception as e:
        logger.debug("Non-critical exception caught at tools/__init__.py:74 - %s", e)


# Auto-discover all individual tool functions
ALL_TOOLS: Dict[str, Any] = {}
for folder in _discover_tool_folders():
    folder_path = os.path.join(_current_dir, folder)
    for file in os.listdir(folder_path):
        if file.startswith('test_'):
            # Suite members, not tools (test_tools/ owns the suite). Importing them here
            # would pull pytest - and the `app` trees - into every CLIENT/SERVER start.
            continue
        if folder == 'test_tools' and file.startswith('_'):
            continue  # suite helpers (_client_imports.py) - private modules, not tools
        if file.endswith('.py') and file != '__init__.py':
            tool_name = file.replace('.py', '')
            try:
                module = importlib.import_module(f'.{folder}.{tool_name}', package='tools')
                func = getattr(module, tool_name, None)
                if func and callable(func):
                    ALL_TOOLS[tool_name] = func
            except Exception as e:
                logger.debug("Non-critical exception caught at tools/__init__.py:90 - %s", e)
