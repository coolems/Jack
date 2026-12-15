"""Bound what ONE tool result may put into the ReAct loop history.

Every delivered tool caps its own output, but nothing bounded the result MESSAGE the loop
appends as ``role="tool"``: whatever a tool returned went into the history verbatim. A few
oversized results (a grep over minified code, a huge stdout, a long transcription) could
fill the whole context window and trip the context guardian, ending the run early.

Rule: a result longer than ``AGENTIC_TOOL_RESULT_MAX_CHARS`` keeps its head (error markers
and headers live there) and its last ``AGENTIC_TOOL_RESULT_TAIL_CHARS`` chars, with an
explicit CUT note in between; the FULL text is written under
``<working_root>/.temp/spill/`` so the AI can page through it with read_file. A result
within the limit is returned unchanged. The returned text is never longer than the limit.
"""

import logging
import os
import time
import uuid

from client_config import (
    AGENTIC_TOOL_RESULT_MAX_CHARS,
    AGENTIC_TOOL_RESULT_SPILL_KEEP,
    AGENTIC_TOOL_RESULT_TAIL_CHARS,
)

logger = logging.getLogger("COOLEMS.Logic.ToolResultCap")

#: File-name prefix of the tool-result spill ring inside .temp/spill.
SPILL_PREFIX = "tool_result_"


def _prune_own_spills(spill_dir: str) -> None:
    """Keep only the newest AGENTIC_TOOL_RESULT_SPILL_KEEP tool-result spill files."""
    try:
        names = [n for n in os.listdir(spill_dir)
                 if n.startswith(SPILL_PREFIX) and n.endswith(".txt")]
        keep = max(1, int(AGENTIC_TOOL_RESULT_SPILL_KEEP))
        if len(names) <= keep:
            return
        paths = [os.path.join(spill_dir, n) for n in names]
        paths.sort(key=lambda p: os.stat(p).st_mtime)
        for old in paths[:-keep]:
            try:
                os.remove(old)
            except OSError:
                pass  # a locked file is left alone; the next spill retries
    except OSError as exc:
        logger.warning("[TOOL-CAP] spill prune failed: %s", exc)


def _spill_full_result(tool_name: str, text: str) -> str:
    """Write *text* to ``<working_root>/.temp/spill/`` and return its working-root-relative
    path ('' when the write failed - a spill must never break a tool result)."""
    try:
        from tools.utils import get_working_root
        root = get_working_root()
        spill_dir = os.path.join(root, ".temp", "spill")
        os.makedirs(spill_dir, exist_ok=True)
        safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in (tool_name or "tool"))[:40]
        name = f"{SPILL_PREFIX}{safe or 'tool'}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.txt"
        path = os.path.join(spill_dir, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        _prune_own_spills(spill_dir)
        return os.path.relpath(path, root).replace("\\", "/")
    except Exception as exc:
        logger.warning("[TOOL-CAP] spill write failed for '%s': %s", tool_name, exc)
        return ""


def _cut_note(total: int, limit: int, keep_tail: int, spill: str) -> str:
    """The marker placed between the kept head and tail of a cut result."""
    if spill:
        where = (f"Full result saved to {spill} (read_file it with "
                 f"path='{os.path.dirname(spill)}' and part=N).")
    else:
        where = "Re-run the tool with narrower arguments to see the rest."
    return (
        f"\n\n[... TOOL RESULT CUT: the full result is {total:,} chars - above the "
        f"{limit:,}-char limit for one tool result in the loop history. The first part and "
        f"the last {keep_tail:,} chars are kept. {where}]\n\n"
    )


def _short_cut_note(total: int, limit: int, spill: str) -> str:
    """Compact variant for a limit too small to carry the full note."""
    tail = f" Full result: {spill}." if spill else " Narrow the call."
    return f"\n[... TOOL RESULT CUT: {total:,} chars > {limit:,} limit.{tail}]\n"


def cap_tool_result(tool_name: str, text: str, max_chars: int = None,
                    tail_chars: int = None) -> str:
    """Return *text*, cut to the per-result history limit when it is longer.

    Short results come back untouched. A long one becomes::

        <first chars>
        [... TOOL RESULT CUT: the full result is N chars - ... Full result saved to ...]
        <last tail_chars>

    The CUT note names the total size, the limit and where the full text lives (or tells
    the model to re-run with narrower arguments when the spill could not be written).
    """
    if not isinstance(text, str):
        text = str(text)
    limit = AGENTIC_TOOL_RESULT_MAX_CHARS if max_chars is None else int(max_chars)
    if limit <= 0 or len(text) <= limit:
        return text

    total = len(text)
    keep_tail = AGENTIC_TOOL_RESULT_TAIL_CHARS if tail_chars is None else int(tail_chars)
    keep_tail = max(0, min(keep_tail, limit // 2))

    spill = _spill_full_result(tool_name, text)
    note = _cut_note(total, limit, keep_tail, spill)
    if len(note) + 200 > limit:
        note = _short_cut_note(total, limit, spill)
    if len(note) >= limit:
        # A limit this small cannot carry a note at all - a hard cut is the only honest cap.
        return text[:limit]

    keep_tail = min(keep_tail, limit - len(note))
    keep_head = limit - len(note) - keep_tail
    tail = text[total - keep_tail:] if keep_tail else ""
    capped = text[:keep_head] + note + tail
    logger.info("[TOOL-CAP] '%s' result %d chars > limit %d -> cut to %d chars (spill=%s)",
                tool_name, total, limit, len(capped), spill or "none")
    return capped
