"""StrataProvider - the SERVER talking to a Strata inference endpoint.

config.SERVER_BACKEND picks the local engine behind the relay brain: "strata" or
"llama". Everything around generation (WebSocket relay, chat queue, worker pool, auth
profiles, streaming frames, token stats, stop button) is shared; only the HTTP peer and
its lifecycle differ. Strata answers the same OpenAI/llama.cpp-compatible surface:
/health, /props, /v1/models and /v1/chat/completions (SSE with delta.content,
delta.reasoning_content, usage), so payload building, SSE parsing and token stats are
reused. Differences: Bearer auth and attach-only lifecycle (Strata owns its model).
"""

import asyncio
import logging
import os
import time
from urllib.parse import urlparse
from typing import Any, Dict, List, Optional, Tuple

from config import (
    HEALTH_CHECK_INTERVAL_SEC,
    PROVIDER_DEFAULT_TIMEOUT,
    strata_auth_headers,
)

from ..llama.provider import LlamaProvider
from ..llama.health import HealthChecker
from ..llama.http_client import get_async_client
from ..llama.streaming import chat_stream as _chat_stream
from ..llama.non_streaming import chat_non_streaming as _chat_non_streaming
from ..llama.server import get_current_model as _get_current_model
from ..llama.model_identity import model_key as model_key_of
from ..llama.vision_support import VisionNotAvailableError
from ..llama.errors import BackendUnavailableError, ContextWindowExceededError

logger = logging.getLogger("COOLEMS.Provider.Strata")

# How long a /health capability answer (images:true/false) is trusted before we re-probe.
# Cheaper than probing on every image-bearing request.
_VISION_PROBE_TTL_SEC = 30.0


