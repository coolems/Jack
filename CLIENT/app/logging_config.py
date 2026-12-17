"""Logging configuration for COOLEMS CLIENT.

Three verbosity modes, one switch resolved once at startup:

    min   -> ERRORS ONLY                                  [default]
    med   -> min + WARNINGS + lifecycle events (server/UI connect, auth, listening,
             ready, boot/shutdown milestones)
    full  -> everything, for debugging

Resolution order: setup_logging(mode=...) > env COOLEMS_LOG_MODE > CLI arg log=<mode>
> config.LOG_MODE (client_config/config.py) > "min". Legacy names are still accepted:
`base` maps to min and `mid` maps to med.

The mode filters the FILES (ModeFilter on the coolems.log handler - med keeps ERROR/WARN
plus records tagged as lifecycle via lifecycle() below, or a message naming a connection
milestone; full passes everything). The root logger always runs at DEBUG so the UI log
buffer (app/ui_log_buffer.py) receives every record for the Settings > Client Logs tab.

Outputs (desktop shell - there is no console window):
    logs/coolems.log - passes the active mode filter (rotating, 10 MB x 3)
    logs/errors.log  - ERROR+ only, always active whatever the mode (rotating, 10 MB x 3)
    UI log buffer    - every record, read by shell/bridge.py for the Client Logs tab

Every handler also carries SensitiveLogFilter redaction (keys/tokens never reach disk).
Child COOLEMS.* loggers inherit levels by propagation, so one level on the root logger
covers the whole subtree with no per-module plumbing.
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
    """Formatter that adds color (or a [LEVEL] prefix on Windows) to log lines.

    The FINAL formatted string is wrapped (never record.msg) so a shared LogRecord can
    never be mutated twice by two handlers.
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
            return f"[DEBUG] {formatted}"
        if record.levelno >= logging.ERROR:
            return f"{Colors.RED}{formatted}{Colors.RESET}"
        elif record.levelno >= logging.WARNING:
            return f"{Colors.YELLOW}{formatted}{Colors.RESET}"
        elif record.levelno >= logging.INFO:
            return f"{Colors.GREEN}{formatted}{Colors.RESET}"
        return f"{Colors.BLUE}{formatted}{Colors.RESET}"


# Log dir is anchored to this module (app/ -> <CLIENT>/logs) so a process started from
# another folder never creates stray logs/ directories outside the project tree.
_LOGS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs"))

MAX_LOG_BYTES: int = 10 * 1024 * 1024  # 10 MB per file
BACKUP_COUNT: int = 3                   # ~40 MB total max per file family

LOG_MODES = ("min", "med", "full")
DEFAULT_LOG_MODE = "min"

#: Accepted spellings -> canonical mode. The two legacy names predate min/med.
_MODE_ALIASES = {"min": "min", "med": "med", "full": "full", "base": "min", "mid": "med"}

#: Root logger level per mode: the first and cheapest filter (records below it are never
#: created at all, so min costs nothing for the thousands of INFO lines of a normal boot).
_MODE_LEVELS = {"min": logging.ERROR, "med": logging.INFO, "full": logging.DEBUG}

#: Substrings marking a LIFECYCLE event - the only INFO lines 'med' mode keeps.
#: Connection/auth/ready milestones and start/stop banners; deliberately narrow so
#: per-request chatter (frames, token stats, bootstrap retries) stays out of med.
_LIFECYCLE_KEYWORDS = (
    "connect", "disconnect", "reconnect",        # connect(ed/ing), disconnected
    "authenticat",                               # authenticated / authentication failed
    "listening", "ready", "serving",
    "starting", "started", "start up", "startup", "boot",
    "shutdown", "shutting down", "stopped", "goodbye",
)

#: Active mode for this process - set once by setup_logging(), read by current_mode().
_MODE = DEFAULT_LOG_MODE


def current_mode() -> str:
    """The active log mode ('min' | 'med' | 'full'). Safe before setup_logging()."""
    return _MODE


def is_verbose() -> bool:
    """True in 'full' mode - lets a caller skip building expensive log detail."""
    return _MODE == "full"


def lifecycle(logger: logging.Logger, msg: str, *args, **kwargs) -> None:
    """Log an INFO line that 'med' mode must keep (a connect/ready/boot milestone).

    Tagging is explicit and O(1): the mode filter reads the record attribute instead of
    scanning the formatted message, and full mode writes exactly the same line.
    """
    extra = dict(kwargs.pop("extra", None) or {})
    extra["lifecycle"] = True
    logger.info(msg, *args, extra=extra, **kwargs)


