"""Execute one tool call and append its result message to the list."""
import json
import logging
from typing import List, Dict, Any, Optional

from ..tool_arguments import argument_problem, input_error
from ..tool_lock import tool_lock, SCREEN_BROWSER_TOOLS
from .parsing import _repair_json_arguments

logger = logging.getLogger("COOLEMS.Logic.ReactLoop")


async def _execute_single_tool_call(
    tc: Dict,
    tool_executor: Any,
    config: Any,
    messages: List[Dict],
    conversation_history: List[Dict],
    repeat_guard: Optional[Any] = None,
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

        # Add tool result message with error
        tool_result_msg = {
            "role": "tool",
            "content": error_msg,
            "tool_call_id": tool_id
        }
        messages.append(tool_result_msg)
        return


    schema = next(((d.get("function") or {}).get("parameters")
                   for d in (getattr(config, "ollama_tools", None) or [])
                   if (d.get("function") or {}).get("name") == tool_name), None)
    problem = argument_problem(parsed_args, schema)
    if problem:
        logger.info("Rejected invalid arguments for %s", tool_name)
        messages.append({"role": "tool", "content": input_error(tool_name, problem), "tool_call_id": tool_id})
        return

    # ---- REPEAT-TOOL-CALL GUARD ----
    # When the last N executed calls all match this one exactly (same name + same args),
    # do NOT run it again and do NOT add its result to history. The OpenAI contract still
    # requires a role="tool" result per tool_call id, so a synthetic "not re-run" result
    # keeps the batch valid, followed by ONE [SYSTEM NOTICE] telling the model to read the
    # existing results carefully instead of repeating the call.
    if repeat_guard is not None and repeat_guard.is_repeat(tool_name, parsed_args):
        notice = repeat_guard.build_notice(tool_name, parsed_args)
        messages.append({"role": "tool", "content": notice["tool_content"], "tool_call_id": tool_id})
        messages.append({"role": "user", "content": notice["system_content"]})
        return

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
                    live_messages=messages,
                    conversation_id=getattr(config, 'conversation_id', None)  # python_exec approval gate
                )
        else:
            result_text = await tool_executor.execute(
                tool_name=tool_name,
                tool_args=parsed_args,
                conversation_history=conversation_history,
                websocket=config.websocket,
                live_messages=messages,
                conversation_id=getattr(config, 'conversation_id', None)  # python_exec approval gate
            )

        # Add tool result message (full result - no history cap; the context-budget
        # chain (warning/trim/guardian) is what keeps the window safe).
        tool_result_msg = {
            "role": "tool",
            "content": str(result_text),
            "tool_call_id": tool_id
        }
        messages.append(tool_result_msg)

        # Record the EXECUTED call in the repeat guard so an identical future call can be
        # detected against it (last N window, see logic/repeat_guard.py).
        if repeat_guard is not None:
            repeat_guard.record(tool_name, parsed_args, result_text)


    except Exception as e:
        logger.error(f"[AGENTIC.DEBUG] react_loop - Tool execution failed for {tool_name}: {e}")
        error_msg = f"Tool execution error: {str(e)[:500]}"
    
        # Add tool result message with error
        tool_result_msg = {
            "role": "tool",
            "content": error_msg,
            "tool_call_id": tool_id
        }
        messages.append(tool_result_msg)


