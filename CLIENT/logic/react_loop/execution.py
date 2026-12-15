"""Execute tool calls and append their results in call order.

One call: ``_execute_single_tool_call`` (prepare -> run -> append).
A batch of independent read-only calls: ``_execute_tool_batch`` runs them concurrently
with ``asyncio.gather`` and still appends every result in the ORIGINAL call order.
"""

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from ..tool_arguments import argument_problem, input_error
from ..tool_lock import tool_lock, SCREEN_BROWSER_TOOLS
from .parsing import _repair_json_arguments
from .turn_context import schema_of

logger = logging.getLogger("COOLEMS.Logic.ReactLoop")


#: Read-only tools safe to run CONCURRENTLY inside one batch: they never mutate the
#: workspace, never drive the desktop/browser (no screen lock, no consent card) and do not
#: depend on another call's result. Everything else stays strictly in call order.
PARALLEL_SAFE_TOOLS: frozenset = frozenset({
    "read_file", "list_files", "glob_files", "grep",
    "view_image", "transcribe_image",
    "web_search", "fetch_url", "youtube_search",
    "get_current_time",
})


def can_run_parallel(tool_name: str) -> bool:
    """True when *tool_name* may run concurrently with its neighbours in the same batch."""
    return tool_name in PARALLEL_SAFE_TOOLS


def _prepare_tool_call(tc: Dict, config: Any, repeat_guard: Optional[Any] = None) -> Dict:
    """Validate one tool call WITHOUT executing it or touching ``messages``.

    Returns either::

        {"kind": "run", "tool_name", "tool_id", "tool_args"}
        {"kind": "reject", "messages": [...]}   # appended in place of the result

    Rejections cover the three pre-execution gates: malformed arguments, schema mismatch
    and the repeat guard.
    """
    # Tool call structure nests name/arguments inside the "function" key.
    func = tc.get("function", {}) if isinstance(tc, dict) else {}
    tool_name = func.get("name", "unknown") if isinstance(func, dict) else "unknown"
    tool_id = tc.get("id", "")

    # Parse arguments - handle both JSON strings and already-parsed dicts
    try:
        args_str = func.get("arguments", "{}") if isinstance(func, dict) else "{}"
        if isinstance(args_str, str):
            try:
                parsed_args = json.loads(args_str)
            except json.JSONDecodeError:
                logger.warning(f"[AGENTIC.DEBUG] react_loop - Malformed JSON in tool arguments for {tool_name}, attempting repair")
                parsed_args = _repair_json_arguments(args_str)
                if parsed_args is None:
                    raise ValueError("invalid argument JSON")
        else:
            parsed_args = args_str
    except (ValueError, RecursionError):
        logger.info("Rejected malformed JSON arguments for %s", tool_name)

        # Tell the model WHAT to do instead of echoing its own broken JSON back at it.
        # The usual cause is the output token limit cutting the tool-call JSON mid-string,
        # so the fix on the next iteration is a smaller payload, not a retry of the same one.
        error_msg = (
            f"Tool argument parsing failed for '{tool_name}': malformed or truncated JSON in tool arguments "
            '(likely hit the output token limit). Do NOT retry the same large payload - re-issue this'
            ' call with a SMALLER argument (e.g. split the code into multiple smaller python_exec calls)'
        )
        return {"kind": "reject", "messages": [{
            "role": "tool",
            "content": error_msg,
            "tool_call_id": tool_id,
        }]}

    schema = next(((d.get("function") or {}).get("parameters")
                   for d in schema_of(config)
                   if (d.get("function") or {}).get("name") == tool_name), None)
    problem = argument_problem(parsed_args, schema)
    if problem:
        logger.info("Rejected invalid arguments for %s", tool_name)
        return {"kind": "reject", "messages": [{
            "role": "tool", "content": input_error(tool_name, problem), "tool_call_id": tool_id,
        }]}

    # ---- REPEAT-TOOL-CALL GUARD ----
    # When the last N executed calls all match this one exactly (same name + same args),
    # do NOT run it again and do NOT add its result to history. The OpenAI contract still
    # requires a role="tool" result per tool_call id, so a synthetic "not re-run" result
    # keeps the batch valid, followed by ONE [SYSTEM NOTICE] telling the model to read the
    # existing results carefully instead of repeating the call.
    if repeat_guard is not None and repeat_guard.is_repeat(tool_name, parsed_args):
        notice = repeat_guard.build_notice(tool_name, parsed_args)
        return {
            "kind": "reject",
            # The role="tool" result keeps the OpenAI contract valid. The corrective
            # [SYSTEM NOTICE] is attached as notice metadata so the caller can route it
            # through LoopNotices (replace/expire) instead of stacking user messages.
            "messages": [
                {"role": "tool", "content": notice["tool_content"], "tool_call_id": tool_id},
            ],
            "notice_kind": "repeat_guard",
            "notice_content": notice["system_content"],
        }

    return {"kind": "run", "tool_name": tool_name, "tool_id": tool_id, "tool_args": parsed_args}


