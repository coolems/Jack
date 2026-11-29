# utils/history_trimmer.py

"""Atomic-unit history trimmer for the agentic loop.

Trims in ATOMIC UNITS so a tool call and its result always leave together, and has no
fixed message floor: the budget decides. Dropping an assistant message that carries
tool_calls while keeping its tool result produces an orphan the provider rejects
("Failed to parse tool call arguments").
"""

import logging
from typing import List, Dict, Optional

from utils.history_manager import estimate_message_tokens

logger = logging.getLogger("COOLEMS.HistoryTrimmer")

# Prefix shared by every injected digest; used to find (and replace) an existing summary
# instead of stacking a second one on the next trim.
_SUMMARY_MARKER = "[EARLIER CONTEXT SUMMARY]"


def _is_protected(msg: Dict) -> bool:
    """A message is protected if it carries the `_protect` tag (current user prompt)."""
    return isinstance(msg, dict) and msg.get("_protect") is True


def build_atomic_units(
    messages: List[Dict],
    loop_start: Optional[int] = None,
) -> List[List[int]]:
    """Group messages into atomic units. Returns a list of index lists.
    Unit types (see module docstring):
      - leading "orphan" units: one message each, for everything before the
        first user-role message;
      - "turn" units: [user msg] + all following assistant/tool messages up to
        (but not including) the next user msg.
    Protected messages are NOT merged into a unit — they form their own single-message unit
    so safe_trim_history can skip them individually.
    """
    units: List[List[int]] = []
    current: Optional[List[int]] = None  # open turn (starts with a user msg)
    orphans: List[int] = []              # non-user msgs before the first user msg

    def _flush_orphans() -> None:
        """Emit the leading orphan block as INCREMENTAL atomic units."""
        if not orphans:
            return
        block = list(orphans)
        del orphans[:]

        start = 0
        first_msg = messages[block[0]]
        if isinstance(first_msg, dict) and first_msg.get("role") == "system":
            units.append([block[0]])   # system prompt: own unit, never removable anyway
            start = 1

        i = start
        while i < len(block):
            unit = [block[i]]
            if isinstance(messages[block[i]], dict) and messages[block[i]].get("tool_calls"):
                # Keep the batch intact: assistant(tool_calls) + its tool results.
                j = i + 1
                while j < len(block) and messages[block[j]].get("role") == "tool":
                    unit.append(block[j])
                    j += 1
            units.append(unit)
            i += len(unit)

    # Only messages BEFORE the loop boundary may ever become a removable unit.
    # The current loop (assistant replies + tool results + mid-run steering) is the
    # AI's working context: it stays in the list, never grouped, never planned away.
    limit = len(messages) if loop_start is None else max(0, min(int(loop_start), len(messages)))

    for idx, msg in enumerate(messages[:limit]):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")

        if _is_protected(msg):
            # Close any open turn; protected message stands alone.
            if current:
                units.append(current)
                current = None
            _flush_orphans()
            units.append([idx])
            continue

        if role == "user":
            if current:
                units.append(current)
            _flush_orphans()
            current = [idx]  # start a new turn unit
            continue

        # assistant / tool / system / anything else
        if current is not None:
            current.append(idx)
        else:
            orphans.append(idx)  # leading block, flushed atomically later

    if current:
        units.append(current)
    _flush_orphans()

    return units


def _summarize_removed(messages: List[Dict], remove_idx: set) -> str:
    """Deterministic compact digest of the messages about to be dropped.

    Replaces raw dropped turns with a tiny `[EARLIER CONTEXT SUMMARY]` so the model keeps the
    semantic content (roles + tool names + truncated text) at a fraction of the token cost.
    """
    parts: List[str] = []
    for i in sorted(remove_idx):
        if len(parts) >= 40:
            parts.append("- … (further earlier turns omitted)")
            break
        m = messages[i]
        if not isinstance(m, dict):
            continue
        role = m.get("role", "?")
        content = m.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        content = " ".join(str(content).split())
        tool_calls = m.get("tool_calls")
        if tool_calls:
            names = [
                (tc.get("function") or {}).get("name", "?")
                for tc in tool_calls if isinstance(tc, dict)
            ]
            content = "tool_calls: " + ", ".join(names) + (f" | {content}" if content else "")
        content = content[:180]
        parts.append(f"- [{role}] {content}")
    return _SUMMARY_MARKER + "\n" + "\n".join(parts)


