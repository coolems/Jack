"""search_engines.json persistence - which web search engines are enabled + their settings.

search_engines.json is the SINGLE SOURCE OF TRUTH for engine selection; the Settings UI
reads/writes it through /api/search-engines and tools/web_tools/web_search.py reads the same
file live on every search. There are NO fallback engine lists anywhere: a missing or corrupt
file means "no engines".
"""

import json
import logging
import os
import re

#: Absolute path of search_engines.json, anchored to this package's folder (never CWD).
SEARCH_ENGINES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "search_engines.json")

#: Accepted shape of an engine id: [a-z0-9_] 1-40 chars.
_ENGINE_ID_RE = r"[a-z0-9_]{1,40}"


def validate_engine_entry(engine) -> str | None:
    """Validate one search-engine entry (from the UI). Returns an error string or None."""
    if not isinstance(engine, dict):
        return "Each engine must be a JSON object."
    eid = engine.get("id")
    if not isinstance(eid, str) or not re.fullmatch(_ENGINE_ID_RE, eid):
        return f"Engine id {eid!r} is invalid (must match {_ENGINE_ID_RE} 1-40 chars)."
    name = engine.get("name")
    if not isinstance(name, str) or not name.strip():
        return f"Engine '{eid}' has an empty name."
    if not isinstance(engine.get("enabled"), bool):
        return f"Engine '{eid}': 'enabled' must be true/false."
    priority = engine.get("priority")
    if not isinstance(priority, int) or isinstance(priority, bool) or priority < 1:
        return f"Engine '{eid}': 'priority' must be an integer >= 1."
    settings = engine.get("settings", {})
    if not isinstance(settings, dict):
        return f"Engine '{eid}': 'settings' must be a JSON object."
    for key, value in settings.items():
        if isinstance(value, bool) or isinstance(value, (int, float)) or isinstance(value, str):
            continue
        if isinstance(value, list) and all(isinstance(x, str) for x in value):
            continue
        return f"Engine '{eid}': setting '{key}' must be a number, string, boolean or list of strings."
    return None


def load_search_engines() -> list:
    """Read the engine list from search_engines.json (fresh on every call).

    Missing/corrupt file: logs an error and returns [] - no fallback engines anywhere."""
    try:
        with open(SEARCH_ENGINES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        engines = data.get("engines") if isinstance(data, dict) else None
        if not isinstance(engines, list):
            raise ValueError("'engines' must be a list")
        return [e for e in engines if isinstance(e, dict)]
    except Exception as e:
        logging.getLogger("COOLEMS").error(
            f"search_engines.json missing or invalid ({e}) - no search engines available. "
            f"Fix {SEARCH_ENGINES_FILE}"
        )
        return []


def save_search_engines(engines) -> None:
    """Validate and write the engine list to search_engines.json (pretty-printed).

    Raises ValueError when validation fails; the file is left untouched."""
    if not isinstance(engines, list) or not engines:
        raise ValueError("Engine list must be a non-empty array.")
    seen = set()
    for e in engines:
        err = validate_engine_entry(e)
        if err:
            raise ValueError(err)
        if e["id"] in seen:
            raise ValueError(f"Duplicate engine id '{e['id']}'.")
        seen.add(e["id"])
    with open(SEARCH_ENGINES_FILE, "w", encoding="utf-8") as f:
        json.dump({"engines": engines}, f, indent=2)