class StrataProvider(LlamaProvider):
    """Strata API provider — same wire format as llama.cpp, Bearer-authenticated, attach-only."""

    def __init__(self, api_url: str, timeout: int = PROVIDER_DEFAULT_TIMEOUT,
                 headers: Optional[dict] = None):
        """Args:
            api_url: Strata base URL (config.STRATA_URL or a strata_servers.json entry).
            timeout: Generation budget in seconds (same budget as the llama path).
            headers: Auth headers for this endpoint; None falls back to config.STRATA_API_KEY,
                     then env STRATA_API_KEY (no key = /health works, /props and chat answer 401).
        """
        super().__init__(api_url, timeout)
        if headers is None:
            headers = strata_headers_for(api_url)
        self._headers = headers
        # Replace the llama health checker: its /health + /v1/models probes must carry auth,
        # and their outcomes should name Strata rather than llama.cpp.
        self._health = HealthChecker(api_url, HEALTH_CHECK_INTERVAL_SEC, headers=self._headers,
                                     label="Strata")
        self._images_enabled: Optional[bool] = None
        self._images_checked_at: float = 0.0
        # Last probe outcome: "explicit" (200 + images:false from /health) vs
        # "probe_failed" (non-200 / exception). _vision_error words the refusal
        # differently for the two: an explicit false is a projector-not-enabled
        # fact; a probe failure must not claim the endpoint said images:false.
        self._images_probe_state: str = "probe_failed"

    @property
    def name(self) -> str:
        return "strata"

    @property
    def headers(self) -> Optional[dict]:
        """The auth headers this endpoint is called with (None = no key configured)."""
        return self._headers

    def _strata_error(self, exc: Exception) -> Exception:
        """Re-word a llama.cpp-flavoured failure to talk about Strata.

        streaming.py / non_streaming.py raise llama-server-worded messages that chat_relay
        forwards to the CLIENT; only the engine names are swapped and the HTTP detail is kept
        verbatim. Messages already mentioning Strata pass through untouched.
        """
        text = str(exc)
        if "Strata" in text or "strata" in text:
            return exc
        reworded = text.replace("llama.cpp", "Strata").replace("llama-server", "Strata")
        if isinstance(exc, BackendUnavailableError):
            # Preserve the recoverable signal (model / oom / retry hint) through the reword,
            # so the SERVER still tags the outage frame and the CLIENT still resumes it.
            return BackendUnavailableError(
                reworded,
                model=getattr(exc, "model", None),
                retry_after_sec=getattr(exc, "retry_after_sec", None),
                oom=bool(getattr(exc, "oom", False)),
                reason=getattr(exc, "reason", "") or reworded,
            )
        if isinstance(exc, ContextWindowExceededError):
            # Preserve the typed signal AND its numbers (prompt_tokens / context_window)
            # through the reword, so run_chat_core still tags the frame and the CLIENT can
            # trim/switch. A bare type(exc)(reworded) would drop both fields.
            return ContextWindowExceededError(
                reworded,
                model=getattr(exc, "model", None),
                prompt_tokens=getattr(exc, "prompt_tokens", None),
                context_window=getattr(exc, "context_window", None),
                reason=getattr(exc, "reason", "") or reworded,
            )
        if isinstance(exc, ConnectionError):
            reworded += (f" Start Strata - the brain attaches to it and never spawns it "
                         f"(GET {self._api_url}/health should answer ok).")
        if isinstance(exc, (ConnectionError, TimeoutError, RuntimeError, FileNotFoundError)):
            return type(exc)(reworded)
        return exc

    # ---- chat_stream ------------------------------------------------------

    async def chat_stream(
        self,
        model: str,
        messages: List[Dict],
        websocket: Any,
        temperature: float = 0.7,
        enable_thinking=None,
        conv_id: str = None,
        tools: list = None,
        stop_event: Optional[asyncio.Event] = None,
        context_window: Optional[int] = None,
    ) -> Tuple[str, Any]:
        """Stream chat completions from Strata (SSE) through the llama.cpp stream machinery.

        Adds Bearer headers, a vision capability check, provider_name="strata" in TokenStats and
        Strata-worded failures (_strata_error); context guard, model guard, stall watchdog,
        stop_event, reasoning frames and token counts are the shared path.

        enable_thinking: bool or canonical level "none"/"low"/"medium"/"high"; a level is
        translated by the serving endpoint's ThinkingPolicy (its /props chat_template).
        """
        if self._has_image_content(messages) and not await self._strata_images_enabled():
            raise self._vision_error(model)
        try:
            return await _chat_stream(
                api_url=self._api_url,
                timeout=self._timeout,
                model=model,
                messages=messages,
                websocket=websocket,
                temperature=temperature,
                enable_thinking=enable_thinking,
                conv_id=conv_id,
                tools=tools,
                stop_event=stop_event,
                context_window=context_window,
                headers=self._headers,
                provider_name="strata",
            )
        except Exception as exc:  # noqa: BLE001 - re-worded below, never swallowed
            raise self._strata_error(exc) from exc

    # ---- chat_non_streaming -----------------------------------------------

    async def chat_non_streaming(
        self,
        model: str,
        messages: List[Dict],
        temperature: float = 0.7,
        enable_thinking=None,
    ) -> str:
        """Non-streaming completion against Strata (same payload, Bearer headers).
        enable_thinking accepts a canonical thinking level string.
        """
        if self._has_image_content(messages) and not await self._strata_images_enabled():
            raise self._vision_error(model)
        try:
            return await _chat_non_streaming(
                api_url=self._api_url,
                timeout=self._timeout,
                model=model,
                messages=messages,
                temperature=temperature,
                headers=self._headers,
                thinking_mode=enable_thinking if isinstance(enable_thinking, str) else None,
                # Strata's MODEL_CARD_SAMPLING picks thinking vs non-thinking sampling per
                # model; the app's temperature/top_p defaults would override it.
                omit_sampling=True,
            )
        except Exception as exc:  # noqa: BLE001 - re-worded below, never swallowed
            raise self._strata_error(exc) from exc

    # ---- model listing ----------------------------------------------------

    async def get_models_list(self) -> List[Dict]:
        """Models served by this endpoint from /v1/models - no disk scan.

        Alias ids alongside the canonical one route to model groups with no workers, so only
        canonical ids are advertised; the catalog merges these with the registry's groups.
        """
        models: List[Dict] = []
        seen_keys: set = set()
        try:
            client = await get_async_client()
            resp = await client.get(f"{self._api_url}/v1/models", headers=self._headers)
            if resp.status_code != 200:
                logger.warning("[STRATA] %s/v1/models returned HTTP %s - no strata models listed "
                               "(check the API key)", self._api_url, resp.status_code)
                return models
            for m in resp.json().get("data", []):
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id") or "").strip()
                if not mid or m.get("alias_of"):
                    continue
                key = model_key_of(mid)
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                models.append({
                    "name": mid,
                    "folder": "strata",
                    "size": 0,
                    "on_disk": False,
                    "loaded": False,
                })
        except Exception as e:
            logger.warning("[STRATA] Could not list models from %s: %s", self._api_url, e)
        logger.debug("[STRATA] Serving %d model(s): %s", len(models),
                     ", ".join(m["name"] for m in models) or "(none)")
        return models

    async def get_current_model(self, force: bool = False) -> Optional[str]:
        """Currently loaded model id, via /v1/models (Bearer headers) + the per-URL cache."""
        return await _get_current_model(self._api_url, force=force, headers=self._headers)

    # ---- vision capability ------------------------------------------------

    @staticmethod
    def _has_image_content(messages: List[Dict]) -> bool:
        """True if any message carries image content (Ollama 'images' or OpenAI image_url)."""
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            if msg.get("images"):
                return True
            content = msg.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        return True
        return False

    async def _strata_images_enabled(self) -> bool:
        """'s own capability answer from /health.images (cached, TTL above).

        /health needs no key, so this stays accurate even when chat is unauthenticated.
        """
        now = time.time()
        if self._images_enabled is not None and (now - self._images_checked_at) < _VISION_PROBE_TTL_SEC:
            return self._images_enabled
        enabled = False
        probe_state = "probe_failed"
        try:
            client = await get_async_client()
            resp = await client.get(f"{self._api_url}/health", headers=self._headers)
            if resp.status_code == 200:
                enabled = bool(resp.json().get("images", False))
                probe_state = "explicit"
            else:
                logger.debug("[STRATA] /health returned HTTP %s - treating vision as unavailable",
                             resp.status_code)
        except Exception as e:
            logger.debug("[STRATA] /health capability probe failed: %s", e)
        self._images_enabled = enabled
        self._images_probe_state = probe_state
        self._images_checked_at = now
        return enabled

    def _vision_error(self, model: str) -> VisionNotAvailableError:
        """Typed, client-renderable error for image input a endpoint cannot accept.

        Same exception type llama.cpp uses, so chat_relay logs one clean line and the
        CLIENT shows its "Vision Not Available" card without retrying forever.
        """
        if self._images_probe_state == "explicit":
            return VisionNotAvailableError(
                "I'm sorry, but vision is not available with the strata backend right now: this "
                "Strata endpoint reports images:false in /health, so its vision projector "
                "(vision encoder) is not enabled on the server. Restart Strata with the "
                "vision encoder enabled (--vision gpu / --vision cpu) so /health reports "
                "images:true, then send the image again.",
                model=model,
                reason="projector_not_enabled",
                detail=("Strata endpoint reports images:false in /health - the vision "
                        "projector (vision encoder) is not enabled on the server."),
            )
        return VisionNotAvailableError(
            "I'm sorry, but vision is not available with the strata backend right now: the "
            "/health capability probe failed, so image support could not be verified. "
            "Check that Strata is running and reports images:true in /health, then retry.",
            model=model,
            reason="probe_failed",
            detail="Strata /health capability probe failed; vision support could not be verified.",
        )

    # ---- OCR --------------------------------------------------------------

    async def ocr_transcribe(self, image_base64: str, ocr_models: List[str]) -> str:
        """OCR is a llama.cpp-only feature here: runs no dedicated OCR instance.

        Returns the "ERROR: …" string the OCR handler turns into a failed ocr_response
        frame (raising would only add a traceback for an expected condition).
        """
        logger.warning("[STRATA] OCR request refused - the strata backend runs no OCR model "
                       "(asked for: %s)", ", ".join(ocr_models or []) or "none")
        return ("ERROR: OCR is not available with the strata backend. Strata serves one chat "
                "model and has no dedicated OCR instance; switch config.SERVER_BACKEND to "
                "\"llama\" to use the OCR models from profiles.json.")

    # ---- unload/reload ----------------------------------------------------

    def unload_model(self, model: str) -> None:
        """No-op: Strata loads and unloads its own model; the brain never touches it."""
        logger.info("[STRATA] unload_model is a no-op - Strata owns its model lifecycle (%s)", model)

    def reload_model(self, model: str) -> None:
        """No-op: Strata loads and unloads its own model; the brain never touches it."""
        logger.info("[STRATA] reload_model is a no-op - Strata owns its model lifecycle (%s)", model)

    async def close(self) -> None:
        """Stop the strata registry (poller only — no process is ever killed) and release the pool."""
        from ..llama.backend_registry import get_registry
        reg = get_registry()
        if reg is not None:
            try:
                reg.stop_health_poller()
                await reg.stop_all()   # attach-only backends: nothing is terminated
            except Exception as e:
                logger.warning("[STRATA] Registry shutdown issue (ignored): %s", e)
        from ..llama.http_client import close_async_client
        await close_async_client()
        logger.info("[STRATA] StrataProvider closed - HTTP pool released (Strata process untouched)")

    # ---- status / error wording -------------------------------------------

    def status_message(self, error: Exception, model_name: str = None, timeout: int = None) -> str:
        """User-friendly wording (llama's status.py says 'llama.cpp' everywhere)."""
        from config import STRATA_URL

        error_str = str(error).lower()
        if "401" in error_str or "credentials" in error_str or "unauthorized" in error_str:
            return (
                "WARNING: Strata Rejected Our Credentials\n\n"
                "Strata requires a Bearer key for /props, /v1/models and chat completion.\n\n"
                "1. Put the key in config/strata_servers.json ('api_key'), or set\n"
                "   STRATA_API_KEY in config/config.py (the env variable works too)\n"
                "2. Check the endpoint is up: visit " + STRATA_URL + "/health\n\n"
                "Then send your message again."
            )
        if "connection" in error_str or "refused" in error_str:
            return (
                "WARNING: Strata Service Not Running\n\n"
                "The AI backend (Strata) is not responding. Please:\n\n"
                "1. Start Strata (its inference endpoint serves " + STRATA_URL + ")\n"
                "2. Check if running: visit " + STRATA_URL + "/health\n\n"
                "The SERVER never starts Strata itself - it only attaches to it.\n"
                "Once Strata is running, send your message again."
            )
        if "timeout" in error_str or "timed out" in error_str:
            time_info = f"({timeout} seconds)" if timeout else ""
            return (
                f"WARNING: Strata Response Timeout\n\n"
                f"The model took too long to respond {time_info}\n\n"
                "1. The request may be near Strata's context limit (--max-context)\n"
                "2. Check Strata's own logs / status page\n"
                "3. Close other workloads on that endpoint"
            )
        if "model" in error_str and ("not found" in error_str or "does not exist" in error_str):
            return (
                f"WARNING: Model Not Found\n\n"
                f"'{model_name}' is not served by this Strata endpoint.\n\n"
                "Check what it serves: visit " + STRATA_URL + "/v1/models (needs the API key),\n"
                "or see the fleet table in the SERVER log."
            )
        return (
            f"WARNING: Strata Error\n\n"
            f"An unexpected error occurred: {str(error)}\n\n"
            "1. Check if Strata is running (" + STRATA_URL + "/health)\n"
            "2. Check its API key in config/strata_servers.json\n"
            "3. Check logs for details"
        )

    # ---- lifecycle --------------------------------------------------------

    async def start_server(self) -> bool:
        """Attach to every configured Strata endpoint - never spawn.

        LlamaProvider.start_server() with kind="strata": the registry reads
        config/strata_servers.json, probes /health + /props (Bearer), reports the fleet table and
        keeps a health poller running. Strata's process is never launched or terminated here.
        """
        from ..llama.backend_registry import LlmBackendRegistry, set_registry

        reg = LlmBackendRegistry.from_config(kind="strata")
        set_registry(reg)
        ok = await reg.start_all()
        if ok:
            reg.start_health_poller(interval_sec=HEALTH_CHECK_INTERVAL_SEC)
        else:
            logger.error(
                "[STRATA] No Strata endpoint is healthy - start Strata locally and check the "
                "API key in config/strata_servers.json; chat stays refused until one answers "
                "/health AND /props"
            )
        return ok

    # ---- unload/reload ----------------------------------------------------
    # Inherited no-ops: Strata loads its model itself, and llama's node launcher is not
    # used at all in this mode.


