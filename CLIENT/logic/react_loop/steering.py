"""Live steering: drain queued user messages into the running turn at safe boundaries."""
import json
import logging
from typing import List, Dict, Any

from ..user_intent import steer_header_for

logger = logging.getLogger("COOLEMS.Logic.ReactLoop")


TOOL_SKIPPED_FOR_STEER = (
    "NOT EXECUTED: the user sent a steering message while this tool call was pending, so it was "
    "re-planned before running. Read the newest user instruction above and decide whether this "
    "call is still needed."
)


def _has_pending_steers(config: Any) -> bool:
    """True when the chat channel holds a steering message NOT yet injected.

    `has_unapplied_steer()` is the gate, not `has_pending_steer()`: an already-injected
    steer must never trigger another pre-emption / second injection.
    """
    source = getattr(config, "steer_source", None)
    gate = getattr(source, "has_unapplied_steer", None) or getattr(source, "has_pending_steer", None)
    if not callable(gate):
        return False
    try:
        return bool(gate())
    except Exception:  # pragma: no cover - steering must never break the loop
        return False


async def _apply_pending_steers(config: Any, messages: List[Dict]) -> int:
    """Drain queued steering messages and append them to *messages* as user turns.
    Ordering contract: callers that are about to inject after a streamed assistant answer
    must append that assistant message FIRST, then call this helper - so the steer is the
    final user message the next provider call sees.
    """
    source = getattr(config, "steer_source", None)
    drain = getattr(source, "drain_steer", None)
    if not callable(drain):
        return 0
    try:
        items = drain() or []
    except Exception as e:  # pragma: no cover - defensive
        logger.warning(f"[STEER] Could not drain steering queue: {e}")
        return 0

    callback = getattr(config, "on_steer_applied", None)
    cycle = getattr(config, "cycle", None)
    applied = 0
    seen_ids: set = set()

    for item in items:
        if isinstance(item, str):
            text, steer_id = item, None
        elif isinstance(item, dict):
            text = item.get("text", "")
            steer_id = item.get("id")
        else:
            continue
        text = (text or "").strip()
        if not text:
            continue
        # Same id twice (drain race) must inject ONE user turn, not two.
        if steer_id is not None:
            key = str(steer_id)
            if key in seen_ids:
                continue
            seen_ids.add(key)

        # The placement time is when the user typed it, never the injection instant -
        # the UI sorts a step group's rows by this value.
        at_ts = item.get("received_at") if isinstance(item, dict) else None

        # Persist BEFORE injection so the DB order matches the order the model sees, and
        # a message that never reached the model is never written (see bus.steer docstring).
        if callable(callback):
            try:
                await callback(item)
            except Exception as e:
                logger.error(f"[STEER] Failed to persist applied steering message {steer_id}: {e}")

        mark = getattr(source, "mark_steer_applied", None)
        if callable(mark):
            try:
                mark(steer_id)
            except Exception:
                pass  # bookkeeping only - injection still happened

        header = steer_header_for(text)
        messages.append({"role": "user", "content": f"{header}\n\n{text}"})
        applied += 1

        # turn_id rides on the ack so the UI can route it into the RUNNING turn's
        # loop-history block (steering is never a chat-level message).
        if getattr(config, "websocket", None):
            try:
                await config.websocket.send_text(json.dumps({
                    "type": "steer_applied",
                    "steer_id": steer_id,
                    "turn_id": getattr(cycle, "turn_id", "") or "",
                    "content": text,
                    "at_ts": at_ts,
                }))
            except Exception:
                pass  # UI gone - injection still happened

        if cycle is not None:
            try:
                await cycle.steer(text, seq=applied, at_ts=at_ts,
                                  steer_id=str(steer_id or ""))
            except Exception:
                pass  # history is best-effort

        logger.info(f"[STEER] Applied steering message {steer_id} at loop boundary "
                    f"(chars={len(text)}, total_applied_now={applied})")

    return applied


def _append_skipped_tool_results(messages: List[Dict], tool_calls: List[Dict], start_idx: int) -> int:
    """Complete every pending tool call with an explicit 'not executed' result.

    The OpenAI message contract REQUIRES one role="tool" message for every tool_call id
    on the preceding assistant message. When steering pre-empts a batch we must keep that
    contract valid or the next provider call is rejected - so each skipped call gets a
    synthetic result explaining why it did not run.
    """
    skipped = 0
    for tc in tool_calls[start_idx:]:
        tool_id = tc.get("id", "") if isinstance(tc, dict) else ""
        messages.append({
            "role": "tool",
            "content": TOOL_SKIPPED_FOR_STEER,
            "tool_call_id": tool_id,
        })
        skipped += 1
    return skipped


