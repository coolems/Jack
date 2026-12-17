"""Providers tab backend - SERVER_BACKEND switch, web relay settings, fleet health, relay start/stop.

Endpoints:
    GET  /api/providers            backend + options + relay snapshot + fleet
    POST /api/providers/backend    {"backend": "local|deepseek|openai|dynamic"}
    GET  /api/providers/dir        active providers folder + the raw provider_dir.json value
    POST /api/providers/dir        {"path": "..."}  providers directory -> config/provider_dir.json
    GET  /api/web-relay            web relay (dial-out) settings + deploy guide
    POST /api/web-relay            {"address": "host:port"|"", "verify_ssl": bool, "cert_pin": ""}
    POST /api/runtime/start        start provider + relay (ServerRuntime.start)
    POST /api/runtime/restart      stop them and start again (ServerRuntime.restart)
    POST /api/runtime/stop         stop them (ServerRuntime.stop)
"""

import os
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.paths import PROVIDERS_DIR_FILE, read_providers_dir_setting
from app.server_ui.store import CONFIG_PY_FILE, write_json

#: Canonical SERVER_BACKEND values. local = all local endpoints (llama + strata) as one fleet,
#: deepseek / openai = one hosted API, dynamic = local + deepseek + openai together.
BACKENDS = ("local", "deepseek", "openai", "dynamic")
#: Older config values still accepted on input and mapped to their canonical name.
LEGACY_BACKENDS = {"llama": "local", "strata": "local"}

WEB_RELAY_GUIDE = [
    "1. Put the web relay code on your PUBLIC web server - web_server_relay/index.php is the "
    "relay the internet clients connect to (it is not shipped inside the SERVER folder).",
    "2. At the top of index.php set ALLOWED_BRAIN_IPS (this machine's egress IP) and BRAIN_KEY "
    "(the admin API key from the Clients API Keys tab), then serve it over HTTPS.",
    "3. Enter the relay address (host:port) below and save. Leave it empty for DIRECT mode - "
    "the SERVER then listens itself on its own TLS WebSocket port.",
    "4. The SERVER dials OUT to the relay as the 'brain' and opens no local port; restart the "
    "relay (Stop relay -> Start relay) after saving to apply the new mode.",
]


class BackendIn(BaseModel):
    backend: str = ""


class ProvidersDirIn(BaseModel):
    path: str = ""


class WebRelayIn(BaseModel):
    address: str = ""
    verify_ssl: bool = True
    cert_pin: str = ""


def _write_providers_dir_file(value: str) -> None:
    """Write config/provider_dir.json (the single source of truth for the providers folder)."""
    try:
        write_json(PROVIDERS_DIR_FILE, {"providers_dir": value})
    except OSError as e:
        raise HTTPException(status_code=500,
                            detail=f"cannot write {PROVIDERS_DIR_FILE}: {e}") from e


def _patch_config_py_backend(name: str) -> None:
    """Rewrite SERVER_BACKEND in config/config.py so the choice survives a restart."""
    with open(CONFIG_PY_FILE, "r", encoding="utf-8") as f:
        src = f.read()
    new_src, n = re.subn(r'^(SERVER_BACKEND:\s*str\s*=\s*)"[^"]*"', rf'\g<1>"{name}"',
                         src, count=1, flags=re.M)
    if n == 0:
        raise HTTPException(status_code=500, detail="SERVER_BACKEND not found in config/config.py")
    if new_src != src:
        with open(CONFIG_PY_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_src)


