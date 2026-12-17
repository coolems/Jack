"""In-memory ring buffer of CLIENT log records for the Settings > Client Logs tab.

setup_logging() installs ONE UiLogBuffer on the root logger at DEBUG level, so every
logging record of this process is readable in the UI (the rotating files under logs/
stay as the on-disk archive, filtered by the active log mode).

Records are plain dicts with a monotonically increasing seq:
    {"seq": 12, "ts": "14:03:22", "level": "INFO", "logger": "COOLEMS", "msg": "..."}
shell/bridge.py pushes snapshot(since_seq) to the page.
"""

import logging
import threading
import time
from collections import deque

MAX_RECORDS = 5000

_UI_LOG_BUFFER = None


class UiLogBuffer(logging.Handler):
    """logging.Handler keeping the newest MAX_RECORDS records in memory."""

    def __init__(self, maxlen: int = MAX_RECORDS):
        super().__init__(level=logging.DEBUG)
        self._records = deque(maxlen=maxlen)
        self._seq = 0
        self._lock = threading.Lock()

    def emit(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg = msg + "\n" + self.formatException(record.exc_info)
            entry = {
                "seq": 0,
                "ts": time.strftime("%H:%M:%S", time.localtime(record.created)),
                "level": record.levelname,
                "logger": record.name,
                "msg": msg,
            }
            with self._lock:
                self._seq += 1
                entry["seq"] = self._seq
                self._records.append(entry)
        except Exception:
            pass  # logging must never break the caller

    def snapshot(self, since_seq: int = 0):
        """Return (records newer than since_seq, latest seq)."""
        with self._lock:
            if since_seq <= 0:
                return list(self._records), self._seq
            return [r for r in self._records if r["seq"] > since_seq], self._seq

    def clear(self):
        with self._lock:
            self._records.clear()


def get_ui_log_buffer():
    """The process-wide buffer (None before setup_logging ran)."""
    return _UI_LOG_BUFFER


def install_ui_log_buffer() -> UiLogBuffer:
    """Create (once) and make sure the buffer is attached to the root logger.

    Re-attaches after setup_logging() cleared root.handlers (log-mode change), so the
    SERVER UI Logs tab keeps receiving records.
    """
    global _UI_LOG_BUFFER
    root = logging.getLogger()
    if _UI_LOG_BUFFER is None:
        _UI_LOG_BUFFER = UiLogBuffer()
    if _UI_LOG_BUFFER not in root.handlers:
        root.addHandler(_UI_LOG_BUFFER)
    return _UI_LOG_BUFFER
