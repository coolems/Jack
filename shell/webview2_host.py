"""WebView2 host - serves the synthesized https origin https://coolems.local from memory.

The ONLY module that touches WebView2 internals (pywebview 6.2.1 pinned). At runtime it
attaches its own WebResourceRequested handler to CoreWebView2 (reached through
window.native.webview):

    https://coolems.local/           -> ASGI GET /  (Jinja2 index.html)
    https://coolems.local/static/*   -> file under CLIENT_UPDATE/static (fast path)
    https://coolems.local/api/*      -> in-process ASGI call (DOM-issued GETs only:
                                        img / iframe / audio / <a download> / media tokens)
    anything else                    -> 404

Nothing reaches DNS or the network, so there is no certificate and no TLS error - the
origin is still a real https origin (secure context: ES modules, localStorage,
getUserMedia, clipboard). Page `fetch()` calls never come here: the JS shim sends those
over the pywebview bridge (shell/bridge.py).

Also hooked on CoreWebView2: NavigationStarting (cancel non-origin navigations, open
http(s) targets in the system browser) and PermissionRequested (microphone/clipboard for
our origin only).
"""

import logging
import mimetypes
import os
import threading
import time
import webbrowser
from http import HTTPStatus
from urllib.parse import unquote, urlsplit

logger = logging.getLogger("COOLEMS.Shell")

ORIGIN = "https://coolems.local"
ORIGIN_PREFIX = ORIGIN + "/"

CLIENT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(CLIENT_ROOT, "static")

#: Request headers forwarded to the ASGI app (auth via ?t= media token; Range for the
#: PDF viewer / FileResponse). Host/Origin/Referer are deliberately NOT forwarded.
_FORWARD_REQUEST_HEADERS = (
    "accept", "range", "if-range", "if-none-match", "if-modified-since",
    "accept-language", "cache-control", "content-type",
)

#: Deterministic content types for the static tree (Windows registry guesses vary).
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".map": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

#: PermissionRequested kinds allowed for our origin (everything else is denied).
#: MultipleAutomaticDownloads: WebView2 asks after the first download; denying it blocks
#: every later <a download> click silently.
_ALLOWED_PERMISSIONS = ("Microphone", "ClipboardRead", "MultipleAutomaticDownloads")


def _reason(status: int) -> str:
    try:
        return HTTPStatus(int(status)).phrase
    except Exception:
        return "OK"


