"""Cycle-history record for one agentic turn.

A "cycle" is one turn: every reasoning step, tool call, consent dialog, steer and
notice, plus every AI text and the final answer. Sent live as frames and persisted as
one `turn_log` row, so a reload rebuilds the turn block as it looked on screen.

THE IDENTITY CONTRACT: `turn_id` is minted at turn start and carried on every frame and
inside the payload; the UI keys blocks by (conv_id, turn_id) and refuses a turn_id
another conversation owns. The payload is a plain dict, read only by parse_payload()."""

import json
import re
import time
from typing import Any, Dict, List, Optional

# ===== DISPLAY SCRUB (2026-11-08, user request: "the AI response block has lines I do
# not need there at all") =====
#
# The AI strip must show ONLY what the AI said to the user. These lines are protocol or
# bookkeeping, not speech, and they were landing inside the answer:
#   * 'Loop stats: N / M | ...'    - the spliced turn-stats line (splicing was removed 2026-11-21;
#                                     old persisted answers still carry it, so the scrub stays),
#   * '<tool_call>...</tool_call>'  - llama.cpp streams tool-call markup as content when the
#                                     model emits it as text; the tool row already shows the call,
#   * '[SYSTEM NOTICE] ...' / the user-message headers - loop plumbing, shown as block rows.
#
# EXACT-SHAPE matching only (same discipline as logic/base_mode._TURN_STATS_LINE_RE), so prose
# that merely mentions one of these words survives.
#
# THE COMPLETION MARKER IS NOT SCRUBBED (restored 2026-11-08, user request: "i want to have
# this as it was before - i do not like code that hides it"). 'Agentic AI: TASK DONE' is the
# loop's stop signal (logic/react_loop.py reads it from the provider text), so the user must be
# able to SEE it in the answer: it proves why the turn ended. The scrub never touches the model
# text or the persisted final answer - it only removes markup/notice lines from speech rows.
# static/ui/cycle-rows.js mirrors these patterns.
_AI_NOISE_PATTERNS = (
    re.compile(r"(?im)^[ \t]*\[LANG:\s*[a-z]{2}\][ \t]*$"),
    re.compile(r"(?m)^[ \t]*Loop stats:\s*\d+\s*/\s*\d+[^\n]*$"),
    re.compile(r"(?im)^[ \t]*<tool_call\s*>[\s\S]*?</tool_call\s*>[ \t]*$"),
    re.compile(r"(?im)^[ \t]*<tool_call\s*>[\s\S]*\Z"),
    re.compile(r"(?m)^[ \t]*</tool_call>[ \t]*$"),
    re.compile(r"(?im)^[ \t]*<function\s*=[\s\S]*\Z"),
    re.compile(r"(?m)^[ \t]*</function>[ \t]*$"),
    re.compile(r"(?m)^[ \t]*<parameter\s*=[^\n]*>[^\n]*$"),
    re.compile(r"(?m)^[ \t]*</parameter>[ \t]*$"),
    re.compile(r"(?m)^[ \t]*\[SYSTEM NOTICE\][^\n]*$"),
    re.compile(r"(?m)^[ \t]*\[USER MESSAGE WHILE YOU WERE WORKING[^\n]*$"),
    re.compile(r"(?m)^[ \t]*\[USER STOP REQUEST[^\n]*$"),
)


def scrub_ai_text(text: str) -> str:
    """Remove protocol/bookkeeping lines from AI speech. Returns "" when nothing is left."""
    if not isinstance(text, str) or not text:
        return ""
    # Strip bare XML parameters only inside a function block, not standalone HTML.
    cleaned = re.sub(r"(?im)^[ \t]*<function\s*=[^>\n]+>[\s\S]*?</function\s*>[ \t]*$", "", text)
    for pat in _AI_NOISE_PATTERNS:
        cleaned = pat.sub("", cleaned)
    if cleaned == text:
        return cleaned
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip("\n")

