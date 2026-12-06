"""Logging configuration for COOLEMS CLIENT.

Three verbosity modes (one switch, resolved once at startup):
    base -> errors/minimal ONLY   [default]
    mid  -> base + lifecycle events: client connected/authenticated/ready/disconnected,
            start/stop banners (the messages worth seeing without the noise)
    full -> EVERYTHING (every INFO/WARN/DEBUG line - debugging mode)

Resolution order: setup_logging(mode=...) argument > env COOLEMS_LOG_MODE >
CLI arg log=<mode> > config.LOG_MODE (client_config/config.py) > "base".

Log Files (rotating, 10 MB max x 3 backups each):
    logs/coolems.log - passes the ACTIVE MODE filter (base/mid hide most INFO noise)
    logs/errors.log  - ERROR+ only, always active regardless of mode

Every handler also carries SensitiveLogFilter redaction (keys/tokens/emails never reach disk).
Child COOLEMS.* loggers inherit levels by propagation; setting COOLEMS to DEBUG makes the
whole subtree verbose with no per-module plumbing.
"""

import sys
import os
import logging
from logging.handlers import RotatingFileHandler


class Colors:
    """ANSI color codes for terminal output."""
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    BLUE = "\033[94m"
    RESET = "\033[0m"


class ColoredFormatter(logging.Formatter):
    """Formatter that adds color to log messages based on severity.

    On Windows (no ANSI support), uses text prefixes instead of colors. The FINAL formatted
    string is wrapped (never record.msg) so a shared LogRecord can never be mutated twice.
    """

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        if sys.platform == "win32":
            if record.levelno >= logging.ERROR:
                return f"[ERROR] {formatted}"
            elif record.levelno >= logging.WARNING:
                return f"[WARN] {formatted}"
            elif record.levelno >= logging.INFO:
                return f"[INFO] {formatted}"
            else:  # DEBUG and below
                return f"[DEBUG] {formatted}"
        else:
            if record.levelno >= logging.ERROR:
                return f"{Colors.RED}{formatted}{Colors.RESET}"
            elif record.levelno >= logging.WARNING:
                return f"{Colors.YELLOW}{formatted}{Colors.RESET}"
            elif record.levelno >= logging.INFO:
                return f"{Colors.GREEN}{formatted}{Colors.RESET}"
            else:
                return f"{Colors.BLUE}{formatted}{Colors.RESET}"


# FIX (2026-08-17): anchor the log dir to this module's location (app/ -> <CLIENT>/logs)
# instead of CWD-relative "logs" -- a process started from another folder would
# otherwise create stray logs/ directories outside the project tree.
_LOGS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs"))

# Log rotation settings
MAX_LOG_BYTES: int = 10 * 1024 * 1024  # 10 MB per file
BACKUP_COUNT: int = 3                   # Keep 3 rotated backups (~40 MB total max)

LOG_MODES = ("base", "mid", "full")
DEFAULT_LOG_MODE = "base"

#: Substrings marking a LIFECYCLE event - the only non-error lines 'mid' mode keeps.
#: Connection state changes and start/stop banners; deliberately narrow so per-request
#: chatter (frames, token stats, bootstrap retries) stays out unless mode is 'full'.
_LIFECYCLE_KEYWORDS = (
    "connected", "disconnected", "disconnect",
    "authenticat",          # authenticated / authentication failed
    "listening", "ready",
    "starting up", "shutdown", "shutting down",
    "stopped by user", "goodbye",
)


class ModeFilter(logging.Filter):
    """Handler-level filter enforcing one of the three verbosity modes.

    base : ERROR+ only.
    mid  : ERROR+ plus records whose message contains a lifecycle keyword.
    full : everything passes.
    """

    def __init__(self, mode: str):
        super().__init__()
        self.mode = mode

    def filter(self, record: logging.LogRecord) -> bool:
        if self.mode == "full":
            return True
        if record.levelno >= logging.ERROR:
            return True
        if self.mode == "base":
            return False
        # mid: keep only lifecycle events among INFO/WARN/DEBUG
        try:
            msg = record.getMessage()
        except Exception:
            return False
        low = msg.lower()
        return any(kw in low for kw in _LIFECYCLE_KEYWORDS)


