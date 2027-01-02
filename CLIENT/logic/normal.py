"""Normal chat mode - a standard conversation without tools.

Builds the system prompt with agent DNA, processes images and file contents, streams the
provider response and pushes TokenStats to the UI over WebSocket. Each WebSocket belongs
to one user/session, so stats are per request with no shared globals.
"""


import logging
from dataclasses import dataclass
from typing import List, Dict, Any


from .base_mode import (
    BaseModeConfig,
    build_messages,
    push_token_stats,
    check_stop_event,
)
from .vision_notice import is_vision_unavailable_error, vision_unavailable_reply
from app.providers.coolems_client.errors import BackendUnavailableError, ContextWindowExceededError



logger = logging.getLogger("COOLEMS.Logic.Normal")



@dataclass
class NormalModeConfig(BaseModeConfig):
    """Configuration for normal chat mode. Inherits all shared fields from BaseModeConfig."""
    pass



async def _chat_stream_once(config: NormalModeConfig, messages: List[Dict]):
    """One provider.chat_stream call for normal mode (no tools)."""
    return await config.provider.chat_stream(
        config.model,
        messages,
        config.websocket,
        temperature=config.temperature,
        enable_thinking=config.enable_thinking,
        conv_id=config.conversation_id,
        tools=None,
        stop_event=config.stop_event,
    )


async def _stream_normal_turn(config: NormalModeConfig, messages: List[Dict]):
    """Stream ONE normal-mode turn, recovering from recoverable provider errors.

    Returns (final_response, stats).

    - Vision refusal: the model cannot accept pixels, so no text-only retry happens - the
      turn ends with vision_notice's honest "I can't see the image" answer (stats None).
    - Backend-outage resume: a recoverable BackendUnavailableError does not kill the
      turn - the prepared messages are preserved and re-sent by
      resume_after_backend_outage once the backend is healthy again. Only a
      budget-exhausted RuntimeError escapes to the caller.
    """
    from .backend_resume import resume_after_backend_outage

    try:
        return await _chat_stream_once(config, messages)
    except BackendUnavailableError as err:
        logger.warning(
            f"Backend unavailable for model '{config.model}' in normal mode "
            f"(recoverable): {err}. Preserving the prepared turn and resuming."
        )
        return await resume_after_backend_outage(config, messages, err)
    except ContextWindowExceededError as err:
        # The prompt outgrew the engine's window even after history was trimmed at load
        # time (the server tokenizer counts more than our estimate). Trim harder once and
        # re-send; a second rejection is a genuine "message too large" and surfaces the
        # clean typed message instead of a bare "Provider Error".
        from utils.history_trimmer import safe_trim_history
        from utils.history_manager import max_history_tokens
        protected = [0]
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].get("role") == "user":
                protected.append(i)
                break
        limit = max(1024, int(max_history_tokens() * 0.75))
        messages = safe_trim_history(messages, limit, protected)
        logger.warning(
            f"Context window exceeded for model '{config.model}' in normal mode "
            f"({err}); trimmed history to {len(messages)} message(s) and retrying."
        )
        return await _chat_stream_once(config, messages)
    except Exception as err:
        # A vision refusal is final: the pixels never reached the model, so there is nothing
        # to re-ask. Answer honestly instead of stripping the images and pretending to see.
        if is_vision_unavailable_error(err):
            logger.warning(
                f"Vision unavailable for model '{config.model}' in normal mode: {err}. "
                f"Answering that the image cannot be seen (no text-only retry)."
            )
            return vision_unavailable_reply(
                getattr(err, "model", None) or config.model,
                image_count=len(getattr(config, "image_data", None) or []),
                filenames=getattr(config, "image_paths", None),
                reason=getattr(err, "reason", "unknown") or "unknown",
                detail=getattr(err, "detail", "") or "",
                mmproj_path=getattr(err, "mmproj_path", None),
            ), None
        raise



