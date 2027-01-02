"""Shared base code for normal and agentic chat modes.

BaseModeConfig (shared fields), build_messages(), attach_images_to_current_user_message(),
push_token_stats(). The vision refusal answer lives in vision_notice.py.
"""

import logging
import re
from typing import List, Dict, Optional, Any
from dataclasses import dataclass, field
import asyncio
import time

from client_config import MODEL_NAME, PROVIDER_DEFAULT_TEMPERATURE, set_context_window
from app.providers import BaseProvider


logger = logging.getLogger("COOLEMS.Logic.Base")


class SessionTimer:
    """Active-time timer for one chat turn.

    Counts only time actually spent working: waiting on a user-decision menu (python_exec
    approval, URL consent) is paused, so an approval wait adds nothing to the session time
    the chat bus logs when the turn settles.
    """

    def __init__(self):
        self._ever_started = False  # True once start() ran at least once
        self._started_at = None     # monotonic ts of the current running segment
        self._accumulated = 0.0     # seconds accumulated over finished segments
        self._running = False

    def start(self) -> None:
        """Begin counting active time (idempotent while already running)."""
        if not self._running:
            self._ever_started = True
            self._started_at = time.monotonic()
            self._running = True

    def pause(self) -> None:
        """Stop counting (e.g. a user decision menu is open). Idempotent."""
        if self._running and self._started_at is not None:
            self._accumulated += time.monotonic() - self._started_at
            self._started_at = None
            self._running = False

    def resume(self) -> None:
        """Resume counting after a pause. No-op before start()."""
        if self._ever_started and not self._running:
            self._started_at = time.monotonic()
            self._running = True

    @property
    def running(self) -> bool:
        return self._running

    def elapsed(self) -> float:
        """Total ACTIVE seconds so far (paused time excluded). Never negative."""
        total = self._accumulated
        if self._running and self._started_at is not None:
            total += time.monotonic() - self._started_at
        return max(0.0, total)

    def stop(self) -> float:
        """Finalize the timer; returns the final elapsed seconds."""
        self.pause()
        return self.elapsed()


@dataclass
class BaseModeConfig:
    """Base configuration shared by both normal and agentic chat modes"""
    model: str = MODEL_NAME
    temperature: float = PROVIDER_DEFAULT_TEMPERATURE
    # Thinking: bool (show reasoning or not) or canonical level
    # "none"/"low"/"medium"/"high". A level is forwarded to the SERVER, which translates
    # it into the serving model's own vocabulary (app/providers/llama/thinking.py). Keep
    # the value as-is on every hop - coercing it with bool() would erase the level.
    enable_thinking: Any = False
    provider: Optional[BaseProvider] = None
    # The finished system prompt for this turn (built locally from app.prompts + DNA)
    # (identity + tool contract, or identity only for plain chat).
    system_prompt: str = ""

    # File handling
    image_data: List[str] = field(default_factory=list)
    image_paths: List[str] = field(default_factory=list)
    file_contents: List[Dict] = field(default_factory=list)

    # WebSocket for streaming
    websocket: Any = None
    conversation_id: str = None
    stop_event: Optional[asyncio.Event] = None

    # (2026-08-23 session stats) active-time timer for THIS turn. Created by the chat bus
    # before dispatch; paused while user-decision menus are open so reported session time
    # only counts real working time.
    session_timer: Optional["SessionTimer"] = None

    # (2026-10-23 live steering) Per-turn source of user messages typed WHILE the agent
    # works. `steer_source` is a ChatChannel-like object exposing has_pending_steer() and
    # drain_steer(); `on_steer_applied` is an async callback (item -> None) used by the
    # turn runner to persist an applied message exactly once. Both are None for callers
    # that do not support steering (normal mode, tests, direct API use).
    steer_source: Any = None
    on_steer_applied: Any = None

    # (2026-11-08 loop history) This turn's app.cycle_recorder.CycleRecorder, created by the
    # chat bus when the turn starts. Every step / tool / consent / steer / AI text of the run
    # is recorded on it and streamed as `cycle_*` frames, so the UI renders ONE collapsed
    # block per turn instead of a flat chat. None for callers without a bus (tests, CLI).
    cycle: Any = None
    
