"""allowed-tools sets CRUD - config/allowed_tools_*.json.

A set file is {"name": ..., "description": ..., "tools": [...]}; "tools" is the allowlist
a profile's allowed_tools field points at (auth_core.authenticate resolves it and ships
the list to the CLIENT). An EMPTY "tools" list means ALL tools are allowed (admin clean
set). A profile with an empty allowed_tools field gets NO tools (chat-only).

Shipped default sets (also exposed as create-templates):
  allowed_tools_admin.json         - admin: empty list = every tool
  allowed_tools_power_user.json    - power user: everything except computer use (cua_*)
  allowed_tools_regular_user.json  - regular user: read/search/web/vision only

The full list of tool names the SERVER can offer (scanned from CLIENT/tools/builtin) is
returned as "available" so the UI can show exactly what can be typed into a set.
"""

import json
import os
import re
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.client_dist.tool_list import all_tool_names, scan_available_tools
from app.server_ui.store import SERVER_CONFIG_DIR, write_json

router = APIRouter(prefix="/api/allowed-tools", tags=["allowed-tools"])

FILE_PREFIX = "allowed_tools_"
FILE_SUFFIX = ".json"
_FILE_RE = re.compile(r"^allowed_tools_[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\.json$")
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")
_TOOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Directory holding the set files (monkeypatched in tests).
CONFIG_DIR = SERVER_CONFIG_DIR

# Regular user: read + search + web + vision, no writes, no shell, no browser control.
REGULAR_USER_TOOLS = [
    "fetch_url", "generate_image", "get_current_time", "glob_files", "grep",
    "list_files", "read_file", "transcribe_image", "view_image", "web_search",
    "youtube_search",
]


class AllowedToolsSetIn(BaseModel):
    description: str = ""
    tools: List[str] = Field(default_factory=list)


class AllowedToolsCreate(AllowedToolsSetIn):
    name: str = ""


def _available() -> List[dict]:
    """Full list of tool names the SERVER can offer (scanned from CLIENT/tools/builtin)."""
    scanned = scan_available_tools()
    if scanned:
        return scanned
    return [{"name": n, "category": ""} for n in all_tool_names()]


def _templates(available: List[dict]) -> List[dict]:
    names = [t["name"] for t in available]
    name_set = set(names)
    power = [n for n in names if not n.startswith("cua_")]
    regular = [n for n in REGULAR_USER_TOOLS if n in name_set] or list(REGULAR_USER_TOOLS)
    return [
        {
            "key": "admin",
            "title": "Admin - all tools",
            "description": "ADMIN clean set: intentionally EMPTY. An empty 'tools' list allows "
                           "EVERY tool for profiles that use this file.",
            "tools": [],
        },
        {
            "key": "power_user",
            "title": "Power user - all tools except computer use",
            "description": "Power-user set: every tool except the computer-use (cua_*) desktop "
                           "control tools.",
            "tools": power,
        },
        {
            "key": "regular_user",
            "title": "Regular user - read / search / web / vision",
            "description": "Regular-user set: read files, search, web lookup and vision only - "
                           "no writes, no shell, no browser or desktop control.",
            "tools": regular,
        },
    ]


def _clean_tools(values) -> List[str]:
    out: List[str] = []
    for v in (values or []):
        s = str(v).strip()
        if not s:
            continue
        if not _TOOL_RE.match(s):
            raise HTTPException(status_code=400,
                                detail=f"invalid tool name '{s}' (letters, digits and _ only)")
        if s not in out:
            out.append(s)
    return out


def _slug(name: str) -> str:
    """'allowed_tools_set.json' / 'set' / 'Set' -> the slug part of the filename."""
    s = str(name or "").strip()
    if s.lower().endswith(FILE_SUFFIX):
        s = s[: -len(FILE_SUFFIX)]
    if s.lower().startswith(FILE_PREFIX):
        s = s[len(FILE_PREFIX):]
    return s


def _read_set(path: str, filename: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict):
        tools = data.get("tools", [])
        name = str(data.get("name") or (FILE_PREFIX + filename[len(FILE_PREFIX):-len(FILE_SUFFIX)]))
        description = str(data.get("description") or "")
    elif isinstance(data, list):
        tools, name, description = data, filename[: -len(FILE_SUFFIX)], ""
    else:
        return None
    if not isinstance(tools, list):
        return None
    clean = [str(t).strip() for t in tools if isinstance(t, str) and str(t).strip()]
    return {"filename": filename, "name": name, "description": description,
            "tools": clean, "count": len(clean)}


def _list_sets() -> List[dict]:
    entries: List[dict] = []
    try:
        names = sorted(os.listdir(CONFIG_DIR))
    except OSError:
        names = []
    for filename in names:
        if not _FILE_RE.match(filename):
            continue
        entry = _read_set(os.path.join(CONFIG_DIR, filename), filename)
        if entry is not None:
            entries.append(entry)
    return entries


def _set_path(filename: str) -> str:
    if not _FILE_RE.match(filename or ""):
        raise HTTPException(status_code=404, detail=f"allowed-tools set '{filename}' not found")
    path = os.path.join(CONFIG_DIR, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail=f"allowed-tools set '{filename}' not found")
    return path


@router.get("")
def list_allowed_tools():
    entries = _list_sets()
    available = _available()
    return {
        "ok": True,
        "dir": CONFIG_DIR,
        "entries": entries,
        "templates": _templates(available),
        "available": available,
        "available_count": len(available),
    }


@router.post("")
def create_allowed_tools(body: AllowedToolsCreate):
    slug = _slug(body.name)
    if not _SLUG_RE.match(slug):
        raise HTTPException(status_code=400,
                            detail="name must be 1-48 chars: letters, digits, _ . - (an "
                                   "'allowed_tools_' prefix and .json suffix are added automatically)")
    filename = FILE_PREFIX + slug + FILE_SUFFIX
    if os.path.exists(os.path.join(CONFIG_DIR, filename)):
        raise HTTPException(status_code=409, detail=f"allowed-tools set '{filename}' already exists")
    tools = _clean_tools(body.tools)
    data = {"name": FILE_PREFIX + slug,
            "description": (body.description or "").strip(),
            "tools": tools}
    os.makedirs(CONFIG_DIR, exist_ok=True)
    write_json(os.path.join(CONFIG_DIR, filename), data)
    return {"ok": True, "filename": filename,
            "entry": {"filename": filename, "name": data["name"],
                      "description": data["description"], "tools": tools,
                      "count": len(tools)}}


@router.put("/{filename}")
def update_allowed_tools(filename: str, body: AllowedToolsSetIn):
    path = _set_path(filename)
    current = _read_set(path, filename)
    if current is None:
        raise HTTPException(status_code=400, detail=f"'{filename}' is not a readable allowed-tools set")
    tools = _clean_tools(body.tools)
    data = {"name": current["name"],
            "description": (body.description or "").strip(),
            "tools": tools}
    write_json(path, data)
    return {"ok": True, "filename": filename,
            "entry": {"filename": filename, "name": data["name"],
                      "description": data["description"], "tools": tools,
                      "count": len(tools)}}


@router.delete("/{filename}")
def delete_allowed_tools(filename: str):
    path = _set_path(filename)
    try:
        os.remove(path)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"could not delete {filename}: {e}") from e
    return {"ok": True, "removed": filename}
