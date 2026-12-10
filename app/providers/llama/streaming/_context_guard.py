"""Context-window token accounting helpers.

Exact prompt-token counting via the engine's /tokenize endpoint (advisory only - every
failure falls back to the chars/4 estimate) and the flattened prompt text used for it.
"""
import json
import logging
from typing import Optional

from ..http_client import get_async_client

logger = logging.getLogger("COOLEMS.Provider.Llama.Streaming")


#: Fraction of the window above which the chars/4 estimate is no longer trusted for the
#: OUTPUT clamp and the engine's own tokenizer is asked instead. Below it the clamp is inert
#: (the free room is already larger than LLAMA_SERVER_MAX_NEW_TOKENS), so a normal chat never
#: pays for the extra probe.
_TOKENIZE_PROBE_WINDOW_FRACTION = 0.55

#: Short timeout for the /tokenize probe: it is advisory, so it may never delay a request.
_TOKENIZE_TIMEOUT_SEC = 10.0

#: Nodes that answered /tokenize with "no such endpoint" (Basalt, Ollama, hosted APIs).
#: Remembered per api_url so the probe is not re-paid on every request of a non-llama node.
_TOKENIZE_UNSUPPORTED = set()


def _prompt_text_for_tokenize(messages, tools=None):
    """(flattened prompt text, attached image count) for an exact /tokenize count.

    Mirrors what _msg_chars charges MINUS the image blobs: text and tool-call arguments are
    tokenized for real, while every image keeps its flat VISION estimate (the CLIP encoder's
    cost, not the base64 payload size). Chat-template markers are not reproduced, so the count
    sits a few tokens below the engine's own - close enough to steer the output clamp, and
    never used to refuse a request.
    """
    parts = []
    images = 0
    for m in messages:
        if not isinstance(m, dict):
            continue
        content = m.get("content", "")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    parts.append(str(part.get("text", "")))
                elif part.get("type") == "image_url":
                    images += 1
            imgs = m.get("images")
            if isinstance(imgs, list):
                images += len(imgs)
        else:
            parts.append(str(content))
        tcs = m.get("tool_calls")
        if tcs:
            try:
                parts.append(json.dumps(tcs))
            except (TypeError, ValueError):
                parts.append(str(tcs))
        parts.append("\n")
    if tools:
        try:
            parts.append(json.dumps(tools))
        except (TypeError, ValueError):
            parts.append(str(tools))
    return "".join(parts), images


async def _count_prompt_tokens(api_url: str, text: str) -> Optional[int]:
    """Exact prompt token count from the engine's /tokenize, or None when it cannot be had.

    Strictly advisory. Every failure path (endpoint missing, timeout, odd body, unparsable
    JSON) returns None so the caller keeps its chars/4 estimate; a chat request must never
    fail or hang because a tokenizer probe did.
    """
    if not text:
        return None
    if api_url in _TOKENIZE_UNSUPPORTED:
        return None
    try:
        client = await get_async_client()
        resp = await client.post(
            f"{api_url}/tokenize",
            json={"content": text},
            timeout=_TOKENIZE_TIMEOUT_SEC,
        )
        if resp.status_code in (404, 405, 501):
            _TOKENIZE_UNSUPPORTED.add(api_url)
            logger.debug(f"[CONTEXT-GUARD] {api_url} exposes no /tokenize - using estimate")
            return None
        if resp.status_code != 200:
            logger.debug(
                f"[CONTEXT-GUARD] /tokenize HTTP {resp.status_code} - using chars/4 estimate")
            return None
        tokens = resp.json().get("tokens")
        if isinstance(tokens, list) and tokens:
            return len(tokens)
        return None
    except Exception as e:
        logger.debug(f"[CONTEXT-GUARD] /tokenize probe failed ({e}) - using chars/4 estimate")
        return None


