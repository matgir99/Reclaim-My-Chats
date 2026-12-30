"""Run execution, live activity strip, login prompt, and review sheets."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from ..core import autostart, browser, config, database, doctor, locks, render
from ..core.events import EventSink, ProgressEvent
from ..core.service import BusyOperationError, RunSummary
from .text import (CHAT_PROGRESS, DISPLAY_NAMES, DISPLAY_ORDER, login_comes_later, names_text,
                   pending_counts, percent, review_items, startup_text)
from .theme import banner_row, brand_badge, ft, status_pill

if TYPE_CHECKING:
    from .window import ReclaimWindow

T = TypeVar('T')

ACTIONS = {
    'update': 'Sync',
    'rebuild': 'Re-download',
    'dry-run': 'Preview',
    'check': 'Connection test',
    'capture': 'Capture',
}
_READY_TEXT = 'Ready to sync'
_UI_UPDATE_INTERVAL = 0.05
_IMMEDIATE_EVENTS = frozenset({
    'run_started', 'run_completed', 'provider_started', 'provider_completed',
    'login_needed', 'logged_in', 'error', 'stopped', 'captured', 'plan',
    'moved', 'replaced', 'checked',
})


class Runs:
    """Owns active run state, event streaming, live activity UI, and review dialogs."""

    def __init__(self, window: ReclaimWindow):
        assert ft is not None
        self.window = window
        self.progress = ft.ProgressBar(value=0, visible=False, key='run-progress')
        self.current = ft.Text(_READY_TEXT, size=13, weight=ft.FontWeight.W_500,
                               selectable=True, key='current-operation')
        self.summary = ft.Text('', size=12, color=ft.Colors.ON_SURFACE_VARIANT,
                               visible=False, selectable=True, key='completion-summary')
        self.log = ft.TextField(
            value='', multiline=True, read_only=True, min_lines=5, max_lines=9,
            text_size=12, key='details-log',
        )
        self._log_visible = False
        self.log_container = ft.Container(content=self.log, visible=False,
                                          padding=ft.Padding.only(top=8))
        self.log_toggle = ft.TextButton(
            'Show log', icon=ft.Icons.EXPAND_MORE, on_click=self._toggle_log,
            key='toggle-activity-log', visible=False,
        )
        # Sync has its own Stop beside its other buttons; this one is for the other screens.
        self.stop_button = ft.OutlinedButton(
            'Stop', icon=ft.Icons.STOP, on_click=lambda _=None: self.stop(),
            key='activity-stop', visible=False,
        )
        self.activity_bar = ft.Container(
            content=ft.Column([
                ft.Row([
                    ft.Column([self.current, self.summary], spacing=2, expand=True),
                    self.stop_button,
                    self.log_toggle,
                ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.progress,
                self.log_container,
            ], spacing=4, tight=True),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=14, vertical=8),
            key='activity-bar',
        )
        self.login_text = ft.Text('', selectable=True, key='login-banner-text',
                                  color=ft.Colors.ON_TERTIARY_CONTAINER, expand=True)
        self.bring_browser_button = ft.FilledButton(
            'Bring browser forward', icon=ft.Icons.OPEN_IN_NEW,
            key='bring-browser-forward',
            on_click=lambda _=None: window.controller.bring_browser_forward(),
        )
        self.login_banner = ft.Container(
            content=banner_row(self.login_text, [self.bring_browser_button],
                               icon=ft.Icons.LOGIN,
                               icon_color=ft.Colors.ON_TERTIARY_CONTAINER),
            bgcolor=ft.Colors.TERTIARY_CONTAINER,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(10),
            visible=False,
            key='login-banner',
        )
        self.running = False
        self.can_stop = False
        self.stopping = False
        self.downloading = False
        self.mode = ''
        self.events: list[ProgressEvent] = []
        self.live_results: list[doctor.Check] = []
        self.captured_path: Path | None = None
        self.pending: dict[str, int] = {}
        self._warnings = 0
        self._log_lines: list[str] = []
        self._provider_index = 0
        self._provider_count = 1
        self._provider_progress: dict[str, float] = {}
        self._provider_done: dict[str, int] = {}
        self._max_progress = 0.0
        self._active_status: dict[str, str] = {}
        self._login_providers: dict[str, str] = {}
        self._last_ui_update = 0.0
        self._ui_dirty = False

    def _toggle_log(self, _=None) -> None:
        assert ft is not None
        self._log_visible = not self._log_visible
        self.log_container.visible = self._log_visible
        self.log_toggle.content = 'Hide log' if self._log_visible else 'Show log'
        self.log_toggle.icon = ft.Icons.EXPAND_LESS if self._log_visible else ft.Icons.EXPAND_MORE
        self.window.page.update()

    def set_running(self, running: bool, *, can_stop: bool = True) -> None:
        """`can_stop=False`: work that Stop cannot interrupt and that reports no progress."""
        self.running = running
        self.can_stop = running and can_stop
        self.progress.visible = running
        if running and not can_stop:
            self.progress.value = None  # a moving bar
        if not running:
            self.stopping = False
            self._login_providers.clear()
            self.login_banner.visible = False
        self.window.selection_changed()

    def refresh_stop_button(self) -> None:
        self.stop_button.visible = self.can_stop and self.window.active_view != 'sync'
        self.stop_button.disabled = self.stopping

    def cannot_start(self, providers: list[str]) -> str | None:
        if not providers:
            return 'Turn on at least one source to sync.'
        if self.running or self.window.controller.busy:
            return 'Another sync operation is already running.'
        if self.window.blocked:
            return 'Resolve the notice at the top of the Sync screen first.'
        return None

    def stop(self) -> None:
        if not self.can_stop or self.stopping:
            return
        self.stopping = True
        self.window.sync_view.stop_button.disabled = True
        self.stop_button.disabled = True
        self.current.value = ('Stopping download…' if self.downloading
                              else 'Stopping after current chat…')
        self.window.controller.stop()
        self.window.page.update()

    def stop_on_close(self) -> None:
        if self.running or self.window.controller.busy:
            self.stopping = True
            self.window.controller.stop()

    def set_summary(self, text: str) -> None:
        self.summary.value = text
        self.summary.visible = bool(text)

    def _clear(self) -> None:
        self.set_summary('')
        self._warnings = 0
        self.events = []
        self._log_lines.clear()
        self.log.value = ''
        self.log_toggle.visible = False
        self._last_ui_update = 0.0
        self._ui_dirty = False

    def _handle_run_error(self, exc: Exception, mode: str) -> None:
        window = self.window
        if isinstance(exc, BusyOperationError):
            window.error(str(exc))
        elif isinstance(exc, locks.LockedError):
            self.current.value = _READY_TEXT
            window.lock_dialog(exc)
        elif isinstance(exc, database.DatabaseError):
            self.current.value = _READY_TEXT
            window.show_database_problem(database.inspect(exc.path))
        elif isinstance(exc, config.SettingsError):
            self.current.value = _READY_TEXT
            window.settings_error = exc
            window.show_settings_problem(exc)
        else:
            self.current.value = f'{ACTIONS.get(mode, "Run")} failed'
            self.set_summary(str(exc))
            self.append_log(f'Run failed: {exc}')
            window.error(str(exc))

    async def _finish_run_ui(self, mode: str) -> None:
        window = self.window
        self.set_running(False)
        if mode != 'capture' and not window.blocked:
            await window.refresh_archive(keep=window.sync_view.kept_prefixes())
        if mode in ('capture', 'check'):
            await window.diagnostics_view.refresh()
        window.page.update()

    def _mark_run_started(self, providers: list[str], mode: str) -> None:
        if mode not in ('dry-run', 'check'):
            return
        self.window.sync_view.mark_checking(providers, mode)
        self.current.value = ('Checking for new chats…' if mode == 'dry-run'
                              else 'Checking connections…')
        self.window.page.update()

    def _classify_result(self, result: RunSummary) -> tuple[list[str], list[str], bool]:
        stopped_providers = {e.provider for e in self.events
                             if e.kind == 'stopped' and e.provider}
        ok = [name for name, code in result.codes
              if code == 0 and name not in stopped_providers]
        failed = [name for name, code in result.codes if code != 0]
        stopped = self.stopping or bool(stopped_providers) or any(
            e.kind == 'stopped' for e in self.events)
        return ok, failed, stopped

    async def run(self, providers: list[str], mode: str, *, url: str = '',
                  only_ids: list[str] | None = None,
                  only_ids_by_provider: dict[str, list[str]] | None = None,
                  quiet_login: bool = False,
                  silent_startup: bool = False) -> None:
        problem = self.cannot_start(providers)
        if problem:
            self.window.error(problem)
            return
        self.set_running(True)
        self._clear()
        self.mode = mode
        if mode == 'capture':
            self.captured_path = None
        self._provider_count = len(providers)
        self._mark_run_started(providers, mode)
        ok_providers: list[str] = []
        failed_providers: list[str] = []
        unchecked: list[str] = []
        stopped = False
        try:
            result = await self._execute(providers, mode, url=url, only_ids=only_ids,
                                         only_ids_by_provider=only_ids_by_provider,
                                         quiet_login=quiet_login)
            ok_providers, failed_providers, stopped = self._classify_result(result)
            unchecked = [name for name in providers if name not in ok_providers]
            self.show_result(result, mode, silent_startup=silent_startup)
        except Exception as exc:
            self._handle_run_error(exc, mode)
        finally:
            if mode in ('update', 'rebuild'):
                for name in (*ok_providers, *failed_providers):
                    self.pending.pop(name, None)
                self.window.sync_view.update_badges(self.pending)
            elif mode == 'dry-run' and failed_providers:
                for name in failed_providers:
                    self.pending.pop(name, None)
                if not ok_providers:
                    self.window.sync_view.update_badges(self.pending)
            await self._finish_run_ui(mode)
        self._after_run(mode, ok_providers, failed_providers,
                        stopped=stopped, silent_startup=silent_startup)
        if silent_startup and (ok_providers or unchecked):  # neither: the run could not start
            self._apply_startup_summary(ok_providers, unchecked)

    def _after_dry_run(self, ok_providers: list[str], failed: list[str], *,
                       stopped: bool, silent_startup: bool) -> None:
        counts = pending_counts([e for e in self.events if e.provider in ok_providers])
        for name in ok_providers:
            self.pending[name] = counts.get(name, 0)
        self.window.sync_view.apply_pending(self.pending, ok_providers)
        self.window.page.update()
        if silent_startup:
            return
        self._open_review(ok_providers, title='Changes found', brake_only=False,
                          failed_providers=failed, stopped=stopped)

    def _after_update(self, ok_providers: list[str]) -> None:
        for name in ok_providers:
            self.pending.pop(name, None)
        self.window.sync_view.update_badges(self.pending)
        # Surface any moves held back by the mass-change safety brake immediately.
        self._open_review(ok_providers, title='Review held moves', brake_only=True)

    def _after_run(self, mode: str, ok_providers: list[str],
                   failed_providers: list[str] | None = None, *,
                   stopped: bool = False, silent_startup: bool = False) -> None:
        failed = list(failed_providers or ())
        if mode in ('dry-run', 'update', 'rebuild'):
            for name in failed:
                self.pending.pop(name, None)
        if not ok_providers:
            if failed and mode == 'dry-run':
                self.window.sync_view.update_badges(self.pending)
            return
        if mode == 'dry-run':
            self._after_dry_run(ok_providers, failed, stopped=stopped,
                                silent_startup=silent_startup)
        elif mode == 'update':
            self._after_update(ok_providers)

    def _apply_startup_summary(self, checked: list[str], unchecked: list[str]) -> None:
        # `pending` still holds what an earlier check found for a source stopped this time.
        total = sum(self.pending.get(name, 0) for name in (*checked, *unchecked))
        self.current.value = startup_text(total, [DISPLAY_NAMES.get(p, p) for p in unchecked],
                                          any_checked=bool(checked))
        self.window.page.update()

    async def _execute(self, providers: list[str], mode: str, *, url: str = '',
                       only_ids: list[str] | None = None,
                       only_ids_by_provider: dict[str, list[str]] | None = None,
                       quiet_login: bool = False) -> RunSummary:
        controller = self.window.controller

        def execute(sink: EventSink) -> RunSummary:
            with browser.quiet_login() if quiet_login else contextlib.nullcontext():
                if mode == 'capture':
                    return controller.capture(providers[0], url, sink)
                if only_ids_by_provider is not None:
                    return controller.run(providers, mode, sink,
                                          only_ids_by_provider=only_ids_by_provider)
                if only_ids is not None:
                    return controller.run(providers, mode, sink, only_ids=only_ids)
                return controller.run(providers, mode, sink)

        return await self.stream(execute)

    async def stream(self, work: Callable[[EventSink], T]) -> T:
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
                enqueue(None)

        task = asyncio.create_task(asyncio.to_thread(execute))
        while (event := await queue.get()) is not None:
            self.events.append(event)
            self.event(event)
            if self._ui_dirty and queue.empty():
                self._flush_ui()
        if self._ui_dirty:
            self._flush_ui()
        return await task

    def append_log(self, line: str) -> None:
        self._log_lines.append(line)
        self._log_lines = self._log_lines[-250:]
        self.log.value = '\n'.join(self._log_lines)
        self.log_toggle.visible = True

    def _flush_ui(self) -> None:
        self._ui_dirty = False
        self._last_ui_update = time.monotonic()
        self.window.page.update()

    def _maybe_flush_ui(self, kind: str) -> None:
        self._ui_dirty = True
        now = time.monotonic()
        if kind in _IMMEDIATE_EVENTS or (now - self._last_ui_update) >= _UI_UPDATE_INTERVAL:
            self._flush_ui()

    def event(self, event: ProgressEvent) -> None:
        if event.kind == 'run_started' and event.message:
            self.mode = event.message
        name = DISPLAY_NAMES.get(event.provider, event.provider)
        self._show_progress(event)
        self._show_status_line(event, name)
        self.window.sync_view.show_event(event, mode=self.mode)
        self._show_login(event, name)
        if event.kind == 'provider_completed' and self.mode == 'dry-run':
            self._show_found(event)
        if event.kind == 'warning':
            self._warnings += 1
        if event.kind == 'captured' and event.detail:
            self.captured_path = Path(event.detail)
        line = render.describe(event)
        if line:
            self.append_log(f'{name}: {line}' if event.provider else line)
        self._maybe_flush_ui(event.kind)

    def _show_found(self, event: ProgressEvent) -> None:
        """What a preview found for one source, without waiting for the rest of the
        run: that can take minutes when another source waits for a login."""
        own = [e for e in self.events if e.provider == event.provider]
        if event.message == 'exit 0' and not any(e.kind == 'stopped' for e in own):
            self.pending[event.provider] = pending_counts(own).get(event.provider, 0)
            self.window.sync_view.apply_pending(self.pending, [event.provider])

    def _show_login(self, event: ProgressEvent, name: str) -> None:
        if event.kind == 'login_needed' and not login_comes_later(event):
            key = event.provider or ''
            self._login_providers[key] = f'{name}: {event.message}' if name else event.message
        elif event.kind == 'run_completed':
            self._login_providers.clear()
        elif event.kind in ('logged_in', 'provider_completed', 'error', 'stopped'):
            if event.provider:
                self._login_providers.pop(event.provider, None)
            else:
                self._login_providers.clear()
        else:
            return
        self.login_banner.visible = bool(self._login_providers)
        if self._login_providers:
            self.login_text.value = next(iter(self._login_providers.values()))

    def _apply_overall_progress(self) -> None:
        total = max(1, self._provider_count)
        overall = min(1.0, sum(self._provider_progress.values()) / total)
        if overall > self._max_progress:
            self._max_progress = overall
        self.progress.value = self._max_progress

    def _reset_progress(self, total: int) -> None:
        self._provider_count = max(1, total)
        self._provider_index = 0
        self._provider_progress.clear()
        self._provider_done.clear()
        self._login_providers.clear()
        self._max_progress = 0.0
        self.progress.value = 0

    def _show_progress(self, event: ProgressEvent) -> None:
        kind = event.kind
        if kind == 'run_started':
            self._reset_progress(event.total)
        elif kind == 'provider_started':
            self._provider_index = event.current
            if event.total and not self._provider_progress:
                self._provider_count = max(1, event.total)
            self._provider_progress.setdefault(event.provider, 0.0)
        elif kind in CHAT_PROGRESS and event.total:
            key = event.provider or str(self._provider_index)
            if kind != 'chat_started':
                done = min(event.total, self._provider_done.get(key, 0) + 1)
                self._provider_done[key] = done
                self._provider_progress[key] = max(
                    self._provider_progress.get(key, 0.0), done / event.total)
            self._apply_overall_progress()
        elif kind == 'provider_completed':
            key = event.provider or str(event.current)
            self._provider_progress[key] = 1.0
            self._apply_overall_progress()
        elif kind == 'run_completed':
            self._max_progress = 1.0
            self.progress.value = 1
        elif kind == 'notice' and self.downloading:
            share = percent(event.message)
            if share is not None:
                self.progress.value = share
            if self.window._onboarding_active:
                self.window.onboarding.update_download_progress(
                    float(self.progress.value or 0), f'Downloading Chromium: {event.message}',
                    visible=True,
                )

    def _show_status_line(self, event: ProgressEvent, name: str) -> None:
        kind = event.kind
        if kind == 'run_started':
            self._active_status.clear()
            label = ACTIONS.get(event.message, event.message)
            self.current.value = f'Starting {label.lower()}…'
            return
        if kind == 'notice' and self.downloading:
            self.current.value = f'Downloading Chromium: {event.message}'
            return
        if kind == 'provider_started':
            line = f'{name}: connecting…'
        elif kind in ('login_needed', 'listing', 'listed', 'captured', 'stopped'):
            line = f'{name}: {event.message}'
        elif kind in CHAT_PROGRESS and event.title:
            clean = ' '.join(event.title.splitlines()).strip()
            line = f'{name}: {clean}'
        elif kind == 'provider_completed':
            self._active_status.pop(event.provider, None)
            if self._active_status:
                self.current.value = next(iter(self._active_status.values()))
            return
        else:
            return
        if event.provider:
            self._active_status[event.provider] = line
        self.current.value = line

    def merge_live_results(self, fresh: list[doctor.Check]) -> list[doctor.Check]:
        by_area = {check.area: check for check in self.live_results}
        for check in fresh:
            by_area[check.area] = check
        ordered = [by_area.pop(name) for name in DISPLAY_ORDER if name in by_area]
        ordered.extend(by_area.values())
        return ordered

    def changes_text(self) -> str:
        parts = [f'{DISPLAY_NAMES.get(e.provider, e.provider)}: {e.message}'
                 for e in self.events if e.kind in ('moved', 'replaced') and e.total]
        return ''.join(f' · {part}' for part in parts)

    @staticmethod
    def _result_state(exit_code: int, stopped: bool) -> str:
        if exit_code != 0:
            return 'completed with errors'
        return 'stopped' if stopped else 'completed successfully'

    @staticmethod
    def _warning_suffix(count: int) -> str:
        if not count:
            return ''
        plural = 's' if count != 1 else ''
        return f' · {count} warning{plural} (open log for details)'

    def show_result(self, result: RunSummary, mode: str, *, silent_startup: bool = False) -> None:
        labels = ', '.join(f'{DISPLAY_NAMES[name]}: {"ok" if code == 0 else "failed"}'
                           for name, code in result.codes)
        if mode == 'check':
            self.live_results = self.merge_live_results(doctor.checks_from_events(self.events))
        stopped = self.stopping or any(e.kind == 'stopped' for e in self.events)
        state = self._result_state(result.exit_code, stopped)
        action = ACTIONS.get(mode, mode)
        capture_suffix = (f' · {self.captured_path}'
                          if mode == 'capture' and self.captured_path is not None else '')
        summary = (f'{action} {state} · {labels}{self.changes_text()}'
                   f'{capture_suffix}{self._warning_suffix(self._warnings)}')
        self.set_summary(summary)
        if not silent_startup:
            self.current.value = (f'{action} finished' if result.exit_code == 0 and not stopped
                                  else f'{action} {state}')
        if mode in ('update', 'rebuild'):
            autostart.notify_desktop('Reclaim My Chats', summary)

    def _open_review(self, providers: list[str], *, title: str, brake_only: bool,
                     failed_providers: list[str] | None = None,
                     stopped: bool = False) -> None:
        failed = list(failed_providers or ())
        planned, warnings = review_items([e for e in self.events if e.provider in providers])
        if brake_only and not warnings:
            return
        if not planned:
            if not brake_only and not failed and not stopped:
                self.current.value = 'Synced — no new or changed chats'
                self.window.page.update()
            return
        failed_note = ''
        if failed:
            names = names_text([DISPLAY_NAMES.get(p, p) for p in failed])
            failed_note = (f'Could not preview {names} (check source status or log for details). '
                           'Apply updates only the checked sources above.')
        self._review_dialog(planned, warnings, title=title, brake_only=brake_only,
                            failed_note=failed_note)

    def _build_review_rows(self, planned: list[tuple[ProgressEvent, str]],
                           on_change: Any) -> tuple[list[tuple[ProgressEvent, Any]], list[Any]]:
        assert ft is not None
        checks: list[tuple[ProgressEvent, Any]] = []
        rows: list[Any] = []
        for i, (ev, action) in enumerate(planned):
            cb = ft.Checkbox(value=True, on_change=on_change, key=f'plan-chat-{i}')
            checks.append((ev, cb))
            pill, _ = status_pill(action)
            rows.append(ft.Row([
                cb,
                brand_badge(ev.provider, size=24),
                ft.Column([
                    ft.Text(' '.join(ev.title.splitlines()).strip() or '(untitled)',
                            size=13, weight=ft.FontWeight.W_500),
                    ft.Text(DISPLAY_NAMES.get(ev.provider, ev.provider), size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT),
                ], spacing=1, expand=True),
                pill,
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=8))
        return checks, rows

    @staticmethod
    def _build_review_banners(warnings: list[str], failed_note: str) -> list[Any]:
        assert ft is not None
        banners: list[Any] = [
            ft.Container(
                content=ft.Text(msg, color=ft.Colors.ON_ERROR_CONTAINER,
                                weight=ft.FontWeight.W_600,
                                key=f'review-brake-{i}'),
                bgcolor=ft.Colors.ERROR_CONTAINER, padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(8),
            )
            for i, msg in enumerate(warnings)
        ]
        if failed_note:
            banners.append(ft.Container(
                content=ft.Text(failed_note, color=ft.Colors.ON_TERTIARY_CONTAINER,
                                weight=ft.FontWeight.W_500,
                                key='review-failed-providers'),
                bgcolor=ft.Colors.TERTIARY_CONTAINER, padding=ft.Padding.all(10),
                border_radius=ft.BorderRadius.all(8),
            ))
        return banners

    async def _run_review_items(self, items: list[tuple[ProgressEvent, Any]]) -> None:
        by_provider: dict[str, list[str]] = {}
        for ev, _ in items:
            cid = ev.detail or ev.title
            if cid:
                by_provider.setdefault(ev.provider, []).append(cid)
        if not by_provider:
            return
        chosen_providers = list(by_provider)
        if len(chosen_providers) == 1:
            await self.run(chosen_providers, 'update',
                           only_ids=by_provider[chosen_providers[0]])
        else:
            await self.run(chosen_providers, 'update',
                           only_ids_by_provider=by_provider)

    def _review_dialog(self, planned: list[tuple[ProgressEvent, str]],
                       warnings: list[str], *, title: str, brake_only: bool,
                       failed_note: str = '') -> None:
        assert ft is not None
        page = self.window.page
        checks: list[tuple[ProgressEvent, Any]] = []
        apply_selected_btn = ft.Button(f'Apply selected ({len(planned)})',
                                       key='review-apply-selected')

        def sync_counts(_=None) -> None:
            count = sum(1 for _, cb in checks if cb.value)
            apply_selected_btn.content = f'Apply selected ({count})'
            apply_selected_btn.disabled = count == 0
            select_all.value = count == len(checks)
            page.update()

        def toggle_all(e) -> None:
            val = bool(e.control.value)
            for _, cb in checks:
                cb.value = val
            sync_counts()

        select_all = ft.Checkbox(label=f'Select all ({len(planned)})', value=True,
                                 on_change=toggle_all, key='review-select-all')
        checks, rows = self._build_review_rows(planned, sync_counts)

        async def apply_selected(_=None) -> None:
            chosen = [(ev, cb) for ev, cb in checks if cb.value]
            if not chosen:
                return
            page.pop_dialog()
            await self._run_review_items(chosen)

        async def apply_all(_=None) -> None:
            if not checks:
                return
            page.pop_dialog()
            await self._run_review_items(checks)

        apply_selected_btn.on_click = apply_selected
        controls = [*self._build_review_banners(warnings, failed_note), select_all, *rows]
        cancel_label = 'Keep in place' if brake_only else 'Close'
        page.show_dialog(ft.AlertDialog(
            modal=True,
            key='review-plan-dialog',
            title=ft.Text(title),
            content=ft.SelectionArea(content=ft.Container(
                width=580,
                content=ft.Column(controls, spacing=8, scroll=ft.ScrollMode.AUTO, height=360,
                                  key='review-items'),
            )),
            actions=[
                ft.OutlinedButton(cancel_label, on_click=lambda _: page.pop_dialog(),
                                  key='review-skip'),
                apply_selected_btn,
                ft.FilledButton('Apply all', on_click=apply_all, key='review-apply-all'),
            ],
        ))

    def confirm_rebuild(self, providers: list[str] | None = None) -> None:
        assert ft is not None
        page = self.window.page
        targets = providers if providers is not None else list(self.window.enabled)
        if not targets:
            self.window.error('Turn on at least one source first.')
            return
        names = names_text([DISPLAY_NAMES[p] for p in targets])

        async def confirm(_=None) -> None:
            page.pop_dialog()
            await self.run(targets, 'rebuild')

        page.show_dialog(ft.AlertDialog(
            modal=True,
            title=ft.Text('Re-download all chats?'),
            content=ft.SelectionArea(content=ft.Text(
                f'This downloads every conversation from {names} again and updates '
                'your saved copies in the database.'
            )),
            actions=[
                ft.OutlinedButton('Cancel', on_click=lambda _: page.pop_dialog(),
                                  key='cancel-rebuild'),
                ft.FilledButton('Re-download', on_click=confirm, key='confirm-rebuild'),
            ],
        ))

    async def download_chromium(self) -> None:
        window = self.window
        if self.running or window.controller.busy:
            window.error('Another operation is already running.')
            return
        self.downloading = True
        self.set_running(True)
        self._clear()
        self.mode = 'download-chromium'
        self.progress.value = 0
        self.current.value = 'Downloading Chromium…'
        if window._onboarding_active:
            window.onboarding.update_download_progress(0, 'Downloading Chromium…', visible=True)
        window.page.update()
        try:
            path = await self.stream(window.controller.install_browser)
        except Exception as exc:
            self.current.value = 'Chromium download failed'
            self.set_summary(str(exc))
            self.append_log(f'Chromium download failed: {exc}')
            window.error(str(exc))
        else:
            self.current.value = 'Chromium is ready' if path else 'Chromium download stopped'
            self.set_summary(f'Chromium is ready: {path}' if path
                             else 'The Chromium download was stopped.')
        finally:
            self.downloading = False
            if window._onboarding_active:
                window.onboarding.update_download_progress(
                    0, str(self.current.value or ''), visible=False,
                )
            self.set_running(False)
            window.refresh_browser_banner()
            window.settings_view.refresh_browser_status()
            window.onboarding.refresh_browser_status()
            window.page.update()
