"""Repo-root path + CLIENT UI port reader.

This package is stdlib-only and must not import either config package (the SERVER
"config" and the CLIENT "CLIENT/client_config" packages would mix in one process, and init
runs before any venv exists). Values that live in a config file are therefore parsed
out of it as text instead of imported.
"""

import json
import os
import re

ROOT: str = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # <repo>/utils/init_setup/paths.py -> <repo>


def _read_client_ui_port() -> int:
    """Read CLIENT_UI_PORT from CLIENT/client_config/config.py as text - NO fallback value.

    This script is stdlib-only and must not import either config package (the SERVER
    "config" and the CLIENT "CLIENT/client_config" packages would mix in one process, and this
    parse the value out of the file. A missing constant or a non-integer value is a
    configuration error - it raises instead of guessing a port (no-fallback contract).
    """
    cfg_path = os.path.join(ROOT, "CLIENT", "client_config", "config.py")
    try:
        with open(cfg_path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise RuntimeError(f"Cannot read {cfg_path} to determine the CLIENT UI port: {e}") from e
    m = re.search(r"^CLIENT_UI_PORT\s*(?::\s*\w+\s*)?=\s*(\d+)\b", text, flags=re.MULTILINE)
    if not m:
        raise RuntimeError(
            "CLIENT_UI_PORT not found in CLIENT/client_config/config.py - cannot determine the UI port."
        )
    return int(m.group(1))


def read_providers_dir() -> str:
    """Providers directory: config/provider_dir.json providers_dir when set, else <ROOT>/providers.

    Read straight from the JSON file (this package stays stdlib-only and must not import
    the config package). An empty/absent value means the SERVER root's own providers/.
    """
    json_path = os.path.join(ROOT, "config", "provider_dir.json")
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    value = str(data.get("providers_dir", "") or "").strip() if isinstance(data, dict) else ""
    if value:
        return os.path.abspath(os.path.expanduser(value))
    return os.path.join(ROOT, "providers")
