"""Scan the CLIENT-owned builtin tools tree and extract every tool definition (AST only).

The tools live on the CLIENT at ``CLIENT/tools/builtin/`` (one folder per category).
Nothing is imported or executed here: ``__tool_description__`` is read with the AST
parser and a signature-based fallback builds a definition for tools that have none.
"""

import logging
import os

from .build_def_from_signature import _build_def_from_signature
from .extract_tool_ast import _extract_ollama_tool_ast

logger = logging.getLogger("COOLEMS.Tools.Scanner")

EXCLUDED_TOOL_DIRS = {"__pycache__"}
SKIP_FILES = {"shared_browser", "tool_detection", "image_worker", "test"}


def builtin_tools_dir() -> str:
    """Absolute path of the CLIENT-owned builtin tools folder (``CLIENT/tools/builtin``).

    This file lives at ``<CLIENT>/tools/remote_tools/scanner/scan.py``:
    scanner -> remote_tools -> tools -> CLIENT.
    """
    client_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    return os.path.join(client_root, "tools", "builtin")


def scan_tool_definitions(tools_dir: str):
    """Scan *tools_dir* and extract every tool definition via AST (no exec).

    Returns ``(definitions, names, categories)`` where ``categories`` maps each tool
    name to its folder (the category) inside the builtin tree.
    """
    definitions = []
    names = []
    categories = {}

    try:
        for item in sorted(os.listdir(tools_dir)):
            item_path = os.path.join(tools_dir, item)
            if not os.path.isdir(item_path) or item in EXCLUDED_TOOL_DIRS:
                continue

            for file in sorted(os.listdir(item_path)):
                if not file.endswith(".py") or file == "__init__.py":
                    continue

                tool_name = file.replace(".py", "")
                if tool_name in SKIP_FILES:
                    continue

                full_path = os.path.join(item_path, file)
                with open(full_path, "r", encoding="utf-8") as f:
                    file_content = f.read()

                tool_def = None
                if "__tool_description__" in file_content:
                    tool_def = _extract_ollama_tool_ast(file_content)
                if not tool_def and (
                    f"def {tool_name}(" in file_content or f"async def {tool_name}(" in file_content
                ):
                    tool_def = _build_def_from_signature(file_content, tool_name)

                if tool_def:
                    definitions.append(tool_def)
                    names.append(tool_name)
                    categories[tool_name] = item
    except Exception as e:
        logger.error("Error scanning builtin tools directory %s: %s", tools_dir, e, exc_info=True)

    return definitions, names, categories
