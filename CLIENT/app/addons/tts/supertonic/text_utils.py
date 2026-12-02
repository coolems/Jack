"""Text sanitization + language auto-detection for the Supertonic engine.

sanitize_for_lang(text, lang) - per-language character fixes BEFORE synthesis.
  German (de) fix list (discovered by testing): eszett->ss, curly quotes->straight,
  en/em-dash->hyphen, ellipsis->...
  Romanian (ro) and English (en) pass through UNCHANGED. supertonic-3's own
  tokenizer supports the Romanian diacritics: its NFKD normalization decomposes
  ă/â/î -> a/i + combining breve/circumflex and ș/ț -> s/t + combining cedilla,
  and the text is wrapped in the <ro> token, so the model pronounces them correctly.
  Stripping the diacritics (the old code) forced plain ASCII - the "Romanian
  voices are missing their diacritics" bug.

detect_language(text, fallback) - character-fingerprint scan (microseconds, no ML):
  Romanian diacritics (ă/â/î/ș/ț, incl. legacy cedilla ş/ţ) exist ONLY in Romanian.
  German: eszett is German-only; umlauts (ä/ö/ü) are ambiguous in the world's
  languages (Swedish/Danish) but NEVER occur in English or Romanian, so within our
  language set a single umlaut already means German. Cyrillic letters -> Russian.
  Everything else -> fallback.
"""

import re
from typing import List

#: Romanian diacritics (composed + legacy cedilla + uppercase). Exists ONLY in ro.
_RO_CHARS = set("ăâîșțĂÂÎȘȚşţŞŢ")
_DE_UMLAUTS = set("äöü")
#: Cyrillic block (incl. Ё/ё). Marks Russian within our language set.
_CYRILLIC = set("абвгдежзийклмнопрстуфхцчшщъыьэюяёАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯЁ")

#: supertonic-2's unicode indexer has NO Romanian diacritics (verified against its
#: unicode_indexer.json: ă/â/î/ș/ț all map to -1). supertonic-3 tokenizes them via
#: NFKD (combining breve/circumflex/cedilla are in its indexer). So when the model
#: is supertonic-2 we rewrite diacritics to plain letters - a phonetic fallback
#: (Romanian is respelled the same way in ASCII anyway: "să" -> "sa").
_RO_FALLBACK = {
    "ă": "a", "â": "a", "î": "i", "ș": "s", "ț": "t",
    "Ă": "A", "Â": "A", "Î": "I", "Ș": "S", "Ț": "T",
    "ş": "s", "ţ": "t", "Ş": "S", "Ţ": "T",
}

#: (pattern, replacement) per language - applied in order, case preserved where noted.
#: "ro" is intentionally ABSENT: it falls back to the neutral "en" fixes (curly
#: quotes/dashes) without ever stripping the diacritics.
_FIXES = {
    "de": [
        ("ß", "ss"),
        ("„", '"'),
        ("“", '"'),
        ("”", '"'),
        ("‘", "'"),
        ("’", "'"),
        ("–", "-"),
        ("—", "-"),
        ("…", "..."),
    ],
    "en": [
        ("„", '"'),
        ("“", '"'),
        ("”", '"'),
        ("‘", "'"),
        ("’", "'"),
        ("–", "-"),
        ("—", "-"),
        ("…", "..."),
    ],
}


def sanitize_for_lang(text: str, lang: str, model: str = "supertonic-3") -> str:
    """Apply the per-language character fixes, then collapse whitespace.

    Romanian and English text keeps its diacritics - supertonic-3 tokenizes them
    correctly (see module docstring); only German needs the phonetic rewrite list.
    supertonic-2 has no Romanian diacritics in its indexer, so for that model the
    diacritics are respelled to plain letters (phonetic, ASCII-safe).
    """
    if not text:
        return ""
    for pat, rep in _FIXES.get(lang, _FIXES["en"]):
        text = text.replace(pat, rep)
    if model == "supertonic-2":
        text = "".join(_RO_FALLBACK.get(c, c) for c in text)
    # Normalize line breaks / tabs to spaces; keep the sentence punctuation as-is.
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"[ ]{2,}", " ", text)
    return text.strip()


def detect_language(text: str, fallback: str = "en") -> str:
    """Character-fingerprint detection (see module docstring)."""
    if not text:
        return fallback
    sample = text[:2000]  # fingerprints appear early; cap the scan
    if any(c in _RO_CHARS for c in sample):
        return "ro"
    if "ß" in sample or any(c in _DE_UMLAUTS for c in sample):
        return "de"
    if any(c in _CYRILLIC for c in sample):
        return "ru"
    return fallback


#: Hard cap on one synthesis chunk. The model raises above ~1024 tokens per chunk
#: (measured on supertonic-3: 1000 ASCII chars fine, 1050 -> ONNXRuntimeError on a
#: Mul node) and its audio stops at a ~23 s ceiling, so a longer chunk either fails
#: or loses its tail. A table / code block / JSON dump has no sentence stops and
#: would otherwise become one huge chunk.
_MAX_CHUNK_CHARS = 300