def _resolve_mode(explicit: str | None = None) -> str:
    """Pick the active log mode: argument > env var > CLI arg > config.LOG_MODE > default."""
    candidate = (explicit or "").strip().lower()
    if candidate in LOG_MODES:
        return candidate

    env = os.environ.get("COOLEMS_LOG_MODE", "").strip().lower()
    if env in LOG_MODES:
        return env

    for arg in sys.argv[1:]:
        if arg.startswith("log=") and arg.split("=", 1)[1].strip().lower() in LOG_MODES:
            return arg.split("=", 1)[1].strip().lower()

    try:
        from client_config import LOG_MODE as _cfg_mode
        value = str(_cfg_mode or "").strip().lower()
        if value in LOG_MODES:
            return value
    except Exception:
        pass  # config unavailable (tests, packaging) - fall through to the default

    return DEFAULT_LOG_MODE


def setup_logging(mode: str | None = None) -> logging.Logger:
    """Configure logging for COOLEMS CLIENT. Returns the main COOLEMS logger.

    Sets up rotating file handlers (coolems.log filtered by the active MODE, errors.log
    ERROR+ always), ONE colored console handler on the main COOLEMS logger, SensitiveLogFilter
    redaction on every handler, and pins the chatty third-party library loggers so their
    internals never flood our files.
    """
    log_mode = _resolve_mode(mode)
    os.makedirs(_LOGS_DIR, exist_ok=True)

    # Fix Windows console encoding issue
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    log_format: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    mode_filter = ModeFilter(log_mode)

    # --- coolems.log: all records that pass the ACTIVE MODE filter, rotating ---
    coolems_handler = RotatingFileHandler(
        os.path.join(_LOGS_DIR, "coolems.log"),
        maxBytes=MAX_LOG_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    coolems_handler.setFormatter(logging.Formatter(log_format))
    coolems_handler.setLevel(logging.DEBUG)
    coolems_handler.addFilter(mode_filter)

    # --- errors.log: ERROR+ only, rotating (mode-independent) ---
    errors_handler = RotatingFileHandler(
        os.path.join(_LOGS_DIR, "errors.log"),
        maxBytes=MAX_LOG_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    errors_handler.setFormatter(logging.Formatter(log_format))
    errors_handler.setLevel(logging.ERROR)

    # --- Sensitive-data redaction on FILE + CONSOLE handlers (2026-10-01 hardening) ---
    # uvicorn.error / websockets records PROPAGATE up to the root logger and were written
    # RAW into coolems.log/errors.log -- including ?api_key=... query params in WS connection
    # lines. The stderr wrapper (entry.sensitive_filter.SensitiveStderr) and
    # create_uvicorn_log_config() only covered console output, so raw keys accumulated on disk
    # (~65 occurrences found by the 2026-10-01 audit). Lazy import keeps app/ free of a
    # module-level dependency on entry/ (code_client.py is where both packages are wired).
    from entry.sensitive_filter import SensitiveLogFilter

    redact = SensitiveLogFilter()
    coolems_handler.addFilter(redact)
    errors_handler.addFilter(redact)

    # Third-party noise pins (root runs at DEBUG; without these every library internal lands
    # in coolems.log):
    #   websockets dumps EVERY sent/received frame at DEBUG (auth frames carry the full API
    #   key, chat content rides along) - INFO keeps connection lifecycle lines only.
    #   uvicorn's wsproto implementation logs every frame at TRACE through "uvicorn.error".
    #   httpx / httpcore log every TCP connect + header exchange at DEBUG.
    logging.getLogger("websockets").setLevel(logging.INFO)
    logging.getLogger("uvicorn.error").setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    # Configure root logger with ONLY file handlers (no StreamHandler
    # here to avoid duplicate console output)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    # Remove any existing handlers (idempotent setup)
    root.handlers.clear()
    root.addHandler(coolems_handler)
    root.addHandler(errors_handler)

    # --- Main logger + exactly ONE console handler (same mode filter as the files) ---
    logger = logging.getLogger("COOLEMS")
    logger.setLevel(logging.INFO)
    # Idempotent like the root logger above: a second setup_logging() call must not
    # stack a second console handler (that would print every line twice).
    logger.handlers.clear()

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(ColoredFormatter(log_format))
    console_handler.setLevel(logging.INFO)
    # Same redaction on the console stream: COOLEMS.* loggers write here directly
    # and bypass the uvicorn stderr wrapper.
    console_handler.addFilter(redact)
    console_handler.addFilter(mode_filter)
    logger.addHandler(console_handler)

    return logger