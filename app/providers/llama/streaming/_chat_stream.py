"""The llama.cpp streaming chat loop.

chat_stream() drives one SSE request end to end: thinking resolution, context-window guard,
pre-flight health + auto-restart, the SSE consumption loop (content/thinking/tool-call
accumulation with flush thresholds), and final TokenStats assembly. Helpers live in the
sibling _errors/_context_guard/_thinking/_sse modules.
"""
import asyncio
import json
import logging
import time
from typing import List, Dict, Any, Optional, Tuple

import httpx

from config import (
    CONTEXT_WINDOW_TOKENS,
    LLAMA_MIN_SAFE_MAX_TOKENS,
    STREAM_BUFFER_SIZE_CHARS,
    STREAM_BUFFER_SIZE_MSGS,
    STREAM_BUFFER_TIMEOUT_SEC,
    LLAMA_SERVER_MAX_NEW_TOKENS,
    LLAMA_STREAM_STALL_TIMEOUT_SEC,
    LLAMA_MODEL_STATE_TTL_SEC,
)

from ...stream_completion import StreamCompletion
from ...token_stats import TokenStats
from ..converter import convert_messages_for_vision
from ..payload import build_llama_payload
from ..request_model import request_model_for
from ..model_utils import _is_mmproj_file, normalize_model_name
from ..vision_support import VisionNotAvailableError, make_vision_error, _looks_like_mmproj_error
from ..http_client import get_async_client
from ..request_retry import stream_with_request_retry
from ..errors import BackendUnavailableError, ContextWindowExceededError
from .. import model_state

from ._errors import (
    _is_backend_unavailable,
    _is_context_window_exceeded,
    _parse_context_window_400,
)
from ._context_guard import (
    _TOKENIZE_PROBE_WINDOW_FRACTION,
    _prompt_text_for_tokenize,
    _count_prompt_tokens,
)
from ._thinking import _thinking_policy_for, _resolve_thinking, _demote_thinking
from ._sse import _iter_sse_with_stall

logger = logging.getLogger("COOLEMS.Provider.Llama.Streaming")


