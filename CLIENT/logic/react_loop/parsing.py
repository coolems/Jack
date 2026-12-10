"""Tool-call parsing / validation helpers (pure, no I/O)."""
import json
import logging
from typing import List, Dict, Any

logger = logging.getLogger("COOLEMS.Logic.ReactLoop")


def _tool_call_args_chars(tc: Dict) -> int:
    """Serialized size (chars) of one tool call's arguments, for the payload budget."""
    if not isinstance(tc, dict):
        return 0
    func = tc.get("function")
    args = func.get("arguments") if isinstance(func, dict) else None
    if isinstance(args, str):
        return len(args)
    if isinstance(args, dict):
        try:
            return len(json.dumps(args))
        except (TypeError, ValueError):
            return 0
    return 0


def _oversized_tool_calls(tool_calls: List[Dict], limit: int) -> List[Dict]:
    """Tool calls whose serialized arguments exceed *limit* chars (pre-flight budget)."""
    return [tc for tc in tool_calls if _tool_call_args_chars(tc) > limit]


def _is_valid_tool_call(tc: Dict) -> bool:
    """Validate a tool call has a non-empty function name.

    Filters out malformed tool calls where the model returned empty/whitespace names.
    This prevents 'unknown' tool errors when the model hallucinates incomplete tool calls.

    Tool call structure from llama.cpp streaming:
        {
            "id": "call_xxx",
            "type": "function",
            "function": {"name": "tool_name", "arguments": "{}"}
        }
    """
    if not isinstance(tc, dict):
        return False
    
    func = tc.get("function")
    if not isinstance(func, dict):
        return False
    
    name = func.get("name", "")
    if not isinstance(name, str) or not name.strip():
        logger.info("Rejected native tool call with an empty name")
        return False
    
    return True


def _extract_tool_calls(result: Any) -> list:
    """Extract tool calls from provider result."""
    if isinstance(result, dict) and result.get("type") == "tool_calls":
        return result.get("tool_calls") if isinstance(result.get("tool_calls"), list) else [None]


    if isinstance(result, str):
        try:
            parsed = json.loads(result)
            if isinstance(parsed, dict) and parsed.get("type") == "tool_calls":
                return parsed.get("tool_calls") if isinstance(parsed.get("tool_calls"), list) else [None]
        except json.JSONDecodeError:
            logger.debug("[AGENTIC.DEBUG] react_loop - Response is plain text (not JSON), no tool calls")


    return []


def _extract_reasoning_content(result: Any) -> str:
    """Reasoning content the provider returned alongside a tool-call batch.

    The SERVER echoes reasoning_content in the tool_calls JSON so the next provider call
    of the SAME turn can send it back (DeepSeek requires it in thinking mode). Returns ""
    when the result is plain text or carries no reasoning.
    """
    if isinstance(result, dict):
        return result.get("reasoning_content") or ""
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
            if isinstance(parsed, dict):
                return parsed.get("reasoning_content") or ""
        except json.JSONDecodeError:
            pass
    return ""


def _repair_json_arguments(args_str):
        """Repair and parse malformed JSON from streamed tool call arguments.

        Only ONE safe completion is attempted: appending missing closing brackets
        when the payload is otherwise complete. A genuinely TRUNCATED payload (output
        token limit hit mid-string) or a corrupted one (raw newlines / stray quotes in
        values) is NEVER "repaired" - any dict salvaged from it would be partial data,
        and executing that (e.g. half-written python_exec code) is worse than failing loud.
        Returns parsed dict on success, None when the payload cannot be recovered
        safely (caller then feeds an actionable error back to the model).
        """
        if not args_str or not isinstance(args_str, str):
            return None

        # First try: parse as-is
        try:
            result = json.loads(args_str)
            if isinstance(result, dict):
                return result
        except (json.JSONDecodeError, TypeError):
            logger.debug("React loop: initial JSON parse failed for tool args, attempting repair")

        s = args_str.strip()

        # Safe completion: append the missing closing bracket when the payload is
        # otherwise complete (streaming occasionally drops only the final closer).
        for closing in ['}', ']', '{}', ']']:
            try:
                repaired = json.loads(s + closing)
                if isinstance(repaired, dict):
                    return repaired
            except (json.JSONDecodeError, TypeError):
                continue




        logger.debug("Could not repair JSON arguments (length=%d)", len(args_str))
        return None


