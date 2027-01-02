"""Non-streaming chat for the llama.cpp provider, over the shared async HTTP client pool
(http_client) so the event loop is never blocked and connections are reused.
"""
import logging
from typing import List, Dict, Optional

import httpx

from config import CONTEXT_WINDOW_TOKENS

from .converter import convert_messages_for_vision
from .vision_support import make_vision_error, _looks_like_mmproj_error
from .payload import build_llama_payload
from .request_model import request_model_for
from .http_client import get_async_client

logger = logging.getLogger("COOLEMS.Provider.Llama.NonStreaming")


async def chat_non_streaming(
    api_url: str,
    timeout: int,
    model: str,
    messages: List[Dict],
    temperature: float = 0.7,
    headers: Optional[dict] = None,
    thinking_mode: Optional[str] = None,
    omit_sampling: bool = False,
) -> str:
    """One non-streaming llama.cpp completion via the shared async client pool.

    headers: per-request headers (Bearer auth); None keeps the plain llama.cpp request.
    thinking_mode: canonical reasoning level ("none"/"low"/"medium"/"high") translated by the
    serving node's ThinkingPolicy; None sends no thinking keys.
    omit_sampling: drop temperature/top_p/top_k/min_p so the endpoint's own sampling applies
    (Strata's MODEL_CARD_SAMPLING).
    """
    messages = convert_messages_for_vision(messages)

    from .streaming import _resolve_thinking
    _mode, thinking_kwargs, _display = _resolve_thinking(api_url, model, thinking_mode, False)

    llama_payload = build_llama_payload(
        # The endpoint's own /props.model_alias when it serves under a different name
        # than the catalog file name (Strata does).
        model=request_model_for(api_url, model),
        messages=messages,
        stream=False,
        temperature=temperature,
        max_tokens=CONTEXT_WINDOW_TOKENS,
        thinking_kwargs=thinking_kwargs,
        omit_sampling=omit_sampling,
    )

    try:
        logger.info(f"Calling llama.cpp model (non-streaming): {model}")

        # Use shared async client pool — no blocking sync requests
        http_client = await get_async_client()
        resp = await http_client.post(
            f"{api_url}/v1/chat/completions",
            json=llama_payload,
            # (2026-11 strata) Bearer headers when the backend requires them (Strata).
            headers=headers,
            timeout=timeout,
        )

        if resp.status_code == 401:
            # (2026-11 strata) Only Strata authenticates: 401 = missing/wrong Bearer key.
            raise RuntimeError(
                f"Backend {api_url} rejected our credentials (HTTP 401). "
                "Set the Strata Bearer key in config/strata_servers.json ('api_key') "
                "or config.STRATA_API_KEY (env STRATA_API_KEY also works)."
            )
        if resp.status_code == 404:
            raise FileNotFoundError(f"Model '{model}' not found in llama.cpp")
        elif resp.status_code != 200:
            # (2026-08-23) Read the body so a vision rejection (no mmproj loaded)
            # is reported with a clean, actionable message instead of a bare HTTP code.
            err_text = (await resp.aread()).decode("utf-8", errors="replace")
            if _looks_like_mmproj_error(err_text):
                logger.error(f"[VISION] llama.cpp rejected image input: no mmproj loaded for '{model}'. Body: {err_text[:300]}")
                raise make_vision_error(model) from None
            # Same fallback rule as the streaming path: if we sent thinking keys and this
            # endpoint rejected the request, its advertised knob is not usable - demote so
            # later requests send nothing and still succeed.
            from .streaming import _demote_thinking
            if resp.status_code in (400, 422) or any(
                    t in err_text.lower() for t in ("reasoning_effort", "enable_thinking",
                                                    "thinking_budget", "chat_template_kwargs")):
                _demote_thinking(api_url, model,
                                 f"HTTP {resp.status_code}: {err_text.strip()[:160]}",
                                 thinking_kwargs)
            raise RuntimeError(f"llama.cpp returned HTTP {resp.status_code}: {err_text.strip()[:300]}")

        data = resp.json()
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()

        if not content:
            if "error" in data:
                raise RuntimeError(f"llama.cpp error: {data['error']}")
            content = "[AI returned empty response]"

        logger.info(f"llama.cpp response: {len(content)} chars")
        return content

    except httpx.ConnectError as e:
        raise ConnectionError("llama.cpp service is not running.") from e
    except httpx.TimeoutException as e:
        raise TimeoutError(f"llama.cpp request timed out after {timeout} seconds.") from e
    except httpx.HTTPError as e:
        # Backend died mid-request (crash / restart) - same expected-condition treatment
        # as the streaming path so chat_relay logs one clean line instead of a traceback.
        logger.warning(f"[LLAMA] llama.cpp connection dropped for model '{model}' "
                       f"({type(e).__name__}: {e})")
        raise ConnectionError(
            "llama.cpp connection dropped mid-response (backend died or was restarted). Please try again."
        ) from None