# (2026-10-11) FINAL TURN STATS HYGIENE: answers persisted BEFORE the spliced "Loop stats:"
# line was removed (2026-11-21) still carry it in the DB. That line must NEVER be sent back
# to the model: when past answers carrying it were fed as history, the model copied an OLD
# stats line verbatim into its new answer (few-shot self-imitation). build_messages() strips
# them from history. The regex matches ONLY the exact spliced shape ("Loop stats: N / M | ...")
# so prose that merely mentions the feature survives.
_TURN_STATS_LINE_RE = re.compile(r"(?m)^[ \t]*Loop stats:\s*\d+\s*/\s*\d+[^\n]*$")


def strip_turn_stats_lines(text: str) -> str:
    """Remove spliced "Loop stats:" lines from a text (exact shape only).

    Collapses the blank lines left behind into one paragraph break; returns the input as-is
    when no such line exists.
    """
    if not isinstance(text, str) or "Loop stats:" not in text:
        return text
    cleaned = _TURN_STATS_LINE_RE.sub("", text)
    if cleaned == text:
        return text
    # Leading stats line(s) are stripped too - drop the blank lines they leave at the top.
    return re.sub(r"\n{3,}", "\n\n", cleaned).lstrip("\n")


def strip_turn_stats_from_messages(messages: List[Dict]) -> int:
    """Strip spliced "Loop stats:" lines from assistant history messages, in place.

    build_messages() calls this so the model never sees a past turn's stats line. The UI is
    unaffected - it renders the persisted text. Returns the number of lines removed.
    """
    removed = 0
    for msg in messages or []:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if not isinstance(content, str) or "Loop stats:" not in content:
            continue
        cleaned = strip_turn_stats_lines(content)
        if cleaned != content:
            removed += len(_TURN_STATS_LINE_RE.findall(content))
            msg["content"] = cleaned
            try:
                from utils.history_manager import invalidate_message_tokens
                invalidate_message_tokens(msg)  # content mutated -> refresh cached token count
            except Exception:
                pass
    return removed


def build_messages(
    system_prompt: str,
    conversation_history: List[Dict],
    user_message_content: str,
    image_data: Optional[List[str]] = None,
) -> List[Dict]:
    """Build the provider message list: [system] + history[:-1] + current user message.

    image_data attaches base64 pixels to the final user message. That message carries
    _protect: True so utils/history_trimmer.safe_trim_history can never remove it.
    """
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(conversation_history[:-1])  # Exclude last user message from history

    # (2026-10-11) Keep past turns' spliced "Loop stats:" lines out of the model's view -
    # see strip_turn_stats_from_messages(). Without this the model copies an old line into
    # its new answer.
    strip_turn_stats_from_messages(messages)

    current_message = {"role": "user", "content": user_message_content}
    # `_protect` marks the CURRENT USER PROMPT for the atomic history trimmer:
    # it must remain in `messages` at all times (alongside the system prompt).
    # It is internal metadata only - the SERVER strips it in build_llama_payload().
    current_message["_protect"] = True
    if image_data:
        current_message["images"] = list(image_data)
    # Provenance (always set, empty when the user uploaded nothing): the pixels
    # the USER uploaded with this turn. Tool-viewed pixels (view_image /
    # screenshots) are appended to "images" later by
    # attach_images_to_current_user_message() and must never be mistaken for
    # these - a vision refusal caused only by tool pixels may drop those and
    # retry, but a refusal on user pixels ends the turn honestly. An absent
    # marker means unknown provenance (hand-built messages): treat every
    # pixel as user-owned.
    current_message["_user_images"] = list(image_data or [])
    messages.append(current_message)

    return messages


MAX_TOOL_IMAGE_B64_CHARS = 2 * 1024 * 1024  # ~1.5MB raw image - cap so one screenshot can't eat the context
MAX_ATTACHED_IMAGES_PER_TURN = 8            # total images (user-uploaded + tool-viewed) riding on one turn