async def _run_prepared_call(
    prep: Dict,
    tool_executor: Any,
    config: Any,
    live_messages: List[Dict],
    conversation_history: List[Dict],
):
    """Execute one prepared call. Returns ``(result_text, executed)``.

    ``executed`` is False when the tool raised: the error text is the result for the model,
    but the call must not count as an executed entry of the repeat guard.
    """
    tool_name = prep["tool_name"]
    parsed_args = prep["tool_args"]
    try:
        # ToolExecutor.execute() returns the tool result text.
        # live_messages=messages is required: tool-viewed image pixels (view_image /
        # screenshots) are sanitized OUT of the tool-result text before it is appended to
        # history, and ToolExecutor re-attaches them to the PROTECTED current-user prompt so
        # the NEXT provider call carries real pixels. `conversation_history` is a DIFFERENT
        # list from the one actually sent to the provider (build_messages copies history[:-1]
        # and creates a fresh protected user message), so re-attaching there lands on a dict
        # that is never sent and the model only sees the "[image: ... chars sanitized]" text.
        # Screen/browser tools are serialized across chats: two agentic loops must not fight
        # over the same mouse/keyboard at once.
        _owner = getattr(config, 'conversation_id', None) or '_unknown'
        if tool_name in SCREEN_BROWSER_TOOLS:
            async with tool_lock(_owner):
                result_text = await tool_executor.execute(
                    tool_name=tool_name,
                    tool_args=parsed_args,
                    conversation_history=conversation_history,
                    websocket=config.websocket,
                    live_messages=live_messages,
                    conversation_id=getattr(config, 'conversation_id', None)  # python_exec approval gate
                )
        else:
            result_text = await tool_executor.execute(
                tool_name=tool_name,
                tool_args=parsed_args,
                conversation_history=conversation_history,
                websocket=config.websocket,
                live_messages=live_messages,
                conversation_id=getattr(config, 'conversation_id', None)  # python_exec approval gate
            )
        return str(result_text), True

    except Exception as e:
        logger.error(f"[AGENTIC.DEBUG] react_loop - Tool execution failed for {tool_name}: {e}")
        return f"Tool execution error: {str(e)[:500]}", False


def _emit_notice(notices: Optional[Any], messages: List[Dict], kind: str,
                 content: str, iteration: int) -> None:
    """Route a corrective notice through the registry when present (direct fallback)."""
    if notices is not None:
        notices.emit(messages, kind, content, iteration=iteration)
    else:
        messages.append({"role": "user", "content": content})


def _append_reject(
    item: Dict,
    messages: List[Dict],
    notices: Optional[Any] = None,
    iteration: int = 0,
) -> None:
    """Append a rejection's tool result(s) and its optional corrective notice."""
    messages.extend(item["messages"])
    if item.get("notice_kind") and item.get("notice_content"):
        _emit_notice(notices, messages, item["notice_kind"], item["notice_content"], iteration)


def _append_tool_outcome(
    prep: Dict,
    outcome: tuple,
    messages: List[Dict],
    repeat_guard: Optional[Any] = None,
) -> None:
    """Append the role="tool" result of one executed call (and record it in the guard)."""
    result_text, executed = outcome
    messages.append({
        "role": "tool",
        "content": result_text,
        "tool_call_id": prep["tool_id"],
    })
    # Record the EXECUTED call in the repeat guard so an identical future call can be
    # detected against it (last N window, see logic/repeat_guard.py).
    if executed and repeat_guard is not None:
        repeat_guard.record(prep["tool_name"], prep["tool_args"], result_text)


async def _execute_single_tool_call(
    tc: Dict,
    tool_executor: Any,
    config: Any,
    messages: List[Dict],
    conversation_history: List[Dict],
    repeat_guard: Optional[Any] = None,
    notices: Optional[Any] = None,
    iteration: int = 0,
) -> None:
    """Execute one tool call and append its result message to *messages*.

    Tool call structure from llama.cpp streaming (OpenAI format):
        {
            "id": "call_xxx",
            "type": "function",
            "function": {"name": "tool_name", "arguments": "{}"}
        }

    Args:
        tc: Tool call dict from provider.
        tool_executor: ToolExecutor instance.
        config: AgenticModeConfig.
        messages: Current message list (modified in place).
        conversation_history: Full conversation history for context.
        repeat_guard: RepeatToolCallGuard for this turn (blocks identical repeated calls).
    """
    item = _prepare_tool_call(tc, config, repeat_guard)
    if item["kind"] == "reject":
        _append_reject(item, messages, notices, iteration)
        return
    outcome = await _run_prepared_call(item, tool_executor, config, messages, conversation_history)
    _append_tool_outcome(item, outcome, messages, repeat_guard)


async def _execute_tool_batch(
    tcs: List[Dict],
    tool_executor: Any,
    config: Any,
    messages: List[Dict],
    conversation_history: List[Dict],
    repeat_guard: Optional[Any] = None,
    notices: Optional[Any] = None,
    iteration: int = 0,
) -> None:
    """Run independent read-only tool calls of one batch CONCURRENTLY.

    Only calls that passed ``can_run_parallel`` may be passed here: they have no shared
    side effects, so their wall-clock time overlaps instead of adding up. Results (and any
    rejection messages) are appended in the ORIGINAL call order, so the history contract
    (one role="tool" message per tool_call id, in the order the assistant emitted them) is
    exactly the same as running the calls one by one.
    """
    items = [_prepare_tool_call(tc, config, repeat_guard) for tc in tcs]
    run_positions = [i for i, it in enumerate(items) if it["kind"] == "run"]
    outcomes = await asyncio.gather(*(
        _run_prepared_call(items[i], tool_executor, config, messages, conversation_history)
        for i in run_positions
    ))
    outcome_by_pos = dict(zip(run_positions, outcomes))
    pending_notices = []
    # Every tool result first, in call order: strict OpenAI-compatible servers expect all
    # role="tool" replies to follow the assistant tool_calls message contiguously. The
    # corrective notices are appended after the batch through the registry.
    for i, item in enumerate(items):
        if item["kind"] == "reject":
            messages.extend(item["messages"])
            if item.get("notice_kind") and item.get("notice_content"):
                pending_notices.append((item["notice_kind"], item["notice_content"]))
        else:
            _append_tool_outcome(item, outcome_by_pos[i], messages, repeat_guard)
    for kind, content in pending_notices:
        _emit_notice(notices, messages, kind, content, iteration)
