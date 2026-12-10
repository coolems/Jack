"""Streaming chat logic for the llama.cpp provider (split package).

See _chat_stream.py (chat_stream) and the _errors/_context_guard/_thinking/_sse helper
modules. The public API is re-exported here so every existing
``from .streaming import ...`` / ``from ..llama.streaming import ...`` site keeps working.
"""
from ..http_client import get_async_client

from ._chat_stream import chat_stream
from ._context_guard import _count_prompt_tokens, _prompt_text_for_tokenize
from ._errors import (
    _is_backend_unavailable,
    _is_context_window_exceeded,
    _parse_context_window_400,
)
from ._sse import _iter_sse_with_stall
from ._thinking import _thinking_policy_for, _resolve_thinking, _demote_thinking

__all__ = [
    "chat_stream",
    "get_async_client",
    "_thinking_policy_for",
    "_resolve_thinking",
    "_demote_thinking",
    "_iter_sse_with_stall",
    "_is_backend_unavailable",
    "_is_context_window_exceeded",
    "_parse_context_window_400",
    "_count_prompt_tokens",
    "_prompt_text_for_tokenize",
]
