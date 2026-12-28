"""CoolemsServerProvider - the gateway WebSocket server.

Accepts encrypted WebSocket connections, authenticates by API key + profile, filters
models/tools by user role, and relays to the local LLM backend chosen by
config.SERVER_BACKEND (llama or strata). With USE_WEB_SERVER set it connects to the web
relay as a "brain" instead of listening locally. Pure asyncio: every server task is an
asyncio.Task on the main event loop.

Siblings: ssl_context.py, tool_scanner/, direct_ws/, ws_brain_relay/, chat_relay.py.
"""

import asyncio
import logging
import time
from typing import List, Dict, Any, Tuple, Optional

from config import (
    PROVIDER_DEFAULT_TIMEOUT,
    COOLEMS_SERVER_HOST,
    USE_WEB_SERVER,
    HEALTH_CHECK_INTERVAL_SEC,
)
from ..base import BaseProvider
from ..token_stats import TokenStats
from app.logging_config import lifecycle

# Split module imports
from .ssl_context import _create_direct_ws_ssl_context
from .ws_client_handler import handle_direct_ws_client
from .ws_brain_relay import connect_to_web_relay
from .connection_enforcement import rate_limiter
from .chat_relay import relay_chat_websocket_direct, relay_chat_websocket

logger = logging.getLogger("COOLEMS.Provider.CoolemsServer")

#: Clock origin for the "boot took N.Ns" reading: this module is imported very early in the
#: SERVER boot, so its import time is a good stand-in for process start.
_MODULE_T0 = time.monotonic()


def _is_loopback_host(host: str) -> bool:
    """True when *host* names the loopback interface (localhost / 127.0.0.0/8 / ::1)."""
    import ipaddress
    h = str(host or "").strip().strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _warn_unverified_direct_tls(host: str, cert_path: str, key_path: str) -> None:
    """LOUD startup notice: direct WS binds a non-loopback address with unverified-by-default TLS.

    The listener serves a self-signed cert (auto-generated unless COOLEMS_DIRECT_WS_CERT_PATH
    is set) while CLIENTs verify it only when configured (COOLEMS_DIRECT_VERIFY_SSL_CERTS /
    direct_cert_pin_fingerprint): encrypted but unauthenticated - an on-path attacker on a
    shared/routed network can impersonate this SERVER and steal the API key from the first
    auth frame. On a trusted LAN this is the documented trade-off. ERROR level on purpose:
    the default LOG_MODE ("min") drops WARNING records at the logger level, and this is the
    one line an operator must not miss. Prints the certificate's SHA-256 pin.
    """
    from .ssl_context import direct_ws_cert_fingerprint
    pin = direct_ws_cert_fingerprint(cert_path, key_path)
    what = ("the auto-generated self-signed certificate" if not (cert_path and key_path)
            else "its TLS certificate")
    pin_hint = (f'set direct_cert_pin_fingerprint="{pin}" in CLIENT/client_config/settings.json'
                if pin else "set direct_cert_pin_fingerprint in CLIENT/client_config/settings.json")
    logger.error(
        "[SERVER][SECURITY] Direct WS listener binds %s (not loopback) and serves %s, which "
        "CLIENTs do NOT verify by default (COOLEMS_DIRECT_VERIFY_SSL_CERTS=False, no "
        "direct_cert_pin_fingerprint). The link is encrypted but unauthenticated: on a shared or "
        "routed network an on-path attacker can impersonate this SERVER and capture the API key "
        "from the first auth frame. On a trusted LAN this is the documented trade-off. To pin this "
        "certificate %s (or enable CA verification with COOLEMS_DIRECT_VERIFY_SSL_CERTS=True + "
        "CLIENT/certs/server_ca.crt).",
        host, what, pin_hint,
    )