class WebView2Host:
    """Attaches to the WebView2 control created by pywebview and serves the page."""

    def __init__(self, window, app_host, static_dir: str = STATIC_DIR):
        self._window = window
        self._app_host = app_host
        self._static_dir = static_dir
        self._form = None
        self._wv = None
        self._core = None
        self._attached = False

    # ------------------------------------------------------------------ attach

    def attach(self) -> bool:
        """Called on the after_start worker thread: hooks CoreWebView2 for the origin.

        The navigation to ORIGIN_PREFIX is pywebview's own: create_window(url=ORIGIN_PREFIX)
        makes pywebview's CoreWebView2InitializationCompleted handler (subscribed before
        ours) load that URL. Navigating again from here would be a second NavigationCompleted
        and pywebview re-injects its JS API on each one (see _on_core_init).
        """
        native = None
        for _ in range(1500):  # up to ~30 s for the window + control to exist
            native = getattr(self._window, "native", None)
            if native is not None and hasattr(native, "webview"):
                break
            time.sleep(0.02)
        if native is None or not hasattr(native, "webview"):
            logger.error("WebView2 control never appeared - window.native.webview missing")
            return False

        self._form = native
        self._wv = native.webview
        self._wv.CoreWebView2InitializationCompleted += self._on_core_init
        logger.info("WebView2 control found - waiting for CoreWebView2 initialization")

        # Covers the race where the event already fired before the subscription above.
        from System import Func, Type

        def probe():
            try:
                if not self._attached and self._wv.CoreWebView2 is not None:
                    # CoreWebView2 finished BEFORE the subscription above: pywebview's
                    # navigation to the origin started with no resource handler installed,
                    # so the page could not be served from memory. Hook now, then load it
                    # ourselves (the only case where this module navigates).
                    if self._setup_core(self._wv.CoreWebView2):
                        self._start_navigation()
            except Exception as e:  # pragma: no cover
                logger.debug(f"CoreWebView2 probe skipped: {e}")

        self._form.BeginInvoke(Func[Type](probe))
        return True

    def _on_core_init(self, sender, args):
        try:
            if not args.IsSuccess:
                logger.error("WebView2 initialization failed: %s",
                             getattr(args, "InitializationException", "unknown"))
                return
            self._setup_core(sender.CoreWebView2)
            # The navigation is pywebview's: its own CoreWebView2InitializationCompleted
            # handler (subscribed before this one) already set webview.Source to
            # window.real_url (ORIGIN_PREFIX) and WebView2 dispatches that request after
            # this event returns - the hook installed above answers it.
            # Do NOT navigate again here: pywebview runs inject_pywebview() on EVERY
            # NavigationCompleted; a second one re-creates window.pywebview and empties
            # _returnValuesCallbacks, so replies to bridge calls already in flight are
            # dropped (JS fetches never settle -> no conversations, no server connection).
            # Only a window created without a url needs a navigation from here.
            if not getattr(self._window, "real_url", None):
                self._start_navigation()
        except Exception:
            logger.exception("WebView2 CoreWebView2 initialization handler failed")

    def _setup_core(self, core):
        """Hook CoreWebView2 for ORIGIN. Returns True when the hook was installed now."""
        if self._attached or core is None:
            return False
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext

        self._core = core
        core.AddWebResourceRequestedFilter(ORIGIN_PREFIX + "*",
                                           CoreWebView2WebResourceContext.All)
        core.WebResourceRequested += self._on_resource_request
        core.PermissionRequested += self._on_permission
        core.NavigationStarting += self._on_navigation_start
        self._attached = True
        logger.info("CoreWebView2 hooked (origin %s served in-process)", ORIGIN)

        # The UI starts downloads from script (<a download>), which WebView2 counts as
        # "multiple automatic downloads": after the first one it asks PermissionRequested
        # and remembers a Deny in the profile. Preset the profile permission to Allow.
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind, CoreWebView2PermissionState

            core.Profile.SetPermissionStateAsync(
                CoreWebView2PermissionKind.MultipleAutomaticDownloads, ORIGIN,
                CoreWebView2PermissionState.Allow)
        except Exception as e:
            logger.warning("Could not preset the downloads permission: %s", e)
        return True

    def _start_navigation(self):
        threading.Thread(target=self._navigate, name="coolems-navigate", daemon=True).start()

    def _navigate(self):
        try:
            shown = self._window.events.shown.wait(20)
            if not shown:
                logger.warning("window shown event not seen - loading the page anyway")
            time.sleep(0.15)
            logger.info("Loading %s/", ORIGIN)
            self._window.load_url(ORIGIN_PREFIX)
        except Exception:
            logger.exception("Navigation to the app origin failed")

    # ------------------------------------------------------------------ WebView2 events (UI thread)

    def _on_navigation_start(self, sender, args):
        try:
            uri = str(args.Uri)
            if uri.startswith(ORIGIN_PREFIX) or uri == ORIGIN:
                return
            if uri.startswith(("about:", "data:", "blob:")):
                return
            args.Cancel = True
            if uri.lower().startswith(("http://", "https://")):
                logger.info("External link -> system browser: %s", uri)
                threading.Thread(target=webbrowser.open, args=(uri,), daemon=True).start()
        except Exception:
            logger.exception("NavigationStarting handler failed")

    def _on_permission(self, sender, args):
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState

            uri = str(args.Uri)
            kind = str(args.PermissionKind)
            if uri.startswith(ORIGIN_PREFIX) and kind in _ALLOWED_PERMISSIONS:
                args.State = CoreWebView2PermissionState.Allow
            else:
                args.State = CoreWebView2PermissionState.Deny
            args.Handled = True
            logger.debug("PermissionRequested %s for %s -> %s", kind, uri, str(args.State))
        except Exception:
            logger.exception("PermissionRequested handler failed")

    def _on_resource_request(self, sender, args):
        try:
            uri = str(args.Request.Uri)
            if not (uri.startswith(ORIGIN_PREFIX) or uri == ORIGIN):
                return
            method = str(args.Request.Method).upper()
            parts = urlsplit(uri)
            path = parts.path or "/"
            target = path + ("?" + parts.query if parts.query else "")

            if method not in ("GET", "HEAD"):
                # Mutations are sent over the bridge; a native non-GET has no backend.
                self._respond(sender, args, 405, [("content-type", "text/plain")],
                              b"method not allowed")
                return

            if path.startswith("/static/"):
                self._serve_static(sender, args, path, method)
                return

            headers = self._request_headers(args.Request)
            deferral = args.GetDeferral()
            threading.Thread(
                target=self._serve_asgi,
                args=(sender, args, deferral, method, target, headers),
                name="coolems-subresource", daemon=True).start()
        except Exception:
            logger.exception("WebResourceRequested handler failed")

    # ------------------------------------------------------------------ responses

    def _request_headers(self, request) -> dict:
        out = {}
        try:
            for header in request.Headers.GetEnumerator():
                name = str(header.Key).lower()
                if name in _FORWARD_REQUEST_HEADERS:
                    out[name] = str(header.Value)
        except Exception as e:
            logger.debug(f"request header read skipped: {e}")
        return out

    def _respond(self, sender, args, status, headers, body):
        """Create the WebView2 response from Python bytes (UI thread)."""
        from System import Array, Byte
        from System.IO import MemoryStream

        try:
            stream = MemoryStream(Array[Byte](body or b""))
            lines = []
            for k, v in headers:
                if str(k).lower() in ("transfer-encoding", "connection"):
                    continue
                lines.append(f"{k}: {v}\r\n")
            if not any(str(k).lower() == "content-length" for k, _ in headers):
                lines.append(f"Content-Length: {len(body or b'')}\r\n")
            args.Response = sender.Environment.CreateWebResourceResponse(
                stream, int(status), _reason(status), "".join(lines))
        except Exception:
            logger.exception("Could not build the WebView2 response")

    def _serve_static(self, sender, args, path, method):
        try:
            rel = unquote(path[len("/static/"):])
            parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]
            if not parts or ".." in parts or ":" in parts[0]:
                self._respond(sender, args, 404, [("content-type", "text/plain")], b"not found")
                return
            full = os.path.join(self._static_dir, *parts)
            if not os.path.isfile(full):
                self._respond(sender, args, 404, [("content-type", "text/plain")], b"not found")
                return
            with open(full, "rb") as f:
                data = f.read()
            if method == "HEAD":
                data = b""
            ctype = _CONTENT_TYPES.get(os.path.splitext(full)[1].lower())
            if ctype is None:
                ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            self._respond(sender, args, 200, [
                ("content-type", ctype),
                ("cache-control", "no-cache"),
            ], data)
        except Exception:
            logger.exception("static file failed: %s", path)
            self._respond(sender, args, 500, [("content-type", "text/plain")], b"static error")

    def _serve_asgi(self, sender, args, deferral, method, target, headers):
        from System import Func, Type

        try:
            status, hdrs, body = self._app_host.call_http(method, target, headers, b"",
                                                          timeout=600.0)
            if method == "HEAD":
                body = b""
        except Exception as e:
            logger.exception("ASGI sub-resource call failed: %s", target)
            status, hdrs, body = 500, [("content-type", "text/plain")], str(e).encode("utf-8")

        def apply():
            try:
                self._respond(sender, args, status, hdrs, body)
            finally:
                deferral.Complete()

        try:
            self._form.BeginInvoke(Func[Type](apply))
        except Exception:
            logger.exception("BeginInvoke failed while answering %s", target)
            deferral.Complete()