# Tool input/output budgets for the persisted turn row. The always-visible LAST-TOOL strip
# shows the FULL text (no line cap), so these budgets are what the user can actually read;
# only the expanded body rows are clipped to 5 input / 4 output lines by the UI.
# 600/1200 used to hide genuine results - the middle of a long output is still marked.
TOOL_INPUT_KEEP = 2000
TOOL_OUTPUT_KEEP = 8000

# ===== THE INPUT FRAME TEXT (2026-11-08, user request) =====
# "in edit_file I see the input block in a very bad way to read: all lines are one after
#  another and there is just a line-breaker printed". The cause was `json.dumps(args)`: a
# newline inside a string VALUE is escaped to the two characters `\` + `n`, so a whole file
# or a whole code block rendered as ONE wrapped line with literal \n markers in it.
#
# The three tools whose payload IS multi-line text print their content as REAL lines with
# the original indentation (a <pre> keeps them). Everything else keeps the compact JSON it
# always had - nothing else changed.
_ARG_TEXT_FIELDS = {
    "edit_file": ("old_string", "new_string"),
    "write_file": ("content",),
    "python_exec": ("code",),
}

#: The file identity that moves to the tool's ROW LINE (next to the tool name) instead of
#: sitting inside the input frame - the frame is for the content now.
_ARG_TARGET_FIELD = {
    "edit_file": "filename",
    "write_file": "filename",
}

#: File tools whose call is ABOUT one workspace file, so the Files panel can follow it
#: ("File tools sync"). Deliberately NOT part of _ARG_TARGET_FIELD: that dict decides what
#: the row line shows, and read_file/delete_file/insert_lines keep their current row look.
_FILE_TOOL_ARG = {
    "read_file": "filename",
    "write_file": "filename",
    "edit_file": "filename",
    "insert_lines": "filename",
    "delete_file": "filename",
}


def _file_identity(filename: Any, path: Any) -> str:
    """``path`` + ``filename`` folded into one workspace-relative path ("" when no name).

    `path` is folded in so a file in a subfolder reads as `config/config.py`, not a bare
    name that could match a file anywhere in the workspace. A tool whose identity IS the
    path is returned as-is - folding the path into itself would duplicate it."""
    name = str(filename or "").strip()
    if not name:
        return ""
    folder = str(path or "").strip()
    if name == folder:
        return name
    if folder and folder not in (".", "root"):
        return f"{folder}/{name}"
    return name


def format_args(name: str, args: Any) -> str:
    """Readable text for a tool's INPUT frame.

    Content tools (edit_file / write_file / python_exec) print their payload as real lines
    so indentation survives; edit_file gets one label line per field. Any other tool keeps
    compact JSON."""
    fields = _ARG_TEXT_FIELDS.get(name)
    if fields and isinstance(args, dict):
        parts: List[str] = []
        for field in fields:
            value = args.get(field)
            if value is None or value == "":
                continue
            text = value if isinstance(value, str) else str(value)
            parts.append(f"{field}:\n{text}" if len(fields) > 1 else text)
        if parts:
            return "\n\n".join(parts)
    if isinstance(args, (dict, list)):
        return json.dumps(args, ensure_ascii=False)
    return "" if args is None else str(args)


def tool_target(name: str, args: Any) -> str:
    """The file a tool call acts on, shown on the tool's row line ("" when it has none)."""
    field = _ARG_TARGET_FIELD.get(name)
    if field is None or not isinstance(args, dict):
        return ""
    return _file_identity(args.get(field), args.get("path"))


def tool_file(name: str, args: Any) -> str:
    """The workspace file a FILE TOOL works on, for the Files panel's sync jump.

    Sent as `sync_file` on the tool_start / tool_end frames. "" for every tool that does not
    act on a single file (python_exec, grep, list_files, ...).

    move_file / rename_file report the DESTINATION: after the call that is where the file
    is, and the Files panel shows the file at its current place. A folder works the same
    way - the panel reveals the folder that was moved or renamed.
    """
    if not isinstance(args, dict):
        return ""
    if name == "move_file":
        return _file_identity(args.get("new_filename") or args.get("source_filename"),
                              args.get("destination_path"))
    if name == "rename_file":
        return _file_identity(args.get("new_filename"), args.get("path"))
    field = _FILE_TOOL_ARG.get(name)
    if field is None:
        return ""
    return _file_identity(args.get(field), args.get("path"))

