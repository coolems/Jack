"""ReAct loop control package.

Public surface mirrors the former single-module ``react_loop.py`` so every existing
``from .react_loop import X`` (and ``from logic import react_loop``) keeps working. The
three provider hooks below live here on purpose: tests monkeypatch them on this package,
and ``loop.run_react_loop`` reads them back through the package namespace at call time.
"""

from utils.history_manager import max_history_tokens
from client_config import get_context_window
from ..provider_call import call_provider_with_retry

from .loop import run_react_loop
from .turn_context import AgentTurnContext, RunOutcome, TurnUsage
from .errors import _is_context_exhaustion, _loop_boundary, _get_tool_compilation_error
from .parsing import (
    _tool_call_args_chars,
    _oversized_tool_calls,
    _is_valid_tool_call,
    _extract_tool_calls,
    _extract_reasoning_content,
    _repair_json_arguments,
)
from .steering import (
    TOOL_SKIPPED_FOR_STEER,
    _has_pending_steers,
    _apply_pending_steers,
    _append_skipped_tool_results,
)
from .tools_control import (
    _schema_by_name,
    _schema_token_cost,
    _refresh_local_tools,
    _mcp_instructions_for_tools,
    _handle_request_tools_call,
    _recover_markup_tools,
)
from .execution import (
    PARALLEL_SAFE_TOOLS,
    _execute_single_tool_call,
    _execute_tool_batch,
    can_run_parallel,
)
from .notices import LoopNotices, notify_generation_stopped

__all__ = [
    # entry point
    "run_react_loop",
    # per-turn context (M7)
    "AgentTurnContext",
    "RunOutcome",
    "TurnUsage",
    # provider hooks (monkeypatchable)
    "max_history_tokens",
    "get_context_window",
    "call_provider_with_retry",
    # errors
    "_is_context_exhaustion",
    "_loop_boundary",
    "_get_tool_compilation_error",
    # parsing
    "_tool_call_args_chars",
    "_oversized_tool_calls",
    "_is_valid_tool_call",
    "_extract_tool_calls",
    "_extract_reasoning_content",
    "_repair_json_arguments",
    # steering
    "TOOL_SKIPPED_FOR_STEER",
    "_has_pending_steers",
    "_apply_pending_steers",
    "_append_skipped_tool_results",
    # tools control
    "_schema_by_name",
    "_schema_token_cost",
    "_refresh_local_tools",
    "_mcp_instructions_for_tools",
    "_handle_request_tools_call",
    "_recover_markup_tools",
    # execution
    "PARALLEL_SAFE_TOOLS",
    "_execute_single_tool_call",
    "_execute_tool_batch",
    "can_run_parallel",
    # notices
    "LoopNotices",
    "notify_generation_stopped",
]
