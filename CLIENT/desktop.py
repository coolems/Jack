"""COOLEMS CLIENT - single entry point for every platform (CLIENT_UPDATE).

Platform dispatch happens below, before any project import:

  Windows  -> native WebView2 window (pywebview). The FastAPI app runs in-process on a
              private asyncio loop (shell/app_host.py) and the page is served from memory
              on the synthesized origin https://coolems.local (shell/webview2_host.py).
              No HTML server, no port, no TLS certificate.
  POSIX    -> headless (Linux / Raspberry Pi, macOS): no WebView2 exists, so the venv
              bootstrap (shell/posix_bootstrap.py) prepares CLIENT/venv and the SAME
              FastAPI app is served over HTTP with uvicorn. Open http://127.0.0.1:8000/
              in any browser: on the machine itself, or http://<ip>:8000/ from the LAN.

Boot flow is the same on both platforms: config bootstrap, DB init, provider/agent boot
(coolems_client over wss to the SERVER) with SETUP MODE running the boot in the
background, then create_app().

Usage:
  python desktop.py                      # Windows shell, or headless HTTP on POSIX
  python desktop.py provider=coolems_client
  python desktop.py --host 0.0.0.0 --port 8000     # POSIX only: LAN access
                                            (env: COOLEMS_CLIENT_HOST / COOLEMS_CLIENT_PORT)
  python desktop.py --web_interface [--host 0.0.0.0] [--port 8000]
                                            # ANY platform (incl. Windows): skip the native
                                            # window and serve the SAME app over HTTP with
                                            # uvicorn, exactly like the POSIX/Pi mode. Open
                                            # http://127.0.0.1:<port>/ locally or
                                            # http://<pc-ip>:<port>/ from a phone on the LAN.
"""

import asyncio
import atexit
import os
import sys

# Ensure CLIENT_UPDATE is in path for imports (and so the POSIX bootstrap is importable)
CLIENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CLIENT_DIR not in sys.path:
    sys.path.insert(0, CLIENT_DIR)

#: Windows runs the WebView2 desktop shell; every other OS runs the headless HTTP client.
IS_WINDOWS = os.name == "nt"

#: --web_interface forces the headless HTTP server on ANY platform (including Windows),
#: skipping the native WebView2 window and using the same uvicorn path POSIX uses. A phone
#: or another machine on the LAN can then open http://<ip>:<port>/ in a browser. Combine
#: with --host 0.0.0.0 to bind all interfaces (default stays loopback 127.0.0.1).
WEB_INTERFACE = "--web_interface" in sys.argv[1:]

# Interpreter floor: this codebase needs Python 3.12+. Checked before any project
# import so an older interpreter reports this instead of failing with a SyntaxError
# deep inside the provider import chain. On POSIX the bootstrap may re-exec a newer
# interpreter found on PATH (Raspberry Pi OS Bookworm ships 3.11).
if sys.version_info < (3, 12):
    if IS_WINDOWS:
        sys.exit(
            f"COOLEMS needs Python 3.12 or newer - this launcher is running "
            f"{sys.version.split()[0]} ({sys.executable}).\n"
            f"  Recreate the venv:  py -3.12 -m venv \"{CLIENT_DIR}\\venv\"\n"
            f"  then:  venv\\Scripts\\activate  and  pip install -r requirements.txt"
        )
    from shell.posix_bootstrap import ensure_python_312
    ensure_python_312()   # re-execs a 3.12+ interpreter, or exits with POSIX instructions

# CRITICAL: Change working directory to CLIENT_UPDATE/ so all relative paths work correctly
os.chdir(CLIENT_DIR)

# Frozen-updater handoff: pending.json means an update was started but not finished.
# Route straight back to the frozen updater (it re-runs the full pull) instead of
# importing app code that may be half replaced.
if os.path.exists(os.path.join(CLIENT_DIR, "pending.json")):
    import subprocess
    sys.exit(subprocess.call([sys.executable, "-m", "client_updater"], cwd=CLIENT_DIR))

# If running from within the repo root (dev mode), ensure we use the CLIENT_UPDATE code
SERVER_ROOT = os.path.dirname(CLIENT_DIR)
sys.path = [p for p in sys.path if not os.path.abspath(p) == SERVER_ROOT]

