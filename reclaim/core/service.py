"""The native-provider operation boundary used by CLI and GUI.

Every run, from the window or any command, passes the same checks before a
browser opens: the settings are valid, the database folder is usable (see
database.prepare), the login data folder and the database are locked
against other runs, and the run's events go to the log file as well as to
the terminal or the window (see events.py and render.py). Anything else
printed, such as a library's warning, is logged too.
"""

from __future__ import annotations

import contextlib
import sys
import threading
import traceback
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from . import browser, config, database, locks, logs
from .database import PROVIDER_DIRS
from .events import EventSink, emit, routed
from .render import LogRenderer, TerminalRenderer, fanout
from .manifest import record_check, write_attempt

if TYPE_CHECKING:  # the engine is imported when a run starts
    from . import engine

ALL_PROVIDERS = list(PROVIDER_DIRS)


def provider_module(name: str):
    """The provider's module. Explicit imports keep every provider visible to
    PyInstaller."""
    from ..providers import (antigravity, chatgpt, claude, claudecode, codex, deepseek,
                             googleaistudio, googlegemini, kimi)
    return {
        'googleaistudio': googleaistudio,
        'deepseek': deepseek,
        'kimi': kimi,
        'chatgpt': chatgpt,
        'claude': claude,
        'googlegemini': googlegemini,
        'antigravity': antigravity,
        'claudecode': claudecode,
        'codex': codex,
    }[name]


def provider(name: str) -> engine.Provider:
    """The provider called `name` (`reclaim <name>`)."""
    return provider_module(name).SPEC


def uses_browser(name: str) -> bool:
    """False for a provider that reads files on this computer (no browser, no login)."""
    return provider(name).uses_browser


def present(name: str) -> bool:
    """Whether this computer has what the provider reads (see engine.Provider.present)."""
    return provider(name).present()


class _Browser:
    """The run's browser, opened when the first provider that needs it starts."""

    def __init__(self, root: Path, profile: Path | None):
        self.root, self.profile = root, profile
        self._stack = ExitStack()
        self._ctx = None
        self.page = None
        self.failed = False
        self.error: Exception | None = None

    def __enter__(self) -> _Browser:
        return self

    def get(self):
        """The page, launching the browser first, or replacing a tab that failed.
        A browser that could not start is not tried again in the same run."""
        if self.error is not None:
            raise RuntimeError(f'the browser could not start: {self.error}')
        if self.page is None:
            from playwright.sync_api import sync_playwright  # imported only when needed
            if self.profile is None:
                raise RuntimeError('no login data folder was locked for this run')
            try:
                playwright = self._stack.enter_context(sync_playwright())
                self._ctx, self.page = browser.launch(playwright, profile_dir=self.profile,
                                                      root=self.root)
            except Exception as exc:
                self.error = exc
                raise
        elif self.failed:
            self.page = browser.replace_failed_page(self.page)
        self.failed = False
        return self.page

    def closed(self) -> bool:
        return self.page is not None and browser._page_closed(self.page)

    def __exit__(self, *exc) -> None:
        try:
            if self._ctx is not None:
                browser.clear_active_page()
                browser.close(self._ctx, self.page)
        finally:
            self._stack.close()


@dataclass(frozen=True)
class RunSummary:
    codes: tuple[tuple[str, int], ...]

    @property
    def exit_code(self) -> int:
        return 0 if self.codes and all(code == 0 for _, code in self.codes) else 2


_BUSY = 'another operation is running'


class BusyOperationError(RuntimeError):
    """A desktop operation is already using the browser profile."""


def _readonly(args) -> bool:
    """True for runs that write nothing: previews and title lists."""
    return bool(getattr(args, 'dry_run', False) or getattr(args, 'list', False))


def _may_create(root: Path, db: Path) -> bool:
    """Only the default database location is created on first use."""
    return config.uses_default_database(root) and Path(db) == config.archive_root(root)


@contextmanager
def _reporting(root: Path, label: str, sink: EventSink | None):
    """The run's log file, with its events sent to `sink` and to the log."""
    with logs.capture(root, label) as log, \
            routed(fanout(sink, LogRenderer(log) if log is not None else None)) as route:
        yield route


@contextmanager
def offline_session(db: Path, label: str, root: Path | None = None):
    """Checks for commands that write without a browser (imports, parsers):
    a usable database folder `db`, its lock, and the log file. Events go to
    the terminal, a line per chat, and to the log."""
    root = Path(root) if root is not None else config.default_root()
    db = Path(db)
    with _reporting(root, label, TerminalRenderer(sys.stdout, verbose=True)):
        database.prepare(db, create=_may_create(root, db), adopt_legacy=False)
        with locks.hold(db, 'update'):
            database.prepare(db)  # marks an older database only under its lock
            yield db