#: Characters that hurt the SPOKEN output. Applied to the WHOLE answer BEFORE it
#: is split into sentences, so the ones rewritten to a full stop become a real
#: sentence boundary (an audible pause) instead of an in-word hiccup. Counts are
#: from the last 200 real answers in chat_history.db:
#:   ':' ';'  -> '.'   a clause break the model voices with NO pause at all
#:                     (2343 + 462 hits): "Note: the fix works" ran straight on
#:   em/en dash -> ','  a dash is a short pause, not a stop (1349 + 152 hits), so
#:                     a comma keeps the sentence in one breath
#:   '·' '→' '←' -> ','  separators and arrows ("turn 10 · thinking", "A -> B")
#:   ` * # _ ~ < > { }  -> ' '   markdown noise: the model either spells them
#:                     ("backtick", "asterisk") or stutters on them
#:                     (10571 backticks, 8710 '*', 3822 '_')
#:   '://'    -> ' '   mapped BEFORE ':' so "https://x" never becomes "https. x"
#:   '|' '[' ']' -> ' '  table cells and list markers ("| 1a | chunk cap |" reads
#:                     as its cells, "[ ]" a checkbox is silent noise)
#:   '/' '\'  -> ' '   paths ("CLIENT/static/ui/voice-ui.js" - the model stutters
#:                     on slashes: 3340 + 587 hits, nearly all of them paths)
#: Order matters: '://' first, then the colon rule, then the rest.
_PUNCT_MAP = [
    ("://", " "),
    (";", "."),
    ("|", " "),
    ("[", " "),
    ("]", " "),
    ("/", " "),
    ("\\", " "),
    ("\u2014", ","),      # em dash
    ("\u2013", ","),      # en dash
    ("\u2011", "-"),      # non-breaking hyphen -> plain hyphen
    ("\u00b7", ","),      # middle dot
    ("\u2192", ","),      # right arrow
    ("\u2190", ","),      # left arrow
    ("`", " "),
    ("*", " "),
    ("#", " "),
    ("_", " "),
    ("~", " "),
    ("<", " "),
    (">", " "),
    ("{", " "),
    ("}", " "),
    ("\u2500", " "), ("\u2502", " "), ("\u251c", " "), ("\u2514", " "),
    ("\u250c", " "), ("\u2510", " "), ("\u2518", " "), ("\u2524", " "),
    ("\u252c", " "), ("\u2534", " "), ("\u253c", " "),
]

#: Emoji, pictographs and invisible joiners - they carry no sound, and the model
#: either skips them mid-word or produces a click. Deliberately NOT touching the
#: ranges our languages live in (Latin-1/Latin Ext 0080-024F, Cyrillic 0400-04FF,
#: typographic quotes/dashes 2010-205F). U+2300-23FF covers the technical
#: symbols answers use as decoration (⏱ ⌛ ⌘ ⚠ ⏳).
_NOISE_RE = re.compile(
    "[\u2300-\u23ff\u2600-\u27bf\u2b00-\u2bff\u200b-\u200f\ufeff\ufe0e\ufe0f]"
    "|[\U0001f000-\U0001faff]"
)

#: The loop's stop marker and the response-language tag are instructions to the
#: client, never content to be read out. The browser strips them before speaking;
#: the server strips them too so ANY caller of the engine (a model tool calling
#: reg.speak with a raw final answer) gets the same clean speech.
_META_RE = re.compile(
    r"(?i)Agentic AI\s*[:.]?\s*TASK DONE|^\s*\[LANG:\s*[a-z]{2}\]\s*",
)


def _colon_to_stop(text: str) -> str:
    """'.' for every colon that is NOT between two digits.

    The colon is the single biggest source of run-on speech (2343 hits in the
    last 200 answers), but it is also the only mapped character with a
    legitimate keep-it case: a time ("12:30"), a ratio ("1:2") or a port
    ("127.0.0.1:8000") all sit BETWEEN two digits, and a period there would be
    read as a decimal point.
    """
    out = []
    for i, ch in enumerate(text):
        if ch == ":" and i and i + 1 < len(text) \
                and text[i - 1].isdigit() and text[i + 1].isdigit():
            out.append(ch)          # 12:30, 1:2, host:8000 - keep
        else:
            out.append("." if ch == ":" else ch)
    return "".join(out)