def _endpoint_host_port(url: str) -> Optional[Tuple[str, Optional[int]]]:
    """(host, port) of an endpoint URL with loopback spellings unified.

    config.STRATA_URL says 'localhost' while a strata_servers.json entry says '127.0.0.1' -
    the same endpoint, so key lookup must not treat them as two hosts.
    """
    raw = (url or "").strip().rstrip("/")
    if not raw:
        return None
    if "://" not in raw:
        raw = "//" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "::1"):
        host = "127.0.0.1"
    if not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        port = None
    return (host, port)


def strata_headers_for(api_url: str) -> Optional[dict]:
    """Auth headers for one Strata endpoint.

    Key precedence: the 'api_key' of the strata_servers.json entry whose host:port matches
    *api_url*, then config.STRATA_API_KEY, then env STRATA_API_KEY. None when no key is set.
    """
    wanted = _endpoint_host_port(api_url)
    try:
        import config
        key = ""
        for inst in config.get_strata_server_instances():
            if _endpoint_host_port(inst.api_url) == wanted:
                if inst.api_key:
                    return strata_auth_headers(inst.api_key)
                break
        key = (getattr(config, "STRATA_API_KEY", "") or "").strip()
    except Exception as e:  # pragma: no cover - defensive: a broken config never blocks chat
        logger.debug("[STRATA] key lookup for %s failed: %s", api_url, e)
        key = ""
    if not key:
        key = (os.environ.get("STRATA_API_KEY") or "").strip()
    return strata_auth_headers(key)
