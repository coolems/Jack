"""Canonical sanitizer for base64 image blobs embedded in text.

Screenshot / image results carry the pixels as base64 (often megabytes). That blob must
never reach a provider prompt, the token estimator or the history, so every base64 field
whose value is at least ``BASE64_THRESHOLD`` chars is replaced by a short reference::

    'image_base64': '[image: shot.png (2,400,000 chars sanitized)]'

The scanner understands both ``str(dict)`` single quotes and JSON double quotes, is
escape-aware when looking for the value's closing quote, and leaves short values alone.
`history_manager` (history load, token estimate) and `tool_executor` (tool results) both
call this: it is the only implementation in the CLIENT.
"""

import os
import re

#: A base64 value shorter than this is left untouched.
BASE64_THRESHOLD = 10000

#: ``<quote><key containing base64><quote> : <value quote>`` (group 1 = key, 2 = quote).
_BASE64_FIELD = re.compile(r"""['"](\w*base64\w*)['"]\s*:\s*(["'])""")

#: Path-like field used as the reference filename (e.g. from a screenshot tool result).
_PATH_FIELD = re.compile(r"""['"](screenshot_path|filepath|path)['"]\s*:\s*['"]([^'"]*)['"]""")

#: Lower wins: the screenshot's own output path beats a generic input path.
_PATH_KEY_PRIORITY = {"screenshot_path": 0, "filepath": 1, "path": 2}


def _find_closing_quote(text: str, value_start: int, quote_char: str) -> int:
    """Index of the quote ending the value that opens at *value_start* (len(text) if none).

    ``str.find`` is C-speed (the value is usually megabytes of base64); a quote preceded by
    an odd number of backslashes is an escaped character, not the end of the value.
    """
    pos = text.find(quote_char, value_start)
    while pos != -1:
        backslashes = 0
        k = pos - 1
        while k >= value_start and text[k] == "\\":
            backslashes += 1
            k -= 1
        if backslashes % 2 == 0:
            return pos
        pos = text.find(quote_char, pos + 1)
    return len(text)


def _reference_filename(text: str) -> str:
    """Basename of the best path field in *text*, or ``'image'`` when there is none."""
    best_prio = None
    best_name = "image"
    for match in _PATH_FIELD.finditer(text):
        prio = _PATH_KEY_PRIORITY[match.group(1)]
        if best_prio is None or prio < best_prio:
            best_prio = prio
            best_name = os.path.basename(match.group(2)) or "image"
            if prio == 0:
                break
    return best_name


def sanitize_base64_in_string(text: str) -> str:
    """Replace every large base64 value in *text* with an ``[image: ...]`` reference.

    Returns *text* itself (no copy) when it contains no base64 field or no value reaches
    ``BASE64_THRESHOLD``. The whole ``key: value`` pair is replaced, so the result is never
    longer than the input and running the function twice is a no-op.
    """
    if not isinstance(text, str) or len(text) < BASE64_THRESHOLD or "base64" not in text:
        return text

    filename = None
    parts = []
    last_end = 0

    for match in _BASE64_FIELD.finditer(text):
        if match.start() < last_end:
            continue
        quote_char = match.group(2)
        value_start = match.end()
        pos = _find_closing_quote(text, value_start, quote_char)

        value_len = pos - value_start
        if value_len < BASE64_THRESHOLD:
            continue

        if filename is None:
            filename = _reference_filename(text)
        key = match.group(1)
        parts.append(text[last_end:match.start()])
        parts.append(
            f"{quote_char}{key}{quote_char}: "
            f"{quote_char}[image: {filename} ({value_len:,} chars sanitized)]{quote_char}"
        )
        last_end = pos + 1

    if not parts:
        return text
    parts.append(text[last_end:])
    return "".join(parts)
