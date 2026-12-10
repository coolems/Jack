"""Outage / context-window detection helpers for the llama.cpp stream.

Body/status markers that classify an HTTP failure as "engine down/restarting" (recoverable)
versus a permanent request failure, and the regexes that extract real token counts from a
context-window rejection body.
"""
import re


#: Body/status markers that mean "the engine is DOWN or RESTARTING and will come back",
#: as opposed to a permanent request failure (bad model, bad prompt, auth).
_BACKEND_UNAVAILABLE_MARKERS = (
    "engine exited before it was ready",
    "engine stopped",
    "engine did not start",
    "engine had stopped",
    "stopped making progress",
    "no progress",
    "mib free",
    "loading the experts",
    "starting the engine",
)


def _is_backend_unavailable(status_code: int, body: str) -> bool:
    """True when an HTTP failure means 'engine down/restarting', not a bad request.

    Strata's engine answers 503 with a JSON body naming the cause (OOM reserve, no-progress
    watchdog, expert reload). These are recoverable: the client should wait/resume, not fail
    the whole turn. 502/503/504 are treated as down regardless of body.
    """
    if status_code in (502, 503, 504):
        return True
    low = (body or "").lower()
    return any(m in low for m in _BACKEND_UNAVAILABLE_MARKERS)


#: Body markers that mean "the prompt alone exceeds the engine's context window", as opposed
#: to a malformed request (bad field, unknown model, thinking-key rejection). The engine
#: rejects these BEFORE generation; the fix is to send less context, never to wait.
_CONTEXT_WINDOW_MARKERS = (
    "exceeds the context window",
    "exceeds the available context size",
    "requests are never truncated",
    "prompt is too long",
    "prompt too long",
)

#: "request exceeds the context window: prompt (305082/321877 tokens) > 262144; ..."
_CONTEXT_WINDOW_400_RE = re.compile(
    r"prompt\s*\(\s*(\d+)\s*/\s*(\d+)\s*tokens?\s*\)\s*>\s*(\d+)", re.IGNORECASE)

#: llama.cpp "request (5429 tokens) exceeds the available context size (4096 tokens)".
_CONTEXT_WINDOW_LLAMACPP_RE = re.compile(
    r"request\s*\(\s*(\d+)\s*tokens?\s*\)\s*exceeds\s+the\s+available\s+context\s+size"
    r"\s*\(\s*(\d+)\s*tokens?\s*\)", re.IGNORECASE)

#: Basalt "request exceeds the context window: prompt (68020 tokens) leaves no room to answer
#: in the context (65536); requests are never truncated", and its max-tokens variant
#: "prompt (N tokens) + max tokens (M) exceeds the context (C); requests are never truncated".
_CONTEXT_WINDOW_BASALT_RE = re.compile(
    r"prompt\s*\(\s*(\d+)\s*tokens?\s*\)\s*(?:"
    r"leaves no room to answer in the context\s*\(\s*(\d+)\s*\)"
    r"|"
    r"\+ max tokens\s*\(\s*\d+\s*\)\s*exceeds the context\s*\(\s*(\d+)\s*\)"
    r")", re.IGNORECASE)


def _is_context_window_exceeded(status_code: int, body: str) -> bool:
    """True when the engine rejected the request because the prompt exceeds its window."""
    if status_code not in (400, 413, 422):
        return False
    low = (body or "").lower()
    return any(m in low for m in _CONTEXT_WINDOW_MARKERS)


def _parse_context_window_400(body: str):
    """(prompt_tokens, context_window) from a context-window rejection body, or (None, None)."""
    m = _CONTEXT_WINDOW_400_RE.search(body or "")
    if m:
        return int(m.group(1)), int(m.group(3))
    m = _CONTEXT_WINDOW_LLAMACPP_RE.search(body or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    m = _CONTEXT_WINDOW_BASALT_RE.search(body or "")
    if m:
        return int(m.group(1)), int(m.group(2) or m.group(3))
    return None, None


