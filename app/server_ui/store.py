"""JSON data-file helpers for the SERVER UI (config/*.json).

All SERVER data files live in the server's config/ folder (config/__init__.py owns the
paths). Writes are atomic (temp file in the same folder + os.replace) so a crash or a
power cut can never leave a half-written config behind.
"""

import json
import os
import tempfile

from config import (
    API_KEYS_FILE,
    PROFILES_FILE,
    LOCAL_SERVERS_FILE,
    DEEPSEEK_SERVERS_FILE,
    OPENAI_SERVERS_FILE,
)

SERVER_CONFIG_DIR = os.path.dirname(API_KEYS_FILE)
CONFIG_PY_FILE = os.path.join(SERVER_CONFIG_DIR, "config.py")
LICENSE_STATE_FILE = os.path.join(SERVER_CONFIG_DIR, "license_state.json")

# (2026-12 local_servers) One local list replaces the per-engine llama/strata files in the
# UI: an entry's free-text "description" (llama / strata / basalt / anything) is info only.
SERVER_FILES = {
    "local_servers": LOCAL_SERVERS_FILE,
    "deepseek": DEEPSEEK_SERVERS_FILE,
    "openai": OPENAI_SERVERS_FILE,
}

SERVER_KINDS = ("local_servers", "deepseek", "openai")

# The llama/strata loaders read local_servers.json when it has entries, so the wizard writes
# its provider endpoints there.
LOCAL_SERVER_DESCRIPTIONS = ("llama", "strata", "basalt")


def read_json(path: str, default):
    """Read JSON from *path*; return *default* when missing or unreadable/corrupt."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, data) -> None:
    """Atomic JSON write (temp file beside the target, then os.replace)."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def is_placeholder_key(entry) -> bool:
    """True for the shipped example rows (empty key or PASTE_YOUR_API_KEY_HERE)."""
    if not isinstance(entry, dict):
        return True
    key = str(entry.get("key", "")).strip()
    return (not key) or ("PASTE" in key.upper()) or ("EXAMPLE" in key.upper())


def load_api_keys() -> list:
    """The raw list from config/.api_keys.json ([] when missing/corrupt)."""
    data = read_json(API_KEYS_FILE, [])
    return data if isinstance(data, list) else []