class ModeFilter(logging.Filter):
    """Handler-level filter enforcing one of the three verbosity modes.

    min  : ERROR+ only.
    med  : ERROR/WARNING plus lifecycle records (tagged, or naming a milestone).
    full : everything passes.

    The decision is cached on the record, so the console handler and the file handler do
    not both lower-case and scan the same message.
    """

    def __init__(self, mode: str):
        super().__init__()
        self.mode = mode

    def filter(self, record: logging.LogRecord) -> bool:
        if self.mode == "full":
            return True
        if record.levelno >= logging.WARNING:
            return True
        if self.mode == "min":
            return False
        keep = getattr(record, "_coolems_keep", None)
        if keep is None:
            keep = self._is_lifecycle(record)
            record._coolems_keep = keep
        return keep

    @staticmethod
    def _is_lifecycle(record: logging.LogRecord) -> bool:
        """True when the record announces a connection/boot milestone (med keeps those)."""
        if getattr(record, "lifecycle", False):
            return True
        try:
            msg = record.getMessage().lower()
        except Exception:
            return False
        return any(kw in msg for kw in _LIFECYCLE_KEYWORDS)


def _resolve_mode(explicit: str | None = None) -> str:
    """Pick the active mode: argument > env var > CLI arg > config.LOG_MODE > default."""
    for candidate in (
        explicit,
        os.environ.get("COOLEMS_LOG_MODE", ""),
        next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("log=")), ""),
    ):
        mode = _MODE_ALIASES.get(str(candidate or "").strip().lower())
        if mode:
            return mode

    try:
        from client_config import LOG_MODE as _cfg_mode
        mode = _MODE_ALIASES.get(str(_cfg_mode or "").strip().lower())
        if mode:
            return mode
    except Exception:
        pass  # config unavailable (tests, packaging) - fall through to the default

    return DEFAULT_LOG_MODE


def setup_logging(mode: str | None = None, console: bool = False) -> logging.Logger:
    """Configure logging for COOLEMS CLIENT. Returns the main COOLEMS logger.

    Installs rotating file handlers (coolems.log filtered by the active mode, errors.log
    ERROR+ always), the in-memory UI log buffer for the Settings > Client Logs tab,
    SensitiveLogFilter redaction on every handler, and pins the chatty third-party
    loggers so their internals never flood the files. Root runs at DEBUG so the UI
    buffer sees every record; the files stay filtered by the active mode.

    console=True adds a colored terminal StreamHandler (same mode filter as the file
    handler) - used by the headless POSIX path of desktop.py where there is no desktop
    shell to show logs. Safe on Windows too (ColoredFormatter falls back to [LEVEL]
    prefixes there); the Windows desktop shell keeps console=False so it stays quiet.
    """
    global _MODE
    log_mode = _resolve_mode(mode)
    _MODE = log_mode
    os.makedirs(_LOGS_DIR, exist_ok=True)

    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass  # detached/redirected streams - formatting already handles unicode

    log_format: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    mode_filter = ModeFilter(log_mode)

    coolems_handler = RotatingFileHandler(
        os.path.join(_LOGS_DIR, "coolems.log"),
        maxBytes=MAX_LOG_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    coolems_handler.setFormatter(logging.Formatter(log_format))
    coolems_handler.setLevel(logging.DEBUG)
    coolems_handler.addFilter(mode_filter)

    errors_handler = RotatingFileHandler(
        os.path.join(_LOGS_DIR, "errors.log"),
        maxBytes=MAX_LOG_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    errors_handler.setFormatter(logging.Formatter(log_format))
    errors_handler.setLevel(logging.ERROR)

    # Redaction on FILE + CONSOLE handlers: uvicorn/websockets records propagate to the root
    # logger and used to be written RAW (api_key=... query params in WS connect lines).
    # Lazy import keeps app/ free of a module-level dependency on entry/.
    from entry.sensitive_filter import SensitiveLogFilter

    redact = SensitiveLogFilter()
    coolems_handler.addFilter(redact)
    errors_handler.addFilter(redact)

    # Third-party noise pins: the root logger always runs at DEBUG (the UI log buffer needs
    # every record), and without these every library internal lands in the buffer
    # (websockets dumps every WS frame - auth keys and chat content included; httpx logs
    # every TCP connect and header exchange).
    logging.getLogger("websockets").setLevel(logging.INFO)
    logging.getLogger("pywebview").setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.handlers.clear()
    root.addHandler(coolems_handler)
    root.addHandler(errors_handler)

    if console:
        # Headless terminals (POSIX path of desktop.py): same mode filter as coolems.log, colored
        # output via ColoredFormatter ([LEVEL] prefixes on Windows). Redacted like the rest.
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(ColoredFormatter(log_format))
        console_handler.setLevel(logging.DEBUG)
        console_handler.addFilter(mode_filter)
        console_handler.addFilter(redact)
        root.addHandler(console_handler)

    # The Settings > Client Logs tab: every record (the shell pushes it to the page).
    from app.ui_log_buffer import install_ui_log_buffer
    ui_buffer = install_ui_log_buffer()
    ui_buffer.addFilter(redact)

    logger = logging.getLogger("COOLEMS")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()   # idempotent: a second setup must not stack handlers

    return logger
