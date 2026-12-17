"""Auto start providers tab backend - supervisor state + per-provider auto_start toggle.

    GET  /api/provider-autostart          every provider config + live supervisor state
    POST /api/provider-autostart/{name}   {"auto_start": bool} -> provider.json + kick

Only LOCAL providers (loopback host + launcher) are supervised - a remote/hosted provider
with auto_start is reported as "not local" and the supervisor just logs an error.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.server_ui import provider_configs as pc
from app.server_ui.provider_supervisor import (
    MAX_DELAY, get_supervisor, is_local_provider, restart_delay,
)

router = APIRouter(prefix="/api/provider-autostart", tags=["provider-autostart"])


class AutoStartIn(BaseModel):
    auto_start: bool = False


def _entries() -> list[dict]:
    snap = get_supervisor().snapshot()
    out = []
    for name, cfg in pc.iter_provider_configs():
        st = snap.get(name) or {}
        auto = bool(cfg.get("auto_start"))
        out.append({
            "name": name,
            "type": cfg.get("type", ""),
            "description": cfg.get("description", ""),
            "auto_start": auto,
            "enabled": bool(cfg.get("enabled", True)),
            "local": is_local_provider(cfg),
            "state": st.get("state") or ("off" if not auto else "pending"),
            "pid": st.get("pid"),
            "attempts": st.get("attempts", 0),
            "restarts": st.get("restarts", 0),
            "next_restart_at": st.get("next_restart_at"),
            "restart_in": st.get("restart_in"),
            "last_exit": st.get("last_exit"),
            "last_output": st.get("last_output", ""),
            "error": st.get("error", ""),
            "log": pc.provider_log_path(name),
        })
    return out


@router.get("")
def list_autostart():
    return {
        "ok": True,
        "supervisor_running": get_supervisor().running,
        "entries": _entries(),
        "delays": {"first": restart_delay(1), "second": restart_delay(2), "max": MAX_DELAY},
    }


@router.post("/{name}")
def set_autostart(name: str, body: AutoStartIn):
    if not any(n == name for n, _cfg in pc.iter_provider_configs()):
        raise HTTPException(status_code=404, detail=f"provider config '{name}' not found")
    try:
        cfg = pc.update_auto_start(name, bool(body.auto_start))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"cannot save provider.json: {e}") from e
    get_supervisor().kick()
    entry = next((e for e in _entries() if e["name"] == name), None)
    return {"ok": True, "name": name, "auto_start": cfg.get("auto_start"), "entry": entry}
