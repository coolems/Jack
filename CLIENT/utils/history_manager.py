"""History management.

Provides:
- Token-aware sliding window trimming
- Image base64 replacement with file-path references
- Combined load-and-prepare function for the WebSocket handler

Notes:
- estimate_message_tokens() handles base64 in tool results and caches its result on the
  message dict, so a message's length is computed once per loop pass. Tool-call messages
  cost 0 tokens while their arguments still consume real context.
- invalidate_message_tokens() drops that cache after in-place content mutations.
- sanitize_images_in_history() also cleans base64 embedded in string content.
"""

import json
import logging
from typing import List, Dict, Optional

from client_config import (
    max_history_tokens,
    estimate_tokens,
    DB_PATH,
    SYSTEM_PROMPT_TOKENS_ESTIMATE,
    IMAGE_TOKENS_PER_512PX,
)
from app.db_manager import get_db_connection
from utils.base64_sanitizer import sanitize_base64_in_string

logger = logging.getLogger("COOLEMS.History")

# ---- Core functions ------

def estimate_message_tokens(msg: dict) -> int:
    """Estimate the token cost of one message dict (CACHED on the dict as `_est_tokens`).

    The ONE local estimator: chars/4 + role framing. It is a relative weight for trimming
    and for tracking deltas; the absolute prompt cost comes from the server anchor in the
    ReAct token budget (prompt_tokens / one prompt calibration), never from this sum
    alone. Images are replaced with a short path reference before counting, so a
    screenshot costs ~10 tokens instead of its base64 length.
    """
    if isinstance(msg, dict):
        cached = msg.get("_est_tokens")
        if isinstance(cached, int) and cached >= 0:
            return cached

    tokens = 0
    # role token overhead
    tokens += 3

    # content - handle both string and list formats
    if isinstance(msg.get("content"), str):
        content = msg["content"]

        # Sanitize base64 data before counting tokens: a screenshot blob is replaced by
        # its short reference and costs ~10 tokens, not its base64 length.
        content = sanitize_base64_in_string(content)

        tokens += estimate_tokens(content)
    elif isinstance(msg.get("content"), list):
        for part in msg["content"]:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    tokens += estimate_tokens(part.get("text", ""))
                elif part.get("type") == "image_url":
                    # Image URLs are counted as fixed token cost (vision model)
                    tokens += IMAGE_TOKENS_PER_512PX
            else:
                tokens += estimate_tokens(str(part))

    # tool_calls — assistant messages that asked for tools. Their arguments
    # (e.g. full python_exec code blocks) are real prompt content and MUST be
    # counted, or the trim math is blind to the fastest-growing part of history.
    tcs = msg.get("tool_calls") if isinstance(msg, dict) else None
    if tcs:
        try:
            tokens += estimate_tokens(json.dumps(tcs))
        except (TypeError, ValueError):
            tokens += estimate_tokens(str(tcs))

    # images key - base64 blobs stored separately from content
    images = msg.get("images", [])
    if images:
        tokens += len(images) * IMAGE_TOKENS_PER_512PX

    if isinstance(msg, dict):
        try:
            msg["_est_tokens"] = tokens  # cache for all future passes
        except Exception:
            pass  # immutable dict or similar — counting still works, just uncached

    return tokens


def invalidate_message_tokens(msg: dict) -> None:
    """Drop the cached `_est_tokens` of a message whose content was mutated in place.

    Use this after appending to msg["content"] (e.g. merged thinking steps) so
    the next get_token_count()/trim pass recomputes instead of using the stale
    cache. No-op for messages that were never counted yet.
    """
    if isinstance(msg, dict):
        msg.pop("_est_tokens", None)


def effective_history_budget(
    max_tokens: Optional[int] = None,
    reserve_for_system: int = SYSTEM_PROMPT_TOKENS_ESTIMATE,
) -> int:
    """Token budget left for history messages once the system-prompt reserve is taken out."""
    if max_tokens is None:
        max_tokens = max_history_tokens()

    budget = max_tokens - reserve_for_system
    if budget <= 0:
        budget = max_tokens
    return budget


