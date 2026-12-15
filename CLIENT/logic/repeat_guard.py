"""Repeat-tool-call guard for the agentic (ReAct) loop.

Detects the endless-loop pattern where the model re-issues the SAME tool call with the
SAME arguments and gets the SAME result back, over and over. When the last N executed calls
(default 3) all match the incoming one, the duplicate is NOT executed and its result is NOT
appended to history - a system notice tells the model it already made this exact call and
must read the existing results carefully instead.
"""

import json
import logging
from collections import deque
from typing import Any, Dict, Optional


logger = logging.getLogger("COOLEMS.Logic.RepeatGuard")


class RepeatToolCallGuard:
    """Per-turn detector for repeated identical tool calls.

    Usage inside the loop:
        guard = RepeatToolCallGuard(window=AGENTIC_REPEAT_CALL_WINDOW)
        ...
        if guard.is_repeat(tool_name, parsed_args):
            # do NOT execute; append the synthetic result + system notice
            return
        result_text = await executor.execute(...)
        guard.record(tool_name, parsed_args, result_text)
    """

    def __init__(self, window: int = 3, same_tool_limit: int = 6):
        self.window = max(1, int(window))
        self.same_tool_limit = max(2, int(same_tool_limit))
        # (name, normalized_arguments, result_text) of the last executed calls
        self._history: deque = deque(maxlen=self.window)
        # Consecutive same-tool tracking (any arguments, different from the identical-repeat
        # check above): last tool name + how many calls in a row hit that same name.
        self._last_tool: Optional[str] = None
        self._same_tool_run: int = 0

    @staticmethod
    def _normalize_args(args: Any) -> str:
        """Canonical JSON form of the arguments so key order/whitespace never hides a repeat."""
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                return args.strip()
        try:
            return json.dumps(args, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(args)

    def is_repeat(self, tool_name: str, args: Any) -> bool:
        """True when ALL recorded calls in the window match name + args exactly."""
        if len(self._history) < self.window:
            return False
        norm = self._normalize_args(args)
        return all(name == tool_name and stored_args == norm
                   for name, stored_args, _ in self._history)

    def record(self, tool_name: str, args: Any, result_text: str) -> None:
        """Store one EXECUTED call so future duplicates can be detected against it."""
        self._history.append((tool_name, self._normalize_args(args), str(result_text)))

    def track_same_tool(self, tool_name: str) -> Optional[str]:
        """Advance the consecutive-same-tool counter; return a convergence notice on the
        threshold, else None.

        The identical-repeat guard only sees byte-identical calls; a reasoning model that
        re-searches with DIFFERENT arguments (grep pattern A, B, C, ...) slips past it and
        can spin for the whole iteration budget. This counts calls to the SAME name in a row
        and, at the limit, returns ONE [SYSTEM NOTICE] - a nudge to converge, never a hard
        stop. A different tool name resets the run.
        """
        if not tool_name:
            return None
        if tool_name == self._last_tool:
            self._same_tool_run += 1
        else:
            self._last_tool = tool_name
            self._same_tool_run = 1
        if self._same_tool_run >= self.same_tool_limit:
            notice = (
                f"[SYSTEM NOTICE] You have called '{tool_name}' {self._same_tool_run} times in a "
                "row with different arguments. Read the tool results already in your context "
                "carefully - they likely already contain what you need. Do not keep re-issuing "
                f"'{tool_name}': change your approach, or if the task is finished, give your "
                "final answer without calling a tool."
            )
            self._last_tool = None
            self._same_tool_run = 0
            return notice
        return None

    def last_result_preview(self, tool_name: str, args: Any, chars: int = 400) -> str:
        """Short excerpt of the most recent matching result, for the system notice."""
        for name, stored_args, result in reversed(self._history):
            if name == tool_name and stored_args == self._normalize_args(args):
                text = result or ""
                return text[:chars] + ("..." if len(text) > chars else "")
        return ""

    def build_notice(self, tool_name: str, args: Any) -> Dict[str, Optional[str]]:
        """System-notice payload replacing the duplicate call's history entry.

        Returns {"tool_content": ..., "system_content": ...}: the first keeps the OpenAI
        message contract valid (one role="tool" result per tool_call id) WITHOUT re-running
        the tool; the second is the [SYSTEM NOTICE] user message telling the model to read
        its existing results carefully instead of repeating the call.
        """
        preview = self.last_result_preview(tool_name, args)
        tool_content = (
            f"NOT RE-RUN: '{tool_name}' with these exact arguments was already called "
            f"{self.window} times in a row and returned the same result. The previous "
            f"result is still in your context - do not repeat this call."
        )
        system_content = (
            f"[SYSTEM NOTICE] You have already issued the exact same '{tool_name}' call "
            f"{self.window} times with identical arguments and received the same result each "
            f"time. This call was NOT executed again. READ THE EXISTING TOOL RESULTS ALREADY "
            f"in your context carefully - they contain the answer you need. Do not repeat "
            f"this call; change your approach or finish the task."
        )
        if preview:
            system_content += (
                f"\n\nMost recent result (first {len(preview)} chars):\n{preview}"
            )
        logger.warning(
            "[REPEAT-GUARD] Blocked repeated %s call (%d identical calls in window=%d)",
            tool_name, self.window, self.window,
        )
        return {"tool_content": tool_content, "system_content": system_content}