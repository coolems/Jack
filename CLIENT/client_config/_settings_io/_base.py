"""settings.json persistence primitives - the SINGLE SOURCE OF TRUTH store.

Every other module in this package (and client_config/config.py itself) reads/writes
client-side state through these two functions only. settings.json lives next to the
package and is created on first boot by bootstrap.ensure_client_config_files().
"""

import json
import logging
import os

#: Absolute path of settings.json, anchored to this package's folder (never CWD).
SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "settings.json")


def load_settings() -> dict:
    """Load settings from settings.json. Returns {} on failure."""
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        logging.getLogger("COOLEMS").debug("Failed to load settings file - returning empty dict")
    return {}


def save_settings(settings: dict) -> None:
    """Save settings dict to settings.json."""
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
    except Exception as e:
        logging.getLogger("COOLEMS").warning(f"Failed to save settings: {e}")