"""create_server_ui_app() - the FastAPI app behind the SERVER UI.

Serves the static UI (static/main_page + static/ui) and the /api/* routers for the
tabs (dashboard, setup wizard, API keys, profiles, servers, providers, logs).

The app runs in-process inside the desktop shell on Windows (shell/app_host.py) or
through uvicorn on Linux (desktop.py starts it on 127.0.0.1:8800).
"""

import logging
import os
import sys

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.paths import SERVER_ROOT
from app.server_ui import allowed_tools, api_keys, blocked_libs, logs, profiles, servers, setup
from app.server_ui.provider_autostart import router as provider_autostart_router
from app.server_ui.provider_configs import create_provider_configs_router
from app.server_ui.provider_supervisor import get_supervisor
from app.server_ui.providers import create_providers_router
from app.server_ui.runtime import ServerRuntime
from app.server_ui.store import SERVER_FILES, SERVER_KINDS, read_json

logger = logging.getLogger("COOLEMS.ServerUI")

STATIC_DIR = os.path.join(SERVER_ROOT, "static")
MAIN_PAGE_DIR = os.path.join(STATIC_DIR, "main_page")


def _tcp_open(host: str, port: int, timeout: float = 0.3) -> bool:
    import socket
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError, TypeError):
        return False


def _count_entries() -> dict:
    """Counts for the dashboard cards.

    counts["servers_running"] lists the servers that are live RIGHT NOW: a local entry
    whose host:port accepts a TCP connection, or a hosted entry (deepseek/openai) that
    has an api_key set (it is ready to be used).
    """
    keys = read_json(api_keys.API_KEYS_FILE, [])
    profs = read_json(profiles.PROFILES_FILE, {})
    counts = {
        "api_keys": len(keys) if isinstance(keys, list) else 0,
        "profiles": len(profs) if isinstance(profs, dict) else 0,
    }
    running = []
    local_probes = []          # (label, host, port)
    for kind in SERVER_KINDS:
        data = read_json(SERVER_FILES[kind], [])
        entries = data if isinstance(data, list) else []
        counts[f"servers_{kind}"] = len(entries)
        for e in entries:
            if not isinstance(e, dict):
                continue
            name = str(e.get("name") or "").strip()
            if kind == "local_servers":
                host = str(e.get("host") or "").strip()
                try:
                    port = int(e.get("port") or 0)
                except (TypeError, ValueError):
                    port = 0
                if host and port:
                    local_probes.append((name or f"{host}:{port}", host, port))
            elif str(e.get("api_key") or "").strip():
                running.append(name or str(e.get("base_url") or "").strip())
    if local_probes:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(local_probes))) as pool:
            flags = list(pool.map(lambda p: _tcp_open(p[1], p[2]), local_probes))
        running.extend(label for (label, _host, _port), ok in zip(local_probes, flags) if ok)
    counts["servers_running"] = running
    return counts


def create_server_ui_app(runtime: ServerRuntime | None = None) -> FastAPI:
    """Build the SERVER UI FastAPI app (routers + static + index page + lifespan)."""
    runtime = runtime or ServerRuntime()
    app = FastAPI(title="COOLEMS SERVER UI", version="1.0.0", docs_url="/api/docs")

    app.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")

    import jinja2 as _jinja2
    templates = Jinja2Templates(env=_jinja2.Environment(
        loader=_jinja2.FileSystemLoader(MAIN_PAGE_DIR),
        autoescape=False, keep_trailing_newline=True))

    @app.get("/")
    async def root(request: Request):
        return templates.TemplateResponse(request=request, name="index.html",
                                          context={}, media_type="text/html; charset=utf-8")

    app.include_router(api_keys.router)
    app.include_router(profiles.router)
    app.include_router(blocked_libs.router)
    app.include_router(allowed_tools.router)
    app.include_router(servers.router)
    app.include_router(logs.router)
    app.include_router(setup.router)
    app.include_router(create_providers_router(runtime))
    app.include_router(create_provider_configs_router())
    app.include_router(provider_autostart_router)

    @app.get("/api/status")
    def status():
        import config as cfg
        from app.logging_config import current_mode
        info = setup.needs_setup_info()
        checks = info.get("checks") or {}
        return {
            "ok": True,
            "server_root": SERVER_ROOT,
            "providers_dir": checks.get("providers_dir", ""),
            "platform": sys.platform,
            "ui_mode": os.environ.get("COOLEMS_SERVER_UI_MODE", "desktop"),
            "backend": cfg.normalize_server_backend(getattr(cfg, "SERVER_BACKEND", "local")),
            "protocol_version": getattr(cfg, "PROTOCOL_VERSION", 0),
            "log_mode": current_mode(),
            "setup": {k: info[k] for k in ("needs_setup", "reasons", "warnings")},
            "relay": runtime.snapshot(),
            "counts": _count_entries(),
        }

    @app.get("/api/ping")
    def ping():
        return {"ok": True}

    @app.on_event("startup")
    async def _startup():
        logger.info("SERVER UI app starting (root=%s)", SERVER_ROOT)
        try:
            setup.compute_startup_choice()      # best model for this machine, each SERVER start
            info = setup.needs_setup_info()
            if info["needs_setup"]:
                logger.info("[SETUP] first-run setup needed (%s) - relay NOT auto-started",
                            ", ".join(info["reasons"]))
            else:
                await runtime.start()
        except Exception as e:  # noqa: BLE001 - UI must stay up even if autostart fails
            logger.warning("[SERVER UI] autostart check failed: %s", e)
        try:
            # Auto start providers: watch every local provider config with auto_start
            get_supervisor().start()
        except Exception as e:  # noqa: BLE001 - supervision must never block the UI
            logger.warning("[SERVER UI] provider supervisor failed to start: %s", e)

    @app.on_event("shutdown")
    async def _shutdown():
        try:
            get_supervisor().stop()
        except Exception as e:  # noqa: BLE001 - shutdown must never raise
            logger.warning("[SERVER UI] provider supervisor stop failed: %s", e)
        await runtime.stop()

    return app
