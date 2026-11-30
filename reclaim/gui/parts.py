"""Building blocks of the window: Flet itself, a banner's row, the grid of
provider checkboxes in Settings and Setup, the main view's provider table,
and opening a folder in the system's file manager."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import flet as ft
else:
    try:
        import flet as ft
    except ImportError:  # The CLI intentionally has no GUI dependency.
        ft = None

from ..core import status
from ..core.events import ProgressEvent
from ..core.service import ALL_PROVIDERS, uses_browser
from .text import DISPLAY_NAMES, disabled_text, status_details, status_text


def open_directory(path: Path) -> None:
    if not path.is_dir():
        raise FileNotFoundError(f'Database folder does not exist yet: {path}')
    if os.name == 'nt':
        os.startfile(str(path))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', str(path)])
    else:
        subprocess.Popen(['xdg-open', str(path)])


def banner_row(text, buttons: list) -> ft.Row:
    """A banner's text, filling the width and wrapping its lines, then its
    buttons. (An expanding text cannot sit in a wrapping row: Flutter cannot
    lay that out and draws an error box instead.)"""
    return ft.Row([text, ft.Row(buttons, tight=True)],
                  vertical_alignment=ft.CrossAxisAlignment.CENTER)


def provider_grid(checks: Iterable[ft.Checkbox]) -> ft.Row:
    """Provider checkboxes in rows of three or so, instead of one per line.
    Each checkbox gets the width itself: wrapped in a sized container, a tap
    on its centre reached the container instead (the device test showed it)."""
    controls: list[ft.Control] = []
    for check in checks:
        check.width = 190
        controls.append(check)
    return ft.Row(controls, wrap=True, spacing=0, run_spacing=0)


# A row's status line that a refresh keeps, because it says what just happened.
KEPT_STATUS = ('Live check:', 'Capture:', 'Needs login:', 'Error:')


class ProviderTable:
    """One row per provider: a checkbox to select it, a chip with its state,
    a status line (the details in its tooltip), and Log in (Check for one that
    reads files on this computer) and Review buttons. `action(name, mode)`
    gives a button's handler; `on_select` is called when a checkbox changes."""

    def __init__(self, enabled: list[str], on_select: Callable[[Any], None],
                 action: Callable[[str, str], Callable[[Any], Any]]):
        self.checks: dict[str, ft.Checkbox] = {}
        self.status: dict[str, ft.Text] = {}
        self.chips: dict[str, ft.Text] = {}
        self.login_buttons: dict[str, ft.TextButton] = {}
        self.review_buttons: dict[str, ft.TextButton] = {}
        rows = []
        for name in ALL_PROVIDERS:
            on = name in enabled
            check = ft.Checkbox(label=DISPLAY_NAMES[name], value=on, disabled=not on,
                                on_change=on_select, key=f'provider-{name}')
            chip = ft.Text('Ready' if on else 'Disabled', size=12,
                           weight=ft.FontWeight.BOLD, key=f'provider-chip-{name}')
            chip_box = ft.Container(content=chip, bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
                                    padding=6, border_radius=12)
            text = ft.Text('Loading' if on else disabled_text(name),
                           key=f'provider-status-{name}', expand=True)
            # A provider that reads files on this computer has no login: its live check lists them.
            login = ft.TextButton('Log in' if uses_browser(name) else 'Check',
                                  on_click=action(name, 'check'),
                                  key=f'provider-login-{name}', disabled=not on)
            review = ft.TextButton('Review', on_click=action(name, 'dry-run'),
                                   key=f'provider-review-{name}', disabled=not on)
            self.checks[name], self.status[name], self.chips[name] = check, text, chip
            self.login_buttons[name], self.review_buttons[name] = login, review
            rows.append(ft.Row([check, chip_box, text, login, review],
                               alignment=ft.MainAxisAlignment.SPACE_BETWEEN))
        # One block, without the page's spacing between rows: nine rows and the
        # run buttons below them fit the device test's surface.
        self.column = ft.Column(rows, spacing=0, key='provider-rows')

    def selected(self, enabled: list[str]) -> list[str]:
        return [name for name in ALL_PROVIDERS if name in enabled and self.checks[name].value]

    def set_enabled(self, enabled: list[str]) -> None:
        """Rows on and ticked for the enabled providers, off for the others."""
        for name in ALL_PROVIDERS:
            on = name in enabled
            self.checks[name].disabled = not on
            self.checks[name].value = on
            if not on:
                self.set_chip(name, 'Disabled')

    def set_busy(self, busy: bool, enabled: list[str]) -> None:
        for name in ALL_PROVIDERS:
            off = busy or name not in enabled
            self.login_buttons[name].disabled = off
            self.review_buttons[name].disabled = off

    def refresh(self, infos: list[status.ProviderStatus], enabled: list[str],
                keep: tuple[str, ...] = ()) -> None:
        """Each row from the database's status, except a status line that
        starts with one of `keep`."""
        for info in infos:
            current = str(self.status[info.provider].value or '')
            if keep and current.startswith(keep):
                continue
            if info.provider in enabled:
                self.status[info.provider].value = status_text(info)
                self.status[info.provider].tooltip = status_details(info)
                self.set_chip(info.provider, 'Error' if info.last_error else 'Ready')
            else:
                self.status[info.provider].value = disabled_text(info.provider)
                self.set_chip(info.provider, 'Disabled')

    def set_chip(self, provider: str, state: str) -> None:
        chip = self.chips.get(provider)
        if chip is not None:
            chip.value = state

    def set_status(self, provider: str, text: str) -> None:
        control = self.status.get(provider)
        if control is not None:
            control.value = text

    def show_event(self, event: ProgressEvent) -> None:
        """A run's event in its provider's row: the status line and the chip."""
        row = self._row_status(event)
        if row is not None:
            self.set_status(event.provider, row)
        self.chip_for_event(event)

    def chip_for_event(self, event: ProgressEvent) -> None:
        # A provider reading files on this computer was checked, not logged in to.
        checked = 'Logged in' if event.provider not in ALL_PROVIDERS or uses_browser(
            event.provider) else 'Checked'
        label = {'provider_started': 'Running', 'logged_in': 'Running',
                 'login_needed': 'Needs login', 'error': 'Error',
                 'checked': checked, 'stopped': 'Stopped'}.get(event.kind)
        if label is not None:
            self.set_chip(event.provider, label)
        elif event.kind == 'provider_completed' and event.message == 'exit 0':
            chip = self.chips.get(event.provider)
            if chip is not None and chip.value not in ('Logged in', 'Checked', 'Stopped'):
                self.set_chip(event.provider, 'Ready')

    def _completed_row_status(self, event: ProgressEvent) -> str | None:
        row = self.status.get(event.provider)
        current = str(row.value) if row is not None else ''
        if event.message == 'exit 0':
            return None if current.startswith(('Live check:', 'Capture:', 'Stopped')) else 'Completed'
        if current.startswith(('Error:', 'Needs login:')):
            return None  # keep the error or login prompt, which says more than the exit code
        return f'Failed ({event.message})'

    def _row_status(self, event: ProgressEvent) -> str | None:
        """The new text of the provider's row, or None to leave it."""
        kind = event.kind
        if kind in ('provider_started', 'logged_in'):
            return 'Running'
        if kind == 'login_needed':
            if 'requires a login' in event.message:
                return f'Needs login: {event.message}'
            return 'Waiting for login in the browser window'
        prefixes = {'error': 'Error', 'checked': 'Live check', 'captured': 'Capture'}
        if kind in prefixes:
            return f'{prefixes[kind]}: {event.message}'
        if kind == 'stopped':
            return event.message or 'Stopped'
        return self._completed_row_status(event) if kind == 'provider_completed' else None