def attach_images_to_current_user_message(messages: List[Dict], new_b64_list: List[str]) -> int:
    """Attach tool-viewed base64 images to the protected CURRENT user message.

    Keeps exactly one copy in flight: it rides the next provider call, then
    sanitize_images_in_history strips it when the turn is persisted. Dedupes by base64
    content and skips oversized blobs.
    """
    if not messages or not new_b64_list:
        return 0

    # The protected current user prompt = last role=user message tagged _protect
    target = None
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user" and msg.get("_protect"):
            target = msg
            break
    if target is None:
        # Fallback: last user message (defensive - _protect should always be present)
        for msg in reversed(messages):
            if isinstance(msg, dict) and msg.get("role") == "user":
                target = msg
                break
    if target is None:
        return 0

    existing = list(target.get("images", []))
    added = 0
    for b64 in new_b64_list:
        if len(existing) >= MAX_ATTACHED_IMAGES_PER_TURN:
            logger.warning(
                "Image re-attach cap reached (%d images on current turn) - skipping further tool images",
                MAX_ATTACHED_IMAGES_PER_TURN,
            )
            break
        if not isinstance(b64, str) or len(b64) < 100:
            continue
        if len(b64) > MAX_TOOL_IMAGE_B64_CHARS:
            logger.warning(
                "Skipping oversized tool image for re-attach (%d chars > %d cap)",
                len(b64), MAX_TOOL_IMAGE_B64_CHARS,
            )
            continue
        if b64 in existing:
            continue  # dedupe - same pixels already attached this turn
        existing.append(b64)
        added += 1

    if added:
        target["images"] = existing
        from utils.history_manager import invalidate_message_tokens
        try:
            invalidate_message_tokens(target)  # images changed -> refresh cached token count
        except Exception:
            pass
    return added


def _protected_user_message(messages: List[Dict]):
    """The protected current user message (last role=user with _protect), or None."""
    for msg in reversed(messages or []):
        if isinstance(msg, dict) and msg.get("role") == "user" and msg.get("_protect"):
            return msg
    return None


def has_user_images(messages: List[Dict]) -> bool:
    """True when the protected message carries USER-uploaded pixels (_user_images).

    Only build_messages() sets _user_images, so a missing marker means the
    provenance is unknown and every pixel on the message must be treated as
    user-owned (never droppable)."""
    target = _protected_user_message(messages)
    if target is None:
        return False
    return bool(target.get("_user_images"))


def drop_tool_images(messages: List[Dict]) -> int:
    """Drop TOOL-viewed pixels from the protected message, keeping user pixels.

    Removes every entry of target["images"] that is not in target["_user_images"]
    (the user-uploaded set recorded by build_messages). Returns how many were
    dropped. Returns 0 - dropping nothing - when there is no protected message,
    when provenance is unknown (no _user_images marker: everything counts as
    user-owned), or when only user pixels are present. User pixels are never
    removed by this function.
    """
    target = _protected_user_message(messages)
    if target is None:
        return 0
    user_images = target.get("_user_images")
    if user_images is None:
        return 0  # unknown provenance: treat all pixels as user-owned
    current = list(target.get("images") or [])
    if not current:
        return 0
    user_set = set(user_images)
    kept = [b for b in current if b in user_set]
    dropped = len(current) - len(kept)
    if dropped <= 0:
        return 0
    if kept:
        target["images"] = kept
    else:
        target.pop("images", None)
    from utils.history_manager import invalidate_message_tokens
    try:
        invalidate_message_tokens(target)  # images changed -> refresh cached token count
    except Exception:
        pass
    return dropped


async def push_token_stats(websocket: Any, stats: Any, session_stats: Optional[Dict] = None):
    """Push token statistics to the UI over the per-user WebSocket.

    send_token_stats is imported lazily to keep the logic <-> app.websocket import graph
    acyclic. session_stats carries per-turn session fields (session_generated_tokens).

    Also ADOPTS stats.context_window as the live context window (before any early return, so
    a turn without a socket still keeps the budget truthful): the stats frame names the
    backend that answered this request, while the auth handshake can only report a fleet-wide
    figure. This is the one place every mode passes through, so the trim budget, the context
    guardian and the status bar all read the SERVING model's window.
    """
    if stats:
        set_context_window(getattr(stats, "context_window", 0), "provider stats")

    if not websocket or not stats:
        return

    # FIXED: Lazy import to break circular import chain
    from app.websocket.message_types import send_token_stats
    await send_token_stats(websocket, stats, session_stats)


def check_stop_event(config: Any) -> Optional[str]:
    """Check if the user triggered a stop event.

    Args:
        config: Mode config with optional stop_event attribute.

    Returns:
        "Generation stopped by user." if stop was triggered, None otherwise.
    """
    if config.stop_event and config.stop_event.is_set():
        return "Generation stopped by user."
    return None


