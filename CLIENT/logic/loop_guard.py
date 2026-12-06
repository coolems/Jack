"""Loop guard: detects when the AI repeats one of its last N tool calls.

A repeat means SAME tool name + SAME arguments AND an identical result text. The
duplicate result is replaced by a 1-line stub in history (the OpenAI contract still
requires one role="tool" message per tool_call id), and ``suppressed_this_batch``
tells the loop to steer the model with ONE notice per burst (a new non-duplicate
call clears the flag, so genuine progress re-arms it). State lives entirely inside
this class - the ReAct loop holds exactly one variable.
"""
import hashlib
import json


class LoopGuard:
    """Fingerprint recent (call signature, result hash) pairs; flag exact repeats."""

    WINDOW = 2          # compare against the last 2 executed calls
    STUB = "(duplicate of your earlier identical call/result - suppressed)"
    REPAIR_MARKER = "__repair__"   # distinguishes bracket-repaired payloads from raw text

    def __init__(self):
        self._recent: list = []             # [(call_sig, result_hash)] max WINDOW+1 entries
        self.suppressed_this_batch = False  # True from the FIRST duplicate until fresh progress

    def check(self, name: str, args_raw: object, result_text: object, repaired: bool = False) -> bool:
        """Record one executed call; return True when it duplicates a recent one.

        ``repaired=True`` marks args salvaged by bracket-completion in react_loop: they
        get their own namespace so a repair-success entry can never collide with the
        raw-text failure path's fingerprint for the same broken payload."""
        sig = self._signature(name, args_raw, repaired=repaired)
        rh = hashlib.sha1(str(result_text).encode("utf-8", "replace")).hexdigest()[:16]
        dup = any(s == sig and r == rh for s, r in self._recent[-self.WINDOW:])
        self._recent.append((sig, rh))
        del self._recent[:-self.WINDOW - 1]
        if dup:
            self.suppressed_this_batch = True   # sticky within the burst: one notice only
        else:
            self.suppressed_this_batch = False  # fresh progress -> a later duplicate may notify again
        return dup

    @staticmethod
    def _normalize_args(args_raw: object) -> str:
        """Canonical argument text. ALWAYS parses JSON strings first so that raw-string
        and parsed-dict call sites produce identical fingerprints for the same call.
        Unparseable input falls back to stripped text (never raises)."""
        if isinstance(args_raw, str):
            try:
                args_raw = json.loads(args_raw)
            except Exception:
                return args_raw.strip()
        try:
            return json.dumps(args_raw, sort_keys=True)
        except Exception:
            # Fingerprinting must never raise into the loop: any serialization
            # failure falls back to text comparison.
            return str(args_raw)

    @staticmethod
    def _signature(name: str, args_raw: object, repaired: bool = False) -> str:
        """Stable fingerprint of tool name + normalized arguments.

        ``repaired=True`` prefixes the marker so bracket-repair entries live in their
        own namespace and cannot collide with raw-text fingerprints."""
        prefix = LoopGuard.REPAIR_MARKER if repaired else ""
        return hashlib.sha1(
            f"{prefix}{name}|{LoopGuard._normalize_args(args_raw)}".encode("utf-8", "replace")
        ).hexdigest()[:16]