# Marker for a consent card that is on screen but not answered yet.
PENDING_DECISION = "pending"

# Decision recorded when the turn ends while a card is still unanswered.
UNANSWERED_DECISION = "unanswered"

#: Legacy wording: a "Allow until task done" unlock used to be recorded as a message
#: line in `feedback`. Rows written by that build are normalized into a `grants` row on
#: read, so the cycle block shows one unlock row instead of an AI-speech-looking line.
LEGACY_GRANT_FEEDBACK_PREFIX = "Allow-until-task-done enabled:"


def _dedupe_feedback(rows: List[Dict]) -> List[Dict]:
    """Drop repeated notice texts inside the SAME step (the loop can re-emit one notice)."""
    seen: set = set()
    out: List[Dict] = []
    for row in rows:
        key = (row.get("step_no"), row.get("text"))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _normalize_legacy_grant_lines(data: Dict) -> Dict:
    """Turn an old grant MESSAGE line into a `grants` row (once per consent row).

    Only payloads with no grant rows are rebuilt, so a new row is never duplicated."""
    consents = data.get("consents") or []
    feedback = data.get("feedback") or []

    if not data.get("grants"):
        grant_rows: List[Dict] = []
        grant_steps: set = set()
        for c in consents:
            if c.get("decision") != "allow_category_until_done":
                continue
            step_no = int(c.get("step_no", 0) or 0)
            if step_no in grant_steps:
                continue
            grant_steps.add(step_no)
            grant_rows.append({"step_no": step_no, "kind": c.get("kind", "python"),
                               "request_id": c.get("request_id", "")})
        if grant_rows:
            data["grants"] = grant_rows
            # The matching message line is the same fact - drop it from the notices.
            feedback = [f for f in feedback
                        if not str(f.get("text", "")).startswith(LEGACY_GRANT_FEEDBACK_PREFIX)]

    data["feedback"] = _dedupe_feedback(feedback)
    # A row written before the question lane has no key -
    # backfill it so the reader never KeyErrors and old turns simply show no cards.
    if not data.get("questions"):
        data["questions"] = []
    if not data.get("speech"):
        data["speech"] = []
    # Rows written before the image lane have no key - backfill it so the reader never
    # KeyErrors and old turns simply show no images.
    if not data.get("images"):
        data["images"] = []
    return data


def _normalize_legacy_tool_rows(data: Dict) -> Dict:
    """Rebuild the input frame of rows written before the input formatter.

    Those rows store `args` as json.dumps, so a multi-line payload reads as one glued
    line and carries no `target`. Only the three content tools are rebuilt; a row with
    `target` is untouched, and a clipped args string stays exactly as stored.
    """
    for row in data.get("tools") or []:
        if "target" in row or not isinstance(row.get("args"), str):
            continue
        name = str(row.get("name") or "")
        if name not in _ARG_TEXT_FIELDS:
            continue
        try:
            parsed = json.loads(row["args"])
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        row["target"] = tool_target(name, parsed)
        row["args"] = _clip(format_args(name, parsed), TOOL_INPUT_KEEP)
    return data