class ArchiveController:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root is not None else config.default_root()
        self._lock = threading.Lock()
        self._stop = threading.Event()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def stop(self) -> None:
        """Request the active run to stop after the current chat."""
        self._stop.set()

    def bring_browser_forward(self) -> bool:
        """Bring the active browser window to the front for login."""
        return browser.bring_browser_forward()

    def run(self, providers: list[str], mode: str = 'update',
            sink: EventSink | None = None, *, log: bool = False,
            only_ids: list[str] | None = None,
            only_ids_by_provider: dict[str, list[str]] | None = None) -> RunSummary:
        """Run a selected set in one Playwright session, off the GUI loop."""
        if mode not in ('update', 'rebuild', 'dry-run', 'check'):
            raise ValueError(f'unknown mode: {mode}')
        chosen = list(dict.fromkeys(providers))
        if not chosen or any(p not in PROVIDER_DIRS for p in chosen):
            raise ValueError('choose at least one known provider')
        if not self._lock.acquire(blocking=False):
            raise BusyOperationError(_BUSY)
        try:
            flags = {'update': [], 'rebuild': ['--rebuild'],
                     'dry-run': ['--dry-run'], 'check': ['--dry-run']}[mode]
            archive = config.archive_root(self.root)
            local_sub = config.local_agents_subdir(self.root)
            parsed = {}
            for name in chosen:
                ids = (only_ids_by_provider.get(name, ())
                       if only_ids_by_provider is not None else (only_ids or ()))
                only_flags = [arg for cid in ids for arg in ('--only-id', cid)]
                out_dir = database.provider_dir(archive, name, local_subdir=local_sub)
                parsed[name] = provider(name).parse_args(
                    [*flags, *only_flags, '-o', str(out_dir), *(['--log'] if log else [])])
            return self._execute(chosen, parsed, mode, sink, {archive},
                                 readonly=mode in ('dry-run', 'check'))
        finally:
            self._lock.release()

    def capture(self, provider: str, url: str, sink: EventSink | None = None,
                destination: Path | None = None) -> RunSummary:
        """Fetch one chat by URL and save its sanitized responses (see capture.py)."""
        if provider not in PROVIDER_DIRS:
            raise ValueError(f'unknown provider: {provider}')
        if not uses_browser(provider):
            raise ValueError(f'{PROVIDER_DIRS[provider]} chats are read from files on this '
                             'computer, so there are no responses to capture')
        url = url.strip()
        if not url:
            raise ValueError('enter a chat URL')
        if not self._lock.acquire(blocking=False):
            raise BusyOperationError(_BUSY)
        try:
            from . import capture as capture_mod
            target = (Path(destination) if destination is not None
                      else capture_mod.default_path(self.root, provider))
            spec = SimpleNamespace(url=url, destination=target, dry_run=True, list=False)
            return self._execute([provider], {provider: spec}, 'capture', sink,
                                 set(), readonly=True)
        finally:
            self._lock.release()

    def install_browser(self, sink: EventSink | None = None) -> str | None:
        """Download Chromium for a computer without a usable browser (see
        chromium.py). Returns its path, or None when stopped."""
        if not self._lock.acquire(blocking=False):
            raise BusyOperationError(_BUSY)
        try:
            from . import chromium
            self._stop.clear()
            with config.use_root(self.root), _reporting(self.root, 'download Chromium', sink):
                return chromium.install(self._stop)
        finally:
            self._lock.release()

    def run_cli(self, providers: list[str], argv: list[str], *,
                headers: bool = True) -> RunSummary:
        """Command-line runs, one or several providers with the same options."""
        if not self._lock.acquire(blocking=False):
            raise BusyOperationError(_BUSY)
        try:
            with config.use_root(self.root):
                archive = config.archive_root(self.root)
                local_sub = config.local_agents_subdir(self.root)
                parsed = {name: provider(name).parse_args(list(argv))
                          for name in providers}
            roots: set[Path] = set()
            for name, args in parsed.items():
                out = Path(args.output_dir)
                expected = database.provider_dir(archive, name, local_subdir=local_sub)
                try:
                    same_target = out.resolve() == expected.resolve()
                except OSError:
                    same_target = out == expected
                roots.add(archive if same_target else out.parent)
            readonly = all(_readonly(args) for args in parsed.values())
            # Bound to the terminal now: the log file only gets the events once.
            terminal = TerminalRenderer(sys.stdout, headers=headers,
                                        verbose=any(args.log for args in parsed.values()))
            return self._execute(providers, parsed, 'cli' if headers else 'cli-single',
                                 terminal, roots, readonly=readonly)
        finally:
            self._lock.release()

    def _execute(self, chosen: list[str], parsed: dict, mode: str,
                 sink: EventSink | None, roots: set[Path], *, readonly: bool) -> RunSummary:
        """The checks every run passes, in this order: open the log and route
        the events; check each database folder; lock the login data folder
        (one browser per profile) when a provider needs the browser; for runs
        that write, lock each database and only then mark one made by an
        earlier version. Then run."""
        self._stop.clear()
        label = f'{mode} {", ".join(chosen)}'
        with ExitStack() as stack:
            stack.enter_context(config.use_root(self.root))
            sink = stack.enter_context(_reporting(self.root, label, sink))
            # Validate first (creating the default location on first use): the
            # lock file lives inside the database folder.
            for db in sorted(roots):
                database.prepare(db, create=_may_create(self.root, db), readonly=readonly,
                                 adopt_legacy=False)
            profile = None
            if any(uses_browser(name) for name in chosen):
                profile = config.profile_root(self.root)
                stack.enter_context(locks.hold(profile, 'browser'))
            if not readonly:
                for db in sorted(roots):
                    stack.enter_context(locks.hold(db, 'update'))
                    database.prepare(db)  # marks an older database only under its lock
            return self._run_providers(chosen, parsed, mode, sink, profile)
        raise AssertionError('unreachable')  # ExitStack never suppresses here

    def _run_providers(self, chosen: list[str], parsed: dict, mode: str,
                       sink: EventSink, profile: Path | None) -> RunSummary:
        """All chosen providers one after another, those that need a browser
        in one browser window (opened when the first of them starts). Those that
        need a login come last: the others do not wait for it, and each login gets
        its whole waiting time when nothing else is going on."""
        from . import engine

        emit(sink, 'run_started', total=len(chosen), message=mode)
        codes: dict[str, int] = {}
        waiting: list[str] = []
        queue = [(name, len(chosen) > 1 and uses_browser(name)) for name in chosen]
        with _Browser(self.root, profile) as pages, engine.stoppable(self._stop):
            for started, (name, login_later) in enumerate(queue):  # grows with the logins to ask
                if started and (self._stop.is_set() or pages.closed()):
                    break
                # The browser starts inside _run_one, so a browser that cannot start
                # fails the providers that need it and not the ones that read files.
                get_page = pages.get if uses_browser(name) else lambda: None
                with browser.no_login_wait() if login_later else contextlib.nullcontext():
                    code, failed = self._run_one(name, parsed[name], mode, sink, get_page,
                                                 len(codes) + 1, len(chosen),
                                                 login_later=login_later)
                pages.failed = pages.failed or failed
                if code is None:
                    waiting.append(name)
                    queue.append((name, False))
                else:
                    codes[name] = code
        for name in waiting:
            codes.setdefault(name, 2)  # stopped before its login was asked for
        summary = RunSummary(tuple((name, codes[name]) for name in chosen if name in codes))
        emit(sink, 'run_completed', current=len(chosen), total=len(chosen),
             message=f'exit {summary.exit_code}')
        return summary

    def _run_one(self, name: str, args, mode: str, sink: EventSink,
                 get_page: Callable[[], Any], index: int, total: int, *,
                 login_later: bool = False) -> tuple[int | None, bool]:
        """Return the provider's exit code and whether its browser tab needs replacing.

        A run that may write also records the attempt for the status view. With
        `login_later`, a provider that needs a login has no exit code yet (None).
        """
        started = time.time()
        emit(sink, 'provider_started', name, current=index, total=total)
        error = None
        reset_page = False
        cancelled = False
        try:
            page = get_page()
            if mode == 'check':  # diagnostics: log in and list, nothing else
                from . import engine
                code = engine.check(provider(name), page, sink)
            elif mode == 'capture':
                from . import engine
                code = engine.capture(provider(name), page,
                                      args.url, args.destination, sink)
            else:
                code = provider(name).run_session(page, args, sink=sink)
        except browser.LoginCancelledError:
            code = 0
            cancelled = True
            emit(sink, 'stopped', name, message='Stopped while waiting for login')
        except browser.LoginRequiredError as exc:
            if login_later:
                return None, False
            code = 2
            error = str(exc)  # login_needed event was already emitted by the browser helper
        except Exception as exc:
            code = 2
            error = str(exc)
            reset_page = isinstance(exc, browser.ProviderNavigationError)
            emit(sink, 'error', name, message=str(exc), detail=traceback.format_exc())
        if mode != 'dry-run' and not _readonly(args):
            out = Path(getattr(args, 'output_dir', database.provider_dir(
                config.archive_root(self.root), name,
                local_subdir=config.local_agents_subdir(self.root))))
            try:
                write_attempt(out, started, code, error)
            except OSError as save_error:
                code = 2
                emit(sink, 'error', name,
                     message=f'Could not save run status: {save_error}')
        if (code == 0 and not cancelled and not self._stop.is_set()
                and mode in ('update', 'rebuild', 'dry-run', 'check', 'cli', 'cli-single')):
            with contextlib.suppress(OSError):
                record_check(self.root, name, started)
        emit(sink, 'provider_completed', name, current=index,
             total=total, message=f'exit {code}')
        return code, reset_page
