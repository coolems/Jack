"""COOLEMS API Endpoints - thin orchestrator assembling all route modules.

WebSocket chat is handled separately in the app/websocket package.

Route modules:
    conversations.py  /api/conversations/* (CRUD, messages, truncate, reset)
    files/            /api/upload, /api/tree, /api/download, /api/file-content, /api/open
    agent/            /api/models, /api/status, /api/agent/*, /api/stop/*, /api/my-permissions
    downloads.py      /api/setup/status?tool=... (live venv/pip/model setup progress)
    this module       GET /api/setup/boot (live boot status, public read-only)
"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncio
import logging

from app.asyncio_teardown import install_teardown_handler
from app.logging_config import lifecycle

logger = logging.getLogger("COOLEMS")

# Strong references for fire-and-forget handoff tasks: the event loop only keeps
# WEAK references to tasks, so an unreferenced task may be garbage collected
# mid-execution (same caveat ChatBus._spawn_background guards against).
_update_handoff_tasks: set = set()


# FIX (2026-08-17): anchor the log dir to this module's location (app/ -> <CLIENT>/logs)
# instead of CWD-relative "logs" -- a process started from another folder would otherwise
# create stray logs/ directories outside the project tree.
_LOGS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs"))

# FIX (2026-08-17): anchor the CLIENT root to this module location (app/ -> <CLIENT>) so UI files
# never resolve against CWD -- a process started from another folder would otherwise 404 on / and /static.
_CLIENT_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


# ===== Module-level cleanup functions =====
# (Moved here so they are visible to startup_event inside create_app())


async def _close_mcp(connect_task=None) -> None:
    """Close every MCP connection: stdio servers are child processes of THIS process.

    Must be awaited, not synchronous: closing a transport waits (bounded) for the child to
    exit. A server left running would outlive the CLIENT process. Never raises - shutdown
    must not fail because of an external server. *connect_task* is the background connect
    started at startup: it is cancelled first so it cannot open a connection after the
    close (the registry refuses to start anything once it is closed).
    """
    if connect_task is not None and not connect_task.done():
        connect_task.cancel()
        try:
            await asyncio.wait({connect_task}, timeout=5.0)
        except Exception as e:  # pragma: no cover - shutdown must never raise
            logger.debug(f"[MCP] connect task cancel failed (non-fatal): {e}")
    try:
        from app.mcp.registry import get_registry
        reg = get_registry()
        if reg is not None:
            await reg.close_all()
    except Exception as e:  # pragma: no cover - shutdown must never raise
        logger.debug(f"[MCP] close failed (non-fatal): {e}")



def create_app(db_path: str, provider, model_name: str, api_timeout: int,
               agent, tool_orchestrator, stop_events, server_port: int, use_https=False,
               deferred_boot=None):
    """Create and configure the FastAPI application with all endpoints.

        deferred_boot: an async callable that performs the
        provider/agent boot in the BACKGROUND on this app's event loop. Setup mode (no API key
        configured yet) passes it so the UI starts IMMEDIATELY instead of blocking for up to
        30 minutes behind a bootstrap that cannot authenticate without a key; every non-public
        /api/* stays locked by APIMiddleware until a key exists, and while the boot task is
        still running keyed requests get 503 "retry shortly" (see app.auth + keys.is_boot_pending).
        Normal boots pass None - behavior is exactly as before.
    """
    from fastapi import FastAPI, Request
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import JSONResponse
    from fastapi.templating import Jinja2Templates

    from app.auth import APIMiddleware
    from app.keys import get_api_keys

    from app.routers.conversations import create_conversations_router
    from app.routers.files import create_files_router
    from app.routers.security import create_security_router
    from app.routers.agent import create_agent_router
    from app.routers.downloads import create_downloads_router
    from app.routers.download_jobs import create_download_jobs_router
    from app.routers.console import create_console_router
    from app.routers.training import create_training_router
    from app.websocket import create_websocket_handler

    # ===== Initialize database manager (WAL mode, safe defaults) =====
    from app.db_manager import init_db_manager
    init_db_manager(db_path)

    # Windowless children (2026-12-16): idempotent (desktop.py already calls it on the
    # desktop shell); called here too so any other entry point (tests, headless host)
    # gets the same no-popup behaviour for every subprocess the CLIENT spawns.
    from app.console_windows import suppress_child_console_windows
    suppress_child_console_windows()

    # ===== (2026-09-08 multi-chat) ChatBus: per-chat background sessions =====
    # One channel per conversation; generation runs as a background task, so switching
    # chats in the browser never kills another chat's session. Created ONCE here and
    # shared by the WebSocket handler factory + (via stop_events) the /api/stop route.
    from app.chat_bus import ChatBus, set_chat_bus

    chat_bus = ChatBus(
        db_path=db_path,
        provider=provider,
        model_name=model_name,
        api_timeout=api_timeout,
        tool_orchestrator=tool_orchestrator,
        stop_events=stop_events,  # legacy dict stays the source of truth for /api/stop
    )
    set_chat_bus(chat_bus)

    app = FastAPI(title="COOLEMS API", version="5.0.0")

    # Create directories (anchored to <CLIENT>/logs -- never CWD/working_root)
    os.makedirs(_LOGS_DIR, exist_ok=True)

    # ===== CORS (SECURITY 2026-08-31) =====
    # The UI is served BY THIS SAME SERVER (/ and /static/), so normal page traffic is
    # same-origin and needs no CORS at all. This block only exists for the narrow case
    # where a separate local tool (e.g. an editor preview on another port) calls /api/*.
    #
    # Why NOT allow_origins=["*"] + allow_credentials=True:
    #   - Browsers REJECT wildcard + credentials, so it silently does nothing useful;
    #     worse, it advertises "any origin may call us with credentials" intent.
    #   - Auth here is header-based (X-API-Key / Authorization), never cookies, so
    #     allow_credentials must be False.
    #
    # Debugging: a request from a disallowed origin gets HTTP 400
    # "Disallowed CORS origin", and the effective allowed list is logged at startup.
    _scheme = "https" if use_https else "http"
    _cors_origins = [f"{_scheme}://localhost:{server_port}", f"{_scheme}://127.0.0.1:{server_port}"]
    for extra in os.environ.get("COOLEMS_CORS_ORIGINS", "").split(","):
        extra = extra.strip()
        if extra and extra not in _cors_origins:
            _cors_origins.append(extra)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,          # explicit list - no wildcards
        allow_credentials=False,              # header auth only; cookies are never used
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],   # exactly what routers use
        allow_headers=["X-API-Key", "X-User-Email", "Authorization", "Content-Type"],  # exactly what the UI sends
    )
    
    # ===== API Key Authentication Middleware =====
    # Protects all /api/*, /ws/* AND /files/* endpoints.
    # Only the UI shell is public: / and /static/. (SECURITY 2026-08-25: /files/
    # was removed from the public list - file content now requires authentication.)

    # FIX (2026-08-26): APIMiddleware was imported above but NEVER registered, so
    # every HTTP request reached the routers WITHOUT auth state -> the agent router fell
    # back to role 'unknown' ("Role 'unknown': N model(s) available") and /api/models
    # returned an unfiltered list. Registered AFTER CORS on purpose: Starlette runs
    # middleware in REVERSE registration order, so APIMiddleware becomes the OUTERMOST
    # layer (auth is evaluated before CORS handling), exactly as designed.

    app.add_middleware(APIMiddleware)

    # Static files
    app.mount("/static", StaticFiles(directory=os.path.join(_CLIENT_ROOT, "static"), check_dir=False), name="static")

    # Plain-browser clients (desktop.py headless HTTP mode on Linux/Pi/LAN): send
    # cache-control: no-cache for the page and its static files so an edited JS/CSS part is
    # always revalidated. The desktop shell already does this in shell/webview2_host.py; on
    # the HTTP path StaticFiles sends no cache header, so a browser kept an old copy under
    # the same ?v= URL (stale bridge-transport.js) and never re-requested it.
    @app.middleware("http")
    async def _ui_no_cache(request: Request, call_next):
        response = await call_next(request)
        _p = request.url.path
        if _p == "/" or _p.startswith("/static/"):
            response.headers["cache-control"] = "no-cache"
        return response

    
    # ===== Root =====
    # (2026-01-31 main-page split) index.html moved to static/main_page/, split into
    # numbered part files assembled by Jinja2 {% include %} in static/main_page/index.html.
    # Custom env: keep_trailing_newline=True (Starlette's default drops the final \n of
    # EVERY loaded template, including each included part) and autoescape=False (the parts
    # are static markup - the old FileResponse served them raw; escaping would corrupt
    # inline JS/HTML entities). No request context is needed; nothing is cached by
    # default, so an edit to any part shows up on the next page reload.
    import jinja2 as _jinja2
    _main_page_dir = os.path.join(_CLIENT_ROOT, "static", "main_page")
    _templates = Jinja2Templates(env=_jinja2.Environment(
        loader=_jinja2.FileSystemLoader(_main_page_dir),
        autoescape=False, keep_trailing_newline=True))

    @app.get("/")
    async def root(request: Request):
        # request MUST be the real Request: starlette's response dispatch does
        # context["request"].get("extensions", {}) - request=None renders fine but
        # raises AttributeError when the response is sent (500 on every page load).
        return _templates.TemplateResponse(request=request, name="index.html",
                                           context={}, media_type="text/html; charset=utf-8")

    # ===== LIVE BOOT STATUS (2026-10-07 setup-mode UI fix) =====
    # Public read-only route (APIMiddleware whitelists GET /api/setup/boot in EVERY mode):
    # while setup mode locks every other /api/* path, the Settings modal polls this to
    # show what boot is doing RIGHT NOW ("waiting for your API key" vs "connecting to
    # SERVER..." with attempt count + budget left). No credential material ever leaves.
    @app.get("/api/setup/boot")
    async def setup_boot_status():
        from app.keys import get_api_keys, is_setup_mode
        try:
            from app.providers.bootstrap import bootstrap_status as _bs
            boot = _bs()
        except Exception:  # pragma: no cover - status must never break the UI
            boot = {"phase": "idle", "attempts": 0, "last_error": "", "budget_sec": 0.0, "remaining_sec": 0.0}
        return {
            "setup_mode": is_setup_mode(),          # credential-level: True while no usable key source exists
            "has_key_source": len(get_api_keys()) > 0,  # what the auth middleware actually gates on
            **boot,
        }

    # ===== STARTUP =====
    # (2026-10-07 setup-mode UI fix): deferred-boot mode runs the provider/agent boot as a
    # background task on THIS loop; startup_event only starts it and skips every
    # provider/agent access while those are still None. Normal boots: unchanged behavior.
    _boot_state = {"task": None}
    #: The MCP connect runs as a background task for the same reason (see startup_event).
    _mcp_state = {"task": None}

    @app.on_event("startup")
    async def startup_event():
        install_teardown_handler()
        api_keys = get_api_keys()
        scheme = "https" if use_https else "http"
        # One line per fact the operator needs; the old block restated the same boot state
        # in 16 lines (banners, "STREAMING MODE ENABLED", three identical "per ROLE" notes).
        lifecycle(logger, "COOLEMS UI starting v5.0.0 - open %s://127.0.0.1:%s/ (bind %s:%s)",
                  scheme, server_port,
                  os.environ.get("COOLEMS_CLIENT_HOST", "127.0.0.1"), server_port)
        if provider is not None:
            lifecycle(logger, "Provider: %s at %s | model: %s | timeout: %ss | %d auth key source(s)",
                      provider.name, provider.api_url,
                      model_name or "<auto-selected after boot>", api_timeout, len(api_keys))
        else:
            lifecycle(logger, "Provider: starting in background (setup mode - live status on "
                              "GET /api/setup/boot) | model: %s | timeout: %ss",
                      model_name or "<auto-selected after boot>", api_timeout)
        logger.debug("CORS: allowed origins=%s (extend via COOLEMS_CORS_ORIGINS); credentials=off",
                     _cors_origins)

        if agent is not None:
            lifecycle(logger, "DNA loaded: AI name is %s.", agent.get_name())
        else:
            lifecycle(logger, "DNA: loading in background (setup mode - identity loads "
                              "locally after key auth)")


        # Start periodic stop_events cleanup task
        chat_bus.start_cleanup()
        logger.debug("ChatBus stale-session cleanup task started (runs every 10 minutes)")

        # ===== MCP external servers =====
        # Built from CLIENT/client_config/mcp_servers.json. Nothing is enabled by default, so this
        # is a no-op unless the user enabled a server. The registry is built HERE (cheap: one
        # JSON read) so the schema and Settings see it, but the CONNECT runs as a background
        # task: uvicorn serves the UI only AFTER startup_event returns (measured: a 6s
        # handshake delayed the first reachable request by 6.57s), so a slow or broken
        # external server must not hold the page. A failure never stops the UI - the MCP
        # tools report the registry state honestly - and an http endpoint the SSRF gate
        # refuses stays 'needs consent' until the human approves that exact URL.
        try:
            from app.mcp.registry import connect_all, wire_mcp
            _mcp_reg = wire_mcp(spill_dir=os.path.normpath(
                os.path.join(_CLIENT_ROOT, ".temp", "mcp")))
            if _mcp_reg is not None:
                async def _connect_mcp():
                    try:
                        state = await connect_all()
                        live = sorted(n for n, ok in state.items() if ok)
                        dead = sorted(n for n, ok in state.items() if not ok)
                        logger.info(f"[MCP] connected: {live or 'none'}"
                                    + (f"; failed: {dead}" if dead else ""))
                        if dead:
                            logger.warning("[MCP] failed server(s) contribute no tools - "
                                           "see Settings > MCP")
                    except asyncio.CancelledError:
                        logger.info("[MCP] connect cancelled (CLIENT shutting down)")
                        raise
                    except Exception as e:  # pragma: no cover - must never break the loop
                        logger.warning(f"[MCP] connect failed (tools report it honestly): {e}")

                _mcp_state["task"] = asyncio.create_task(_connect_mcp(), name="mcp-connect")
                logger.info(f"[MCP] {len(_mcp_reg.clients())} enabled server(s) - "
                            "connecting in the background")
        except Exception as e:  # pragma: no cover - MCP must never block the UI boot
            logger.warning(f"[MCP] startup wiring failed (MCP tools report it honestly): {e}")

        # ===== Voice addons (TTS + STT) =====
        # Built from CLIENT/client_config/addons.json. Nothing is enabled by default, so
        # this is a no-op unless the user enabled an addon in Settings > Addons. The
        # registry is built here (cheap: one JSON read); engine loading (model
        # download/load) runs in background tasks, so a slow first load never holds
        # the page. A failure never stops the UI - the addon endpoints report it.
        try:
            from app.addons.registry import wire_addons
            _addons_reg = wire_addons()
            if _addons_reg is not None:
                enabled = [e.name for e in _addons_reg.entries() if e.enabled]
                for e in _addons_reg.entries():
                    _addons_reg._load_task(e.name)
                lifecycle(logger, "[Addons] %d enabled addon(s) - loading in the background",
                          len(enabled))
        except Exception as e:  # pragma: no cover - addons must never block the UI boot
            logger.warning(f"[Addons] startup wiring failed (addon endpoints report it honestly): {e}")

        # Scratch retention: MCP payloads spill to .temp so a clipped result still has a
        # locator, but they must not accumulate forever. Bounded cleanup at startup only.
        try:
            from app.spill_archive import prune_spill_dir
            from client_config import MCP_SPILL_KEEP_FILES
            _mcp_spill = os.path.normpath(os.path.join(_CLIENT_ROOT, ".temp", "mcp"))
            prune_spill_dir(_mcp_spill, keep=MCP_SPILL_KEEP_FILES, suffix=".txt")
            prune_spill_dir(_mcp_spill, keep=MCP_SPILL_KEEP_FILES, suffix=".bin")
            # Blobs are saved with a mime-mapped extension (app.mcp.client._save_blob);
            # prune those too so image/other payloads don't accumulate unbounded.
            for _suffix in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
                            ".svg", ".tiff", ".pdf", ".json"):
                prune_spill_dir(_mcp_spill, keep=MCP_SPILL_KEEP_FILES, suffix=_suffix)
        except Exception as e:  # pragma: no cover - cleanup must never block startup
            logger.debug(f"[SPILL] startup prune skipped: {e}")

        # ===== DEFERRED BOOT (2026-10-07 setup-mode UI fix) =====
        # The provider/agent boot runs as a background task on THIS event loop. It keeps
        # retrying the SERVER bootstrap until it succeeds or its budget expires; the phase
        # flips waiting_key -> bootstrapping automatically once the user sets a key in the
        # UI (bootstrap._refresh_phase re-reads the key source every attempt). Routers are
        # safe with provider/agent = None: APIMiddleware blocks every non-public /api/*
        # while no key exists, and returns 503 "retry shortly" until this task finishes.
        if deferred_boot is not None:
            async def _run_deferred():
                try:
                    await deferred_boot()
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    # One actionable line - the UI stays alive so the user can fix the key /
                    # SERVER address and restart. bootstrap_framework already logged details.
                    logger.error(f"[FATAL] Background provider boot failed: {e}")

            _boot_state["task"] = asyncio.create_task(_run_deferred(), name="deferred-provider-boot")
            logger.info("Deferred provider/agent boot started as background task (setup mode)")

        if provider is not None:
            if getattr(provider, "boot_verified", False):
                # Boot already authenticated to the SERVER on the bootstrap socket and got
                # the model list from auth_ok. A second connect+auth+catalog fetch here cost
                # ~4.8 s of blocked startup and returned exactly the same data (measured
                # 2026-12), so it is skipped - the boot already logged the connection.
                # The control channel is created on first use.
                logger.debug("[CLIENT] SERVER verified during boot - skipping the startup probes")
            else:
                logger.info(f"Checking {provider.name} service status...")
                # (2026-08-20) async control channel: one persistent WS instead of a fresh
                # connect+auth per call. We are inside startup_event() -- the loop is running.
                is_healthy, error_msg, models = await provider.health_check_async(force=True)

                if is_healthy:
                    lifecycle(logger, "[CLIENT] SERVER connected - %d model(s) available",
                              len(models))
                else:
                    logger.warning(f"{provider.name} check failed: {error_msg}")
                    logger.info(f"Attempting to start {provider.name} server automatically...")
                    started = provider.start_server()
                    if started:
                        is_healthy, error_msg, models = await provider.health_check_async(force=True)
                        if is_healthy:
                            lifecycle(logger, "[CLIENT] SERVER started - %d model(s) available",
                                      len(models))
                        else:
                            logger.error(f"{provider.name} started but health check still failing: "
                                         f"{error_msg}")
                    else:
                        logger.error(f"Failed to start {provider.name} server automatically.")
                        logger.error(f"  Please start {provider.name} service manually.")

    # ===== SHUTDOWN (2026-08-20) =====
    @app.on_event("shutdown")
    async def shutdown_event():
        """Tear down the persistent control channel cleanly."""
        # (2026-10-07 setup-mode UI fix): stop a still-running deferred boot task first so
        # it cannot outlive the loop ("Task was destroyed" noise / late framework install).
        _bt = _boot_state.get("task") if isinstance(_boot_state, dict) else None
        if _bt is not None and not _bt.done():
            _bt.cancel()
            try:
                await asyncio.wait({_bt}, timeout=5.0)
            except Exception as e:  # pragma: no cover - shutdown must never raise
                logger.debug(f"Deferred boot task cancel wait failed (non-fatal): {e}")
        # (2026-09-10 stale-task fix, user contract): when the CLIENT backend goes away,
        # EVERY live chat session must be stopped - no zombie turns keep streaming after
        # the window is gone. stop_all() is bounded and cross-loop safe; it runs BEFORE
        # anything else so sessions get a clean 'done' frame while sockets are still alive.
        try:
            await chat_bus.stop_all(reason="client-shutdown")
        except Exception as e:  # pragma: no cover - shutdown must never raise
            logger.warning(f"stop_all on shutdown failed (non-fatal): {e}")
        # MCP stdio servers are child processes of THIS process - close them (bounded) so no
        # server outlives the CLIENT. Awaited: closing a transport waits for the child to exit.
        # The background connect (if still running) is cancelled first, so it cannot open a
        # connection after this close.
        await _close_mcp(_mcp_state.get("task") if isinstance(_mcp_state, dict) else None)
        # Voice addon engines (TTS/STT models) are in-process - release them so no
        # model memory outlives the CLIENT. Never raises: shutdown must not fail
        # because of an addon.
        try:
            from app.addons.registry import get_registry
            _ar = get_registry()
            if _ar is not None:
                _ar.close()
        except Exception as e:  # pragma: no cover - shutdown must never raise
            logger.debug(f"[Addons] close on shutdown failed (non-fatal): {e}")
        # (2026-09-08 multi-chat) stop the bus' cleanup task first
        chat_bus.stop_cleanup()
        if provider is not None:
            try:
                await provider.close_control_channel()
            except Exception as e:
                logger.debug(f"Control channel close on shutdown: {e}")
            try:
                await provider.close_chat_channels()
            except Exception as e:
                logger.debug(f"Chat channels close on shutdown: {e}")

    # ===== SHUTDOWN-ALL ENDPOINT (2026-09-10 stale-task fix) ======================
    # The UI calls this from beforeunload/pagehide: "anytime we close the UI, all tasks
    # must be stopped". Loopback-only on purpose - stopping every session is a local
    # owner action and must never be reachable by remote LAN clients.
    @app.post("/api/shutdown-all")
    async def shutdown_all_sessions(request: Request):
        from app.auth import is_local_request

        if not is_local_request(request):
            return JSONResponse(
                status_code=403,
                content={"status": "error", "message": "shutdown-all is only allowed from this machine."}
            )

        try:
            result = await chat_bus.stop_all(reason="ui-closed")
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(f"stop_all(ui-closed) failed: {e}")
            return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

        logger.info(f"[SHUTDOWN-ALL] UI closed/crashed - stopped all live sessions: {result}")
        return {"status": "ok", **result}

    # ===== LICENSE ==============================================================
    # The CLIENT keeps no license files and never talks to coolems.com. The SERVER owns
    # the logic and feeds us a slim payload over WebSocket (auth_ok + every token_stats
    # frame); this endpoint only composes the badge from that in-memory cache.

    @app.get("/api/license/status")
    async def license_status():
        """Public read-only (whitelisted in app/auth.py): badge snapshot, no network call."""
        from app import license_cache
        return license_cache.badge_status()

    # ===== CLIENT VERSION =======================================================
    # The SERVER hashes its own CLIENT folder at startup; this copy presents the stamp
    # from client_version.txt on every auth frame and the SERVER's verdict is cached in
    # client_config.client_version (auth_ok in direct mode, client_version_check otherwise).
    # This endpoint is that cached state only - no network call, no hashing on the CLIENT.

    @app.get("/api/client/update/status")
    async def client_update_status():
        """Public read-only (whitelisted in app/auth.py): CLIENT version verdict snapshot."""
        from client_config import client_version
        return client_version.snapshot()

    @app.post("/api/client/update/start")
    async def client_update_start(request: Request):
        """User accepted the update: hand the process to the frozen updater.

        Loopback-only (a local owner action, same rule as /api/shutdown-all). The
        response goes out first; the handoff task then stops every live generation,
        writes pending.json, starts `python -m client_updater` and exits this process.
        """
        from app.auth import is_local_request

        if not is_local_request(request):
            return JSONResponse(
                status_code=403,
                content={"status": "error", "message": "update start is only allowed from this machine."}
            )
        from client_config import client_version
        snap = client_version.snapshot()
        if not snap.get("update_required"):
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": "no client update required"}
            )
        from app.updater_handoff import begin_update_handoff
        _handoff_task = asyncio.create_task(begin_update_handoff(chat_bus),
                                             name="client-update-handoff")
        _update_handoff_tasks.add(_handoff_task)
        _handoff_task.add_done_callback(_update_handoff_tasks.discard)
        logger.info("[UPDATE] Client update accepted by the user - handing over to client_updater")
        return JSONResponse(status_code=202, content={"status": "updating"})

# ===== Include route modules =====
    app.include_router(create_conversations_router(db_path=db_path, model_name=model_name, agent=agent))
    app.include_router(create_files_router())
    app.include_router(create_security_router())  # /api/security/events (admin review)
    app.include_router(create_downloads_router())  # /api/setup/status (2026-09-21)
    app.include_router(create_download_jobs_router())  # /api/downloads/* background download jobs (2026-12-08)
    app.include_router(create_console_router())  # /api/console/* workspace console history + prompt (2026-12-16)
    app.include_router(create_training_router(provider=provider))  # /api/training/* -> SERVER training over the existing WS
    app.include_router(create_agent_router(
        provider=provider,
        model_name=model_name,
        api_timeout=api_timeout,
        agent=agent,
        stop_events=stop_events,
    ))

    # ===== WEBSOCKET =====
    # The socket authenticates from its FIRST FRAME (app.auth.authenticate_websocket) and
    # passes that key through to the tool orchestrator.
    ws_handler = create_websocket_handler(
        db_path=db_path,
        provider=provider,
        model_name=model_name,
        api_timeout=api_timeout,
        agent=agent,
        tool_orchestrator=tool_orchestrator,
        stop_events=stop_events,
        bus=chat_bus,
    )
    app.websocket("/ws/chat/{conv_id}")(ws_handler)

    return app