async def chat_stream(
    api_url: str,
    timeout: int,
    model: str,
    messages: List[Dict],
    websocket: Any,
    temperature: float = 0.7,
    enable_thinking: Any = False,
    conv_id: Optional[str] = None,
    tools: Optional[list] = None,
    stop_event: Optional[asyncio.Event] = None,
    context_window: Optional[int] = None,
    headers: Optional[dict] = None,
    provider_name: str = "llama",
    thinking_mode: Optional[str] = None,
) -> Tuple[str, TokenStats]:
    """Stream chat completions from llama.cpp via SSE, returning (response_str, TokenStats)
    with the real counts from the final response chunk (one TokenStats per call).

    thinking_mode: canonical level for this request - "none"/"low"/"medium"/"high",
    translated by the serving model's ThinkingPolicy into chat_template_kwargs. None/"" sends
    no thinking keys and leaves the display decision to enable_thinking.
    enable_thinking: bool (show reasoning) or the same level string; see _resolve_thinking.
    """

    window = int(context_window or CONTEXT_WINDOW_TOKENS)

    # The model id the endpoint accepts in the request body: its own /props.model_alias
    # when it serves the model under another name than the catalog file name (Strata does).
    upstream_model = request_model_for(api_url, model)

    # ---- THINKING: what the model is told vs what the UI shows ----
    # The policy comes from the backend that will answer, so the kwargs use the model's own
    # vocabulary; `think_display` decides whether reasoning_content reaches the UI.
    _thinking_mode, thinking_kwargs, think_display = _resolve_thinking(
        api_url, model, thinking_mode, enable_thinking)

    # Convert messages to OpenAI-compatible multimodal format
    messages = convert_messages_for_vision(messages)

    logger.info(f"Sending {len(messages)} message(s) to llama.cpp")

    # Log if images are present
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            image_count = sum(1 for c in content if isinstance(c, dict) and c.get("type") == "image_url")
            if image_count:
                logger.info(f"Message contains {image_count} image(s) for vision processing")

    full_response_parts = []
    content_buffer = ""
    think_buffer = ""
    message_counter = 0
    last_send_time = asyncio.get_running_loop().time()

    # Accumulator for tool_calls deltas (llama.cpp streams tool calls as deltas)
    accumulated_tool_calls = []

    # Variables to capture from the final SSE chunk
    prompt_tokens: int = 0
    completion_tokens: int = 0
    eval_duration_seconds: float = 0.0
    finish_reason: Optional[str] = None   # "stop" | "length" - set by llama.cpp on the last chunk

    # Track if generation was stopped by user
    was_stopped = False
    stream_completion = StreamCompletion()

    async def flush_content():
        """Flush the content buffer to the WebSocket client."""
        nonlocal content_buffer, message_counter, last_send_time
        if content_buffer and websocket:
            try:
                await websocket.send_text(json.dumps({
                    "type": "content",
                    "content": content_buffer
                }))
                content_buffer = ""
                message_counter = 0
                last_send_time = asyncio.get_running_loop().time()
            except Exception as e:
                logger.warning(f"Failed to send content buffer: {e}")
                raise

    async def flush_thinking():
        """Flush the thinking buffer to the WebSocket client."""
        nonlocal think_buffer
        if think_buffer and websocket:
            try:
                await websocket.send_text(json.dumps({
                    "type": "thinking",
                    "content": think_buffer
                }))
                think_buffer = ""
            except Exception as e:
                logger.warning(f"Failed to send thinking buffer: {e}")
                raise

    # ---- SAFE MAX-TOKENS (context-overflow guard) ------------------------
    # Requesting max_tokens == full context window is what caused the b10441
    # "Failed to parse tool call arguments as JSON" 500 errors: when the prompt
    # nearly fills the window, llama.cpp truncates generation mid-way through a
    # native tool-call JSON and then fails to parse its own output.
    # FIXED (2026-08): count tool_calls JSON in the prompt estimate. The old
    # content-only sum counted every assistant tool-call message (content="") as
    # 0 tokens, so this CONTEXT-GUARD clamp was blind to the fastest-growing part
    # of agentic history and could leave llama.cpp with no room for output.
    def _msg_chars(m: dict) -> int:
        # TRUNCATION-LOOP FIX (2026-09-10): the old version did len(str(content)),
        # which on a vision message counted RAW BASE64 IMAGE BLOBS as text (~330K
        # chars per 500KB image). That inflated est_prompt_tokens into the millions,
        # drove the clamp below to its floor (exactly 1024 tokens of output room),
        # cut every answer mid-sentence and made the ReAct loop re-ask forever.
        # Now: text parts count at chars/4 like before; each image is charged a
        # flat VISION estimate (llama.cpp's CLIP encoder turns a ~1600px JPEG into
        # roughly 1-2K tokens, independent of the base64 size).
        content = m.get("content", "")
        if isinstance(content, list):
            chars = 0
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "text":
                    chars += len(str(part.get("text", "")))
                elif ptype == "image_url":
                    chars += _VISION_TOKENS_PER_IMAGE * 4   # flat per-image estimate
            # Ollama-style 'images' key (pre-conversion safety net) - same flat charge.
            imgs = m.get("images")
            if isinstance(imgs, list):
                chars += len(imgs) * _VISION_TOKENS_PER_IMAGE * 4
        else:
            chars = len(str(content))
        tcs = m.get("tool_calls")
        if tcs:
            try:
                chars += len(json.dumps(tcs))
            except (TypeError, ValueError):
                chars += len(str(tcs))
        return chars

    _VISION_TOKENS_PER_IMAGE = 1500   # flat estimate per attached image (see _msg_chars)
    est_prompt_tokens = sum(_msg_chars(m) for m in messages if isinstance(m, dict)) // 4
    if tools:
        try:
            est_prompt_tokens += len(json.dumps(tools)) // 4
        except Exception:
            pass
    # Reasoning tokens are billed against max_tokens too, and they are consumed first: a
    # small budget can be spent entirely on thinking, leaving an empty answer.
    _THINK_RESERVE_TOKENS = {"low": 512, "medium": 1536, "high": 4096}
    # When the model accepts a thinking_budget, the cap IS the reserve: the same number we
    # send is what the context guard plans for. Otherwise the estimate above stands.
    _policy = _thinking_policy_for(api_url, model)
    _budget = _policy.budget_for(_thinking_mode) if _thinking_mode else 0
    if _budget and _policy.budget:
        _THINK_RESERVE_TOKENS = dict(_THINK_RESERVE_TOKENS)
        _THINK_RESERVE_TOKENS[_thinking_mode] = _budget
    _reserve = _THINK_RESERVE_TOKENS.get(_thinking_mode, 0) if think_display else 0
    # ---- SIZE DECISION: never on a guess ----
    # chars/4 is only an average, and a bad one: measured on real prompts it runs ~5.9
    # chars/token for repetitive prose and ~3.7 for digit/JSON-heavy text, so it is wrong in
    # BOTH directions. Refusing here on that guess rejected a prompt the engine answered fine
    # (over-estimate) and still let an overflowing one through (under-estimate). The engine is
    # the authority: an oversized prompt comes back as an HTTP 400 that
    # _is_context_window_exceeded turns into ContextWindowExceededError WITH the real token
    # counts, and the CLIENT trims history and re-sends - that is how the whole answer is got.
    # The estimate is still needed for the OUTPUT clamp, which only bites when the window is
    # nearly full: that is the one place an exact count is worth asking the engine for.
    if est_prompt_tokens > int(window * _TOKENIZE_PROBE_WINDOW_FRACTION):
        _probe_text, _probe_images = _prompt_text_for_tokenize(messages, tools)
        _exact = await _count_prompt_tokens(api_url, _probe_text)
        if _exact:
            est_prompt_tokens = _exact + _probe_images * _VISION_TOKENS_PER_IMAGE
            logger.info(
                f"[CONTEXT-GUARD] /tokenize reports {est_prompt_tokens} prompt tokens "
                f"({_exact} text + {_probe_images} image(s) charged at "
                f"{_VISION_TOKENS_PER_IMAGE}) of the {window}-token window"
            )
            if est_prompt_tokens > window:
                logger.warning(
                    f"[CONTEXT-GUARD] Prompt ({est_prompt_tokens}) exceeds the window "
                    f"({window}) - the engine will reject it and the CLIENT will trim and "
                    f"re-send. Output room is 0 for this attempt."
                )
    _room = max(0, window - est_prompt_tokens - 512)
    # max_tokens is a ceiling, so it is never raised above the room the window actually has.
    # The reserve only says how much of that room reasoning is likely to take.
    safe_max_tokens = min(
        LLAMA_SERVER_MAX_NEW_TOKENS,
        # Floor is now configurable (was hardcoded 1024 - too small for a full
        # multi-image answer + a final-answer header; see plan_20260910_1835.md).
        max(LLAMA_MIN_SAFE_MAX_TOKENS, _room),
    )
    if _reserve and _room < LLAMA_MIN_SAFE_MAX_TOKENS + _reserve:
        logger.warning(
            f"[CONTEXT-GUARD] Thinking is on ({_thinking_mode}, ~{_reserve} reasoning tokens) "
            f"but only {_room} tokens of output room remain - reasoning may consume most of "
            f"the answer. Prompt ~{est_prompt_tokens}/{window}."
        )
    if safe_max_tokens < LLAMA_SERVER_MAX_NEW_TOKENS:
        logger.warning(
            f"[CONTEXT-GUARD] Prompt ~{est_prompt_tokens} tokens leaves only "
            f"{max(0, window - est_prompt_tokens)} free of {window}. "
            f"Clamping max_tokens to {safe_max_tokens} (default {LLAMA_SERVER_MAX_NEW_TOKENS})."
        )
    if safe_max_tokens <= LLAMA_MIN_SAFE_MAX_TOKENS:
        # The prompt alone nearly fills the window - answers WILL be short. Say so
        # loudly: this is exactly the condition that caused the 2026-09-10 truncation loop.
        logger.warning(
            f"[CONTEXT-GUARD] *** OUTPUT ROOM AT FLOOR ({safe_max_tokens} tokens) *** "
            f"prompt ~{est_prompt_tokens}/{window}. Long answers or multi-part "
            f"responses will be truncated - consider trimming history / downscaling images."
        )

    llama_payload = build_llama_payload(
        model=upstream_model,
        messages=messages,
        stream=True,
        temperature=temperature,
        tools=tools,
        max_tokens=safe_max_tokens,
        thinking_kwargs=thinking_kwargs,
        # Prompt KV-cache reuse is a llama.cpp extension; Strata reuses this same
        # chat_stream with provider_name="strata", so gate it to the real llama path.
        cache_prompt=(provider_name == "llama"),
        # Strata's MODEL_CARD_SAMPLING owns sampling per model and thinking state; the
        # app's temperature/top_p/top_k/min_p would override it on every request.
        omit_sampling=(provider_name == "strata"),
    )

    if tools:
        logger.info(f"Added {len(tools)} native tools to llama.cpp request")

    # ============================================================
    # PRE-FLIGHT HEALTH CHECK + AUTO-RESTART
    # (moved BEFORE auto-switch: the switch check below queries /v1/models,
    #  so the server must be known-up first — otherwise a downed server would
    #  silently skip the switch and request a model that is not loaded)
    # Uses shared HTTP client pool instead of creating new client per request
    # ============================================================
    # (2026-12 turn cost) The registry ALREADY tracks this backend's health: the poller
    # re-probes every 30 s and a failed request marks it unhealthy immediately
    # (LlmBackend.mark_unhealthy). Re-probing /health on every request bought nothing and
    # put a serial round trip in front of each turn (3 s when the node had just died), so
    # the probe is skipped while the registry answers "healthy", and runs at most ONCE per
    # request - the thinking_budget retry below re-enters this block.
    _probe_state = {"checked": False}

    async def _probe_needed() -> bool:
        """True when this request must verify the backend itself."""
        if _probe_state["checked"]:
            return False
        _probe_state["checked"] = True
        try:
            from ..backend_registry import get_registry as _get_registry
            _reg = _get_registry()
            _trusted = _reg.get_for_api_url(api_url, model) if _reg is not None else None
            return not (_trusted is not None and _trusted.healthy)
        except Exception:
            return True   # no registry (single-instance path): always verify

    # A rejected thinking_budget is retried once with the effort words only, so this
    # whole block runs at most twice per request.
    for _attempt in range(2):
        try:
            if await _probe_needed():
                http_client = await get_async_client()
                health_resp = await http_client.get(f"{api_url}/health", timeout=3.0, headers=headers)
                if health_resp.status_code != 200:
                    raise ConnectionError("Health check failed")
        except Exception:
            logger.warning(f"[LLAMA] Server not responding - checking whether it can be restarted...")
            try:
                from ..server import start_server as _start_server
                from ..backend_registry import get_registry

                # (2026-10 fleet) Only a LOCAL node may be spawned by the brain. A remote
                # node is owned by its launcher: spawning "api_url" here would silently start
                # a rogue local llama on port 5000. Resolve the backend and pass its real
                # host/port/concurrency instead of the legacy defaults.
                _reg = get_registry()
                _backend = _reg.get_for_api_url(api_url) if _reg is not None else None
                if _backend is not None and not _backend.spawnable:
                    # (2026-11 strata) Attach-only backends (remote llama nodes AND every Strata
                    # endpoint) are never spawned by the brain: mark them unhealthy and leave the
                    # fix to the health poller / the operator who owns the process.
                    _backend.mark_unhealthy(
                        "backend not responding (attach-only: the brain does not spawn %s backends)"
                        % _backend.kind
                    )
                    logger.error(
                        "[LLAMA] Backend %s is %s - the brain never spawns it. %s "
                        "Leaving it to the health poller.",
                        _backend.label,
                        "STRATA" if _backend.kind == "strata" else "REMOTE",
                        "Start/restart Strata and check its API key (config/strata_servers.json)."
                        if _backend.kind == "strata" else "Check the node machine (llama-node log).",
                    )
                elif _backend is not None:
                    # Serialize restarts between slots of the same local node.
                    async with _backend.restart_lock:
                        restarted = await _start_server(
                            api_url,
                            host=_backend.instance.host,
                            port=_backend.instance.port,
                            concurrency=_backend.configured_capacity or _backend.capacity,
                        )
                    if restarted:
                        logger.info(f"[LLAMA] Auto-restart successful, proceeding with request")
                    else:
                        _backend.mark_unhealthy("local backend restart failed")
                        logger.error(f"[LLAMA] Auto-restart failed, will attempt request anyway (may fail)")
                else:  # legacy single-instance path (no registry yet)
                    await _start_server(api_url)
            except Exception as restart_err:
                logger.error(f"[LLAMA] Auto-restart error: {restart_err}")

        # ============================================================
        # MODEL GUARD (2026-10 fleet): NO auto-switch.
        #
        # Every llama node is started with a FIXED model by its node launcher, and the
        # server queue routes each request to the model group it names. A mismatch here
        # therefore means the node was restarted with a different model than the registry
        # (and the client) believe. We must NEVER silently answer with the wrong model -
        # refuse with a clear, retryable error instead of reloading anything.
        # ============================================================
        if not _is_mmproj_file(model):
            try:
                # The node's own reported id (its /v1/models alias) names the same model:
                # accept it alongside the catalog name (Strata serves its model_alias).
                req_norms = {normalize_model_name(model),
                             normalize_model_name(upstream_model)}
                _ms_key = model_state.key_for_api_url(api_url)
                cached_loaded, cache_fresh = model_state.get_cached_model(
                    LLAMA_MODEL_STATE_TTL_SEC, key=_ms_key
                )
                if (cache_fresh and cached_loaded
                        and normalize_model_name(cached_loaded) not in req_norms):
                    msg = (f"Backend {api_url} is serving '{cached_loaded}', not '{model}'. "
                           f"Model routing mismatch - start/restart that node with '{model}'.")
                    logger.error("[MODEL-GUARD] %s", msg)
                    raise RuntimeError(msg)
            except RuntimeError:
                raise
            except Exception as guard_err:
                logger.debug("[MODEL-GUARD] check skipped: %s", guard_err)
        # ============================================================

        try:
            logger.info(f"Calling llama.cpp model with STREAMING: {model}")
            start_time = time.time()

            # Use shared HTTP client pool — no new client created per request
            http_client = await get_async_client()

            async with stream_with_request_retry(
                http_client, f"{api_url}/v1/chat/completions",
                stop_event=stop_event, conv_id=conv_id,
                json=llama_payload,
                # (2026-11 strata) Bearer auth headers when the backend needs them (Strata);
                # None on the llama path, which stays byte-for-byte the old request.
                headers=headers,
                # 2026-10 fleet: `timeout` is the long GENERATION budget (9300 s). Using it as
                # the connect timeout too means a blackholed remote node holds a slot for
                # hours. Keep generation unbounded-ish but fail an unreachable node in 10 s.
                timeout=httpx.Timeout(timeout, connect=10.0, read=timeout,
                                      write=timeout, pool=10.0),
            ) as response:
                if response.status_code == 401:
                    # (2026-11 strata) Only Strata authenticates: a 401 means the key is missing
                    # or wrong. Actionable message, no retry storm (the worker treats it as fatal).
                    raise RuntimeError(
                        f"Backend {api_url} rejected our credentials (HTTP 401). "
                        "Set the Strata Bearer key in config/strata_servers.json ('api_key') "
                        "or config.STRATA_API_KEY (env STRATA_API_KEY also works)."
                    )
                if response.status_code == 404:
                    raise FileNotFoundError(f"Model '{model}' not found in llama.cpp")
                elif response.status_code == 500:
                    error_detail = await response.aread()
                    err_text = error_detail.decode("utf-8", errors="replace")
                    # (2026-11 strata resilience) The engine can surface an OOM/restart as a
                    # 500 too (not just 503). Detect it FIRST so a recoverable outage is never
                    # mistaken for a vision/tool-JSON/thinking problem.
                    if _is_backend_unavailable(response.status_code, err_text):
                        low_err = err_text.lower()
                        logger.warning(
                            f"[BACKEND-DOWN] HTTP 500 from {api_url} looks like an engine "
                            f"restart/OOM: {err_text[:200]}"
                        )
                        raise BackendUnavailableError(
                            f"Backend {api_url} is unavailable (engine restarting or out of "
                            f"memory): {err_text.strip()[:300]}",
                            model=model,
                            oom=("mib free" in low_err or "out of memory" in low_err),
                            reason=err_text,
                        )
                    # (2026-08-23) VISION CHECK FIRST: llama-server started without a multimodal
                    # projector (mmproj) rejects ANY image input with HTTP 500 + the body
                    # "image input is not supported - hint: ... provide the mmproj". Detect it and
                    # raise a typed, human-friendly error so logs/UI never see raw JSON. The CLIENT
                    # recognizes this exception type (via the WS error_type tag) and shows a clean
                    # "Vision Not Available" card instead of retrying 60 times for nothing.
                    if _looks_like_mmproj_error(err_text):
                        logger.error(
                            f"[VISION] llama.cpp rejected image input: no multimodal projector (mmproj) "
                            f"is loaded for model '{model}'. Raw body: {err_text[:300]}"
                        )
                        raise make_vision_error(model) from None
                    if "parse tool call arguments" in err_text.lower():
                        # The model's own tool-call JSON was cut off before it could be parsed.
                        # Usual causes (in order of likelihood): max_tokens hit mid-JSON,
                        # or a prompt so large that output room ran out. est_prompt_tokens
                        # now includes tool_calls args, so [CONTEXT-GUARD] logs are trustworthy.
                        logger.error(
                            f"[TOOL-JSON-PARSE] llama.cpp could not parse its own (truncated) tool-call JSON. "
                            f"Prompt ~{est_prompt_tokens} est tokens of the {window}-token window; "
                            f"check [CONTEXT-GUARD]/[SAFE_TRIM] logs on the client side."
                        )
                        logger.error(f"[TOOL-JSON-PARSE] Raw llama.cpp error body: {err_text[:2000]}")
                        # Propagate a SHORT actionable message only. The raw body can be ~10KB of
                        # truncated JSON; sending it to the client would poison logs and history.
                        raise RuntimeError(
                            "llama.cpp truncated its own tool-call JSON (context exhausted mid-output). "
                            f"Prompt ~{est_prompt_tokens} tokens left only {max(0, window - est_prompt_tokens)} of {window}. "
                            "Re-issue with smaller payloads (split large code into multiple calls)."
                        )
                    logger.error(f"llama.cpp HTTP 500 body: {err_text[:2000]}")
                    # A jinja raise_exception in the chat template surfaces as HTTP 500. Demote
                    # only when the body names a thinking/effort term - a 500 from vision or
                    # tool-JSON problems must not disable thinking.
                    low_err = err_text.lower()
                    if any(t in low_err for t in ("reasoning_effort", "enable_thinking",
                                                  "thinking_budget", "reasoning effort",
                                                  "chat_template_kwargs")):
                        # A budget-only rejection must not drop the effort words: retry once
                        # without the cap so the level still influences thinking.
                        if "thinking_budget" in low_err and "thinking_budget" in thinking_kwargs:
                            thinking_kwargs = {k: v for k, v in thinking_kwargs.items()
                                               if k != "thinking_budget"}
                            llama_payload["chat_template_kwargs"] = dict(thinking_kwargs)
                            logger.info(
                                "[THINKING] %s/%s rejected thinking_budget - retrying with "
                                "effort words only (no token cap).", api_url, model or "?")
                            continue
                        _demote_thinking(api_url, model,
                                         f"HTTP 500: {err_text.strip()[:160]}", thinking_kwargs)
                    raise RuntimeError(f"llama.cpp server error: {err_text.strip()[:300]}")
                elif response.status_code == 400:
                        # Read the actual error body from llama.cpp for debugging
                        error_body = (await response.aread()).decode("utf-8", errors="replace")
                        logger.error(f"llama.cpp HTTP 400 Bad Request - body: {error_body[:500]}")
                        # (2026-11 context window) A prompt that exceeds the engine's window
                        # is rejected UP FRONT as HTTP 400. It is a distinct condition from a
                        # malformed request or a thinking-key rejection, and the ONLY correct
                        # response is to send less context: raise the typed error so the CLIENT
                        # can trim history and re-send instead of surfacing a bare error.
                        if _is_context_window_exceeded(response.status_code, error_body):
                            prompt_tokens, window = _parse_context_window_400(error_body)
                            raise ContextWindowExceededError(
                                f"request exceeds the context window: prompt "
                                f"({prompt_tokens or '?'} tokens) > {window or '?'}; "
                                f"requests are never truncated",
                                model=model, prompt_tokens=prompt_tokens,
                                context_window=window, reason=error_body,
                            )
                        # (2026-11-21 strata resilience) A 400 whose body names the engine
                        # being down/restarting is an OUTAGE, not a bad request: the engine
                        # answered mid-crash (e.g. basalt OOM-killed on the shared GPU after
                        # the OCR model loaded). Raise the typed recoverable error so the
                        # CLIENT preserves the call and resumes; a bare RuntimeError here is
                        # non-retryable and kills the whole turn, and the demotion below
                        # would wrongly blame the model's template.
                        if _is_backend_unavailable(response.status_code, error_body):
                            low_body = error_body.lower()
                            logger.warning(
                                f"[BACKEND-DOWN] HTTP 400 from {api_url}: "
                                f"engine down/restarting - {error_body[:200]}"
                            )
                            raise BackendUnavailableError(
                                f"Backend {api_url} is unavailable (HTTP 400): {error_body.strip()[:300]}",
                                model=model,
                                oom=("mib free" in low_body or "out of memory" in low_body),
                                reason=error_body,
                            )
                        # If we sent thinking keys and the endpoint rejected the request, its
                        # advertised knob is not usable: demote so the next request sends
                        # nothing instead of failing the same way every turn. Only a body that
                        # NAMES a thinking key proves the template rejected the knob - a
                        # generic 400 (e.g. "Unterminated string" from a strict template) is
                        # about something else and must not disable thinking for the node.
                        low_body = error_body.lower()
                        if any(t in low_body for t in ("reasoning_effort", "enable_thinking",
                                                      "thinking_budget", "reasoning effort",
                                                      "chat_template_kwargs")):
                            _demote_thinking(api_url, model,
                                             f"HTTP 400: {error_body.strip()[:160]}", thinking_kwargs)
                        raise RuntimeError(f"llama.cpp returned HTTP 400: {error_body.strip()[:300]}")
                elif response.status_code != 200:
                    error_text = await response.aread()
                    # Same contract as the 500/400 branches above: the body carries the
                    # actual llama.cpp reason, so a bare status code would hide it. Keep
                    # the message short - the raw body can be large.
                    body = error_text.decode("utf-8", errors="replace").strip()
                    # (2026-11 strata resilience) 502/503/504 (and OOM/restart markers) are a
                    # DOWN engine, not a bad request: raise the typed, recoverable error so the
                    # CLIENT preserves the call and resumes / offers a model switch.
                    if _is_backend_unavailable(response.status_code, body):
                        low_body = body.lower()
                        logger.warning(
                            f"[BACKEND-DOWN] HTTP {response.status_code} from {api_url}: "
                            f"engine down/restarting - {body[:200]}"
                        )
                        raise BackendUnavailableError(
                            f"Backend {api_url} is unavailable (HTTP {response.status_code}): {body[:300]}",
                            model=model,
                            oom=("mib free" in low_body or "out of memory" in low_body),
                            reason=body,
                        )
                    # A strict server may reject unknown body fields with a 4xx instead of
                    # ignoring them. 400/422 are the "bad request" shapes proving this node
                    # cannot take our keys; 429/413 are load/size problems and must not
                    # disable thinking.
                    if _is_context_window_exceeded(response.status_code, body):
                        prompt_tokens, window = _parse_context_window_400(body)
                        raise ContextWindowExceededError(
                            f"request exceeds the context window: prompt "
                            f"({prompt_tokens or '?'} tokens) > {window or '?'}; "
                            f"requests are never truncated",
                            model=model, prompt_tokens=prompt_tokens,
                            context_window=window, reason=body,
                        )
                    if response.status_code in (400, 422):
                        _demote_thinking(api_url, model,
                                         f"HTTP {response.status_code}: {body[:160]}",
                                         thinking_kwargs)
                    raise RuntimeError(
                        f"llama.cpp returned HTTP {response.status_code}: {body[:300]}"
                    )

                # Effective stall timeout scales with prompt size so a legitimate
                # long prefill of a near-full context is not mistaken for a freeze.
                effective_stall = max(
                    LLAMA_STREAM_STALL_TIMEOUT_SEC,
                    min(600, est_prompt_tokens // 400),
                )
                logger.info(f"[STREAM] Stall watchdog armed: {effective_stall}s (est_prompt={est_prompt_tokens} tokens)")

                async for line in _iter_sse_with_stall(response.aiter_lines(), effective_stall, conv_id or "", api_url):
                    # ---- STOP CHECK: on every SSE chunk ----
                    if stop_event and stop_event.is_set():
                        was_stopped = True
                        logger.info(f"Stop requested for conversation {conv_id}, ending generation")
                        await flush_content()
                        await flush_thinking()
                        break

                    if not line.strip():
                        continue

                    if not line.startswith("data:"):
                        continue

                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        stream_completion.done = True
                        break
                    if not stream_completion.accept_event(data_str):
                        logger.warning("[STREAM] Backend response exceeded the SSE output limit")
                        break

                    try:
                        data = json.loads(data_str)

                        # ============================================================
                        # CRITICAL FIX: Capture token stats from the 'usage' field
                        # Present in final chunks of llama.cpp responses
                        # ============================================================
                        usage = data.get("usage", {})
                        if usage:
                            if "prompt_tokens" in usage:
                                prompt_tokens = usage.get("prompt_tokens", 0)
                            if "completion_tokens" in usage:
                                completion_tokens = usage.get("completion_tokens", 0)
                            # eval_duration in nanoseconds - convert to seconds
                            eval_dur_ns = usage.get("eval_duration", 0)
                            if eval_dur_ns:
                                eval_duration_seconds = eval_dur_ns / 1_000_000_000

                            logger.info(
                                f"[Llama.cpp] Token stats - prompt: {prompt_tokens}, "
                                f"completion: {completion_tokens}, "
                                f"duration: {eval_duration_seconds:.2f}s"
                            )

                        choices = data.get("choices", [])
                        if choices:
                            # TRUNCATION FIX (2026-09-10): llama.cpp reports finish_reason on the final chunk
                            # ("stop" = natural end, "length" = hit max_tokens). The old code dropped it
                            # entirely, so a cut-off answer looked like a complete one and the ReAct loop
                            # re-asked forever. Capture every value seen; the last non-null wins.
                            fr = choices[0].get("finish_reason")
                            if fr:
                                finish_reason = fr
                            delta = choices[0].get("delta", {})

                            # Tool calls - accumulate deltas
                            if "tool_calls" in delta and delta["tool_calls"]:
                                for tc_delta in delta["tool_calls"]:
                                    tc_index = tc_delta.get("index", 0)
                                    while len(accumulated_tool_calls) <= tc_index:
                                        accumulated_tool_calls.append({
                                            "id": "",
                                            "type": "function",
                                            "function": {"name": "", "arguments": ""}
                                        })
                                    acc_tc = accumulated_tool_calls[tc_index]
                                    if tc_delta.get("id"):
                                        acc_tc["id"] = tc_delta["id"]
                                    if tc_delta.get("type"):
                                        acc_tc["type"] = tc_delta["type"]
                                    func = tc_delta.get("function", {})
                                    if func.get("name"):
                                        acc_tc["function"]["name"] = func["name"]
                                    if func.get("arguments"):
                                        acc_tc["function"]["arguments"] += func["arguments"]

                            # ---- Thinking / Reasoning content extraction ----
                            # think_display gates it, not enable_thinking: a chosen thinking
                            # level shows reasoning even when the flag is off.
                            think_chunk = None
                            if think_display:
                                think_chunk = delta.get("reasoning_content", "")

                            if think_chunk:
                                think_buffer += think_chunk
                                await flush_thinking()

                            # Content chunk
                            chunk = delta.get("content", "")
                            if chunk:
                                full_response_parts.append(chunk)
                                content_buffer += chunk
                                message_counter += 1

                                current_time = asyncio.get_running_loop().time()
                                should_flush = (
                                    len(content_buffer) >= STREAM_BUFFER_SIZE_CHARS or
                                    message_counter >= STREAM_BUFFER_SIZE_MSGS or
                                    (current_time - last_send_time) >= STREAM_BUFFER_TIMEOUT_SEC
                                )

                                if should_flush:
                                    await flush_content()

                    except json.JSONDecodeError:
                        stream_completion.damaged = True
                        logger.warning("[STREAM] Invalid SSE JSON; discarding unfinished output")
                        break

                # Final flush (skip if stopped - already flushed on break)
                if not was_stopped:
                    await flush_content()
                    await flush_thinking()

                full_response = ''.join(full_response_parts)
                total_duration = time.time() - start_time

                # ============================================================
                # Calculate generation speed from REAL llama.cpp data
                # ============================================================
                gen_speed = None
                if eval_duration_seconds > 0 and completion_tokens > 0:
                    gen_speed = round(completion_tokens / eval_duration_seconds, 1)
                    logger.info(
                        f"Generation speed: {gen_speed} tok/s "
                        f"({completion_tokens} tokens in {eval_duration_seconds:.2f}s)"
                    )
                elif total_duration > 0 and completion_tokens > 0:
                    # Fallback using total request time
                    gen_speed = round(completion_tokens / total_duration, 1)
                    logger.info(f"Fallback speed estimate: {gen_speed} tok/s (using total duration)")

                # A stream cut by the SSE output limit (stream_completion.damaged) is an
                # INCOMPLETE answer, not an outage: it exits below with truncated=True.
                # Reporting it as BackendUnavailableError sent the CLIENT into outage
                # resume/retry for a condition retrying cannot fix.
                if (not was_stopped and not stream_completion.damaged and not finish_reason
                        and not full_response.strip()
                        and not accumulated_tool_calls and not completion_tokens):
                    raise BackendUnavailableError(
                        f"Backend {api_url} ended the stream without output or finish reason",
                        model=model, oom=False, reason="Empty generation stream",
                    )

                # Zero tokens WITH finish_reason "stop": Basalt maps an engine stop (serve RAM
                # guard, engine error, cancel) to "stop" (serve/api/openai.py finish_reason),
                # so a stopped request arrives as an empty answer. Returning it empty made the
                # agent re-ask the same prompt - that is the loop the user sees. Fail once,
                # non-retryable, naming the one place that says why.
                if (not was_stopped and not stream_completion.damaged
                        and not full_response.strip() and not accumulated_tool_calls
                        and not completion_tokens):
                    logger.error(
                        "[STREAM] %s ended with 0 tokens (finish_reason=%r): the engine "
                        "stopped the request without generating (RAM guard or engine error).",
                        api_url, finish_reason,
                    )
                    raise RuntimeError(
                        f"Backend {api_url} stopped the request before generating any tokens "
                        f"(finish_reason={finish_reason!r}, 0 tokens). On Basalt this is the "
                        "serve RAM guard or an engine error: see the engine log "
                        "(~/.cache/basalt/<id>/engine.log), free RAM or lower max-context."
                    )

                if prompt_tokens == 0 and completion_tokens == 0:
                    logger.warning(
                        f"No token statistics received from llama.cpp! "
                        f"Response length: {len(full_response)} chars"
                    )
                    # Try to estimate tokens roughly (fallback)
                    prompt_tokens = max(1, sum(len(str(m.get("content", ""))) // 4 for m in messages))
                    completion_tokens = max(1, len(full_response) // 4) if full_response else 0

                was_truncated, discard_tools = stream_completion.classify(
                    finish_reason, bool(accumulated_tool_calls), was_stopped
                )
                if finish_reason:
                    logger.info(
                        f"[Llama.cpp] finish_reason={finish_reason!r} (truncated={was_truncated}, "
                        f"completion_tokens={completion_tokens})"
                    )
                if was_truncated and finish_reason == "length":
                    logger.warning(
                        f"[TRUNCATED] Generation hit the output limit ({safe_max_tokens} tokens) before finishing. "
                        f"The client will resume or accept this partial answer instead of looping."
                    )

                # Build the TokenStats with REAL data from llama.cpp
                stats = TokenStats(
                    prompt_tokens=prompt_tokens,
                    generated_tokens=completion_tokens,
                    truncated=was_truncated,
                    discarded_tool_calls=discard_tools and not was_stopped,
                    generation_speed=gen_speed,
                    total_duration=round(total_duration, 2),
                    provider_name=provider_name,
                    model=model,
                    context_window=window,
                )

                logger.info(
                    f"[Llama.cpp] Final TokenStats: prompt={stats.prompt_tokens}, "
                    f"gen={stats.generated_tokens}, speed={stats.generation_speed}, "
                    f"remaining={stats.tokens_remaining}"
                )

                if accumulated_tool_calls and not discard_tools:
                    return json.dumps({
                        "type": "tool_calls",
                        "tool_calls": accumulated_tool_calls
                    }), stats

                return full_response, stats

        except httpx.ConnectError as e:
            logger.error(f"Cannot connect to llama.cpp: {e}")
            raise ConnectionError("llama.cpp service is not running. Please start llama-server.")
        except httpx.TimeoutException as e:
            logger.error(f"llama.cpp timeout after {timeout}s: {e}")
            raise TimeoutError(f"llama.cpp request timed out after {timeout} seconds.")
        except httpx.HTTPError as e:
            # Expected user-facing condition: llama-server DIED MID-STREAM (crash, OOM kill,
            # manual restart) after the response had already started. ConnectError and
            # TimeoutException are subclasses of HTTPError so they keep their own handlers
            # above; what lands here is ReadError / RemoteProtocolError & co. Log ONE clean
            # line (no traceback) and re-raise as ConnectionError with an actionable message,
            # so chat_relay's expected-condition guard handles it the same way as a downed server.
            logger.warning(
                f"[LLAMA] llama.cpp connection dropped mid-stream for model '{model}' "
                f"({type(e).__name__}: {e}). The backend likely crashed or was restarted - retrying will re-route to a healthy node."
            )
            raise ConnectionError(
                "llama.cpp connection dropped mid-response (backend died or was restarted). Please try again."
            ) from None
        except VisionNotAvailableError as e:
            # Expected user-facing condition (image sent to a model without mmproj), NOT a
            # server fault — log one clean line, no traceback. The typed error still propagates
            # so chat_relay can tag the WS frame and show the "Vision Not Available" card.
            logger.warning(f"[VISION] Image input rejected for model '{model}': {e}")
            raise
        except BackendUnavailableError:
            # Expected recoverable condition (engine down/restarting) - already logged where
            # it was raised; propagate untouched so chat_relay tags the frame.
            raise
        except ContextWindowExceededError:
            # Expected condition (prompt exceeds the window) - already logged where it was
            # raised; propagate untouched so chat_relay tags the frame as a context-window
            # rejection rather than a generic "server error".
            raise
        except Exception as e:
            logger.error(f"llama.cpp stream failed: {e}")
            raise

