"""COOLEMS SERVER - app UI entry point.

Windows : native WebView2 window (pywebview) rendering the same page on the synthesized
          https origin https://coolems.local, served from memory by shell/webview2_host.py
          - no HTTP port, no browser tab (identical to the CLIENT desktop shell).
Linux   : the same FastAPI app is served over HTTP (uvicorn) on 127.0.0.1:8800
          (--ui-host / --ui-port to change; ssh -L 8800:127.0.0.1:8800 host to reach it
          from a workstation). The page uses plain fetch() there.

The relay/provider (ServerRuntime) is started by the app's startup event: automatically
when the server is already set up, or after the Setup wizard finishes on a first run.
"""

import logging
import os
import sys

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))

logger = logging.getLogger("COOLEMS.ServerUI")

DEFAULT_UI_HOST = "127.0.0.1"
DEFAULT_UI_PORT = 8800


def _run_desktop_window(app) -> int:
    """Windows: WebView2 window with the in-process ASGI host (no port, no TLS)."""
    os.environ.setdefault("COOLEMS_SERVER_UI_MODE", "desktop")

    from shell.stdio_redirect import install_stdio_logging
    install_stdio_logging()

    import webview

    _debug_port = os.environ.get("COOLEMS_SERVER_WEBVIEW_DEBUG_PORT", "").strip()
    if _debug_port.isdigit():
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(_debug_port)
    webview.settings["ALLOW_DOWNLOADS"] = True

    from shell.app_host import AppHost
    from shell.bridge import Bridge
    from shell.webview2_host import ORIGIN_PREFIX, WebView2Host

    host = AppHost(app)
    logger.info("Starting in-process ASGI host (no HTTP server, no port)")
    host.start()

    bridge = Bridge(host)
    window = webview.create_window(
        "COOLEMS SERVER",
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
        private_mode=False,
        storage_path=os.path.join(_SERVER_DIR, "webview_data"),
    )
    logger.info("Window closed - shutting down")
    bridge._stop_pump()
    host.stop()
    return 0


def _run_http(app, ui_host: str | None, ui_port: int | None) -> int:
    """Linux (and any non-Windows OS): serve the same UI over HTTP with uvicorn."""
    os.environ.setdefault("COOLEMS_SERVER_UI_MODE", "http")
    import uvicorn

    host = (ui_host or DEFAULT_UI_HOST).strip() or DEFAULT_UI_HOST
    port = int(ui_port or DEFAULT_UI_PORT)
    logger.info("COOLEMS SERVER UI: http://%s:%s/  (bind %s:%s)", host, port, host, port)
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


def start_ui(ui_host: str | None = None, ui_port: int | None = None) -> int:
    """Build the SERVER UI app and show it (desktop window on Windows, HTTP on Linux)."""
    from app.server_ui.app import create_server_ui_app
    from app.server_ui.runtime import ServerRuntime

    runtime = ServerRuntime()
    app = create_server_ui_app(runtime)

    if os.name == "nt":
        return _run_desktop_window(app)
    return _run_http(app, ui_host, ui_port)


if __name__ == "__main__":
    # `python desktop.py` == `python code.py` (UI by default). Loaded by path so the
    # local code.py never collides with Python's stdlib "code" module.
    import importlib.util
    _spec = importlib.util.spec_from_file_location("coolems_server_code",
                                                   os.path.join(_SERVER_DIR, "code.py"))
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    sys.exit(_mod.main([]))
