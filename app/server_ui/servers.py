"""Server lists CRUD + health probe.

Files (config/):
    local_servers.json     [{name, host, port, description?, api_key?, concurrency?, ctx_per_slot?}]
    deepseek_servers.json  [{name, base_url, api_key?, concurrency?, ...}]
    openai_servers.json    [{name, base_url, api_key?, concurrency?, ...}]

local_servers is ONE list for every local endpoint (llama / strata / basalt / anything).
"description" is free text the user types for his own reference - the loaders ignore it.
Entries are returned raw (the UI shows the file as-is, including invalid rows the user
can fix). Save validates the fields the config loader requires.
"""

from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.server_ui.store import SERVER_FILES, SERVER_KINDS, read_json, write_json

router = APIRouter(prefix="/api/servers", tags=["servers"])

LOCAL = "local_servers"


class ServerIn(BaseModel):
    name: str = ""
    host: str = ""
    port: Optional[int] = None
    concurrency: Optional[int] = None
    ctx_per_slot: Optional[int] = None
    api_key: str = ""
    base_url: str = ""
    description: str = ""


def _load(kind: str) -> list:
    if kind not in SERVER_FILES:
        raise HTTPException(status_code=404, detail=f"unknown server kind '{kind}'")
    data = read_json(SERVER_FILES[kind], [])
    return data if isinstance(data, list) else []


def _clean(kind: str, body: ServerIn) -> dict:
    """Validated entry dict for *kind* (only the fields that kind's loader reads)."""
    if kind == LOCAL:
        host = (body.host or "").strip()
        if not host:
            raise HTTPException(status_code=400, detail="host is required")
        port = body.port
        if port is None or isinstance(port, bool) or not (1 <= int(port) <= 65535):
            raise HTTPException(status_code=400, detail="port must be an integer 1-65535")
        entry = {"name": (body.name or "").strip() or f"{host}:{int(port)}",
                 "host": host, "port": int(port),
                 "description": (body.description or "").strip()}
        key = (body.api_key or "").strip()
        if key:
            entry["api_key"] = key
    else:
        base = (body.base_url or "").strip().rstrip("/")
        parsed = urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise HTTPException(status_code=400,
                                detail="base_url must be an http(s) URL (e.g. https://api.deepseek.com)")
        entry = {"name": (body.name or "").strip() or parsed.hostname,
                 "base_url": base, "api_key": (body.api_key or "").strip()}

    if body.concurrency is not None:
        if isinstance(body.concurrency, bool) or int(body.concurrency) < 1:
            raise HTTPException(status_code=400, detail="concurrency must be an integer >= 1")
        entry["concurrency"] = int(body.concurrency)
    if body.ctx_per_slot is not None:
        if isinstance(body.ctx_per_slot, bool) or int(body.ctx_per_slot) < 1:
            raise HTTPException(status_code=400, detail="ctx_per_slot must be an integer >= 1")
        entry["ctx_per_slot"] = int(body.ctx_per_slot)
    return entry


@router.get("/{kind}")
def list_servers(kind: str):
    entries = _load(kind)
    return {"ok": True, "kind": kind, "path": SERVER_FILES[kind], "entries": entries}


@router.post("/{kind}")
def add_server(kind: str, body: ServerIn):
    entries = _load(kind)
    entry = _clean(kind, body)
    entries.append(entry)
    write_json(SERVER_FILES[kind], entries)
    return {"ok": True, "index": len(entries) - 1, "entry": entry}


@router.put("/{kind}/{index}")
def update_server(kind: str, index: int, body: ServerIn):
    entries = _load(kind)
    if index < 0 or index >= len(entries):
        raise HTTPException(status_code=404, detail="no server entry at this index")
    entry = _clean(kind, body)
    # keep unknown extra keys the hand-edited row may carry (thinking, ...)
    if isinstance(entries[index], dict):
        merged = dict(entries[index])
        merged.update(entry)
        if kind == LOCAL and not entry.get("api_key"):
            merged.pop("api_key", None)
        entry = merged
    entries[index] = entry
    write_json(SERVER_FILES[kind], entries)
    return {"ok": True, "index": index, "entry": entry}


@router.delete("/{kind}/{index}")
def delete_server(kind: str, index: int):
    entries = _load(kind)
    if index < 0 or index >= len(entries):
        raise HTTPException(status_code=404, detail="no server entry at this index")
    removed = entries.pop(index)
    write_json(SERVER_FILES[kind], entries)
    return {"ok": True, "removed": removed, "entries": entries}


def _probe_sync(kind: str, body: ServerIn, timeout: float = 5.0) -> dict:
    """Short HTTP health probe for one entry. Never raises."""
    import httpx

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            if kind == LOCAL:
                base = f"http://{(body.host or '').strip()}:{int(body.port or 0)}"
                headers = {"Authorization": f"Bearer {body.api_key}"} if (body.api_key or "").strip() else {}
                r = client.get(f"{base}/health", headers=headers)
                if r.status_code != 200:
                    return {"ok": False, "status": r.status_code,
                            "detail": f"/health answered HTTP {r.status_code}"}
                out = {"ok": True, "status": 200, "detail": "healthy", "model": "", "slots": None}
                try:
                    p = client.get(f"{base}/props", headers=headers)
                    if p.status_code == 200:
                        data = p.json() or {}
                        out["model"] = str(data.get("model_path") or data.get("model_alias") or "")
                        out["slots"] = data.get("total_slots")
                except Exception:
                    pass
                return out

            base = (body.base_url or "").strip().rstrip("/")
            headers = {"Authorization": f"Bearer {body.api_key}"} if (body.api_key or "").strip() else {}
            r = client.get(f"{base}/models", headers=headers)
            if r.status_code != 200:
                return {"ok": False, "status": r.status_code,
                        "detail": f"/models answered HTTP {r.status_code}"}
            try:
                items = (r.json() or {}).get("data", [])
                names = [str(m.get("id")) for m in items if isinstance(m, dict)]
            except Exception:
                names = []
            return {"ok": True, "status": 200,
                    "detail": f"{len(names)} model(s) available" + (": " + ", ".join(names[:8]) if names else ""),
                    "model": ", ".join(names[:8]), "slots": None}
    except Exception as e:
        return {"ok": False, "status": None, "detail": f"{type(e).__name__}: {e}"}


@router.post("/{kind}/probe")
def probe_server(kind: str, body: ServerIn):
    if kind not in SERVER_KINDS:
        raise HTTPException(status_code=404, detail=f"unknown server kind '{kind}'")
    return {"ok": True, "probe": _probe_sync(kind, body)}


@router.get("/local_servers/health")
def local_servers_health():
    """Health of every LOCAL server right now (parallel, 2 s timeout each).

    Results are index-aligned with GET /api/servers/local_servers entries; hosted
    kinds (deepseek/openai) are never contacted here.
    """
    from concurrent.futures import ThreadPoolExecutor

    entries = _load(LOCAL)

    def one(e) -> dict:
        if not isinstance(e, dict):
            return {"ok": False, "detail": "invalid entry"}
        host = str(e.get("host") or "").strip()
        try:
            port = int(e.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        if not host or not port:
            return {"ok": False, "detail": "host/port missing"}
        return _probe_sync(LOCAL, ServerIn(host=host, port=port,
                                           api_key=str(e.get("api_key") or "")), timeout=2.0)

    results = []
    if entries:
        with ThreadPoolExecutor(max_workers=min(8, len(entries))) as pool:
            results = list(pool.map(one, entries))
    return {"ok": True, "results": results}