# Content-generating tools unfold their heavy runtimes under <CLIENT>/tools/runtimes/<name>.
os.environ.setdefault("COOLEMS_CLIENT_ROOT", CLIENT_DIR)

# POSIX: headless runtime. Creates CLIENT/venv on first run and installs the pinned
# dependency subset, then re-execs this file inside venv/bin/python (never returns on
# that first run). Must run BEFORE the project imports below - the system interpreter
# has none of the dependencies.
if not IS_WINDOWS:
    from shell.posix_bootstrap import ensure_posix_runtime
    ensure_posix_runtime()

# Windows only: the page's origin (served from memory by shell/webview2_host.py) for the
# CORS allowlist. The headless HTTP client does not set it - endpoints.create_app builds
# its allowlist from the real http://localhost:<port> / http://127.0.0.1:<port> origins.
if IS_WINDOWS and not WEB_INTERFACE:
    os.environ.setdefault("COOLEMS_CORS_ORIGINS", "https://coolems.local")

from client_config import (
    DB_PATH as CONFIG_DB_PATH,
    MODEL_NAME as CONFIG_MODEL_NAME,
    PROVIDER as CONFIG_PROVIDER,
    PROVIDER_DEFAULT_TIMEOUT as CONFIG_PROVIDER_DEFAULT_TIMEOUT,
)

# FIX: Import utils.history_manager BEFORE tools to prevent shadowing
import utils.history_manager  # noqa: F401 -- side-effect import (must precede tools to avoid shadowing)

from app.browser import WebInteract
from app.logging_config import setup_logging, lifecycle
from app.database import init_db
from app.endpoints import create_app
from app.initialization_client import init_provider_and_app, resolve_provider_and_url

# == Logging Setup ==
# console=True on POSIX: the headless client has no desktop shell, so logs also go to the
# terminal. The Windows shell keeps console=False (pythonw.exe has no console window).
logger = setup_logging(console=(not IS_WINDOWS) or WEB_INTERFACE)

if IS_WINDOWS and not WEB_INTERFACE:
    # pythonw.exe has no console: stdout/stderr writes go into the COOLEMS log stream
    # (files + Settings > Client Logs tab) instead of raising AttributeError.
    from shell.stdio_redirect import install_stdio_logging
    install_stdio_logging()

# Windowless children (2026-12-16): without a console, every console child spawned
# without CREATE_NO_WINDOW opens its own window and steals focus. Patch Popen once for
# the whole process (tools, endpoints, background workers all inherit it). No-op on POSIX.
from app.console_windows import suppress_child_console_windows
suppress_child_console_windows()

DB_PATH = CONFIG_DB_PATH
MODEL_NAME = CONFIG_MODEL_NAME
PROVIDER_DEFAULT_TIMEOUT = CONFIG_PROVIDER_DEFAULT_TIMEOUT

lifecycle(logger, "COOLEMS CLIENT starting (%s, provider=%s, timeout=%ss)",
          "desktop shell" if (IS_WINDOWS and not WEB_INTERFACE) else "headless web",
          CONFIG_PROVIDER, PROVIDER_DEFAULT_TIMEOUT)

# ===== Config Bootstrap =====
# Create missing CLIENT config data files from their shipped example templates so a
# fresh checkout never fails at startup: .api_client_keys.json, settings.json.
from client_config.bootstrap import ensure_client_config_files, ensure_database_file
_created_configs = ensure_client_config_files()
if _created_configs:
    logger.info("Client bootstrap created missing file(s): " + ", ".join(_created_configs))

# ===== Database Setup =====
ensure_database_file(DB_PATH)  # parent dir exists (file itself is created by init_db)
init_db(DB_PATH)

# Cycle-history rows left by an older build (deleted workspace, FK enforcement off)
# are not owned by any workspace but are still readable by the history API.
from app.db_manager import get_db_connection, close_db_connection
from app.websocket.turn_ops import prune_orphan_turn_logs
_conn = get_db_connection()
try:
    prune_orphan_turn_logs(_conn)
except Exception as _e:
    logger.warning(f"turn_log orphan prune skipped: {_e}")
finally:
    close_db_connection(_conn)

# ===== Provider-Dependent Objects (initialized in main()) =====
# app/keys.py reads tool_orchestrator from the __main__ module (_get_tool_orchestrator),
# which is THIS file - both platform paths assign these globals below.
provider = None
tool_orchestrator = None
agent = None  # Initialized AFTER provider setup (agent + DNA are the CLIENT's own app.dna package)
app = None

