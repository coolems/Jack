"""API keys CRUD - config/.api_keys.json (the SERVER auth credential list).

Each entry: {key, email, role, date_acquired, is_active, max_connections, last_used}.
The role must exist in profiles.json (auth resolves the profile by it).
"""

import secrets

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.server_ui.store import API_KEYS_FILE, load_api_keys, write_json, PROFILES_FILE, read_json

router = APIRouter(prefix="/api/api-keys", tags=["api-keys"])

_KEY_HEX_BYTES = 32  # secrets.token_hex(32) == 64 hex chars, same as the init wizard


class ApiKeyIn(BaseModel):
    key: str = ""
    email: str = ""
    role: str = "user"
    is_active: bool = True
    max_connections: int = 1


def _role_names() -> list:
    profiles = read_json(PROFILES_FILE, {})
    return list(profiles.keys()) if isinstance(profiles, dict) else []


def _validate_role(role: str) -> str:
    role = (role or "").strip()
    if not role:
        raise HTTPException(status_code=400, detail="role is required")
    names = _role_names()
    if names and role not in names:
        raise HTTPException(status_code=400,
                            detail=f"unknown role '{role}' - profiles: {', '.join(names)}")
    return role


def _validate_connections(value: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="max_connections must be an integer")
    if n < 1 or n > 1000:
        raise HTTPException(status_code=400, detail="max_connections must be between 1 and 1000")
    return n


@router.get("")
def list_api_keys():
    entries = load_api_keys()
    return {"ok": True, "path": API_KEYS_FILE, "entries": entries,
            "roles": _role_names()}


@router.post("")
def add_api_key(body: ApiKeyIn):
    entries = load_api_keys()
    key = (body.key or "").strip() or secrets.token_hex(_KEY_HEX_BYTES)
    if any(isinstance(e, dict) and e.get("key") == key for e in entries):
        raise HTTPException(status_code=400, detail="an entry with this key already exists")
    entry = {
        "key": key,
        "email": (body.email or "").strip(),
        "role": _validate_role(body.role),
        "date_acquired": None,
        "is_active": bool(body.is_active),
        "max_connections": _validate_connections(body.max_connections),
        "last_used": None,
    }
    entries.append(entry)
    write_json(API_KEYS_FILE, entries)
    return {"ok": True, "index": len(entries) - 1, "entry": entry}


@router.put("/{index}")
def update_api_key(index: int, body: ApiKeyIn):
    entries = load_api_keys()
    if index < 0 or index >= len(entries) or not isinstance(entries[index], dict):
        raise HTTPException(status_code=404, detail="no API key entry at this index")
    entry = dict(entries[index])
    new_key = (body.key or "").strip() or entry.get("key") or secrets.token_hex(_KEY_HEX_BYTES)
    if new_key != entry.get("key") and any(
        isinstance(e, dict) and e.get("key") == new_key for i, e in enumerate(entries) if i != index
    ):
        raise HTTPException(status_code=400, detail="another entry already uses this key")
    entry["key"] = new_key
    entry["email"] = (body.email or "").strip()
    entry["role"] = _validate_role(body.role)
    entry["is_active"] = bool(body.is_active)
    entry["max_connections"] = _validate_connections(body.max_connections)
    entries[index] = entry
    write_json(API_KEYS_FILE, entries)
    return {"ok": True, "index": index, "entry": entry}


@router.delete("/{index}")
def delete_api_key(index: int):
    entries = load_api_keys()
    if index < 0 or index >= len(entries):
        raise HTTPException(status_code=404, detail="no API key entry at this index")
    removed = entries.pop(index)
    write_json(API_KEYS_FILE, entries)
    return {"ok": True, "removed": removed, "entries": entries}


@router.post("/generate")
def generate_key():
    """A fresh random key for the Add form (not saved until the form is submitted)."""
    return {"ok": True, "key": secrets.token_hex(_KEY_HEX_BYTES)}
