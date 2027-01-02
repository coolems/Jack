"""Provider call handling with automatic restart on connection errors.

A vision refusal on USER-uploaded pixels is NOT recovered here: there is no
image-stripping retry for those. When the model cannot accept the user's pixels
the caller ends the turn with the honest answer from logic/vision_notice.py
("I can't see the image"), and the user decides what to do next.

A vision refusal caused ONLY by TOOL-viewed pixels (view_image / screenshots
re-attached by ToolExecutor) is different: those pixels were never the user's
question, the tool result text (sanitized reference, file path, rect) is already
in history, and the model can re-observe with a text tool (cua_get_state). So
those pixels are dropped once and the SAME call is retried text-only - the turn
continues instead of dying. User pixels are never dropped by this path.
"""

import json
import logging
import time
from typing import List, Dict, Any, Tuple

from app.providers.coolems_client.errors import BackendUnavailableError, StreamStalledError

from .vision_notice import is_vision_unavailable_error

logger = logging.getLogger("COOLEMS.Logic.ProviderCall")


async def call_provider_with_retry(
    config: Any,
    messages: List[Dict],
    enable_thinking_override: Any = None,
) -> Tuple[Any, Any]:
    """Call provider with automatic restart on connection error.

    Args:
        config: AgenticModeConfig instance (provider, websocket, etc.).
        messages: Messages list to send to provider.
        enable_thinking_override: When not None, override the turn's thinking setting for
            THIS call only (used to force a concise, no-reasoning continuation after a
            truncated generation). Flows through the existing enable_thinking field, so no
            protocol change is required.

    Returns:
        Tuple of (result, stats) from provider.chat_stream()
    """
    effective_thinking = (
        config.enable_thinking if enable_thinking_override is None else enable_thinking_override
    )
    # One tool-image drop per call: a refusal caused only by tool pixels is
    # retried once text-only (see below). Connection/stall retries keep their
    # own single-retry budgets via the flags, so this loop may run up to 3
    # times in the worst (unrelated) combination, never in a single failure.
    _vision_drop_tried = False
    _stall_retried = False
    _conn_retried = False
    _last_error = None
    for attempt in range(3):
        try:
            provider_call_start = time.time()

            _turn_ctx = getattr(config, "turn_context", None)
            _tools = _turn_ctx.tool_schema if _turn_ctx is not None else config.ollama_tools
            result, stats = await config.provider.chat_stream(
                config.model,
                messages,
                config.websocket,
                temperature=config.temperature,
                enable_thinking=effective_thinking,
                conv_id=config.conversation_id,
                tools=_tools,
                stop_event=config.stop_event,
            )

            if isinstance(result, dict):
                logger.info(f"[AGENTIC.DEBUG] Provider returned dict with keys: {list(result.keys())}")

            return result, stats

        except Exception as err:
            _last_error = err
            # ---- VISION REFUSAL -----------------------------------------------------
            # Tool-only pixels: drop them and retry ONCE text-only. The tool result
            # text is already in history, so the turn can continue with text tools
            # (cua_get_state) instead of dying on pixels the user never sent.
            # User pixels: NEVER dropped - react_loop ends the turn with
            # vision_notice's honest reply. drop_tool_images() only removes pixels
            # that are not in the protected message's _user_images, and it drops
            # nothing when provenance is unknown, so a refusal with user pixels in
            # flight always falls through to the raise below.
            if is_vision_unavailable_error(err):
                from .base_mode import drop_tool_images, has_user_images
                if (not _vision_drop_tried and not has_user_images(messages)
                        and drop_tool_images(messages) > 0):
                    _vision_drop_tried = True
                    logger.warning(
                        f"[AGENTIC.DEBUG] Vision unavailable for model '{config.model}': {err} - "
                        f"dropping tool-viewed pixels only and retrying text-only once "
                        f"(user pixels untouched)."
                    )
                    continue
                logger.warning(
                    f"[AGENTIC.DEBUG] Vision unavailable for model '{config.model}': {err} - "
                    f"no text-only retry; the loop answers that it cannot see the image."
                )
                raise

            # ---- BACKEND UNAVAILABLE RESUME (2026-11-19 strata OOM/restart) ----
            # The engine is down/restarting (503 / OOM / no-progress). Do NOT unwind the
            # ReAct loop: preserve the in-loop `messages` and resume the SAME call once the
            # backend is healthy again, offering a switch-model card as an escape hatch.
            if isinstance(err, BackendUnavailableError):
                from .backend_resume import resume_after_backend_outage
                logger.warning(
                    f"[AGENTIC.DEBUG] Backend unavailable for '{config.model}' "
                    f"(recoverable): {err}. Preserving in-loop context and resuming."
                )
                return await resume_after_backend_outage(config, messages, err)

            # ---- STREAM STALL (idle watchdog fired) ----
            # The socket was open and the SERVER went silent. One immediate retry of the
            # SAME request on a fresh connection (the failed transport has already dropped
            # its socket, which aborts the server-side generation); a second stall raises.
            if isinstance(err, StreamStalledError):
                if not _stall_retried:
                    logger.warning(
                        f"[AGENTIC.DEBUG] Provider stream stalled ({err}) - "
                        f"retrying the same request once on a fresh connection"
                    )
                    try:
                        if config.websocket:
                            await config.websocket.send_text(json.dumps({
                                "type": "system",
                                "content": "SERVER stopped answering mid-stream. Reconnecting and retrying...",
                            }))
                    except Exception:
                        pass
                    _stall_retried = True
                    continue
                raise err

            # ---- CONNECTION ERROR RESTART (original behavior) -----------------
            if not isinstance(err, ConnectionError):
                raise

            conn_elapsed = time.time() - provider_call_start
            logger.error(f"[AGENTIC.DEBUG] ConnectionError after {conn_elapsed:.2f}s: {err}")

            if not _conn_retried:
                _conn_retried = True
                restart_msg = f"Warning: {config.provider.name} is not running. Attempting automatic restart..."
                await config.websocket.send_text(json.dumps({
                    "type": "system",
                    "content": restart_msg
                }))

                logger.info("[AGENTIC.DEBUG] Calling provider.start_server()")
                # (2026-09 threadless refactor): the coolems_client start_server() is a trivial non-blocking
                # no-op (it only logs - there is nothing local to start), so it is called directly instead of
                # being pushed onto a worker thread via to_thread.
                restarted = config.provider.start_server()

                if restarted:
                    logger.info(f"[AGENTIC.DEBUG] {config.provider.name} restarted successfully, retrying...")
                    success_msg = f"{config.provider.name} restarted. Resending request..."
                    await config.websocket.send_text(json.dumps({
                        "type": "system",
                        "content": success_msg
                    }))
                    continue  # Retry the call
                else:
                    logger.error("[AGENTIC.DEBUG] Failed to restart provider")
                    raise err
            else:
                logger.error("[AGENTIC.DEBUG] Second attempt also failed, raising ConnectionError")
                raise err
    # All attempts consumed by `continue` retries (e.g. vision -> stall -> connection):
    # re-raise the last failure instead of falling off the end and returning None,
    # which would crash the caller unpacking `result, stats` with a TypeError.
    raise _last_error