# ===== Global Stop Events =====
stop_events = {}

# ===== Cleanup on Exit =====
atexit.register(WebInteract.cleanup)


def _local_ocr_exit_cleanup():
    """Terminate the CLIENT-local OCR llama-server (never leave an orphaned process)."""
    try:
        from app.providers.coolems_client import ocr_local
        ocr_local.shutdown_local_ocr_server()
    except Exception as e:
        logger.warning(f"Local OCR server cleanup on exit failed (ignored): {e}")


atexit.register(_local_ocr_exit_cleanup)


def _provider_arg() -> str | None:
    """provider=<name> from the command line (only coolems_client is accepted)."""
    for arg in sys.argv[1:]:
        if arg.startswith("provider="):
            return arg.split("=", 1)[1].strip().lower()
    return None


def _headless_bind() -> tuple[str, int]:
    """Bind address for the headless (POSIX) HTTP server: CLI flag > env var > default."""
    host = os.environ.get("COOLEMS_CLIENT_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("COOLEMS_CLIENT_PORT", "8000"))
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if arg == "--host" and i + 1 < len(args):
            host = args[i + 1]
        elif arg.startswith("--host="):
            host = arg.split("=", 1)[1]
        elif arg == "--port" and i + 1 < len(args):
            port = int(args[i + 1])
        elif arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
    # endpoints.create_app logs the bind address from this env var at startup.
    os.environ["COOLEMS_CLIENT_HOST"] = host
    return host, port


def _serve_http(application, host: str, port: int) -> int:
    """Headless (POSIX) server: the same FastAPI app over plain HTTP, UI in a browser."""
    import uvicorn
    lifecycle(logger, "COOLEMS CLIENT (headless) serving on http://%s:%s/", host, port)
    if host not in ("127.0.0.1", "localhost"):
        logger.warning("Serving on a non-loopback interface: SETUP MODE set-key and the local-owner "
                       "gates only accept loopback callers - pre-configure the API key for LAN use.")
    uvicorn.run(application, host=host, port=port, log_level="info")
    logger.info("HTTP server stopped - shutting down")
    return 0


def main() -> int:
    global provider, tool_orchestrator, agent, app, MODEL_NAME, DB_PATH

    # 1. Determine final provider name and URL (MUST be coolems_client)
    try:
        final_provider_name, final_api_url = resolve_provider_and_url(cli_provider=_provider_arg())
    except ValueError as e:
        logger.error(f"Provider resolution failed: {e}")
        return 1

    # 2. SETUP MODE (no outbound key configured on this machine yet?): the UI starts
    # IMMEDIATELY and the provider/agent boot runs in the BACKGROUND on the app's loop.
    from app.keys import is_setup_mode as _is_setup_mode
    setup_boot = _is_setup_mode()
    if setup_boot:
        lifecycle(logger, "SETUP MODE detected (no API key configured yet) - starting the UI "
                          "immediately; provider boot runs in background")
    else:
        lifecycle(logger, "Server address: %s", final_api_url)

    # 3. Initialize provider, tool orchestrator, and agent (DNA is loaded from CLIENT/app/dna).
    async def _boot():
        from app.asyncio_teardown import install_teardown_handler

        if not setup_boot:  # setup mode already installed it in the ASGI startup event
            install_teardown_handler()
        return await init_provider_and_app(final_provider_name, final_api_url)

    if setup_boot:
        from app.keys import mark_boot_pending as _mark_bp

        async def _deferred_boot():
            global provider, tool_orchestrator, agent, MODEL_NAME, DB_PATH
            try:
                provider, tool_orchestrator, agent, MODEL_NAME, DB_PATH = await _boot()
                logger.info(f"{agent.get_name()} DNA system initialized")
                atexit.register(lambda: logger.info(f"{agent.get_name()} says goodbye. Until next time!"))
            finally:
                _mark_bp(False)   # open the 503 gate - routers are fully wired now (or boot failed)

        deferred_boot = _deferred_boot
    else:
        import time as _time
        _t_boot = _time.monotonic()
        try:
            provider, tool_orchestrator, agent, MODEL_NAME, DB_PATH = asyncio.run(_boot())
        except KeyboardInterrupt:
            logger.info("Client startup cancelled by user (Ctrl+C)")
            return 130
        except RuntimeError as e:
            # The message is already actionable and names the root cause. No traceback dump.
            logger.error(f"[FATAL] {e}")
            return 1

        lifecycle(logger, "%s DNA system initialized (boot took %.1fs)",
                  agent.get_name(), _time.monotonic() - _t_boot)
        atexit.register(lambda: logger.info(f"{agent.get_name()} says goodbye. Until next time!"))
        deferred_boot = None

    # 4. Build the FastAPI app. server_port: the real HTTP port whenever we serve over
    # HTTP (POSIX always, or Windows with --web_interface) - it feeds the CORS allowlist and
    # the startup log. The Windows WebView2 shell calls the ASGI app in-process, so 0 (the
    # page origin https://coolems.local comes from COOLEMS_CORS_ORIGINS instead).
    if IS_WINDOWS and not WEB_INTERFACE:
        host, server_port = "", 0
    else:
        host, server_port = _headless_bind()

    if setup_boot:
        from app.keys import mark_boot_pending as _mark_bp2
        _mark_bp2(True)   # 503 gate: keyed requests wait for the deferred boot to finish
    app = create_app(
        db_path=DB_PATH,
        provider=provider,
        model_name=MODEL_NAME,
        api_timeout=PROVIDER_DEFAULT_TIMEOUT,
        agent=agent,
        tool_orchestrator=tool_orchestrator,
        stop_events=stop_events,
        server_port=server_port,
        use_https=False,
        deferred_boot=deferred_boot,   # None in normal boots; background boot task in setup mode
    )

    # Serve over HTTP: POSIX always; Windows only when --web_interface was passed (same
    # uvicorn path as the Pi) - the UI is a normal browser page, so there is no window.
    if not IS_WINDOWS or WEB_INTERFACE:
        return _serve_http(app, host, server_port)

    # 5. In-process ASGI host (lifespan = startup_event: ChatBus, MCP, addons)
    import webview

    # Opt-in only: a local CDP endpoint for diagnostics (set COOLEMS_DESKTOP_DEBUG_PORT=9223).
    _debug_port = os.environ.get("COOLEMS_DESKTOP_DEBUG_PORT", "").strip()
    if _debug_port.isdigit():
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(_debug_port)

    # <a download>, window.location.href to an attachment URL and the download endpoint:
    # WebView2 raises DownloadStarting and pywebview shows a Save-As dialog.
    webview.settings["ALLOW_DOWNLOADS"] = True

    from shell.app_host import AppHost
    from shell.bridge import Bridge
    from shell.webview2_host import ORIGIN_PREFIX, WebView2Host

    host = AppHost(app)
    lifecycle(logger, "Starting in-process ASGI host (no HTTP server, no port)")
    host.start()

    # 6. Native window: the page is served from memory on https://coolems.local.
    # url=ORIGIN_PREFIX (not None): pywebview itself navigates to the origin as soon as
    # CoreWebView2 is ready. A url=None window first loads pywebview's DEFAULT_HTML page,
    # and a navigation done later by WebView2Host would be a SECOND NavigationCompleted -
    # pywebview re-injects its JS API on every one of them, which drops the replies of
    # bridge calls already in flight (the UI then hangs on its very first fetches:
    # no conversations and no server connection on a cold start).
    bridge = Bridge(host)
    window = webview.create_window(
        "COOLEMS",
        url=ORIGIN_PREFIX,
        js_api=bridge,
        width=1440,
        height=920,
        min_size=(900, 600),
        text_select=True,
        background_color="#111318",
    )
    bridge._attach_window(window)
    view = WebView2Host(window, host)

    def _after_start():
        try:
            view.attach()
        except Exception:
            logger.exception("WebView2 host failed to attach")

    webview.start(
        func=_after_start,
        gui="edgechromium",
        private_mode=False,                      # keep localStorage (api key, email) across restarts
        storage_path=os.path.join(CLIENT_DIR, "webview_data"),
    )

    logger.info("Window closed - shutting down")
    bridge._stop_pump()
    host.stop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        logger.info("Client stopped by user (KeyboardInterrupt)")
        sys.exit(130)
    except SystemExit:
        raise
    except Exception as e:
        logger.exception(f"Client crashed with unhandled exception: {e}")
        sys.exit(-1)
