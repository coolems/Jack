"""COOLEMS CLIENT - desktop entry point (CLIENT_UPDATE).

There is NO HTML server, NO browser tab and NO TLS certificate: the FastAPI app runs
in-process on a private asyncio loop (shell/app_host.py) and the UI is the native
WebView2 window (pywebview) rendering the same page on the synthesized https origin
https://coolems.local (shell/webview2_host.py).

Boot flow is the same as code_client.py: config bootstrap, DB init, provider/agent boot
(coolems_client over wss to the SERVER) with SETUP MODE running the boot in the
background, then create_app() and the window.

Usage:
  python desktop.py                      # start the desktop client
  python desktop.py provider=coolems_client
"""

import asyncio
import atexit
import os
import sys

# Interpreter floor: this codebase needs Python 3.12+. Checked before any project
# import so an older interpreter reports this instead of failing with a SyntaxError
# deep inside the provider import chain.
if sys.version_info < (3, 12):
    sys.exit(
        f"COOLEMS needs Python 3.12 or newer - this launcher is running "
        f"{sys.version.split()[0]} ({sys.executable}).\n"
        f"  Recreate the venv:  py -3.12 -m venv \"{os.path.dirname(os.path.abspath(__file__))}\\venv\"\n"
        f"  then:  venv\\Scripts\\activate  and  pip install -r requirements.txt"
    )

# Ensure CLIENT_UPDATE is in path for imports AND set as working directory
CLIENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CLIENT_DIR not in sys.path:
    sys.path.insert(0, CLIENT_DIR)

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

# The page's origin (served from memory by shell/webview2_host.py) for the CORS allowlist.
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
logger = setup_logging()

# pythonw.exe has no console: stdout/stderr writes go into the COOLEMS log stream
# (files + Settings > Client Logs tab) instead of raising AttributeError.
from shell.stdio_redirect import install_stdio_logging
install_stdio_logging()

# Windowless children (2026-12-16): without a console, every console child spawned
# without CREATE_NO_WINDOW opens its own window and steals focus. Patch Popen once for
# the whole process (tools, endpoints, background workers all inherit it).
from app.console_windows import suppress_child_console_windows
suppress_child_console_windows()

DB_PATH = CONFIG_DB_PATH
MODEL_NAME = CONFIG_MODEL_NAME
PROVIDER_DEFAULT_TIMEOUT = CONFIG_PROVIDER_DEFAULT_TIMEOUT

lifecycle(logger, "COOLEMS CLIENT starting (desktop shell, provider=%s, timeout=%ss)",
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
# app/keys.py reads tool_orchestrator from the __main__ module (_get_tool_orchestrator).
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

    # 4. Build the FastAPI app (no port, no TLS: the ASGI app is called in-process)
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
        server_port=0,
        use_https=False,
        deferred_boot=deferred_boot,   # None in normal boots; background boot task in setup mode
    )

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
