"""Payload builder for llama.cpp /v1/chat/completions requests.

Sampling defaults (top_p, top_k, min_p) come from config.py - change them there, not here.
`presence_penalty` is sent only when the caller gives a value: omitted, the endpoint's own
server default applies (Basalt config `presence-penalty`; llama.cpp's default is 0 anyway).
"""
from typing import List, Dict, Optional

from config import (
    LLAMA_SERVER_MAX_NEW_TOKENS,
    LLAMA_SERVER_TEMP,
)


def build_llama_payload(
    model: str,
    messages: List[Dict],
    *,
    stream: bool = True,
    temperature: float = None,
    tools: list = None,
    max_tokens: int = None,
    top_p: float = 0.8,
    top_k: int = 20,
    min_p: float = 0.0,
    presence_penalty: Optional[float] = None,
    thinking_kwargs: Dict = None,
    cache_prompt: bool = False,
    omit_sampling: bool = False,
) -> Dict:
    """Build an OpenAI-compatible /v1/chat/completions payload.

    thinking_kwargs: chat_template_kwargs for reasoning control, already translated to this
    model's vocabulary by ThinkingPolicy. payload.py never invents a kwarg - a strict
    template raises on an undeclared variable - so empty/None sends no thinking keys.

    omit_sampling: drop temperature/top_p/top_k/min_p so the endpoint's own per-model
    sampling applies (Strata's MODEL_CARD_SAMPLING: different values for thinking vs
    non-thinking). Sending the app defaults would override those.
    """
    # Use config defaults if not explicitly overridden
    if temperature is None:
        temperature = LLAMA_SERVER_TEMP
    if max_tokens is None:
        max_tokens = LLAMA_SERVER_MAX_NEW_TOKENS

    # Strip internal metadata keys before the messages leave the process. The client
    # caches the chars/4 token estimate on the dicts (`_est_tokens`; `_exact_tokens` is a
    # retired per-message exact count that an older client may still send), tags the
    # current user prompt with `_protect`, and re-attaches `_image_paths` /
    # `_file_contents`; none of that belongs in the llama.cpp payload.
    _INTERNAL_KEYS = ("_est_tokens", "_exact_tokens", "_protect", "_image_paths", "_file_contents",
                      "_user_images")
    messages = [
        {k: v for k, v in m.items() if k not in _INTERNAL_KEYS} if isinstance(m, dict) else m
        for m in (messages or [])
    ]

    payload: Dict = {
        "model": model,
        "messages": messages,
        "stream": stream,
        "max_tokens": max_tokens,
    }

    # ---- Sampling ----
    # Sent unless the endpoint owns the per-model values (omit_sampling=True): a request
    # field always wins over Strata's model card, so omitting them lets the card pick the
    # thinking vs non-thinking sampling for the loaded model.
    if not omit_sampling:
        payload["temperature"] = temperature
        payload["top_p"] = top_p
        payload["top_k"] = top_k
        payload["min_p"] = min_p

    # Only when asked for: an omitted field lets the endpoint's server default apply.
    # (Basalt: per-request fields win over the config's presence-penalty, so sending 0.0
    # here would switch off the loop-breaking penalty the starter configures.)
    if presence_penalty is not None:
        payload["presence_penalty"] = presence_penalty

    if tools:
        payload["tools"] = tools

    # ---- Prompt KV-cache reuse (llama.cpp only) ----
    # With category-discovery tool schemas the per-turn prompt is no longer 63 tools every time,
    # and the system prompt + control-flow prefix is byte-stable across turns. cache_prompt
    # lets llama.cpp reuse the KV cache for that shared prefix, cutting repeat-turn prefill
    # latency. It never changes prompt_tokens (logical length) - it only skips recompute.
    # Sent only when the caller opts in: Strata/DeepSeek reuse this payload builder and
    # must not get the llama.cpp-specific field.
    if cache_prompt:
        payload["cache_prompt"] = True

    # ---- Reasoning control ----
    # Only what ThinkingPolicy produced, verbatim. An empty dict is deliberately not added:
    # llama.cpp/Strata ignore unknown keys, but a strict GGUF template raises on an
    # undeclared template variable, so a model without thinking knobs must get no keys.
    if thinking_kwargs:
        payload["chat_template_kwargs"] = dict(thinking_kwargs)

    # ---- Token Usage in SSE Chunks ----
    # Always request usage data from llama.cpp for streaming responses.
    # This enables accurate per-request token stats (prompt_tokens, completion_tokens)
    # captured from the final SSE chunk's 'usage' field. Without this, streaming.py
    # falls back to rough character-based estimates (len(text) // 4).
    if stream:
        payload["stream_options"] = {"include_usage": True}

    return payload
