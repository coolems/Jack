"""The model's [LANG:xx] answer header: stripped by the transport, forwarded as a frame.

The prompt asks the model to open every FINAL answer with `[LANG:xx]` on its own line,
where xx is the ISO 639-1 code of the language the model wrote that answer in. The
transport (stream_core) removes the header before anything downstream sees it and
forwards the language as a `{"type": "lang", "lang": xx}` frame: the signal that the
final answer has started streaming AND which voice should speak it. The header never
reaches the UI text, the conversation history, the DB or the next turn's prompt.

A reply without the header keeps its text untouched; the language then stays
DEFAULT_LANG (English). No component guesses a language from the text.
"""

import re
from typing import List, Optional, Tuple

DEFAULT_LANG = "en"

#: A complete header at the start of the answer: optional blank lines, the tag, the
#: rest of its line. Case-insensitive; xx is two ASCII letters.
_TAG_RE = re.compile(r"^[ \t]*(?:\r?\n[ \t]*)*\[LANG:[ \t]*([A-Za-z]{2})\][ \t]*(?:\r?\n)?",
                     re.IGNORECASE)

#: The longest an undecided header prefix can be (blanks + "[LANG:" + 2 letters + "]" +
#: blanks + line break). Beyond this the buffered start cannot be a header.
_MAX_HEADER_CHARS = 32


def strip_lang_tag(text: str) -> Tuple[Optional[str], str]:
    """Split a leading [LANG:xx] header off *text*: (lang or None, text after it)."""
    m = _TAG_RE.match(text or "")
    if not m:
        return None, text
    return m.group(1).lower(), text[m.end():]


def _scan_header(buf: str) -> str:
    """Classify the start of *buf*: 'found', 'wait' (still a possible prefix) or 'none'."""
    i, n = 0, len(buf)
    while i < n and buf[i] in " \t\r\n":
        i += 1
    for ch in "[LANG:":
        if i >= n:
            return "wait"
        if buf[i].upper() != ch:
            return "none"
        i += 1
    while i < n and buf[i] in " \t":
        i += 1
    letters = 0
    while i < n and letters < 2 and buf[i].isascii() and buf[i].isalpha():
        i += 1
        letters += 1
    if i >= n:
        return "wait"
    if letters < 2 or buf[i] != "]":
        return "none"
    return "found"


class LangTagGate:
    """Streaming filter for the leading content of ONE assistant reply.

    feed(chunk) returns the text parts that are safe to forward now (empty while a
    possible header prefix is held back). When a header is recognised, .lang carries
    the lower-case code and every following chunk passes straight through. finish()
    flushes whatever is still held (an unfinished prefix is ordinary text).
    """

    def __init__(self) -> None:
        self.lang: Optional[str] = None
        self._decided = False
        self._skip_ws = False
        self._buf = ""

    @property
    def decided(self) -> bool:
        """True once the start of the reply is settled (header or plain text)."""
        return self._decided

    def feed(self, chunk: str) -> List[str]:
        if not chunk:
            return []
        if self._decided:
            if self._skip_ws:
                chunk = chunk.lstrip()
                if not chunk:
                    return []
                self._skip_ws = False
            return [chunk]
        self._buf += chunk
        state = _scan_header(self._buf)
        if state == "wait" and len(self._buf) <= _MAX_HEADER_CHARS:
            return []
        if state == "found":
            lang, rest = strip_lang_tag(self._buf)
            self.lang = lang
            self._decided = True
            self._buf = ""
            rest = rest.lstrip()
            if not rest:
                self._skip_ws = True   # the newline after the header is still in flight
                return []
            return [rest]
        self._decided = True
        out, self._buf = self._buf, ""
        return [out]

    def finish(self) -> List[str]:
        """Flush text held back by an unfinished header prefix (end of the reply)."""
        if self._decided or not self._buf:
            return []
        out, self._buf = self._buf, ""
        self._decided = True
        return [out]