class CoolemsServerProvider(BaseProvider):

    def __init__(self, api_url: str, timeout: int = PROVIDER_DEFAULT_TIMEOUT):
        self._api_url = api_url
        self._timeout = timeout
        self._local_provider = None
        self._running = False  # Simple boolean flag for shutdown signaling (replaces threading.Event)

        # WebSocket relay state
        self._ws_connected = False

        # Smart auth gateway for profile-based permission enforcement
        from ...auth_gateway import AuthGateway
        self._auth_gateway = AuthGateway()

        # (2026-12 startup speed) Set the moment the TLS context is created and the port is
        # bound, so the caller (code.py, which launches the local CLIENT) can WAIT for the
        # real event instead of sleeping a guessed 2 s.
        self._listening_event: asyncio.Event = asyncio.Event()

        # asyncio task handles (replaces threads — stored properly so they can be cancelled)
        self._direct_ws_task: Optional[asyncio.Task] = None
        self._relay_brain_task: Optional[asyncio.Task] = None
        # L5 fix: explicit idle sentinel for the inactive mode so start_all_servers()
        # never passes an anonymous asyncio.sleep(float('inf')) coroutine into gather
        # (those were only ever cleaned up by GC on cancel). Created in
        # start_all_servers(), cancelled explicitly in stop_all_servers().
        self._idle_sentinel_task: Optional[asyncio.Task] = None

        # (2026-09-08 multi-chat) chat request queue + worker pool over the llama backend registry.
        # Created lazily on the boot event loop by _ensure_chat_queue(); unit tests may build their own.
        self._chat_queue = None
        self._worker_pool = None

        # (2026-12 boot speed) Chat queue + fleet discovery warm up in the BACKGROUND, so
        # start_all_servers() can bind the port first. _fleet_discovery_pending marks a
        # registry published from config whose probe wave has not run yet.
        self._chat_boot_task: Optional[asyncio.Task] = None
        self._fleet_discovery_pending = False

    @property
    def name(self): return "coolems_server"

    @property
    def api_url(self): return self._api_url

    # --- Lazy init local backend provider (llama.cpp or Strata) ---

    def _get_local_provider(self):
        """The local inference backend this relay talks to, chosen by config.SERVER_BACKEND.

        "strata" -> StrataProvider (same wire format, Bearer key, attach-only),
        "deepseek" -> DeepSeekProvider, "openai" -> OpenAIProvider (hosted APIs, own
        payload/response transform, attach-only), "llama" -> LlamaProvider. "dynamic" also
        maps to LlamaProvider: chat
        routing goes through the mixed registry + worker pool, so this handle only does the
        local GGUF disk scan and OCR.
        """
        if self._local_provider is None:
            import config
            backend = getattr(config, "SERVER_BACKEND", "llama")
            if backend == "strata":
                from ..strata.provider import StrataProvider
                self._local_provider = StrataProvider(self._api_url, self._timeout)
                logger.info(f"[SERVER] Local StrataProvider initialized at {self._api_url} "
                            f"(attach-only; auth={'Bearer key' if self._local_provider.headers else 'none'})")
            elif backend == "deepseek":
                from ..deepseek.provider import DeepSeekProvider
                self._local_provider = DeepSeekProvider(self._api_url, self._timeout)
                logger.info(f"[SERVER] Local DeepSeekProvider initialized at {self._api_url} "
                            f"(hosted API, attach-only; auth={'Bearer key' if self._local_provider.headers else 'none'})")
            elif backend == "openai":
                from ..openai.provider import OpenAIProvider
                self._local_provider = OpenAIProvider(self._api_url, self._timeout)
                logger.info(f"[SERVER] Local OpenAIProvider initialized at {self._api_url} "
                            f"(hosted API, attach-only; auth={'Bearer key' if self._local_provider.headers else 'none'})")
            else:
                from ..llama.provider import LlamaProvider
                self._local_provider = LlamaProvider(self._api_url, self._timeout)
                logger.info(f"[SERVER] Local LlamaProvider initialized at {self._api_url}")
        return self._local_provider

    # --- Chat relay methods (delegate to split modules) ---

    async def _relay_chat_websocket_direct(self, msg: dict, ws):
        """Delegate to chat_relay module."""
        await relay_chat_websocket_direct(self, msg, ws)

    async def _relay_chat_websocket(self, msg: dict, ws, user_info=None):
        """Delegate to chat_relay module.

             *user_info* is the RELAYED CLIENT's resolved profile; it drives
            per-client tool-schema filtering and response routing inside relay_chat_websocket().
        """
        await relay_chat_websocket(self, msg, ws, user_info)

    # --- Direct WebSocket Server (SECURE MODE - TLS encrypted + Auth + Profile Enforcement) ---

    async def _run_direct_ws_server(self):
        """Start the direct WebSocket server with TLS encryption. Runs as asyncio.Task on main loop."""
        import websockets

        from config import (
            COOLEMS_DIRECT_WS_PORT,
            COOLEMS_DIRECT_WS_CERT_PATH,
            COOLEMS_DIRECT_WS_KEY_PATH, WEB_RELAY_MAX_MESSAGE_SIZE,
            WEB_RELAY_HEARTBEAT_INTERVAL, WEB_RELAY_HEARTBEAT_TIMEOUT,
        )

        host = COOLEMS_SERVER_HOST
        port = COOLEMS_DIRECT_WS_PORT

        ssl_context = None
        # TLS always enabled
        try:
            ssl_context = _create_direct_ws_ssl_context(COOLEMS_DIRECT_WS_CERT_PATH, COOLEMS_DIRECT_WS_KEY_PATH)
        except Exception as e:
            logger.critical(f"[SERVER] TLS initialization FAILED - refusing to start without encryption: {e}")
            raise RuntimeError("Cannot start coolems_server: TLS/SSL certificate generation failed. "
                             "Ensure 'cryptography' package is installed and config directory is writable.") from e

        # (2026-12-01 port rescue) WinError 10048 / EADDRINUSE used to kill startup with a
        # raw traceback. Now: on bind conflict, port_rescue reports everything readable about
        # the app holding the port and the OPERATOR chooses - [K]ill it and retry, or exit.
        # Other exceptions keep the old behavior (log + return -> fail-fast in start_all_servers).
        from .port_rescue import is_port_bind_conflict, resolve_port_conflict

        max_bind_attempts = 3
        tls_notice_logged = False
        for attempt in range(1, max_bind_attempts + 1):
            try:
                async with websockets.serve(
                    self._handle_direct_ws_client,
                    host, port,
                    ssl=ssl_context,
                    max_size=WEB_RELAY_MAX_MESSAGE_SIZE,
                    ping_interval=WEB_RELAY_HEARTBEAT_INTERVAL,
                    ping_timeout=WEB_RELAY_HEARTBEAT_TIMEOUT,
                ) as server:  # noqa: F841 - binding keeps the serving context alive for the loop below
                    scheme = "wss" if ssl_context else "ws"
                    lifecycle(logger, "[SERVER] Listening on %s://%s:%s (boot took %.1fs)",
                              scheme, host, port, time.monotonic() - _MODULE_T0)
                    self._listening_event.set()

                    # (2026-12-18 H1) LOUD startup notice when this listener is reachable from
                    # other machines: CLIENTs do NOT verify the self-signed cert by default.
                    if not tls_notice_logged and not _is_loopback_host(host):
                        tls_notice_logged = True
                        _warn_unverified_direct_tls(host, COOLEMS_DIRECT_WS_CERT_PATH, COOLEMS_DIRECT_WS_KEY_PATH)

                    # Run until shutdown flag is set
                    while self._running:
                        await asyncio.sleep(1)
                return  # _running cleared -> normal shutdown

            except asyncio.CancelledError:
                raise  # shutdown path: never swallow
            except Exception as e:
                if is_port_bind_conflict(e) and attempt < max_bind_attempts:
                    logger.warning(f"[SERVER] Port {port} busy (attempt {attempt}/{max_bind_attempts})")
                    if await resolve_port_conflict(port, attempt):
                        continue  # operator freed the port - retry the bind
                logger.error(f"[SERVER] Direct WS server error: {e}", exc_info=True)
                return

    async def _handle_direct_ws_client(self, ws):
        """Delegate to ws_client_handler module."""
        await handle_direct_ws_client(ws, self)

    # --- WebSocket Relay Brain Mode ---

    async def _connect_to_web_relay(self):
        """Delegate to ws_brain_relay module."""
        await connect_to_web_relay(self)

    # --- Server Lifecycle Management (asyncio Tasks — no threads) ---

    async def _ensure_llm_healthy(self):
        """Start the local LLM backend and wait until it reports healthy. Returns True/False.

        Called from the boot sequence (code.py wraps init in asyncio.run). WebSocket tasks are
        started later by provider.start_all_servers().
        """
        import config
        if getattr(config, "SERVER_BACKEND", "llama") == "dynamic":
            return await self._ensure_dynamic_backend_healthy()

        local = self._get_local_provider()
        ok = await local.start_server()

        healthy = False
        for i in range(10):
            healthy, _, models = await local.health_check(force=True)
            if healthy:
                lifecycle(logger, "[SERVER] LLM healthy with %d model(s)", len(models))
                break
            await asyncio.sleep(2 ** min(i, 3))
        if not healthy:
            logger.warning("[SERVER] LLM not healthy within timeout")

        # Report the ACTUAL readiness: spawn success alone is not enough - if the
        # health loop never saw a healthy backend, callers must know (they treat
        # True as "ready").
        return ok and healthy

    async def _ensure_dynamic_backend_healthy(self) -> bool:
        """Publish the mixed llama+strata+deepseek+openai registry WITHOUT probing it.

        SERVER_BACKEND="dynamic" enumerates every endpoint in the four config files at once.
        It is ATTACH-ONLY: nothing is ever spawned, so if no endpoint is already up the fleet
        simply reports unhealthy and the picker grays out every model. Chat routing stays
        per-backend through the worker pool.

        (2026-12 boot speed) Discovery is the slowest boot step - a down endpoint costs its
        full connect timeout and a blackholed host up to 5 s - and NOTHING about it is needed
        to bind the port. The registry is therefore published from config alone here and the
        probe wave runs on the serving loop right after the socket exists
        (_ensure_chat_queue -> start_all). Clients that connect inside that window wait for
        the chat queue (server_queue.wait_queue) instead of being refused.
        """
        from ..llama.backend_registry import LlmBackendRegistry, set_registry

        reg = LlmBackendRegistry.from_config(kind="dynamic")
        set_registry(reg)
        self._fleet_discovery_pending = True
        lifecycle(logger, "[SERVER] Dynamic fleet loaded from config (%d endpoint(s), %d "
                          "node(s)) - discovery runs after the port binds",
                  len(reg.endpoints), len(reg.backends))
        return True

    async def start_server(self) -> bool:
        """Async entry point — called from the boot sequence (code.py asyncio.run(_boot())).

        Starts the local llama.cpp server and verifies health. Returns quickly so
        initialization can continue. WebSocket tasks are started later by code.py
        via await provider.start_all_servers()."""
        return await self._ensure_llm_healthy()

    # --- (2026-09-08 multi-chat) chat queue + worker pool lifecycle -----------------

    async def _ensure_chat_queue(self) -> None:
        """Discover the fleet, then create the request queue and the worker pool (idempotent).

        Runs on the SERVING event loop and in the BACKGROUND (start_all_servers creates it
        after the port is bound): the queue Condition, HTTP pool, health poller and workers
        all bind to this loop.

        This is the ONE discovery wave. Boot publishes the registry from config only, so the
        fleet is probed exactly once here - in parallel, on the loop that keeps polling. A
        second, reduced probe wave right after boot only re-paid every reachable node's round
        trip for values it had just learned.
        """
        if self._chat_queue is not None:
            return

        from app.server_queue import RequestQueue, WorkerPool, set_queue, set_worker_pool
        from ..llama.backend_registry import get_registry

        reg = get_registry()
        if reg is None:
            # No registry means no backend could have been started. Do NOT publish a
            # queue: requests would enqueue and never run. Clients get the clear
            # "request queue unavailable" error instead of hanging.
            logger.error(
                "[SERVER] LLM backend registry missing at queue init - refusing to create "
                "a chat queue (every request would hang). Check the LLM startup logs."
            )
            set_queue(None)
            set_worker_pool(None)
            return

        if self._fleet_discovery_pending:
            ok = await reg.start_all()
            self._fleet_discovery_pending = False
            if not ok:
                logger.error(
                    "[SERVER] No %s endpoint is healthy - chat stays refused until one "
                    "endpoint answers (llama /props, strata /health + /props, or hosted /models)",
                    reg.backend_noun(),
                )
            lifecycle(logger, "[SERVER] Fleet discovery finished (%d healthy node(s))",
                      len(reg.healthy_backends()))
        reg.start_health_poller(interval_sec=HEALTH_CHECK_INTERVAL_SEC)

        # (2026-11 strata outage) push live fleet health to attached clients on every
        # health transition + poller heartbeat, so an open outage dialog updates in place.
        from .fleet_status import get_hub
        reg.add_health_change_listener(lambda snapshot: get_hub().broadcast(self, snapshot))

        queue = RequestQueue()
        pool = WorkerPool(reg, queue)
        pool.start()
        # Publish the queue LAST: wait_queue() releases a waiting chat request only once
        # workers are already polling their groups.
        set_queue(queue)
        set_worker_pool(pool)
        self._chat_queue = queue
        self._worker_pool = pool

        queue.start_stats_logger()
        lifecycle(logger, "[SERVER] Chat request queue ready (per-slot workers start on demand)")

    async def _stop_chat_queue(self) -> None:
        """Stop workers, drain the backlog and clear singletons (shutdown path)."""
        aborted = 0
        if self._worker_pool is not None:
            await self._worker_pool.stop()
            self._worker_pool = None
        if self._chat_queue is not None:
            # abort anything still queued so no worker wakes up mid-shutdown
            aborted = await self._chat_queue.drain_and_cancel_all()
            self._chat_queue.stop_stats_logger()
            self._chat_queue = None
        from app.server_queue import set_queue, set_worker_pool

        set_queue(None)
        set_worker_pool(None)
        if aborted:
            logger.info("[SERVER] Aborted %d queued chat request(s) during shutdown", aborted)

    async def wait_listening(self, timeout: float = 15.0) -> bool:
        """Wait until the direct WS server has actually bound its port.

        Returns True when the port is bound, False on timeout (the caller may continue -
        the server task keeps trying and reports its own errors). Used by code.py instead
        of a fixed sleep before launching the local CLIENT.

        In WEB-RELAY mode this process binds NO local port at all - the brain task dials
        OUT to the relay - so _listening_event is never set and the caller would sit out
        the whole timeout on every boot. There is nothing to wait for: return at once.
        """
        if USE_WEB_SERVER:
            return True
        try:
            await asyncio.wait_for(self._listening_event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    @staticmethod
    def _on_chat_boot_done(task: asyncio.Task) -> None:
        """Report a warm-up failure instead of losing it in the task's exception slot.

        Chat requests then wait out wait_queue()'s timeout, so the reason must be in the log.
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.critical("[SERVER] Chat queue warm-up failed - chat requests will be "
                            "refused: %s", exc, exc_info=exc)

    async def start_all_servers(self) -> bool:
        """Async entry point — called from code.py's _run_coolems_server_async (async context).

        Creates WebSocket tasks on the current event loop and awaits them forever
        until cancelled by stop_all_servers(). Assumes LLM is already started/healthy
        """
        # 1. Set running flag and create WebSocket tasks
        self._running = True

        if USE_WEB_SERVER:
            # Connect to external web relay as brain server
            lifecycle(logger, "[SERVER] Connecting to the external web relay: %s", USE_WEB_SERVER)
            self._relay_brain_task = asyncio.create_task(
                self._connect_to_web_relay(), name="coolems-ws-brain"
            )
        else:
            # Start Direct WebSocket server with TLS (secure PC-to-PC) — ALWAYS ON when not using web relay
            # (2026-11 review fix A5) Read the attribute off the config MODULE, not a value
            # snapshot: code.py's _apply_port_override() mutates config.COOLEMS_DIRECT_WS_PORT
            # after this module was imported, so `from config import COOLEMS_DIRECT_WS_PORT`
            # would bind the pre-override number and the banner here could name a port that
            # _run_direct_ws_server() (line ~137, attribute read) does not bind. Attribute
            # access keeps banner and bind in agreement regardless of import order.
            import config as _cfg
            lifecycle(logger, "[SERVER] Direct WebSocket mode on port %s (TLS encrypted)",
                      _cfg.COOLEMS_DIRECT_WS_PORT)
            self._direct_ws_task = asyncio.create_task(
                self._run_direct_ws_server(), name="coolems-direct-ws"
            )

        # 1b. (2026-12 boot speed) BIND FIRST: the socket task above is already scheduled, so
        # the port opens now and the chat queue + fleet discovery warm up BEHIND it. A chat
        # request that arrives inside that window waits on server_queue.wait_queue() instead
        # of being refused, and code.py can launch the local CLIENT the moment the port is up.
        self._chat_boot_task = asyncio.create_task(
            self._ensure_chat_queue(), name="coolems-chat-boot"
        )
        self._chat_boot_task.add_done_callback(self._on_chat_boot_done)

        # 2. Await both tasks forever (until cancelled by stop_all_servers)
        # L5 fix: the inactive mode gets an explicit, named sentinel task instead of
        # anonymous asyncio.sleep(float('inf')) coroutines — it is tracked on self and
        # cancelled explicitly in stop_all_servers() rather than only GC'd on cancel.
        if not self._direct_ws_task and not self._relay_brain_task:
            raise RuntimeError("start_all_servers(): no WebSocket mode selected")

        if self._idle_sentinel_task and not self._idle_sentinel_task.done():
            self._idle_sentinel_task.cancel()  # defensive: re-entry safety
        self._idle_sentinel_task = asyncio.create_task(
            asyncio.sleep(float('inf')), name="coolems-idle-sentinel"
        )

        # 2b. Await until an ACTIVE server task terminates (FIRST_COMPLETED).
        #     (2026-10-11 fix) The idle sentinel must NOT be awaited: if the real
        #     task dies (TLS init failure, port in use), gather() on
        #     (real_task, infinite_sentinel) would hang forever with no listener.
        #     asyncio.wait() over only the active tasks fails fast instead.
        active_tasks = [t for t in (self._direct_ws_task, self._relay_brain_task) if t is not None]

        try:
            done, _pending = await asyncio.wait(active_tasks, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            logger.info("[SERVER] Server tasks cancelled (shutdown)")
            return True  # code.py finally -> stop_all_servers()

        # A real server task ended. Distinguish shutdown-cancel vs genuine death.
        died = False
        for t in done:
            if t.cancelled():
                continue  # normal shutdown path (stop_all_servers cancelled it)
            exc = t.exception()
            if exc is not None:
                logger.critical(f"[SERVER] {t.get_name()} died with unhandled exception - exiting", exc_info=exc)
                raise exc  # fail fast: non-zero exit; code.py finally still runs stop_all_servers()
            logger.critical(f"[SERVER] {t.get_name()} exited without error - server NOT listening; exiting")
            died = True

        if not died:
            return True  # every done task was cancelled -> clean shutdown

        raise RuntimeError("start_all_servers(): active WebSocket task terminated unexpectedly")

    async def stop_all_servers(self) -> None:
        """Gracefully shut down all server tasks and the local LLM.

        Cancels both WebSocket tasks with a timeout, unloads the model, and closes
        the shared HTTP client pool to release pooled connections.
        Must be called from within an async context (on the same event loop as tasks).
        """
        logger.info("[SERVER] Stopping all servers...")
        self._running = False

        # Stop rate limiter cleanup task first (proper lifecycle management)
        await rate_limiter.stop()

        # (2026-09-08 multi-chat) stop the worker pool + drain the queue first
        await self._stop_chat_queue()

        # Cancel WebSocket tasks with timeout
        tasks_to_cancel = []
        if self._direct_ws_task and not self._direct_ws_task.done():
            tasks_to_cancel.append(self._direct_ws_task)
        if self._relay_brain_task and not self._relay_brain_task.done():
            tasks_to_cancel.append(self._relay_brain_task)
        # L5 fix: cancel the idle sentinel explicitly (it is a real Task now,
        # not an anonymous coroutine abandoned to GC).
        if self._idle_sentinel_task and not self._idle_sentinel_task.done():
            tasks_to_cancel.append(self._idle_sentinel_task)
        # (2026-12 boot speed) a still-running warm-up must not outlive the server
        if self._chat_boot_task and not self._chat_boot_task.done():
            tasks_to_cancel.append(self._chat_boot_task)

        for task in tasks_to_cancel:
            task.cancel()
        if tasks_to_cancel:
            logger.debug("[SERVER] Cancelling %d task(s): %s",
                         len(tasks_to_cancel), ", ".join(t.get_name() for t in tasks_to_cancel))

        # Wait for tasks to finish with timeout (on current event loop)
        if tasks_to_cancel:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks_to_cancel, return_exceptions=True),
                    timeout=5.0
                )
            except asyncio.TimeoutError:
                logger.warning("[SERVER] Task cleanup timed out - forcing exit")
            except Exception as e:
                logger.warning(f"[SERVER] Task cleanup issue: {e}")

        # Unload local LLM model and close HTTP client pool
        if self._local_provider:
            self._local_provider.unload_model(None)
            await self._local_provider.close()  # Close shared httpx/requests pools

        logger.info("[SERVER] All servers stopped.")

    def stop_server(self) -> None:
        """Synchronous no-op required by the BaseProvider interface.

        Shutdown is the async path: stop_all_servers(), called from
        code.py's _run_coolems_server_async.
        """
        logger.debug("[SERVER] stop_server() called — no-op, shutdown handled by async path")

    # --- BaseProvider Interface (all delegate to local LlamaProvider) ---

    async def chat_stream(
        self, model: str, messages: List[Dict], websocket: Any,
        temperature: float = 0.7, enable_thinking=None,
        conv_id: str = None, tools: list = None,
        stop_event: Optional[asyncio.Event] = None,
        context_window: Optional[int] = None,
    ) -> Tuple[str, TokenStats]:
        """chat_stream for the local UI (same PC) - delegates to the local backend provider.

        enable_thinking accepts a bool or a canonical thinking level.
        """
        return await self._get_local_provider().chat_stream(
            model=model, messages=messages, websocket=websocket,
            temperature=temperature, enable_thinking=enable_thinking,
            conv_id=conv_id, tools=tools, stop_event=stop_event,
            context_window=context_window,
        )

    async def chat_non_streaming(self, model: str, messages: List[Dict],
                                  temperature: float = 0.7,
                                  enable_thinking=None) -> str:
        return await self._get_local_provider().chat_non_streaming(
            model=model, messages=messages, temperature=temperature,
            enable_thinking=enable_thinking,
        )

    def build_payload(self, model: str, messages: List[Dict], *, stream: bool = True,
                      temperature: float = 0.7, enable_thinking=None,
                      tools: list = None) -> Dict:
        """Build a backend payload. enable_thinking is a bool or a canonical thinking level;
        the serving endpoint's ThinkingPolicy translates a level into chat_template_kwargs.
        """
        return self._get_local_provider().build_payload(
            model=model, messages=messages, stream=stream,
            temperature=temperature, tools=tools, enable_thinking=enable_thinking,
        )

    async def health_check(self, force: bool = False) -> Tuple[bool, str, List[str]]:
        import config
        if getattr(config, "SERVER_BACKEND", "llama") != "dynamic":
            return await self._get_local_provider().health_check(force=force)
        from ..llama.backend_registry import get_registry
        reg = get_registry()
        if reg is None:
            return False, "dynamic backend registry not initialized", []
        if reg.healthy_backends():
            names = sorted({
                b.model_label or b.model_key for b in reg.backends.values() if b.healthy
            })
            return True, "", names
        return False, "no dynamic backend is healthy", []

    async def get_current_model(self, force: bool = False):
        """Currently loaded model from the local backend, via _get_local_provider() so a call
        before the first chat still answers. For the dynamic fleet, the first healthy backend's
        model is reported (routing picks a node per request; nothing is globally "loaded").
        """
        import config
        if getattr(config, "SERVER_BACKEND", "llama") != "dynamic":
            return await self._get_local_provider().get_current_model(force=force)
        from ..llama.backend_registry import get_registry
        reg = get_registry()
        if reg is None:
            return None
        for b in reg.backends.values():
            if b.healthy:
                return b.model_label or b.model_key or None
        return None

    async def get_balance_for_model(self, model: str) -> Optional[Dict]:
        """(2026-11 balance chip) Balance of the provider that serves *model*.

        Resolves model -> backend(s) via the registry; hosted backends (deepseek/
        openai) know their own account, local ones have no billable balance (None).
        Never raises - a balance lookup must not disturb a running turn.
        """
        try:
            from ..llama.backend_registry import get_registry
            reg = get_registry()
            if reg is not None:
                for b in reg.backends_for_model(model or ""):
                    if b.kind in ("deepseek", "openai"):
                        provider = b.provider()
                        if provider is not None:
                            return await provider.get_balance()
                # dynamic fleet not yet probed: ask the local backend's provider
                local = self._get_local_provider()
                if getattr(local, "name", "") in ("deepseek", "openai"):
                    return await local.get_balance()
        except Exception as e:
            logger.warning("[SERVER] balance lookup for %r failed: %s", model, e)
        return None

    async def get_models_list(self) -> List[Dict]:
        return await self._get_local_provider().get_models_list()

    def unload_model(self, model: str):
        if self._local_provider: self._local_provider.unload_model(model)

    def reload_model(self, model: str):
        if self._local_provider: self._local_provider.reload_model(model)

    def status_message(self, error: Exception, model_name: str = None,
                       timeout: int = None) -> str:
        return self._get_local_provider().status_message(
            error, model_name=model_name, timeout=timeout
        )

    async def ocr_transcribe(self, image_base64: str, ocr_models: List[str]) -> str:
        return await self._local_provider.ocr_transcribe(
            image_base64=image_base64, ocr_models=ocr_models
        ) if self._local_provider else ""