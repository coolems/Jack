"""Server root + providers directory (single source of truth for this SERVER copy).

SERVER_ROOT = the SERVER folder itself (the parent of app/).

Providers directory:
  * config/provider_dir.json  providers_dir set (absolute path) -> that folder
  * default (empty)                                            -> <SERVER_ROOT>/providers
    (the folder the SERVER's own first-run init downloads llama.cpp + models into)

The folder lives ONLY in config/provider_dir.json - it is not a constant in config.py.
"""

import json
import os

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROVIDERS_DIR_FILE = os.path.join(SERVER_ROOT, "config", "provider_dir.json")


def read_providers_dir_setting() -> str:
    """Raw providers_dir value from config/provider_dir.json ("" when unset/missing)."""
    try:
        with open(PROVIDERS_DIR_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("providers_dir", "") or "").strip()


def get_providers_dir() -> str:
    """Absolute providers directory (provider_dir.json providers_dir or <SERVER_ROOT>/providers)."""
    raw = read_providers_dir_setting()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.join(SERVER_ROOT, "providers")


def get_provider_home(name: str) -> str:
    """Absolute path of one provider runtime bundle (e.g. providers/llama)."""
    return os.path.join(get_providers_dir(), name)
