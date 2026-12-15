"""Prompt token calibration for the agentic context budget.

ONE source of truth for prompt cost:

  - The SERVER reports ``prompt_tokens`` for every answered request. The loop stores it as
    an anchor overhead: ``anchor_overhead = prompt_tokens - local_est(messages) - schema``.
    From then on ``current_tokens = local_est(messages) + schema + anchor_overhead`` is
    server-accurate and still follows every local change (new messages, a trim).
  - Before the first request of a turn there is no anchor yet. ``calibrate_prompt_tokens``
    makes ONE ``provider.tokenize()`` round-trip for the whole prompt text and seeds the
    same overhead, so the very first budget decision is server-exact too.

The local estimator is ``utils.history_manager.estimate_message_tokens`` (chars/4 + role
framing) everywhere: there is no per-message exact cache and no second estimator mixed
into the sum. The server counts message text only (role/chat-template framing and images
are a near-constant overhead the anchor carries), so the calibrated text excludes them.
"""

import json
import logging
from typing import Optional

from utils.history_manager import _sanitize_base64_in_string

logger = logging.getLogger("COOLEMS.TokenCounter")


def _message_text(msg) -> str:
    """The prompt text of one message: content + tool_calls.

    Role framing and images are excluded: the server counts those as a near-constant
    overhead that the anchor already captures, so mixing them in here would double-count.
    ``image_url`` list parts are skipped for the same reason (the estimate charges them a
    fixed per-image cost instead of text).
    """
    if not isinstance(msg, dict):
        return str(msg)
    parts = []
    content = msg.get("content")
    if isinstance(content, str):
        s = content
        if "base64" in s.lower() and len(s) > 10000:
            s = _sanitize_base64_in_string(s)
        parts.append(s)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    parts.append(part.get("text", ""))
            else:
                parts.append(str(part))
    tcs = msg.get("tool_calls")
    if tcs:
        try:
            parts.append(json.dumps(tcs))
        except (TypeError, ValueError):
            parts.append(str(tcs))
    return "\n".join(p for p in parts if p)


def _prompt_text(messages) -> str:
    """All message texts of one prompt, joined for a single tokenize call."""
    return "\n".join(t for t in (_message_text(m) for m in messages) if t)


async def _tokenize_or_none(provider, text: str, model: str | None = None):
    """Exact token count of *text* via the server, or None when it is unavailable.

    Never raises: a dead tokenizer must degrade to the chars/4 estimate, not break the
    budget chain. Returns None for a non-int/negative result (server sent something odd).
    """
    tok = getattr(provider, "tokenize", None) if provider is not None else None
    if not callable(tok):
        return None
    try:
        n = await tok(text, model=model)
    except TypeError as e:
        # Only a signature mismatch ("unexpected keyword argument 'model'") justifies the
        # older-provider retry. Any OTHER TypeError came from inside the tokenizer, so
        # re-asking would just pay a second round-trip for the same failure.
        if "unexpected keyword argument" not in str(e):
            logger.debug(f"[TOKEN-COUNTER] exact tokenize raised ({e}); chars/4 fallback")
            return None
        try:
            n = await tok(text)
        except Exception as e2:  # pragma: no cover - defensive
            logger.debug(f"[TOKEN-COUNTER] exact tokenize raised ({e2}); chars/4 fallback")
            return None
    except Exception as e:  # pragma: no cover - defensive
        logger.debug(f"[TOKEN-COUNTER] exact tokenize raised ({e}); chars/4 fallback")
        return None
    return n if isinstance(n, int) and n >= 0 else None


async def calibrate_prompt_tokens(provider, messages, model: str | None = None) -> Optional[int]:
    """Exact token count of the message text of *messages* - ONE server tokenize call.

    Returns None when the tokenizer is unavailable (hosted backend / llama down), so the
    caller keeps the chars/4 estimate. An empty prompt is 0 tokens without a round-trip.
    """
    text = _prompt_text(messages)
    if not text:
        return 0
    return await _tokenize_or_none(provider, text, model=model)