def trim_history_to_token_limit(
    messages: List[Dict],
    max_tokens: Optional[int] = None,
    reserve_for_system: int = SYSTEM_PROMPT_TOKENS_ESTIMATE,
) -> List[Dict]:
    """Return the longest suffix of *messages* that fits within *max_tokens* tokens.
    The most-recent messages are kept; the oldest are dropped.

    There is NO minimum-message floor: if the budget requires it,
    every message may be dropped and only system prompt + current user prompt
    remain - same contract as safe_trim_history() in utils/history_trimmer.py.

    One estimate pass + a single forward scan to find the cut index (O(n)).
    """
    budget = effective_history_budget(max_tokens, reserve_for_system)

    weights = [estimate_message_tokens(m) for m in messages]
    total = sum(weights)
    if total <= budget:
        return messages

    # Walk oldest-first and advance the cut while the remaining suffix is still too
    # big; the result is the longest suffix that fits (weights are always positive).
    removed = 0
    cut = 0
    count = len(weights)
    while cut < count and total - removed > budget:
        removed += weights[cut]
        cut += 1

    trimmed = messages[cut:]
    logger.info(
        f"History trimmed: {len(messages)} -> {len(trimmed)} messages "
        f"({total - removed} tokens)"
    )
    return trimmed


def sanitize_images_in_history(messages: List[Dict]) -> List[Dict]:
    """Replace base64 image data in messages with lightweight references.

    Cleans both the separate 'images' key and base64 embedded in string content
    (from tool results), replacing it with a reference like "[image: filename.png]".
    This keeps the history list from ballooning; the actual image files remain on
    disk and can be re-loaded when needed.
    """
    cleaned = []
    for msg in messages:
        new_msg = dict(msg)

        # Strip images key (base64 blobs stored separately)
        if "images" in new_msg and new_msg["images"]:
            # Try to guess filenames from paths if available
            paths = new_msg.get("_image_paths", [])
            if paths:
                refs = ", ".join(f"[image: {p}]" for p in paths)
            else:
                refs = f"[{len(new_msg['images'])} image(s) attached]"
            # Append reference to content
            content = new_msg.get("content", "")
            if content:
                new_msg["content"] = f"{content}\n{refs}"
            else:
                new_msg["content"] = refs
            del new_msg["images"]

        # CRITICAL FIX: Also sanitize base64 data in string content (from tool results)
        if isinstance(new_msg.get("content"), str):
            original_content = new_msg["content"]
            sanitized_content = sanitize_base64_in_string(original_content)

            if len(sanitized_content) < len(original_content):
                saved_chars = len(original_content) - len(sanitized_content)
                logger.info(
                    f"[SANITIZE] Cleaned base64 from message: "
                    f"{len(original_content):,} -> {len(sanitized_content):,} chars "
                    f"({saved_chars:,} chars saved)"
                )
                new_msg["content"] = sanitized_content

        cleaned.append(new_msg)
    return cleaned


def count_messages_for_conv(
    conv_id: str,
    db_path: str = None,
) -> int:
    """Lightweight COUNT query for a conversation. Returns message count without loading content.
    Used by the WebSocket handler to detect history changes without full DB scan.
    """
    if db_path is None:
        db_path = DB_PATH

    # (2026-08-21 fix) the query block was spliced INSIDE the `if db_path is None:`
    # branch, so any call passing an explicit db_path silently returned None.
    # Dedented to run unconditionally — matches load_conversation_history() below.
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?",
            (conv_id,),
        )
        count = cursor.fetchone()[0]
        return count
    finally:
        conn.close()


#: Rows per query in the newest-first history loader. The loader stops as soon as the token
#: budget is filled, so a long conversation is read from its tail instead of transferring
#: the whole transcript on every turn.
HISTORY_LOAD_BATCH_ROWS = 100


