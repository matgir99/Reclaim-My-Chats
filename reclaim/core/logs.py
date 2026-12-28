"""Run log: a rotating log file in the data folder.

Every run, from the window or the command line, copies what it prints to
`<data folder>/logs/reclaim.log`: provider progress, warnings and error
tracebacks. The file rotates at 1 MB and keeps five older files. It stays
on this computer. It contains chat titles and error details, never chat
text or login data. The packaged desktop app has no terminal, so this log
is the only record of what a run did.
"""

from __future__ import annotations

import io
import logging
import logging.handlers
import re
import sys
import threading
from contextlib import contextmanager, suppress
from pathlib import Path

from . import config

LOG_NAME = 'reclaim.log'
# A request or its headers in the call log of a Playwright error (see
# events.without_call_log), when something else than an event printed it.
_CALL_LOG_LINE = re.compile(
    r'(?:\x1b\[\d+m)*\s+- (?:[\u2192\u2190] |(?:[\w-]*authorization|(?:set-)?cookie|x-[\w-]+): )',
    re.IGNORECASE)


class _SafeFileHandler(logging.handlers.RotatingFileHandler):
    """Stops logging after the first failure. The default handler prints its
    errors to stderr, which a run redirects into this log: the error would
    be logged again, endlessly."""

    broken = False

    def emit(self, record: logging.LogRecord) -> None:
        if not self.broken:
            super().emit(record)

    def handleError(self, record: logging.LogRecord) -> None:
        self.broken = True


_handler: _SafeFileHandler | None = None
_handler_path: Path | None = None
_capture_depth = 0
_capture_lock = threading.RLock()
_local = threading.local()


def log_dir(root: Path | None = None) -> Path:
    return (Path(root) if root is not None else config.default_root()) / 'logs'


def log_file(root: Path | None = None) -> Path:
    return log_dir(root) / LOG_NAME


def get_logger(root: Path | None = None) -> logging.Logger:
    """The app logger, writing to this data folder's log file."""
    global _handler, _handler_path
    path = log_file(root)
    with _capture_lock:
        log = logging.getLogger('reclaim')
        log.setLevel(logging.INFO)
        log.propagate = False
        if _handler_path != path or (_handler is not None and _handler.broken):
            path.parent.mkdir(parents=True, exist_ok=True)
            # Opened now, not on the first message, so a file that cannot be
            # opened raises OSError here, before any output is redirected.
            handler = _SafeFileHandler(path, maxBytes=1_000_000, backupCount=5, encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)-7s %(message)s'))
            if _handler is not None:
                log.removeHandler(_handler)
                _handler.close()
            log.addHandler(handler)
            _handler, _handler_path = handler, path
        return log


def close_logger() -> None:
    """Close and detach the active log file handler so Windows does not keep the file locked."""
    global _handler, _handler_path
    with _capture_lock:
        if _handler is not None:
            logging.getLogger('reclaim').removeHandler(_handler)
            with suppress(Exception):
                _handler.close()
            _handler, _handler_path = None, None


class _Tee(io.TextIOBase):
    """A text stream that writes through and logs each complete line."""

    def __init__(self, stream, log: logging.Logger, level: int):
        super().__init__()
        self._stream = stream
        self._log = log
        self._level = level
        self._pending = ''
        self._lock = threading.Lock()

    def writable(self) -> bool:
        return True

    def write(self, text) -> int:
        text = str(text)
        if self._stream is not None:
            with suppress(OSError, ValueError):
                self._stream.write(text)
        with self._lock:
            *lines, self._pending = (self._pending + text).split('\n')
        for line in lines:
            self._log_line(line)
        return len(text)

    def _log_line(self, line: str) -> None:
        # Anything printed while logging (a logging error) must not be logged again.
        if not line.strip() or getattr(_local, 'active', False):
            return
        if _CALL_LOG_LINE.match(line):  # can hold login data
            return
        _local.active = True
        try:
            self._log.log(self._level, line.rstrip())
        finally:
            _local.active = False

    def flush(self) -> None:
        if self._stream is not None:
            with suppress(OSError, ValueError):
                self._stream.flush()

    def isatty(self) -> bool:
        return bool(self._stream is not None and self._stream.isatty())

    @property
    def encoding(self):  # type: ignore[override]
        return getattr(self._stream, 'encoding', None) or 'utf-8'

    def fileno(self) -> int:
        if self._stream is None:
            raise io.UnsupportedOperation('fileno')
        return self._stream.fileno()

    def finish(self) -> None:
        with self._lock:
            rest, self._pending = self._pending, ''
        self._log_line(rest)


@contextmanager
def capture(root: Path | None, label: str):
    """Copy everything printed during the block to the log file.

    If the log cannot be opened (for example a read-only data folder), the
    run continues without it."""
    global _capture_depth
    try:
        log = get_logger(root)
    except OSError:
        yield None
        return
    with _capture_lock:
        _capture_depth += 1
    out, err = sys.stdout, sys.stderr
    tee_out, tee_err = _Tee(out, log, logging.INFO), _Tee(err, log, logging.WARNING)
    sys.stdout, sys.stderr = tee_out, tee_err
    try:
        log.info('=== %s: started', label)
        yield log
    except BaseException:
        log.exception('=== %s: stopped by an error', label)
        raise
    finally:
        tee_out.finish()
        tee_err.finish()
        sys.stdout, sys.stderr = out, err
        log.info('=== %s: finished', label)
        with _capture_lock:
            _capture_depth = max(0, _capture_depth - 1)
            should_close = _capture_depth == 0
        if should_close:
            close_logger()