async def normal_mode(
    config: NormalModeConfig,
    conversation_history: List[Dict],
    enhanced_message: str,
    media_files: List[str] = None
) -> str:
    """Run normal chat mode (no tools).

    Pushes the returned TokenStats to the UI over WebSocket. config's stop_event is passed to
    the provider so the red stop button aborts the streaming loop immediately.
    """
    # The prompt for this turn is built locally (identity + identity lock);
    # plain chat carries no tool contract.
    messages = build_messages(
        system_prompt=config.system_prompt,
        conversation_history=conversation_history,
        user_message_content=f"\n{enhanced_message}",
        image_data=config.image_data,
    )

    if config.image_data:
        logger.info(f"Sending {len(config.image_data)} image(s) to provider vision API")

    # Stream the response via provider - now returns (response, TokenStats).
    # Vision refusal + backend-outage resume live in _stream_normal_turn (see there).
    final_response, stats = await _stream_normal_turn(config, messages)

    # Push token stats to the UI via WebSocket - bulletproof per-user delivery.
    # (2026-08-23 session stats) normal mode has exactly ONE provider call per turn, so
    # the cumulative 'session generated tokens' is this call's count.
    await push_token_stats(config.websocket, stats, {
        "session_generated_tokens": int(getattr(stats, "generated_tokens", 0) or 0),
    })

    # If stop was triggered during streaming, return early message
    stopped = check_stop_event(config)
    if stopped:
        return stopped

    if getattr(stats, "truncated", False):
        if getattr(stats, "discarded_tool_calls", False):
            return "The model response was cut off. The incomplete tool-call batch did not run."
        partial = (final_response or "").strip()
        notice = "The model response was cut off before it finished."
        return f"{partial}\n\n{notice}" if partial else notice

    if not (final_response or "").strip():
        return "The model produced no visible answer. Please retry."

    return final_response



# ---- Backward-compatible wrappers (used by websocket.py for /search) ----


async def stream_ollama(
    model: str,
    messages: List[Dict],
    websocket: Any,
    temperature: float = None,
    timeout: int = None,
    # enable_thinking: bool or canonical level, forwarded verbatim.
    enable_thinking: Any = False,
    conv_id: str = None,
    tools: list = None,
    provider=None,
    ollama_url: str = None,  # deprecated, ignored in CLIENT
    stop_event=None,
) -> str:
    """Stream one normal-mode turn through the active provider.

    Uses the given provider or the ProviderManager active provider, then pushes TokenStats to
    the UI. ollama_url is unused in CLIENT mode.
    """
    from client_config import PROVIDER_DEFAULT_TEMPERATURE
    if temperature is None:
        temperature = PROVIDER_DEFAULT_TEMPERATURE

    p = _resolve_provider(provider)
    result, stats = await p.chat_stream(
        model, messages, websocket,
        temperature=temperature,
        enable_thinking=enable_thinking,
        conv_id=conv_id,
        tools=tools,
        stop_event=stop_event,
    )
    await push_token_stats(websocket, stats)
    return result



async def call_ollama_non_streaming(
    model: str,
    messages: List[Dict],
    temperature: float = None,
    timeout: int = None,
    provider=None,
    ollama_url: str = None,  # deprecated, ignored in CLIENT
) -> str:
    """Non-streaming completion through the active provider.

    Uses the given provider or the ProviderManager active provider. ollama_url is unused in
    CLIENT mode.
    """
    from client_config import PROVIDER_DEFAULT_TEMPERATURE
    if temperature is None:
        temperature = PROVIDER_DEFAULT_TEMPERATURE

    p = _resolve_provider(provider)
    result = await p.chat_non_streaming(
        model, messages,
        temperature=temperature,
    )
    return result



def get_ollama_status_message(
    error: Exception,
    model_name: str = None,
    timeout: int = 9300,
    provider=None,
) -> str:
    """Backward-compatible status message wrapper.

    Uses the provided provider or falls back to ProviderManager active provider."""
    from client_config import MODEL_NAME
    if model_name is None:
        model_name = MODEL_NAME

    p = _resolve_provider(provider)
    return p.status_message(error, model_name, timeout)



# ---- Internal helper for backward-compat wrappers ----


def _resolve_provider(provider):
    """Resolve the active provider: explicit argument first, then the ProviderManager
    singleton. Raises RuntimeError when neither is available.
    """
    if provider is not None:
        return provider

    from app.provider_manager import ProviderManager
    managed = ProviderManager.get_provider()
    if managed is not None:
        return managed

    raise RuntimeError(
        "No AI provider available for normal mode request. "
        "This should not happen - the CoolemsClientProvider must be initialized at startup. "
        "Check that desktop.py completed initialization successfully."
    )