def speakable_punct(text: str) -> str:
    """Rewrite the characters the model can't voice, before any splitting.

    Line structure is preserved (a line break stays a line break) so
    terminate_lines() still sees one layout line per line.
    """
    if not text:
        return ""
    # BEFORE any rewriting: the marker contains a colon, and rewriting it first
    # would leave 'Agentic AI. TASK DONE.' behind for the regex to miss.
    text = _META_RE.sub(" ", text)
    text = text.replace("\u2028", "\n").replace("\u2029", "\n")
    text = text.replace("://", " ")      # before the colon rule
    text = _colon_to_stop(text)
    for pat, rep in _PUNCT_MAP:
        text = text.replace(pat, rep)
    text = _NOISE_RE.sub(" ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    # 'Fix the bug .' -> 'Fix the bug.'  (the map leaves gaps before moved marks)
    text = re.sub(r" +([,.;!?)\]\"'])", r"\1", text)
    return text


#: Characters that already close a sentence.
_SENT_END = ".!?"
#: ... and the ones that mean "this line is still the same sentence" (a wrapped
#: line, a list lead-in, an open bracket) - a period there would cut a sentence.
_CONT_END = ",:;([{\u201c\u2018"
#: Closing quotes/brackets skipped to reach the real last character, so
#: 'He said stop."' counts as finished instead of getting a second period.
_CLOSERS = "\"'\u201d\u2019)]}"


def _needs_period(line: str) -> bool:
    """True when a line ends WITHOUT a terminator and without a continuation mark."""
    s = line.rstrip()
    while s and s[-1] in _CLOSERS:
        s = s[:-1]
    if not s:
        return False
    # Markup-only lines (``` fences, |---| rules, a lone '-' or '#') carry no
    # words to speak - a period there is pure noise.
    if not any(ch.isalnum() for ch in s):
        return False
    last = s[-1]
    return last not in _SENT_END and last != "\u2026" and last not in _CONT_END


def _terminate(sentence: str) -> str:
    """Give a sentence a period when it has no terminator at all."""
    s = sentence.rstrip()
    return s + "." if s and _needs_period(s) else s


def terminate_lines(text: str) -> str:
    """Put a period at the end of every line that has no terminator of its own.

    An answer is laid out in LINES (headings, bullets, table rows, numbered
    steps) and most of them end bare: "- Fix the bug", "## What I did",
    "| 1a | chunk cap |". split_into_sentences() can only cut on . ! ?, so a
    bare line end is invisible to it and the line glues itself onto the NEXT,
    totally separate sentence - one chunk, no pause, two thoughts read as one.
    Terminating each line makes every line end a real sentence boundary.

    Lines ending with a continuation mark (`,` `:` `;` `(` `[` `{` or an opening
    quote) are left alone: they genuinely continue on the next line.
    """
    out: List[str] = []
    for line in text.split("\n"):
        s = line.rstrip()
        out.append(s + "." if s and _needs_period(s) else s)
    return "\n".join(out)


def _cap_chunks(chunks: List[str]) -> List[str]:
    """Cut every chunk to _MAX_CHUNK_CHARS at a word boundary (a hard cut when the
    range holds no space), so no caller can hand the model an oversized chunk.
    A cut piece ends mid-sentence, so it gets a period too - every chunk the model
    receives is then a finished sentence and never runs on into the next one."""
    capped: List[str] = []
    for chunk in chunks:
        rest = chunk
        while len(rest) > _MAX_CHUNK_CHARS:
            cut = rest.rfind(" ", 0, _MAX_CHUNK_CHARS)
            if cut < _MAX_CHUNK_CHARS // 2:
                cut = _MAX_CHUNK_CHARS
            piece = rest[:cut].strip()
            if piece:
                capped.append(_terminate(piece))
            rest = rest[cut:].strip()
        if rest:
            capped.append(_terminate(rest))
    return capped


def split_into_sentences(text: str, min_words: int = 5) -> List[str]:
    """Split on sentence boundaries (period/!/? followed by space or end), then
    merge chunks shorter than `min_words` words with the NEXT one (a trailing
    short chunk merges into the PREVIOUS one). The merge loop re-checks the
    joined chunk until it reaches `min_words`, so TTS never speaks 1-4 word
    fragments that sound clipped.

    Lines are made speakable FIRST (speakable_punct: ':' ';' -> '.', dashes and
    arrows -> ',', markdown/path/emoji noise dropped), then terminated line by
    line (terminate_lines): a bare line end - heading, bullet, table row - is
    otherwise invisible to this splitter and the line glues itself onto the next,
    unrelated sentence.

    Every resulting chunk is then hard-capped at _MAX_CHUNK_CHARS, because the
    model fails (or truncates the audio) on a long chunk and punctuation-free
    text produces exactly one.

    Supertonic handles one chunk per call best; long texts are chunked here so
    the first audio bytes arrive fast (the old pool.py's job, inlined - playback
    now happens in the browser, so no server-side queue is needed).
    """
    if not text:
        return []
    text = speakable_punct(text)
    text = terminate_lines(text)
    # A piece with no letters/digits is pure markup residue (a table rule
    # '|---|---|', a code fence) - the model would voice it as a stutter.
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text)
             if p.strip() and any(ch.isalnum() for ch in p)]
    if not parts:
        return []
    if min_words < 2:
        return _cap_chunks(parts)

    out: List[str] = []
    for p in parts:
        # Merge forward while the pending chunk is too short - a merged chunk
        # that is STILL short stays at the end of `out` and merges again next
        # round, so the check loops until the chunk reaches min_words.
        if out and len(out[-1].split()) < min_words:
            out[-1] = out[-1] + " " + p
        else:
            out.append(p)
    # A trailing chunk still too short has no next to merge into: join previous.
    if len(out) > 1 and len(out[-1].split()) < min_words:
        out[-2] = out[-2] + " " + out[-1]
        out.pop()
    return _cap_chunks(out)
