"""Role profiles CRUD - config/profiles.json.

A profile is keyed by role name and carries the permission fields the auth gateway
reads: description, allowed_models (null = all), max_parallel_slots, ocr_model,
allowed_tools, python_exec_blocked_libs, max_rate_limit, max_connections,
show_provider_balance.
"""

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional, Union

from app.server_ui.store import PROFILES_FILE, read_json, write_json

router = APIRouter(prefix="/api/profiles", tags=["profiles"])

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class ProfileIn(BaseModel):
    description: str = ""
    allowed_models: Optional[List[str]] = None      # null = all models
    max_parallel_slots: int = Field(default=1, ge=1, le=1024)
    ocr_model: Optional[str] = ""
    allowed_tools: Union[str, List[str]] = ""        # set file name (or legacy list)
    python_exec_blocked_libs: str = ""
    max_rate_limit: int = Field(default=30, ge=0, le=100000)
    max_connections: int = Field(default=1, ge=1, le=1000)
    show_provider_balance: bool = False


class ProfileCreate(ProfileIn):
    name: str = ""


def _load() -> dict:
    data = read_json(PROFILES_FILE, {})
    if not isinstance(data, dict):
        raise HTTPException(status_code=500, detail="config/profiles.json is not a JSON object")
    return data


def _clean_models(values) -> Optional[List[str]]:
    if values is None:
        return None
    out = []
    for v in values:
        s = str(v).strip()
        if s and s not in out:
            out.append(s)
    return out


def _clean_tools(values) -> List[str]:
    out = []
    for v in (values or []):
        s = str(v).strip()
        if s and s not in out:
            out.append(s)
    return out


def _tools_field(value) -> Union[str, List[str]]:
    """Profile allowed_tools: an allowed-tools SET FILE name (or a legacy name list)."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return _clean_tools(value)
    return ""


def _to_profile(body: ProfileIn) -> dict:
    return {
        "description": (body.description or "").strip(),
        "allowed_models": _clean_models(body.allowed_models),
        "max_parallel_slots": int(body.max_parallel_slots),
        "ocr_model": (body.ocr_model or "").strip() or None,
        "allowed_tools": _tools_field(body.allowed_tools),
        "python_exec_blocked_libs": (body.python_exec_blocked_libs or "").strip(),
        "max_rate_limit": int(body.max_rate_limit),
        "max_connections": int(body.max_connections),
        "show_provider_balance": bool(body.show_provider_balance),
    }


@router.get("")
def list_profiles():
    profiles = _load()
    entries = []
    for name, prof in profiles.items():
        if isinstance(prof, dict):
            entries.append({"name": name, **prof})
    entries.sort(key=lambda e: e["name"])
    return {"ok": True, "path": PROFILES_FILE, "entries": entries}


@router.post("")
def create_profile(body: ProfileCreate):
    name = (body.name or "").strip()
    if not _NAME_RE.match(name):
        raise HTTPException(status_code=400,
                            detail="name must be 1-64 chars: letters, digits, _ . -")
    profiles = _load()
    if name in profiles:
        raise HTTPException(status_code=400, detail=f"profile '{name}' already exists")
    profiles[name] = _to_profile(body)
    write_json(PROFILES_FILE, profiles)
    return {"ok": True, "name": name, "profile": profiles[name]}


@router.put("/{name}")
def update_profile(name: str, body: ProfileIn):
    profiles = _load()
    if name not in profiles:
        raise HTTPException(status_code=404, detail=f"profile '{name}' not found")
    profiles[name] = _to_profile(body)
    write_json(PROFILES_FILE, profiles)
    return {"ok": True, "name": name, "profile": profiles[name]}


@router.delete("/{name}")
def delete_profile(name: str):
    profiles = _load()
    if name not in profiles:
        raise HTTPException(status_code=404, detail=f"profile '{name}' not found")
    removed = profiles.pop(name)
    write_json(PROFILES_FILE, profiles)
    return {"ok": True, "removed": name, "profile": removed}
