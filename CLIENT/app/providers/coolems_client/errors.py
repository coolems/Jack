"""Client-side typed provider errors.

The SERVER tags a recoverable outage frame with error_type="backend_unavailable"; the
CLIENT's transport modules (direct_mode / relay_mode) use it, so the typed exception
lives here. It carries the same fields the
SERVER sends so the retry loop and the resume path can inspect them without any SERVER
import.
"""

import logging
import re

logger = logging.getLogger("COOLEMS.Provider.Errors")

# Matches the SERVER's "model not served" catalog dump:
#   "... right now. Available: chat-latest (1 slot(s)), gpt-x (4 slot(s)), ..."
# The full list is useless in logs/UI - keep only the actionable sentence.
_CATALOG_DUMP_RE = re.compile(r"^(?P<head>.*?right now\.)\s*Available:.*$", re.DOTALL)


def summarize_error_message(msg: str) -> str:
    """Strip the SERVER's full model-catalog dump from an error message.

    The 'No backend is serving X right now. Available: <hundreds of models>' text is
    noise everywhere it lands (logs, retry, chat bus, UI). Keep the actionable part
    (what was requested and that nothing serves it) and drop the catalog.
    """
    if not isinstance(msg, str):
        return msg
    m = _CATALOG_DUMP_RE.match(msg)
    if not m:
        return msg
    head = m.group("head").strip()
    return f"{head} (full model catalog omitted)"


class BackendUnavailableError(ConnectionError):
    """Recoverable backend outage - the engine is down/restarting and expected to return.

    Raised when a chat frame arrives with error_type == "backend_unavailable" (Strata OOM /
    503 / no-progress watchdog / expert reload). Subclasses ConnectionError so every existing
    connection-error guard keeps working; the extra fields let the resume path preserve the
    in-flight call and (optionally) offer a model switch.
    """

    def __init__(self, message: str, *, model: str = None, retry_after_sec: int = None,
                 oom: bool = False, available_models: list = None, server_down: bool = False):
        super().__init__(message)
        self.model = model
        self.retry_after_sec = retry_after_sec
        self.oom = oom
        self.available_models = list(available_models or [])
        self.server_down = server_down


class ServerUnreachableError(BackendUnavailableError):
    """The COOLEMS SERVER itself is unreachable (not the model backend).

    Raised by the CLIENT transport when no configured SERVER address answers (direct mode)
    or the web relay is down. It is recoverable too - the resume loop waits for the SERVER
    and re-sends the in-flight messages when it returns - but there is no model catalog to
    offer a switch from, so the dialog only offers keep-waiting / cancel.
    """

    def __init__(self, message: str, *, model: str = None):
        super().__init__(message, model=model, server_down=True)


class StreamStalledError(TimeoutError):
    """The SERVER went silent on an open chat socket - the stream watchdog fired.

    Raised by stream_core when no frame arrives within the phase budget
    (PROVIDER_STREAM_WAIT_TIMEOUT_SEC before the answer starts, else
    PROVIDER_STREAM_IDLE_TIMEOUT_SEC between frames). Subclasses TimeoutError so existing
    'is this a timeout?' checks keep working; the transport wrappers re-raise it BEFORE
    their connect-timeout mapping so a stalled stream is never reported as "Timeout
    connecting to Direct WS". phase is "wait" or "idle".
    """

    def __init__(self, message: str, *, phase: str = "", seconds: float = 0.0):
        super().__init__(message)
        self.phase = phase
        self.seconds = seconds


class ContextWindowExceededError(RuntimeError):
    """The prompt exceeded the engine's context window (HTTP 400 'request exceeds ...').

    Not a backend outage: waiting will not help. The caller must trim history / reduce the
    payload and re-send. Carries the prompt_tokens / context_window the SERVER reported so
    the recovery can size the next attempt.
    """

    def __init__(self, message: str, *, model: str = None,
                 prompt_tokens: int = None, context_window: int = None):
        super().__init__(message)
        self.model = model
        self.prompt_tokens = prompt_tokens
        self.context_window = context_window


class VisionNotAvailableError(RuntimeError):
    """Image input refused: the backend has no vision projector / no image modality.

    Raised when a chat frame arrives with error_type == "vision_not_available" (the
    SERVER-side typed error). Carries reason/detail/model/mmproj_path so the reply can
    say WHY (projector not enabled on the server, mmproj not loaded, model has no image
    input) instead of a generic "vision is not available". Subclasses RuntimeError so
    existing guards (provider_call vision check, react_loop) keep catching it.
    """

    error_type = "vision_not_available"

    def __init__(self, message: str, *, model: str = None, reason: str = "unknown",
                 detail: str = "", mmproj_path: str = None):
        super().__init__(message)
        self.model = model
        self.reason = reason or "unknown"
        self.detail = detail or ""
        self.mmproj_path = mmproj_path


def raise_for_error_frame(msg: dict) -> None:
    """Raise the right exception for a SERVER ``{'type': 'error'}`` frame.

    A recoverable outage becomes a :class:`BackendUnavailableError` so the resume path
    preserves the in-flight call and offers a model switch; a context-window rejection
    becomes a :class:`ContextWindowExceededError` so the caller can trim and re-send;
    anything else stays a plain ``RuntimeError`` as before. Both transports (direct_mode /
    relay_mode) call this, so the typed-error decision lives in one place instead of two
    copies.

    A frame is recoverable-outage when ANY of these is true (three SERVER shapes all mean
    "wait and resend", never "fail the turn"):
      - ``error_type == "backend_unavailable"``  (run_chat_core's tagged outage frame)
      - ``recoverable`` truthy                    (same frame's explicit flag)
      - ``retryable`` truthy                      (queue worker watchdog / dropped-at-pickup:
        "no node serving / backend unavailable - please retry")
    A frame is a context-window rejection when ``error_type == "context_window_exceeded"``.
    """
    err_msg = msg.get("message", "Server error") if isinstance(msg, dict) else "Server error"
    # (2026-12-11) The SERVER's "No backend is serving X right now. Available: <full
    # catalog>" dump is noise in every log/UI surface this exception reaches. Keep the
    # actionable sentence, drop the catalog. The full text is still logged at DEBUG.
    if isinstance(err_msg, str) and _CATALOG_DUMP_RE.match(err_msg):
        logger.debug(f"[ERRORS] Full SERVER error message: {err_msg}")
        err_msg = summarize_error_message(err_msg)
    if isinstance(msg, dict) and msg.get("error_type") == "vision_not_available":
        raise VisionNotAvailableError(
            err_msg,
            model=msg.get("model"),
            reason=msg.get("reason") or "unknown",
            detail=msg.get("detail") or "",
            mmproj_path=msg.get("mmproj_path"),
        )
    if isinstance(msg, dict) and msg.get("error_type") == "context_window_exceeded":
        raise ContextWindowExceededError(
            err_msg,
            model=msg.get("model"),
            prompt_tokens=msg.get("prompt_tokens"),
            context_window=msg.get("context_window"),
        )
    if isinstance(msg, dict) and (
        msg.get("error_type") == "backend_unavailable"
        or msg.get("recoverable")
        or msg.get("retryable")
    ):
        raise BackendUnavailableError(
            err_msg,
            model=msg.get("model"),
            retry_after_sec=msg.get("retry_after", msg.get("retry_after_sec")),
            oom=bool(msg.get("oom")),
            available_models=msg.get("available_models"),
        )
    raise RuntimeError(err_msg)