def _insert_or_replace_summary(messages: List[Dict], summary_msg: Dict) -> None:
    """Insert the digest after the system prompt, or replace an existing one in place.

    Each trim must NOT stack a second summary user message: the next trim would re-digest
    the previous summary as if it were real history (and the model keeps reading a stale
    "user" instruction). A single summary slot is maintained by replacing the first
    user-role message that already carries the marker.
    """
    for i, m in enumerate(messages):
        if (isinstance(m, dict) and m.get("role") == "user"
                and isinstance(m.get("content"), str)
                and m["content"].startswith(_SUMMARY_MARKER)):
            messages[i] = summary_msg
            return
    messages.insert(1, summary_msg)


def safe_trim_history(
    messages: List[Dict],
    max_tokens: int,
    protected_ids: Optional[List[int]] = None,
    loop_start: Optional[int] = None,
    allow_loop_trim: bool = False,
    compact: bool = False,
) -> List[Dict]:
    """Remove oldest atomic units until the message list fits in max_tokens.

    When *compact* is True, the dropped units are replaced by a single small
    `[EARLIER CONTEXT SUMMARY]` user message (right after the system prompt) instead of being
    lost entirely - but only when that digest is strictly smaller than the removed material.
    """
    if not messages:
        return messages

    protected = set(protected_ids or [])
    protected |= {i for i, m in enumerate(messages) if _is_protected(m)}
    protected.add(0)  # system prompt — always kept

    current_tokens = sum(estimate_message_tokens(m) for m in messages)
    if current_tokens <= max_tokens:
        return messages

    # The loop is removable only when the guardian already spoke (see docstring);
    # otherwise its messages are added to the protected set so no unit can cover them.
    loop_protected: set = set()
    if loop_start is not None and not allow_loop_trim:
        loop_protected = {i for i in range(max(0, min(int(loop_start), len(messages))), len(messages))}

    units = build_atomic_units(
        messages,
        loop_start=None if allow_loop_trim else loop_start,
    )
    original_length = len(messages)
    loop_msgs = max(0, original_length - int(loop_start)) if loop_start is not None else 0
    removed_count = 0
    removed_tokens = 0
    remove_idx: set = set()

    removable = protected | loop_protected

    # Decide removals first (whole units, oldest-first), then rebuild the list.
    # Deciding up-front keeps every index valid - no pop-while-indexing bugs.
    for unit in units:
        if current_tokens - removed_tokens <= max_tokens:
            break
        if any(i in removable for i in unit):
            continue  # this unit (or part of it) must stay - skip it entirely

        remove_idx.update(unit)
        removed_count += len(unit)
        removed_tokens += sum(estimate_message_tokens(messages[i]) for i in unit)

    summary_text = ""
    if compact and remove_idx:
        summary_text = _summarize_removed(messages, remove_idx)

    if remove_idx:
        messages[:] = [m for i, m in enumerate(messages) if i not in remove_idx]
        if summary_text:
            _summary_msg = {"role": "user", "content": summary_text}
            # Only inject when it is a NET reduction - never let the digest push us back
            # over budget (a tiny emergency trim budget must not be undone by the summary).
            if estimate_message_tokens(_summary_msg) < removed_tokens:
                _insert_or_replace_summary(messages, _summary_msg)

    if removed_count > 0:
        new_tokens = sum(estimate_message_tokens(m) for m in messages)
        logger.warning(
            f"[SAFE_TRIM] Removed {removed_count} oldest message(s) "
            f"({len(units)} atomic units considered). "
            f"Tokens: {current_tokens} -> {new_tokens} (limit {max_tokens}). "
            f"Messages: {original_length} -> {len(messages)}"
        )
        if new_tokens > max_tokens:
            logger.warning(
                f"[SAFE_TRIM] Still over budget after removing every removable unit "
                f"({new_tokens} > {max_tokens}) — only protected messages remain"
                + (f" plus the CURRENT LOOP ({loop_msgs} msgs, "
                   f"loop_start={int(loop_start)})" if loop_protected else "")
                + ". The context-guardian must fire: write a continue plan and stop, "
                  f"so the next loop resumes from user input + AI output + plan."
            )

    return messages

def get_token_count(messages: List[Dict]) -> int:
    """Total estimated tokens (uses per-message cached counts when available)."""
    return sum(estimate_message_tokens(m) for m in messages)
