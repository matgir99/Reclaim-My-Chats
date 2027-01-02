"""Turning progress events into text: once for the terminal, once for the
log file, and one shared wording (`describe`) that the log and the window's
Details panel both use. See events.py for the kinds."""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from typing import TextIO

from .events import EventSink, ProgressEvent
from .progress import progress

RULE = '=' * 50
TITLE_WIDTH = 55

# Per-chat progress: the window's progress bar and a verbose terminal show
# it; the log and the Details panel keep only outcomes.
PER_CHAT = frozenset({'chat_started', 'chat_skipped', 'chat_planned', 'chat_listed'})


_STATIC_KINDS = {
    'run_started': 'Run started: {message}',
    'run_completed': 'Run completed: {message}',
    'provider_started': 'started',
    'provider_completed': 'finished ({message})',
}


def _single_line(text: str) -> str:
    return re.sub(r'[\r\n\t]+', ' ', text).strip() if text else ''


def _describe_titled(title: str, message: str, prefix: str = '') -> str:
    clean = _single_line(title)
    return f'{prefix}{clean} — {message}' if clean else f'{prefix}{message}'


def _describe_outcome(event: ProgressEvent) -> str:
    kind, message = event.kind, event.message
    title = _single_line(event.title)
    if kind == 'chat_completed':
        return f'{title} — saved ({message})'
    if kind == 'error':
        return f'{title} — FAILED: {message}' if title else f'FAILED: {message}'
    if kind == 'warning':
        return _describe_titled(title, message, 'warning: ')
    if kind in ('plan', 'moved', 'replaced'):
        return '\n'.join(part for part in (message, event.detail) if part)
    if kind in ('downloaded', 'captured'):
        return f'{message} · {event.detail}' if message and event.detail else (event.detail or message)
    return message or kind.replace('_', ' ')


def describe(event: ProgressEvent) -> str | None:
    """The event in plain words, without the provider's name; None for
    per-chat progress."""
    if event.kind in PER_CHAT:
        return None
    template = _STATIC_KINDS.get(event.kind)
    if template is not None:
        return template.format(message=event.message)
    return _describe_outcome(event)


def fanout(*sinks: EventSink | None) -> EventSink:
    """One sink that hands each event to every given sink, in order."""
    targets = [sink for sink in sinks if sink is not None]

    def send(event: ProgressEvent) -> None:
        for target in targets:
            target(event)
    return send


def _position(event: ProgressEvent) -> str:
    return f'[{event.current}/{event.total}] ' if event.total else ''


class TerminalRenderer:
    """What a command prints. Summary-level by default; `verbose` (--log)
    adds a line per chat and the tracebacks of failures."""

    def __init__(self, stream: TextIO | None = None, *, verbose: bool = False,
                 headers: bool = False):
        self.stream = stream        # None: whatever sys.stdout is when writing
        self.verbose = verbose
        self.headers = headers      # a heading per provider (multi-provider runs)
        self._started = time.time()
        self._started_by_provider: dict[str, float] = {}
        self._multi_provider = False
        self._lock = threading.Lock()

    def __call__(self, event: ProgressEvent) -> None:
        with self._lock:
            if event.kind == 'run_started':
                self._multi_provider = self.headers and event.total > 1
                self._started_by_provider.clear()
            text = self.text(event)
            if text is None:
                return
            if self._multi_provider and event.provider:
                text = self._prefix(event.provider, text)
            print(text, file=self.stream or sys.stdout, flush=True)

    @staticmethod
    def _prefix(provider: str, text: str) -> str:
        prefix = f'[{provider}] '
        return '\n'.join(f'{prefix}{line}' if line.strip() else line
                         for line in text.splitlines())

    def text(self, event: ProgressEvent) -> str | None:
        """The lines for one event, or None when the terminal skips it."""
        kind = event.kind
        if kind in ('run_started', 'run_completed', 'provider_completed'):
            return None  # the command prints its own summary
        if kind in PER_CHAT or kind == 'chat_completed':
            return self._chat_line(event)
        special = {'provider_started': self._heading, 'login_needed': self._banner,
                   'downloading': self._download_start, 'downloaded': self._download_end,
                   'error': self._failure, 'warning': self._warning, 'plan': self._plan,
                   'moved': self._with_titles, 'replaced': self._with_titles,
                   'checked': lambda e: f'{e.provider}: {e.message}',
                   'captured': self._captured}.get(kind)
        return special(event) if special else event.message or None

    @staticmethod
    def _with_titles(event: ProgressEvent) -> str:
        return '\n'.join(part for part in (event.message, event.detail) if part)

    @staticmethod
    def _captured(event: ProgressEvent) -> str:
        return (f'{event.message} · {event.detail}' if event.message and event.detail
                else (event.detail or event.message))

    def _heading(self, event: ProgressEvent) -> str | None:
        if not self.headers:
            return None
        return 'starting...' if self._multi_provider else f'\n========== {event.provider} =========='

    def _banner(self, event: ProgressEvent) -> str:
        if self._multi_provider:
            return event.message
        return f'\n{RULE}\n  {event.message}\n{RULE}\n'

    def _download_start(self, event: ProgressEvent) -> str:
        now = time.time()
        self._started = now  # for the elapsed time and ETA of --log
        if event.provider:
            self._started_by_provider[event.provider] = now
        if self._multi_provider:
            return f'Downloading {event.message}'
        return self._banner(event)

    def _download_end(self, event: ProgressEvent) -> str:
        if self._multi_provider:
            return (f'{event.message} ({event.detail})' if event.detail else event.message)
        detail = [f'  {event.detail}'] if event.detail else []
        return '\n'.join((f'\n{RULE}', f'  {event.message}', *detail, RULE))

    def _chat_line(self, event: ProgressEvent) -> str | None:
        title = _single_line(event.title)
        if event.kind == 'chat_listed':  # --list prints titles in any mode
            return f'{event.current}. {title}'
        if not self.verbose:
            return None
        if event.kind == 'chat_started':
            started = self._started_by_provider.get(event.provider, self._started)
            return progress(event.current, event.total, started) if event.total else None
        line = f'{_position(event)}{title[:TITLE_WIDTH]} -> {event.message}'
        return f'{line}\n    {event.detail}' if event.detail else line

    def _failure(self, event: ProgressEvent) -> str:
        title = _single_line(event.title)[:TITLE_WIDTH]
        where = (f'{_position(event)}{title} -> ' if title
                 else f'{event.provider}: ' if event.provider else '')
        line = f'{where}FAILED: {event.message}'
        if self.verbose and event.detail:  # the traceback
            line += '\n' + event.detail.rstrip()
        return line

    @staticmethod
    def _warning(event: ProgressEvent) -> str:
        title = _single_line(event.title)[:TITLE_WIDTH]
        return f'  warning: {title}: {event.message}' if title else f'warning: {event.message}'

    def _plan(self, event: ProgressEvent) -> str:
        # with --log the per-chat lines already show what would be fetched
        if self.verbose or not event.detail:
            return event.message
        return f'{event.message}\n{event.detail}'


class LogRenderer:
    """The log file's lines: outcomes, warnings and errors with their
    tracebacks, each prefixed with the provider's name."""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    def __call__(self, event: ProgressEvent) -> None:
        text = describe(event)
        if text is None:
            return
        level = {'error': logging.ERROR, 'warning': logging.WARNING}.get(event.kind,
                                                                        logging.INFO)
        prefix = f'{event.provider}: ' if event.provider else ''
        self.logger.log(level, '%s%s', prefix, text)
        if event.kind == 'error' and event.detail:
            self.logger.log(level, '%s', event.detail.rstrip())