def parse_payload(raw: Any) -> Optional[Dict]:
    """Parse a stored payload. Never raises - bad/empty data means 'no history'.

    Legacy rows (grant message lines, repeated notices, missing speech, pre-formatter tool
    rows) are normalized so the UI reader sees one shape."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    data = _normalize_legacy_grant_lines(data)
    data = _normalize_legacy_tool_rows(data)
    data["counts"] = counts_of(data)
    return data


def counts_of(data: Dict) -> Dict[str, int]:
    """The summary-line counters, derived from the rows (single source of truth).

    'consents' counts every card the user had to answer - consent cards and
    ask_user_question cards - so the head line reads the same live and after a reload."""
    tools = data.get("tools") or []
    return {
        "turns": len(data.get("steps") or []),
        "tools": len(tools),
        "tools_ok": sum(1 for t in tools if t.get("ok")),
        "consents": len(data.get("consents") or []) + len(data.get("questions") or []),
        "grants": len(data.get("grants") or []),
        "steers": len(data.get("steers") or []),
        "notices": len(data.get("feedback") or []),
    }


def _clip(text: str, keep: int) -> str:
    """Keep the head and tail of a long string (the interesting parts)."""
    if not isinstance(text, str) or len(text) <= keep:
        return text
    head = text[: keep // 2]
    tail = text[-(keep // 2):]
    clipped = len(text) - len(head) - len(tail)
    return f"{head}\n\n... [{clipped} chars clipped] ...\n\n{tail}"


class TurnLog:
    """Counters + rows for one turn. Every row carries its own time (at_ts) so the
    UI can interleave steers with tools/consents inside a step group."""

    def __init__(self, turn_started_at: Optional[float] = None, turn_id: str = ""):
        self.turn_id = turn_id or ""
        self.turn_started_at = turn_started_at if turn_started_at is not None else time.time()
        self.steps: List[Dict] = []
        self.tools: List[Dict] = []
        self.consents: List[Dict] = []
        self.steers: List[Dict] = []
        self.grants: List[Dict] = []
        self.feedback: List[Dict] = []
        # Question cards of this turn, one row per request id.
        self.questions: List[Dict] = []
        # Images the AI produced this turn (generated or fetched), one row per image.
        # The pixels are NEVER stored here: a row carries the workspace-relative
        # `path` (served through the authenticated /api/download endpoint) and, while
        # the turn is live, the base64 for the instant on-screen card.
        self.images: List[Dict] = []
        self.speech: List[Dict] = []
        self.final: Optional[Dict] = None
        self.final_step: int = 0
        self.turn_generated = 0
        self._elapsed_total = 0.0

    # ===== steps =====

    def add_step(self, step_no: int, stats: Any, elapsed_sec: float) -> Dict:
        """Record one reasoning step. Same step_no twice = a retry path: the later
        call replaces the earlier one instead of duplicating the line."""
        generated = int(getattr(stats, "generated_tokens", 0) or 0)
        speed = float(getattr(stats, "calculated_speed", 0.0) or 0.0)
        self._elapsed_total += float(elapsed_sec or 0.0)

        row = {
            "step_no": int(step_no),
            "generated_tokens": generated,
            "speed_tps": round(speed, 1),
            "duration_sec": round(float(getattr(stats, "total_duration", 0.0) or 0.0), 2),
            "prompt_tokens": int(getattr(stats, "prompt_tokens", 0) or 0),
            "context_window": int(getattr(stats, "context_window", 0) or 0),
            "turn_generated": self.turn_generated + generated,
            "turn_elapsed_sec": round(self._elapsed_total, 1),
            "at_ts": time.time(),
        }

        existing = next((s for s in self.steps if s["step_no"] == row["step_no"]), None)
        if existing is None:
            self.steps.append(row)
            self.turn_generated += generated
        else:
            # Retry: replace, and re-count the delta so the total stays honest.
            self.turn_generated += generated - existing["generated_tokens"]
            row["turn_generated"] = self.turn_generated
            self.steps[self.steps.index(existing)] = row
        return row

    # ===== tools =====

    def add_tool(self, step_no: int, name: str, args: Any, ok: bool,
                 output: Any, duration_ms: float, at_ts: Optional[float] = None,
                 call_id: str = "") -> Dict:
        ts = at_ts if at_ts is not None else time.time()
        # The input frame text is formatted per tool (see `format_args`), so a multi-line
        # payload keeps its real lines and indentation instead of an escaped one-liner.
        # `target` is the file identity that belongs on the ROW LINE, next to the tool name.
        row = {
            "step_no": int(step_no),
            "call_id": call_id or "",
            "name": name,
            "target": tool_target(name, args),
            "args": _clip(format_args(name, args), TOOL_INPUT_KEEP),
            "ok": bool(ok),
            "output": _clip("" if output is None else str(output), TOOL_OUTPUT_KEEP),
            "duration_ms": round(float(duration_ms or 0.0), 1),
            "started_at": ts,
            "at_ts": ts,
        }
        self.tools.append(row)
        return row

    # ===== consent dialogs =====

    def add_consent_pending(self, step_no: int, kind: str, request_id: str,
                            payload: Any = "", description: str = "") -> Dict:
        """Open a row for a card that is on screen. The decision folds into THIS row."""
        row = {
            "step_no": int(step_no),
            "kind": kind,
            "decision": PENDING_DECISION,
            "request_id": request_id or "",
            "payload": "" if payload is None else str(payload),
            "description": description or "",
            "pending": True,
            "at_ts": time.time(),
        }
        self.consents.append(row)
        return row

    def find_consent(self, request_id: str) -> Optional[Dict]:
        """The still-pending row for this card, or None."""
        return next((c for c in self.consents
                     if c["request_id"] == request_id and c["pending"]), None)

    def add_consent(self, step_no: int, kind: str, decision: str,
                    request_id: str = "", payload: Any = "") -> Dict:
        """Record an answer. If the card was opened first, the SAME row is folded
        an answered card must never produce two history lines.
        """
        row = self.find_consent(request_id) if request_id else None
        if row is None:
            row = {
                "step_no": int(step_no),
                "kind": kind,
                "decision": decision,
                "request_id": request_id or "",
                "payload": "" if payload is None else str(payload),
                "description": "",
                "pending": False,
                "at_ts": time.time(),
            }
            self.consents.append(row)
        else:
            row["decision"] = decision
            row["pending"] = False
            if payload is not None and not row["payload"]:
                row["payload"] = str(payload)
        return row

    def add_grant(self, step_no: int, kind: str, request_id: str = "",
                  at_ts: Optional[float] = None) -> Dict:
        """A consent auto-allow timer / category grant that skipped the card.

        ONE row PER KIND - the first request_id wins, so a repeat never prints a second row."""
        existing = next((g for g in self.grants if g["kind"] == kind), None)
        if existing is not None:
            return existing
        row = {"step_no": int(step_no), "kind": kind,
               "request_id": request_id or "",
               "at_ts": at_ts if at_ts is not None else time.time()}
        self.grants.append(row)
        return row

    # ===== steers / notices =====

    def add_steer(self, step_no: int, text: str, seq: int = 0,
                  at_ts: Optional[float] = None, steer_id: str = "") -> Dict:
        """A steering message the loop actually injected.

        `at_ts` is WHEN THE USER TYPED it, so the UI places the row inside the turn block at
        that moment. `steer_id` correlates it with the ack frames: one steer, one row."""
        row = {"step_no": int(step_no), "text": text or "", "seq": int(seq or 0),
               "applied": True, "reason": "", "steer_id": steer_id or "",
               "at_ts": at_ts if at_ts is not None else time.time()}
        self.steers.append(row)
        return row

    def add_feedback(self, step_no: int, text: str,
                     at_ts: Optional[float] = None) -> Dict:
        """A loop notice. The same text inside the SAME step is recorded once - the loop can
                re-emit one notice on a retry path and the block must not show it twice."""
        existing = next((f for f in self.feedback
                         if f["step_no"] == int(step_no) and f["text"] == (text or "")), None)
        if existing is not None:
            return existing
        row = {"step_no": int(step_no), "text": text or "",
               "at_ts": at_ts if at_ts is not None else time.time()}
        self.feedback.append(row)
        return row

    # ===== ask_user_question cards =====

    def add_question(self, request_id: str, question: str = "",
                     options: Optional[List[str]] = None, decision: str = "",
                     pending: bool = True, at_ts: Optional[float] = None) -> Dict:
        """One ask_user_question card. The card itself is transient (like a consent card);
        this row is the durable fact. An answer folds into the SAME row."""
        existing = next((q for q in self.questions if q["request_id"] == request_id), None)
        if existing is None:
            row = {"step_no": self.final_step or len(self.steps), "request_id": request_id,
                   "question": question or "", "options": list(options or []),
                   "decision": decision or "", "pending": bool(pending and not decision),
                   "at_ts": at_ts if at_ts is not None else time.time()}
            self.questions.append(row)
            return row
        if decision:
            existing["decision"] = decision
            existing["pending"] = False
        return existing

    # ===== images =====

    def add_image(self, filename: str, path: str = "", width: Any = None,
                  height: Any = None, at_ts: Optional[float] = None) -> Dict:
        """One image the AI produced this turn (generated or fetched from the web).

        The row stores the workspace-relative `path` ONLY - the pixels live in the file,
        never in the DB. `path` is what the UI serves through the authenticated
        /api/download endpoint, so the image survives a reload like every other fact."""
        row = {"step_no": self.final_step or len(self.steps),
               "filename": str(filename or ""), "path": str(path or ""),
               "width": width, "height": height,
               "at_ts": at_ts if at_ts is not None else time.time()}
        self.images.append(row)
        return row

    # ===== AI text =====

    def add_speech(self, step_no: int, text: str, kind: str = "answer") -> Optional[Dict]:
        """One AI text block of one reasoning step: 'thinking' (reasoning stream) or
                'answer' (content stream).

        Scrubbed first (see `scrub_ai_text`) - protocol lines are loop facts, not speech. A
        chunk of pure noise records NOTHING."""
        visible = scrub_ai_text(text)
        if not visible:
            return None
        row = {"step_no": int(step_no), "kind": kind if kind in ("thinking", "answer") else "answer",
               "text": visible, "at_ts": time.time(),
               "final": bool(kind == "answer" and int(step_no) == self.final_step)}
        self.speech.append(row)
        return row

    def set_final(self, text: str, stopped: bool = False) -> Dict:
        self.final = {"text": text or "", "stopped": bool(stopped)}
        return self.final

    # ===== payload =====

    def payload(self, elapsed_sec: float) -> Dict:
        """The persisted/frames payload. Cards nobody answered are settled here - a pending
                card must not survive into history as 'pending'."""
        for c in self.consents:
            if c["pending"]:
                c["decision"] = UNANSWERED_DECISION
                c["pending"] = False
        # A question the user never answered is a fact too: record it as
        # unanswered, never leave the row claiming the card is still open.
        for q in self.questions:
            if q["pending"]:
                q["decision"] = UNANSWERED_DECISION
                q["pending"] = False

        speeds = [s["speed_tps"] for s in self.steps if s["speed_tps"]]
        avg_speed = round(sum(speeds) / len(speeds), 1) if speeds else 0.0
        last_step = self.steps[-1] if self.steps else {}

        data = {
            "turn_id": self.turn_id,
            "turn_started_at": self.turn_started_at,
            "elapsed_sec": round(float(elapsed_sec or 0.0), 1),
            "turn_generated": self.turn_generated,
            "window": int(last_step.get("context_window", 0) or 0),
            "prompt_tokens": int(last_step.get("prompt_tokens", 0) or 0),
            "speed_tps": avg_speed,
            "steps": self.steps,
            "tools": self.tools,
            "speech": self.speech,
            "steers": self.steers,
            "consents": self.consents,
            "grants": self.grants,
            "feedback": self.feedback,
            # Question cards asked in this turn; the answer is
            # folded into the same row, so a reload shows question + answer together.
            "questions": self.questions,
            # Images of this turn (path-based rows - the pixels stay in the files).
            "images": self.images,
            "final": self.final or {"text": "", "stopped": False},
        }
        data["counts"] = counts_of(data)
        return data
