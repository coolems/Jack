"""Context-exhaustion detection, lazy ToolCompilationError resolution, loop boundary."""
from typing import List, Dict, Any

from app.providers.coolems_client.errors import ContextWindowExceededError


def _is_context_exhaustion(err: BaseException) -> bool:
    """True when the provider failed because the prompt outgrew the context window.

    Two SERVER shapes mean the same thing and both recover by trimming history and re-sending
    a smaller payload:
      - an HTTP 400 rejected UP FRONT because the prompt exceeds the window
        (``ContextWindowExceededError``, or the 'exceeds the context window' /
        'requests are never truncated' markers it survives the WS pipe with), and
      - an HTTP 500 where the engine truncated its own tool-call JSON mid-output
        (the existing 'truncated its own tool-call' marker).
    """
    if isinstance(err, ContextWindowExceededError):
        return True
    text = str(err)
    return ("truncated its own tool-call" in text
            or "exceeds the context window" in text
            or "exceeds the available context size" in text
            or "requests are never truncated" in text)


def _loop_boundary(messages: List[Dict]) -> int:
    """Index where the CURRENT loop begins: one past the protected user prompt.

    Derived from the `_protect` tag on the message dict rather than a captured index, so
    it stays correct after a trim rebuilds the list (removals happen BEFORE the boundary,
    which shifts every later index down). Everything after that prompt is what this loop
    appended - assistant replies, tool results, mid-run steering and notices - and is never
    trimmed.
    """
    for i, msg in enumerate(messages):
        if isinstance(msg, dict) and msg.get("_protect") is True:
            return i + 1
    return len(messages)



# Lazy-import ToolCompilationError to avoid circular dependency at module load time
_TOOL_COMPILATION_ERROR: Any = None
_TOOL_COMPILATION_ERROR_RESOLVED = False


def _get_tool_compilation_error():
    """Get the ToolCompilationError class (lazy import, resolved ONCE).

    The class is a constant: resolve it once and cache the result (including the
    "not available" result), so repeated calls are a dict-free attribute read instead of
    two failed imports per occurrence on a hot error path.
    """
    global _TOOL_COMPILATION_ERROR, _TOOL_COMPILATION_ERROR_RESOLVED
    if _TOOL_COMPILATION_ERROR_RESOLVED:
        return _TOOL_COMPILATION_ERROR
    try:
        from tools.remote_tools.dynamic_loader import ToolCompilationError
        _TOOL_COMPILATION_ERROR = ToolCompilationError
    except ImportError:
        # Fallback for when running in CLIENT context where module path differs
        try:
            from CLIENT.tools.remote_tools.dynamic_loader import ToolCompilationError
            _TOOL_COMPILATION_ERROR = ToolCompilationError
        except ImportError:
            _TOOL_COMPILATION_ERROR = None
    _TOOL_COMPILATION_ERROR_RESOLVED = True
    return _TOOL_COMPILATION_ERROR


