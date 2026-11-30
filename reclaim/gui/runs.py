"""Runs started from the window: the progress section and the login banner,
a run in a worker thread with its events shown as they arrive, the result,
the review that follows a check for new chats, and the Chromium download."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from ..core import autostart, browser, config, database, doctor, locks, render
from ..core.events import EventSink, ProgressEvent
from ..core.service import ALL_PROVIDERS, BusyOperationError, RunSummary
from .parts import KEPT_STATUS, ft
from .text import CHAT_PROGRESS, DISPLAY_NAMES, percent, review_items

if TYPE_CHECKING:
    from .window import ReclaimWindow

T = TypeVar('T')

ACTIONS = {'update': 'Update', 'rebuild': 'Rebuild', 'dry-run': 'Dry run',
           'check': 'Live check', 'capture': 'Capture'}


class Runs:
    """What the window shows of a run, and the state of the one running."""

    def __init__(self, window: ReclaimWindow):
        self.window = window
        self.progress = ft.ProgressBar(value=0, key='run-progress')
        self.current = ft.Text('Ready', key='current-operation')
        self.summary = ft.Text('', key='completion-summary')
        self.log = ft.TextField(value='', multiline=True, read_only=True,
                                min_lines=6, max_lines=10, key='details-log')
        self.login_text = ft.Text('', selectable=True, key='login-banner-text',
                                  color=ft.Colors.ON_TERTIARY_CONTAINER, expand=True)
        self.bring_browser_button = ft.FilledButton(
            'Bring browser forward', key='bring-browser-forward',
            on_click=lambda _=None: window.controller.bring_browser_forward())
        self.login_banner = ft.Container(
            content=ft.Row([self.login_text, self.bring_browser_button],
                           alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            bgcolor=ft.Colors.TERTIARY_CONTAINER, padding=14, border_radius=8,
            visible=False, key='login-banner')
        self.running = False
        self.stopping = False
        self.downloading = False
        self.events: list[ProgressEvent] = []       # the last run's
        self.live_results: list[doctor.Check] = []  # every live check's, for Diagnostics
        self.captured_path: Path | None = None
        self._warnings = 0
        self._log_lines: list[str] = []
        self._provider_index = 0
        self._provider_count = 1

    # Starting and stopping

    def set_running(self, running: bool) -> None:
        self.running = running
        if not running:
            self.stopping = False
            self.login_banner.visible = False
        self.window.selection_changed()

    def cannot_start(self, providers: list[str]) -> str | None:
        """Why a run cannot start now, or None when it can."""
        if not providers:
            return 'Select at least one enabled provider.'
        if self.running or self.window.controller.busy:
            return 'Another operation is already running.'
        if self.window.blocked:
            return 'Fix the problem shown at the top of the window first.'
        return None

    def stop(self) -> None:
        if not self.running or self.stopping:
            return
        self.stopping = True
        self.window.stop_button.disabled = True
        self.current.value = ('Stopping the download...' if self.downloading
                              else 'Stopping after current chat...')
        self.window.controller.stop()
        self.window.page.update()

    def stop_on_close(self) -> None:
        if self.running or self.window.controller.busy:
            self.stopping = True
            self.window.controller.stop()

    def _clear(self) -> None:
        self.summary.value = ''
        self._warnings = 0
        self.events = []
        self._log_lines.clear()
        self.log.value = ''

    async def run(self, providers: list[str], mode: str, *, url: str = '',
                  only_ids: list[str] | None = None, no_login_wait: bool = False) -> None:
        window = self.window
        problem = self.cannot_start(providers)
        if problem:
            window.error(problem)
            return
        self.set_running(True)
        self._clear()
        if mode == 'capture':
            self.captured_path = None
        self._provider_count = len(providers)
        review: list[str] = []
        try:
            result = await self._execute(providers, mode, url=url, only_ids=only_ids,
                                         no_login_wait=no_login_wait)
            self.show_result(result, mode)
            if mode == 'dry-run':
                review = [name for name, code in result.codes if code == 0]
        except BusyOperationError as exc:
            window.error(str(exc))
        except locks.LockedError as exc:
            self.current.value = 'Ready'
            window.lock_dialog(exc)
        except database.DatabaseError as exc:
            self.current.value = 'Ready'
            window.show_database_problem(database.inspect(exc.path))
        except config.SettingsError as exc:
            self.current.value = 'Ready'
            window.settings_error = exc
            window.show_settings_problem(exc)
        except Exception as exc:
            self.summary.value = f'Failed: {exc}'
            self.append_log(f'Run failed: {exc}')
            window.error(str(exc))
        finally:
            self.set_running(False)
            if mode != 'capture' and not window.blocked:
                await window.refresh_archive(keep=KEPT_STATUS)
            window.page.update()
        if review:
            self._review(review)

    async def _execute(self, providers: list[str], mode: str, *, url: str = '',
                       only_ids: list[str] | None = None,
                       no_login_wait: bool = False) -> RunSummary:
        controller = self.window.controller

        def execute(sink: EventSink) -> RunSummary:
            wait = browser.no_login_wait() if no_login_wait else contextlib.nullcontext()
            with wait:
                if mode == 'capture':
                    return controller.capture(providers[0], url, sink)
                if only_ids is not None:
                    return controller.run(providers, mode, sink, only_ids=only_ids)
                return controller.run(providers, mode, sink)

        return await self.stream(execute)

    async def stream(self, work: Callable[[EventSink], T]) -> T:
        """`work` in a worker thread, its events shown as they arrive."""
        queue: asyncio.Queue[ProgressEvent | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def enqueue(item: ProgressEvent | None) -> None:
            if not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(queue.put_nowait, item)

        def execute() -> T:
            try:
                return work(enqueue)
            finally:
                # Use the same thread-safe channel as events so completion
                # cannot overtake progress/error messages still in transit.
                enqueue(None)

        task = asyncio.create_task(asyncio.to_thread(execute))
        while (event := await queue.get()) is not None:
            self.events.append(event)
            self.event(event)
        return await task

    # A run's events

    def append_log(self, line: str) -> None:
        self._log_lines.append(line)
        self._log_lines = self._log_lines[-200:]
        self.log.value = '\n'.join(self._log_lines)

    def event(self, event: ProgressEvent) -> None:
        """The window's rendering of a run's events: the progress bar, the
        status line, each provider's row, and Details (in the same words as
        the log file, from render.describe)."""
        name = DISPLAY_NAMES.get(event.provider, event.provider)
        self._show_progress(event)
        self._show_status_line(event, name)
        self.window.table.show_event(event)
        self._show_login(event, name)
        if event.kind == 'warning':
            self._warnings += 1
        if event.kind == 'captured' and event.detail:
            self.captured_path = Path(event.detail)
        line = render.describe(event)
        if line:
            self.append_log(f'{name}: {line}' if event.provider else line)
        self.window.page.update()

    def _show_login(self, event: ProgressEvent, name: str) -> None:
        if event.kind == 'login_needed':
            self.login_text.value = f'{name}: {event.message}'
            self.login_banner.visible = True
        elif event.kind in ('logged_in', 'provider_completed', 'run_completed', 'error', 'stopped'):
            self.login_banner.visible = False

    def _show_progress(self, event: ProgressEvent) -> None:
        """The progress bar: each provider is an equal share of the run."""
        kind = event.kind
        if kind == 'run_started':
            self.progress.value = 0
        elif kind == 'provider_started':
            self._provider_index, self._provider_count = event.current, event.total
        elif kind in CHAT_PROGRESS and event.total:
            done = event.current - (1 if kind == 'chat_started' else 0)
            self.progress.value = min(1, ((self._provider_index - 1) + done / event.total)
                                      / self._provider_count)
        elif kind == 'provider_completed':
            self.progress.value = event.current / event.total
        elif kind == 'run_completed':
            self.progress.value = 1
        elif kind == 'notice' and self.downloading:
            share = percent(event.message)
            if share is not None:
                self.progress.value = share

    def _show_status_line(self, event: ProgressEvent, name: str) -> None:
        """The line under the buttons: what the run is doing now."""
        kind = event.kind
        if kind == 'run_started':
            self.current.value = f'Starting {event.message}'
        elif kind == 'provider_started':
            self.current.value = f'{name}: starting'
        elif kind in ('login_needed', 'listing', 'listed', 'captured', 'stopped'):
            self.current.value = f'{name}: {event.message}'
        elif kind in CHAT_PROGRESS and event.title:
            self.current.value = f'{name}: {event.title}'
        elif kind == 'notice' and self.downloading:
            self.current.value = f'Chromium: {event.message}'

    # The result

    def merge_live_results(self, fresh: list[doctor.Check]) -> list[doctor.Check]:
        """Merge latest live check results with prior providers, keeping provider order."""
        by_area = {check.area: check for check in self.live_results}
        for check in fresh:
            by_area[check.area] = check
        ordered = [by_area.pop(name) for name in ALL_PROVIDERS if name in by_area]
        ordered.extend(by_area.values())
        return ordered

    def changes_text(self) -> str:
        """What the run filed away or replaced, as ' · ChatGPT: filed 3 chats (...)'."""
        parts = [f'{DISPLAY_NAMES.get(e.provider, e.provider)}: {e.message}'
                 for e in self.events if e.kind in ('moved', 'replaced') and e.total]
        return ''.join(f' · {part}' for part in parts)

    def show_result(self, result: RunSummary, mode: str) -> None:
        labels = ', '.join(f'{DISPLAY_NAMES[name]}: {"ok" if code == 0 else "failed"}'
                           for name, code in result.codes)
        if mode == 'check':
            self.live_results = self.merge_live_results(doctor.checks_from_events(self.events))
        stopped = self.stopping or any(e.kind == 'stopped' for e in self.events)
        if result.exit_code != 0:
            state = 'completed with errors'
        elif stopped:
            state = 'stopped'
        else:
            state = 'completed successfully'
        summary = f'{ACTIONS[mode]} {state} · {labels}{self.changes_text()}'
        if mode == 'capture' and self.captured_path is not None:
            summary += f' · {self.captured_path}'
        if self._warnings:
            plural = 's' if self._warnings != 1 else ''
            summary += f' · {self._warnings} warning{plural} (see Details)'
        self.summary.value = summary
        self.current.value = 'Ready'
        if mode in ('update', 'rebuild'):
            autostart.notify_desktop('Reclaim My Chats', summary)

    # Dialogs that start runs

    def _review(self, providers: list[str]) -> None:
        planned, warnings = review_items([e for e in self.events if e.provider in providers])
        if planned:
            self._review_dialog(providers, planned, warnings)

    def _review_dialog(self, providers: list[str], planned: list[tuple[ProgressEvent, str]],
                       warnings: list[str]) -> None:
        """The planned downloads and moves per provider: merge all, a subset, or skip."""
        page = self.window.page
        items = [
            (e, ft.Checkbox(label=f'{DISPLAY_NAMES.get(e.provider, e.provider)}: '
                                  f'{e.title} ({action})',
                            value=True, key=f'plan-chat-{i}'))
            for i, (e, action) in enumerate(planned)
        ]

        async def merge_selected(_=None) -> None:
            page.pop_dialog()
            chosen_providers = list(dict.fromkeys(e.provider for e, c in items if c.value))
            chosen_ids = [e.detail or e.title for e, c in items if c.value]
            if chosen_providers and chosen_ids:
                await self.run(chosen_providers, 'update', only_ids=chosen_ids)

        async def merge_all(_=None) -> None:
            page.pop_dialog()
            if warnings:  # past the brake only the chats shown here
                await self.run(providers, 'update', only_ids=[e.detail or e.title for e, _ in items])
            else:
                await self.run(providers, 'update')

        controls: list[ft.Control] = [
            ft.Text(msg, color=ft.Colors.ERROR, weight=ft.FontWeight.BOLD,
                    selectable=True, key=f'review-brake-{i}')
            for i, msg in enumerate(warnings)
        ]
        controls.extend(c for _, c in items)
        page.show_dialog(ft.AlertDialog(
            modal=True,
            key='review-plan-dialog',
            title='Review updates',
            content=ft.Container(
                width=580,
                content=ft.Column(controls, spacing=6, scroll=ft.ScrollMode.AUTO, height=340,
                                  key='review-items'),
            ),
            actions=[
                ft.OutlinedButton('Skip', on_click=lambda _: page.pop_dialog(),
                                  key='review-skip'),
                ft.Button('Merge selected', on_click=merge_selected,
                          key='review-merge-selected'),
                ft.FilledButton('Merge all', on_click=merge_all, key='review-merge-all'),
            ],
        ))

    def confirm_rebuild(self) -> None:
        page = self.window.page
        names = ', '.join(DISPLAY_NAMES[p] for p in self.window.selected())

        async def confirm(_=None) -> None:
            page.pop_dialog()
            await self.run(self.window.selected(), 'rebuild')

        page.show_dialog(ft.AlertDialog(
            modal=True,
            title='Rebuild selected providers?',
            content=ft.Text('This fetches every conversation again and overwrites its copy '
                            f'in the database for: {names}.'),
            actions=[ft.OutlinedButton('Cancel', on_click=lambda _: page.pop_dialog(),
                                       key='cancel-rebuild'),
                     ft.FilledButton('Rebuild', on_click=confirm, key='confirm-rebuild')],
        ))

    # A computer without a usable browser

    async def download_chromium(self) -> None:
        window = self.window
        if self.running or window.controller.busy:
            window.error('Another operation is already running.')
            return
        self.downloading = True
        self.set_running(True)
        self._clear()
        self.progress.value = 0
        self.current.value = 'Downloading Chromium...'
        window.page.update()
        try:
            path = await self.stream(window.controller.install_browser)
        except Exception as exc:
            self.summary.value = f'Chromium was not downloaded: {exc}'
            self.append_log(self.summary.value)
            window.error(str(exc))
        else:
            self.summary.value = (f'Chromium is ready: {path}' if path
                                  else 'The Chromium download was stopped.')
            self.current.value = 'Ready'
        finally:
            self.downloading = False
            self.set_running(False)
            window.refresh_browser_banner()
            window.page.update()