def _row_to_history_message(row, conv_id: str) -> Optional[Dict]:
    """Build one history message dict from a DB row; None when the row must be skipped."""
    role, content, media_urls, file_contents = row
    msg: Dict = {"role": role, "content": content or ""}

    # Re-attach image paths (stored as media_urls JSON) so the
    # agentic / normal mode can re-load them when *needed*.
    if media_urls:
        try:
            paths = json.loads(media_urls)
            if paths:
                msg["_image_paths"] = paths
        except (json.JSONDecodeError, TypeError):
            logger.debug("Parse/decode error ignored at CLIENT/utils/history_manager.py:191")

    # Re-attach file contents reference
    if file_contents:
        try:
            fc = json.loads(file_contents)
            if fc:
                msg["_file_contents"] = fc
        except (json.JSONDecodeError, TypeError):
            logger.debug("Parse/decode error ignored at CLIENT/utils/history_manager.py:200")

    # An assistant turn with no content, images or files is useless to the model and
    # INVALID on strict backends (DeepSeek: HTTP 400 "content, tool_calls or
    # reasoning_content must be set"). Such a row can exist when a reasoning model spent
    # its whole output budget thinking and returned an empty answer. Drop it instead of
    # re-sending it - provider-agnostic, so no backend ever sees a bare assistant turn.
    if (role == "assistant" and not (content or "").strip()
            and not media_urls and not file_contents):
        logger.warning(
            f"[HISTORY] dropping empty assistant message (id-less row, conv={conv_id}) "
            "before it is sent to the provider"
        )
        return None

    return msg


def load_conversation_history(
    conv_id: str,
    max_tokens: Optional[int] = None,
    include_images: bool = False,
    db_path: str = None,
) -> List[Dict]:
    """Load the newest DB messages of *conv_id* that fit the history token budget.

    Reads newest-first in bounded LIMIT batches (keyset-paginated on timestamp, rowid)
    and stops at the first message that no longer fits the effective budget - the same
    longest-suffix selection as trim_history_to_token_limit, without loading the whole
    transcript. Returns messages oldest-first (provider order) with optional base64 strip.
    """
    if db_path is None:
        db_path = DB_PATH

    budget = effective_history_budget(max_tokens)

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        kept_rev: List[Dict] = []
        total = 0
        scanned = 0
        last_ts = None
        last_rowid = None
        while True:
            if last_ts is None:
                cursor.execute(
                    "SELECT rowid, timestamp, role, content, media_urls, file_contents "
                    "FROM messages WHERE conversation_id = ? "
                    "ORDER BY timestamp DESC, rowid DESC LIMIT ?",
                    (conv_id, HISTORY_LOAD_BATCH_ROWS),
                )
            else:
                cursor.execute(
                    "SELECT rowid, timestamp, role, content, media_urls, file_contents "
                    "FROM messages WHERE conversation_id = ? "
                    "AND (timestamp < ? OR (timestamp = ? AND rowid < ?)) "
                    "ORDER BY timestamp DESC, rowid DESC LIMIT ?",
                    (conv_id, last_ts, last_ts, last_rowid, HISTORY_LOAD_BATCH_ROWS),
                )
            rows = cursor.fetchall()
            if not rows:
                break

            budget_full = False
            for rowid, ts, role, content, media_urls, file_contents in rows:
                last_ts, last_rowid = ts, rowid
                scanned += 1
                msg = _row_to_history_message(
                    (role, content, media_urls, file_contents), conv_id
                )
                if msg is None:
                    continue
                cost = estimate_message_tokens(msg)
                if total + cost > budget:
                    budget_full = True
                    break
                kept_rev.append(msg)
                total += cost

            if budget_full or len(rows) < HISTORY_LOAD_BATCH_ROWS:
                break
    finally:
        conn.close()

    messages = list(reversed(kept_rev))

    if scanned > len(messages):
        logger.info(
            f"History trimmed: scanned {scanned} newest rows -> kept "
            f"{len(messages)} messages ({total} tokens, budget {budget})"
        )

    # Strip base64 images from history (keep only references)
    if not include_images:
        messages = sanitize_images_in_history(messages)

    return messages
