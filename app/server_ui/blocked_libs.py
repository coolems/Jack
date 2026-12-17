"""python_exec blocked-libs sets CRUD - config/blocked_libs_*.json.

A set file is {"name": ..., "description": ..., "modules": [...]}; "modules" is what a
profile's python_exec_blocked_libs field points at (load_blocked_libs_file in
app/auth_gateway/profile_loader.py). An EMPTY "modules" list means NO restrictions at all
(admin clean set). A profile whose field is empty uses the tool's built-in default blocklist.

Shipped default sets (also exposed as create-templates):
  blocked_libs_admin.json         - admin: no restrictions
  blocked_libs_power_user.json    - power user: shell / network / native code / deserialization blocked
  blocked_libs_regular_user.json  - regular user: everything that can escape working_root blocked
"""

import json
import os
import re
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.server_ui.store import SERVER_CONFIG_DIR, write_json

router = APIRouter(prefix="/api/blocked-libs", tags=["blocked-libs"])

FILE_PREFIX = "blocked_libs_"
FILE_SUFFIX = ".json"
_FILE_RE = re.compile(r"^blocked_libs_[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\.json$")
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")
_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")

# Directory holding the set files (monkeypatched in tests).
CONFIG_DIR = SERVER_CONFIG_DIR

# Power user: filesystem + normal Python stay allowed; shell, network, native code and
# deserialization are blocked.
POWER_USER_MODULES = [
    "subprocess", "popen2", "commands", "pty",
    "socket", "http.client", "urllib.request", "httplib",
    "ctypes", "cffi",
    "pickle", "shelve", "marshal", "copyreg",
    "importlib", "runpy",
]

# Regular user: every module that can escape working_root, run shell commands, reach the
# network, load native code or deserialize arbitrary payloads.
REGULAR_USER_MODULES = [
    "os", "importlib", "shutil", "tempfile", "stat", "fileinput", "glob", "posixpath",
    "ntpath", "zipfile", "tarfile", "subprocess", "popen2", "commands", "pty", "socket",
    "http.client", "urllib.request", "httplib", "pickle", "shelve", "marshal", "copyreg",
    "ctypes", "cffi", "pathlib", "sqlite3", "mysql.connector", "psycopg2", "resource",
    "grp", "pwd", "fcntl", "termios", "sys", "builtins", "io", "codecs", "inspect",
    "runpy", "linecache", "pkgutil", "tokenize",
]

TEMPLATES = (
    {
        "key": "admin",
        "title": "Admin - no restrictions",
        "description": "ADMIN clean set: intentionally EMPTY. An empty 'modules' list disables ALL "
                       "python_exec restrictions for profiles that use this file.",
        "modules": [],
    },
    {
        "key": "power_user",
        "title": "Power user - shell / network / native code blocked",
        "description": "Power-user set: filesystem and normal Python stay allowed; subprocess, "
                       "network, native code loading, deserialization and dynamic imports are blocked.",
        "modules": list(POWER_USER_MODULES),
    },
    {
        "key": "regular_user",
        "title": "Regular user - strict",
        "description": "Standard python_exec constraint set: every module that can escape working_root, "
                       "run shell commands, reach the network, load native code or deserialize "
                       "arbitrary payloads.",
        "modules": list(REGULAR_USER_MODULES),
    },
)


class BlockedLibsSetIn(BaseModel):
    description: str = ""
    modules: List[str] = Field(default_factory=list)


class BlockedLibsCreate(BlockedLibsSetIn):
    name: str = ""


def _clean_modules(values) -> List[str]:
    out: List[str] = []
    for v in (values or []):
        s = str(v).strip()
        if not s:
            continue
        if not _MODULE_RE.match(s):
            raise HTTPException(status_code=400,
                                detail=f"invalid module name '{s}' (letters, digits, _ and . only)")
        if s not in out:
            out.append(s)
    return out


def _slug(name: str) -> str:
    """'blocked_libs_set.json' / 'set' / 'Set' -> the slug part of the filename."""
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
        modules = data.get("modules", [])
        name = str(data.get("name") or (FILE_PREFIX + filename[len(FILE_PREFIX):-len(FILE_SUFFIX)]))
        description = str(data.get("description") or "")
    elif isinstance(data, list):
        modules, name, description = data, filename[: -len(FILE_SUFFIX)], ""
    else:
        return None
    if not isinstance(modules, list):
        return None
    clean = [str(m).strip() for m in modules if isinstance(m, str) and str(m).strip()]
    return {"filename": filename, "name": name, "description": description,
            "modules": clean, "count": len(clean)}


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
        raise HTTPException(status_code=404, detail=f"blocked-libs set '{filename}' not found")
    path = os.path.join(CONFIG_DIR, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail=f"blocked-libs set '{filename}' not found")
    return path


@router.get("")
def list_blocked_libs():
    entries = _list_sets()
    return {
        "ok": True,
        "dir": CONFIG_DIR,
        "entries": entries,
        "templates": [dict(t) for t in TEMPLATES],
    }


@router.post("")
def create_blocked_libs(body: BlockedLibsCreate):
    slug = _slug(body.name)
    if not _SLUG_RE.match(slug):
        raise HTTPException(status_code=400,
                            detail="name must be 1-48 chars: letters, digits, _ . - (a "
                                   "'blocked_libs_' prefix and .json suffix are added automatically)")
    filename = FILE_PREFIX + slug + FILE_SUFFIX
    if os.path.exists(os.path.join(CONFIG_DIR, filename)):
        raise HTTPException(status_code=409, detail=f"blocked-libs set '{filename}' already exists")
    modules = _clean_modules(body.modules)
    data = {"name": FILE_PREFIX + slug,
            "description": (body.description or "").strip(),
            "modules": modules}
    os.makedirs(CONFIG_DIR, exist_ok=True)
    write_json(os.path.join(CONFIG_DIR, filename), data)
    return {"ok": True, "filename": filename,
            "entry": {"filename": filename, "name": data["name"],
                      "description": data["description"], "modules": modules,
                      "count": len(modules)}}


@router.put("/{filename}")
def update_blocked_libs(filename: str, body: BlockedLibsSetIn):
    path = _set_path(filename)
    current = _read_set(path, filename)
    if current is None:
        raise HTTPException(status_code=400, detail=f"'{filename}' is not a readable blocked-libs set")
    modules = _clean_modules(body.modules)
    data = {"name": current["name"],
            "description": (body.description or "").strip(),
            "modules": modules}
    write_json(path, data)
    return {"ok": True, "filename": filename,
            "entry": {"filename": filename, "name": data["name"],
                      "description": data["description"], "modules": modules,
                      "count": len(modules)}}


@router.delete("/{filename}")
def delete_blocked_libs(filename: str):
    path = _set_path(filename)
    try:
        os.remove(path)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"could not delete {filename}: {e}") from e
    return {"ok": True, "removed": filename}
