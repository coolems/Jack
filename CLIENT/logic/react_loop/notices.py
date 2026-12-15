"""Transient corrective notices for the ReAct loop.

The loop injects several ``[SYSTEM NOTICE]`` user messages (context recovery, truncation
resume, rejected oversized calls, markup recovery, same-tool spin, thinking stall, repeat
guard, context guardian). Before this registry each guard appended its own permanent
message, so a notice from twenty iterations ago was still paid for and could contradict
the current state.

Contract:
  * ONE active notice per kind. Emitting a kind again removes the previous message and
    appends the new one at the current end of the list.
  * A notice has an iteration TTL (default AGENTIC_NOTICE_TTL_ITERATIONS). At the top of
    every loop iteration ``expire(messages, iteration)`` removes notices whose TTL ran out.
  * ``ttl=None`` keeps a notice until ``remove()`` is called - the context guardian uses
    this because the condition, not a timer, decides when that notice is stale.
  * Only messages this registry created are ever removed; user prompts and steering
    messages are never touched.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from client_config import AGENTIC_NOTICE_TTL_ITERATIONS

logger = logging.getLogger("COOLEMS.Logic.ReactLoop.Notices")

_UNSET = object()

#: Per-kind TTL overrides (in loop iterations). None = no timer; explicit remove() only.
#: A TTL of 2 survives exactly one following provider call; 3 survives two.
_TTL_BY_KIND: Dict[str, Optional[int]] = {
    "context_guardian": None,   # removed when the guardian re-arms / context recovers
    "context_recovery": 3,
    "truncation_resume": 3,
    "thinking_stall": 3,
    "same_tool_spin": 3,
    "oversized_tool_args": 2,
    "markup_invalid": 2,
    "markup_recovered": 2,
    "repeat_guard": 2,
}


@dataclass
class _ActiveNotice:
    kind: str
    message: Dict[str, Any]
    created_iteration: int
    expires_at: Optional[int]


class LoopNotices:
    """Tracks the loop's own transient user messages and expires/replaces them."""

    def __init__(self, default_ttl: Optional[int] = None):
        self.default_ttl = (AGENTIC_NOTICE_TTL_ITERATIONS if default_ttl is None
                            else max(1, int(default_ttl)))
        self._active: Dict[str, _ActiveNotice] = {}

    def emit(
        self,
        messages: List[Dict],
        kind: str,
        content: str,
        *,
        iteration: int = 0,
        ttl: Any = _UNSET,
    ) -> Dict:
        """Append a notice, replacing any active notice of the same *kind*.

        Returns the new message dict. ``ttl`` is counted in loop iterations; ``None``
        keeps the notice until ``remove`` is called.
        """
        self.expire(messages, iteration)
        self.remove(messages, kind)

        if ttl is _UNSET:
            if kind in _TTL_BY_KIND:
                ttl = _TTL_BY_KIND[kind]
            else:
                ttl = self.default_ttl

        msg = {"role": "user", "content": content}
        messages.append(msg)
        expires_at = None if ttl is None else int(iteration) + max(1, int(ttl))
        self._active[kind] = _ActiveNotice(
            kind=kind,
            message=msg,
            created_iteration=int(iteration),
            expires_at=expires_at,
        )
        return msg

    def expire(self, messages: List[Dict], iteration: int) -> int:
        """Remove every notice whose TTL elapsed at or before *iteration*.

        Returns the number of messages removed. Identity matching (``is``) is used so a
        dict equal to a notice but owned by history can never be removed by accident.
        """
        removed = 0
        for kind, entry in list(self._active.items()):
            if entry.expires_at is None or int(iteration) < entry.expires_at:
                continue
            if self._discard(messages, entry.message):
                removed += 1
                logger.debug(
                    "[LOOP-NOTICES] expired kind=%s created_iter=%s expired_at=%s",
                    kind, entry.created_iteration, entry.expires_at,
                )
            self._active.pop(kind, None)
        return removed

    def remove(self, messages: List[Dict], kind: str) -> bool:
        """Remove the active notice of *kind* immediately (state-driven staleness)."""
        entry = self._active.pop(kind, None)
        if entry is None:
            return False
        return self._discard(messages, entry.message)

    def clear(self, messages: Optional[List[Dict]] = None) -> int:
        """Drop all tracked notices (and remove their messages when *messages* is given)."""
        removed = 0
        for kind in list(self._active):
            if messages is None:
                self._active.pop(kind, None)
            elif self.remove(messages, kind):
                removed += 1
        return removed

    def active_kinds(self) -> List[str]:
        """Kinds currently tracked (useful for diagnostics/tests)."""
        return sorted(self._active)

    def expires_at(self, kind: str) -> Optional[int]:
        """Iteration at which *kind* expires, or None when it is not active / untimed."""
        entry = self._active.get(kind)
        return None if entry is None else entry.expires_at

    @staticmethod
    def _discard(messages: List[Dict], msg: Dict) -> bool:
        for i, candidate in enumerate(messages):
            if candidate is msg:
                del messages[i]
                return True
        return False


