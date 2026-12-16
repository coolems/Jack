"""Route sys.stdout / sys.stderr into the COOLEMS log stream.

desktop.py runs under pythonw.exe where both streams are None; library prints (pywebview,
pythonnet, playwright) would raise AttributeError. They become line-buffered writers on
the "COOLEMS.stdio" logger, so the text lands in logs/coolems.log, logs/errors.log
(ERROR+) and the Settings > Client Logs tab instead of a console window.
"""

import logging
import sys
import threading


class _StreamToLogger:
    encoding = "utf-8"
    errors = "replace"

    def __init__(self, logger_name: str, level: int):
        self._logger = logging.getLogger(logger_name)
        self._level = level
        self._buf = ""
        self._lock = threading.Lock()
        self._local = threading.local()

    def write(self, text):
        if not text:
            return 0
        if isinstance(text, (bytes, bytearray)):
            text = bytes(text).decode("utf-8", "replace")
        if getattr(self._local, "busy", False):
            return len(text)  # re-entrant write from the logging module - drop
        with self._lock:
            self._local.busy = True
            try:
                self._buf += text
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    line = line.rstrip()
                    if line:
                        self._logger.log(self._level, "%s", line)
            finally:
                self._local.busy = False
        return len(text)

    def flush(self):
        if not hasattr(self, "_buf"):
            return
        with self._lock:
            self._local.busy = True
            try:
                if self._buf.strip():
                    self._logger.log(self._level, "%s", self._buf.rstrip())
                self._buf = ""
            finally:
                self._local.busy = False

    def isatty(self):
        return False

    def writable(self):
        return True

    def readable(self):
        return False

    def fileno(self):
        raise OSError("stdio is redirected into the COOLEMS log stream")


def install_stdio_logging():
    """Replace sys.stdout / sys.stderr with logger-backed writers."""
    sys.stdout = _StreamToLogger("COOLEMS.stdio", logging.INFO)
    sys.stderr = _StreamToLogger("COOLEMS.stdio.stderr", logging.WARNING)
