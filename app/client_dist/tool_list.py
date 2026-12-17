"""CLIENT builtin tool names for the SERVER UI / auth (no CLIENT code is imported).

Mirrors the CLIENT's own scan rules (CLIENT/tools/remote_tools/scanner/scan.py):
one folder per category under CLIENT/tools/builtin, one .py file per tool - the file
stem is the tool name. A file counts as a tool when it carries ``__tool_description__``
or defines a function named like the file.
"""

import logging
import os
from typing import Dict, List

from .version import client_dir

logger = logging.getLogger("COOLEMS.ClientTools")

EXCLUDED_TOOL_DIRS = {"__pycache__"}
SKIP_FILES = {"shared_browser", "tool_detection", "image_worker", "test"}

# Fallback used ONLY when the CLIENT tree cannot be scanned: an empty allowed-tools set
# means ALL tools, and the CLIENT requires an explicit list of names.
KNOWN_TOOLS = [
    "browser_screenshot", "check_url", "connect", "cua_capabilities", "cua_click",
    "cua_drag", "cua_get_app", "cua_get_state", "cua_hover", "cua_list_apps",
    "cua_list_windows", "cua_paste", "cua_perform_action", "cua_press_key",
    "cua_screenshot", "cua_scroll", "cua_select_text", "cua_show_window",
    "cua_type_text", "delete_file", "disconnect", "download_file", "edit_file",
    "ensure_connected", "fetch_url", "generate_image", "get_current_time",
    "get_page_content", "git_clone", "glob_files", "go_back", "goto", "grep",
    "insert_lines", "list_files", "move_file", "python_exec", "read_file", "reload",
    "rename_file", "run_tests", "save_current_image", "scroll", "transcribe_image",
    "view_image", "web_search", "write_file", "youtube_search",
]


def builtin_tools_dir() -> str:
    """Absolute path of CLIENT/tools/builtin."""
    return os.path.join(client_dir(), "tools", "builtin")


def scan_available_tools(tools_dir: str = None) -> List[Dict[str, str]]:
    """Every tool found on disk: [{'name': ..., 'category': ...}], category/name sorted."""
    base = tools_dir or builtin_tools_dir()
    out: List[Dict[str, str]] = []
    try:
        categories = sorted(os.listdir(base))
    except OSError:
        return out
    for category in categories:
        cat_path = os.path.join(base, category)
        if not os.path.isdir(cat_path) or category in EXCLUDED_TOOL_DIRS:
            continue
        try:
            files = sorted(os.listdir(cat_path))
        except OSError:
            continue
        for filename in files:
            if not filename.endswith(".py") or filename == "__init__.py":
                continue
            name = filename[:-3]
            if name in SKIP_FILES:
                continue
            try:
                with open(os.path.join(cat_path, filename), "r", encoding="utf-8",
                          errors="ignore") as f:
                    content = f.read()
            except OSError:
                continue
            if ("__tool_description__" in content
                    or f"def {name}(" in content
                    or f"async def {name}(" in content):
                out.append({"name": name, "category": category})
    return out


def all_tool_names(tools_dir: str = None) -> List[str]:
    """Every tool name available on this system (scanned); KNOWN_TOOLS when unscannable."""
    scanned = [t["name"] for t in scan_available_tools(tools_dir)]
    if scanned:
        return scanned
    logger.warning("[SERVER] CLIENT/tools/builtin could not be scanned - using the static tool list")
    return list(KNOWN_TOOLS)
