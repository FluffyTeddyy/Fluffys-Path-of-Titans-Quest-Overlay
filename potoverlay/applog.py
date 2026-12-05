"""The overlay's log: what used to scroll by in the console window.

Saved to data/overlay.log (kept small: 1 MB, plus one older file) and shown live on the control
panel's Log page. The launcher (tools/launch.py) writes to the same file, so update messages show
there too. No Qt here: the launcher runs before Qt may be loaded.
"""
from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import sys
import threading
from collections import deque
from pathlib import Path

from . import config as C

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"
_recent: deque[str] = deque(maxlen=3000)
_listeners: list = []
_lock = threading.Lock()
_fault_file = None


def path() -> Path:
    return C.DATA_DIR / "overlay.log"


def crash_path() -> Path:
    """Stack traces of hard crashes (a separate file: the log itself is rotated, and Windows can't
    rename a file that's held open)."""
    return C.DATA_DIR / "overlay-crash.log"


class _Recent(logging.Handler):
    """Keeps the latest lines in memory and passes each new one to the listeners (the Log page)."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            return
        with _lock:
            _recent.append(line)
            listeners = list(_listeners)
        for fn in listeners:
            try:
                fn(line)
            except Exception:
                pass


class _Writer:
    """Stands in for stdout/stderr when there's no console (pythonw): prints become log lines."""

    def __init__(self, logger: logging.Logger, level: int):
        self.logger, self.level, self._buf = logger, level, ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self.logger.log(self.level, line.rstrip())
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            self.logger.log(self.level, self._buf.rstrip())
        self._buf = ""

    def isatty(self) -> bool:
        return False


def setup(name: str = "overlay") -> None:
    """Log to data/overlay.log, to the console if there is one, and to the Log page."""
    global _fault_file
    root = logging.getLogger()
    if getattr(root, "_overlay_log", False):
        return
    root._overlay_log = True
    root.setLevel(logging.INFO)
    fmt = logging.Formatter(FORMAT, DATEFMT)
    try:
        path().parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(path(), maxBytes=1_000_000, backupCount=1,
                                                  encoding="utf-8", delay=True)
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass  # read-only folder: the Log page still works
    rec = _Recent()
    rec.setFormatter(fmt)
    root.addHandler(rec)
    if sys.stderr is not None:  # started from a console (python.exe): show it there too
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    if sys.stdout is None:
        sys.stdout = _Writer(logging.getLogger(name), logging.INFO)
    if sys.stderr is None:
        sys.stderr = _Writer(logging.getLogger(name), logging.ERROR)
    # A hard crash (in Qt, OpenCV...) leaves a stack trace instead of nothing.
    try:
        _fault_file = open(crash_path(), "a", encoding="utf-8")
        faulthandler.enable(file=_fault_file)
    except OSError:
        pass


def recent() -> list[str]:
    with _lock:
        return list(_recent)


def add_listener(fn) -> None:
    with _lock:
        _listeners.append(fn)


def remove_listener(fn) -> None:
    with _lock:
        if fn in _listeners:
            _listeners.remove(fn)


def tail(n: int = 400) -> list[str]:
    """The last lines of the log file (earlier starts and the launcher's update check included)."""
    try:
        with open(path(), "r", encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\n") for line in deque(f, maxlen=n)]
    except OSError:
        return []