def _patch_config_py_web_relay(address: str, verify_ssl: bool, cert_pin: str) -> None:
    """Rewrite USE_WEB_SERVER / WEB_RELAY_VERIFY_SSL_CERTS / WEB_RELAY_CERT_PIN_FINGERPRINT."""
    with open(CONFIG_PY_FILE, "r", encoding="utf-8") as f:
        src = f.read()
    if address:
        value = '"' + address.replace("\\", "\\\\").replace('"', '\\"') + '"'
    else:
        value = "None"
    new_src, n = re.subn(r'^(USE_WEB_SERVER:\s*Optional\[str\]\s*=\s*)(?:None|"[^"]*")',
                         lambda m: m.group(1) + value, src, count=1, flags=re.M)
    if n == 0:
        raise HTTPException(status_code=500, detail="USE_WEB_SERVER not found in config/config.py")
    new_src, n = re.subn(r'^(WEB_RELAY_VERIFY_SSL_CERTS:\s*bool\s*=\s*)(?:True|False)',
                         lambda m: m.group(1) + ("True" if verify_ssl else "False"),
                         new_src, count=1, flags=re.M)
    if n == 0:
        raise HTTPException(status_code=500,
                            detail="WEB_RELAY_VERIFY_SSL_CERTS not found in config/config.py")
    pin_literal = cert_pin.replace("\\", "\\\\").replace('"', '\\"')
    new_src, n = re.subn(r'^(WEB_RELAY_CERT_PIN_FINGERPRINT:\s*str\s*=\s*)"[^"]*"',
                         lambda m: m.group(1) + f'"{pin_literal}"', new_src, count=1, flags=re.M)
    if n == 0:
        raise HTTPException(status_code=500,
                            detail="WEB_RELAY_CERT_PIN_FINGERPRINT not found in config/config.py")
    if new_src != src:
        with open(CONFIG_PY_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_src)


def _set_runtime_attr(name: str, value) -> None:
    """Update a config value on the package re-export AND config.config itself."""
    try:
        import config as cfg
        setattr(cfg, name, value)
    except Exception:  # noqa: BLE001 - runtime refresh is best-effort
        pass
    try:
        from config import config as _mod
        setattr(_mod, name, value)
    except Exception:  # noqa: BLE001
        pass


def _validate_relay_address(raw: str) -> str:
    address = (raw or "").strip()
    if not address:
        return ""
    if "://" in address or any(ch.isspace() for ch in address):
        raise HTTPException(status_code=400,
                            detail="relay address must be host or host:port (no scheme, no spaces)")
    if ":" in address:
        host, port_s = address.rsplit(":", 1)
        if not host or not port_s.isdigit() or not (1 <= int(port_s) <= 65535):
            raise HTTPException(status_code=400, detail=f"bad port in relay address '{address}'")
    return address


def _web_relay_payload() -> dict:
    import config as cfg
    address = getattr(cfg, "USE_WEB_SERVER", None) or ""
    from app.paths import SERVER_ROOT
    return {
        "ok": True,
        "address": address,
        "verify_ssl": bool(getattr(cfg, "WEB_RELAY_VERIFY_SSL_CERTS", False)),
        "cert_pin": str(getattr(cfg, "WEB_RELAY_CERT_PIN_FINGERPRINT", "") or ""),
        "default_port": getattr(cfg, "WEB_RELAY_DEFAULT_PORT", 8443),
        "direct_host": getattr(cfg, "COOLEMS_SERVER_HOST", "0.0.0.0"),
        "direct_port": getattr(cfg, "COOLEMS_DIRECT_WS_PORT", 8080),
        "active_mode": "web_relay" if address else "direct",
        "guide": list(WEB_RELAY_GUIDE),
        "relay_code_dir": os.path.join(SERVER_ROOT, "web_server_relay"),
        "config_path": CONFIG_PY_FILE,
    }


def _fleet_snapshot() -> list:
    """Healthy/unhealthy view of the fleet registry (empty when the relay never started)."""
    try:
        from app.providers.llama.backend_registry import get_registry
        reg = get_registry()
        if reg is None:
            return []
        out = []
        for b in list(reg.backends.values()):
            out.append({
                "kind": getattr(b, "kind", ""),
                "url": getattr(b, "api_url", ""),
                "local": bool(getattr(b, "local", False)),
                "healthy": getattr(b, "healthy", None),
                "model": getattr(b, "model_label", "") or getattr(b, "model_key", ""),
                "slots": getattr(b, "total_slots", None),
                "ctx_per_slot": getattr(b, "ctx_per_slot", None),
                "busy": getattr(b, "busy", 0),
                "spawned_by_us": bool(getattr(b, "spawned_by_us", False)),
                "last_error": getattr(b, "last_error", ""),
            })
        out.sort(key=lambda x: (x["kind"], x["url"], x["model"]))
        return out
    except Exception:  # noqa: BLE001 - fleet view must never break the endpoint
        return []