# ---------------------------------------------------------------------------
# Notice text builders (kept out of the loop body)
# ---------------------------------------------------------------------------

def context_recovery_text() -> str:
    return (
        "[SYSTEM NOTICE] The context window ran out. Continue the task with SMALLER "
        "payloads: split large code into multiple small calls (one file per call, "
        "< ~200 lines each) and avoid re-sending content you already have."
    )


def truncation_resume_text(instruction: str) -> str:
    return (
        "[SYSTEM NOTICE] " + instruction
        + " Begin with 'Agentic AI: TASK DONE' only when the task is finished."
    )


def oversized_tool_args_text(names: List[str], max_chars: int) -> str:
    return (
        f"[SYSTEM NOTICE] Tool call(s) {', '.join(names)} were rejected: their "
        f"arguments exceed the per-call budget ({max_chars} chars). "
        "Split the payload into smaller calls and retry."
    )


def markup_invalid_text() -> str:
    return (
        "[SYSTEM NOTICE] Your previous tool call was invalid and did not run. "
        "Send a native tool call with a declared name and valid arguments, not markup. "
        "If a tool is missing, use request_tools with its exact catalog name."
    )


def markup_recovered_text(added: List[str]) -> str:
    return (
        "[SYSTEM NOTICE] You wrote a tool call as plain text because that tool was not in "
        f"your available schema. It is now available natively: {', '.join(added)}. Re-issue "
        "the call as a REAL tool call (not as text) and continue."
    )


def context_guardian_text(
    pct: int,
    current_tokens: int,
    left: int,
    window_tokens: int,
    reason: str,
) -> str:
    return (
        f"[SYSTEM NOTICE] The context window is at {pct}% ({current_tokens} tokens sent, "
        f"{left} left of {window_tokens}) and {reason}. "
        "You MUST now finish the current work step and STOP calling tools. "
        "Write a plan file (plan_<YYYYMMDD_HHMM>_continue.md - write_file with path='' puts it in .temp/plans/) that captures: "
        "(1) what is already DONE, (2) the exact remaining steps to finish the task, and "
        "(3) any context/decisions needed to continue in the next work loop. "
        "Then begin your response with 'Agentic AI: TASK DONE' so we can resume from that plan later."
    )


def thinking_stall_text(
    consecutive_replies: int,
    pct_now: int,
    current_tokens: int,
    window_tokens: int,
    free_tokens: int,
) -> str:
    return (
        f"[SYSTEM NOTICE] You sent {consecutive_replies} replies in a row with no tool "
        f"call and no completion marker, so this run is treated as stalled. This is NOT a "
        f"context limit - the window is at {pct_now}% ({current_tokens} of {window_tokens} tokens, "
        f"{free_tokens} still free). "
        "If the task is finished: provide your final answer and begin with "
        "'Agentic AI: TASK DONE'. If it is NOT finished: do NOT claim completion - write a "
        "plan file (plan_<YYYYMMDD_HHMM>_continue.md - write_file with path='' puts it in .temp/plans/) naming what is "
        "done and the exact remaining steps, then begin with 'Agentic AI: TASK DONE' so the "
        "next run can resume from that plan."
    )


async def notify_generation_stopped(config: Any) -> None:
    """Send the one-stop UI system frame (best-effort; a closed socket is ignored)."""
    websocket = getattr(config, "websocket", None)
    if websocket is None:
        return
    try:
        await websocket.send_text(json.dumps({
            "type": "system",
            "content": "Generation stopped. Type new message to continue.",
        }))
    except Exception:
        pass  # UI socket may already be closed after a stop click