def create_providers_router(runtime) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["providers"])

    @router.get("/providers")
    def get_providers():
        import config as cfg
        backend = cfg.normalize_server_backend(getattr(cfg, "SERVER_BACKEND", "local"))
        return {
            "ok": True,
            "backend": backend,
            "options": list(BACKENDS),
            "relay": runtime.snapshot(),
            "fleet": _fleet_snapshot(),
            "config_path": CONFIG_PY_FILE,
            "providers_dir": _providers_dir(),
            "dir_value": read_providers_dir_setting(),
        }

    @router.post("/providers/backend")
    def set_backend(body: BackendIn):
        name = (body.backend or "").strip().lower()
        name = LEGACY_BACKENDS.get(name, name)
        if name not in BACKENDS:
            raise HTTPException(status_code=400,
                                detail=f"unknown backend '{name}' - options: {', '.join(BACKENDS)}")
        import config as cfg
        cfg.set_server_backend(name)
        _patch_config_py_backend(name)
        return {"ok": True, "backend": name, "restart_required": runtime.active}

    @router.get("/providers/dir")
    def get_providers_dir_endpoint():
        """Providers folder shown/edited in the Setup tab (stored in config/provider_dir.json)."""
        return {
            "ok": True,
            "providers_dir": _providers_dir(),
            "dir_value": read_providers_dir_setting(),
            "config_path": PROVIDERS_DIR_FILE,
        }

    @router.post("/providers/dir")
    def set_providers_dir_endpoint(body: ProvidersDirIn):
        """Point the server at another providers folder ("" restores the default)."""
        from app.paths import SERVER_ROOT as _srv_root
        raw = (body.path or "").strip()
        default_dir = os.path.join(_srv_root, "providers")
        if raw:
            folder = os.path.abspath(os.path.expanduser(raw))
            if not os.path.isabs(os.path.expanduser(raw)):
                folder = os.path.abspath(os.path.join(_srv_root, raw))
            # the field is pre-filled with the folder in use - saving the default folder keeps
            # provider_dir.json empty (= default) instead of pinning the absolute path
            if os.path.normcase(os.path.normpath(folder)) == os.path.normcase(os.path.normpath(default_dir)):
                folder = ""
        else:
            folder = ""                      # default: <SERVER root>/providers
        target = folder or default_dir
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            raise HTTPException(status_code=400, detail=f"cannot create {target}: {e}") from e
        _write_providers_dir_file(folder)
        return {"ok": True, "providers_dir": target, "dir_value": folder,
                "config_path": PROVIDERS_DIR_FILE}

    @router.get("/web-relay")
    def get_web_relay():
        """Web relay (dial-out) settings + the deploy guide shown in the Providers tab."""
        return _web_relay_payload()

    @router.post("/web-relay")
    def set_web_relay(body: WebRelayIn):
        """Save USE_WEB_SERVER + TLS trust for the brain->relay link ("" address = direct mode)."""
        address = _validate_relay_address(body.address)
        pin = (body.cert_pin or "").strip()
        verify = bool(body.verify_ssl)
        if address and not verify and not pin:
            raise HTTPException(status_code=400,
                                detail="web relay needs TLS trust: enable verify_ssl (Let's Encrypt "
                                       "relay) or set a cert pin - connections are refused otherwise")
        _patch_config_py_web_relay(address, verify, pin)
        _set_runtime_attr("USE_WEB_SERVER", address or None)
        _set_runtime_attr("WEB_RELAY_VERIFY_SSL_CERTS", verify)
        _set_runtime_attr("WEB_RELAY_CERT_PIN_FINGERPRINT", pin)
        payload = _web_relay_payload()
        payload["restart_required"] = bool(runtime.active)
        return payload

    @router.post("/runtime/start")
    async def runtime_start():
        return await runtime.start()

    @router.post("/runtime/stop")
    async def runtime_stop():
        return await runtime.stop()

    @router.post("/runtime/restart")
    async def runtime_restart():
        """Reboot the provider + WS server - use when the current one looks stuck."""
        return await runtime.restart()

    @router.get("/runtime")
    def runtime_status():
        return {"ok": True, "relay": runtime.snapshot()}

    return router


def _providers_dir() -> str:
    try:
        from app.paths import get_providers_dir
        return get_providers_dir()
    except Exception:  # noqa: BLE001
        return os.path.join(os.path.dirname(CONFIG_PY_FILE), "..", "providers")
