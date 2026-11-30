"""The Diagnostics dialog: the same checks as `reclaim doctor [--live]`, a
copy for an issue report, and capturing one chat's responses."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ..core import doctor
from ..core.service import ALL_PROVIDERS, uses_browser
from .parts import ft
from .text import DISPLAY_NAMES

if TYPE_CHECKING:
    from .window import ReclaimWindow


class Diagnostics:
    def __init__(self, window: ReclaimWindow):
        self.window = window
        capturable = [name for name in ALL_PROVIDERS if uses_browser(name)]
        self._capture_provider = next((name for name in window.enabled if name in capturable),
                                      capturable[0])
        self._capture_url = ''

    async def show(self) -> None:
        window, runs = self.window, self.window.runs
        try:
            checks = await asyncio.to_thread(doctor.run_checks, window.root)
        except Exception as exc:
            window.error(f'Could not run the diagnostics: {exc}')
            return
        colors = {doctor.OK: ft.Colors.PRIMARY, doctor.PROBLEM: ft.Colors.ERROR,
                  doctor.WARNING: ft.Colors.TERTIARY, doctor.INFO: ft.Colors.ON_SURFACE_VARIANT}
        rows: list[ft.Control] = []
        for check in [*checks, *runs.live_results]:
            area = DISPLAY_NAMES.get(check.area, check.area)
            lines: list[ft.Control] = [ft.Text(f'{area}: {check.detail}', selectable=True)]
            if check.advice:
                lines.append(ft.Text(check.advice, italic=True, selectable=True))
            rows.append(ft.Row([
                ft.Text(check.status.upper(), width=78, weight=ft.FontWeight.BOLD,
                        color=colors[check.status]),
                ft.Column(lines, spacing=2, expand=True)],
                vertical_alignment=ft.CrossAxisAlignment.START))

        async def live(_=None) -> None:
            window.page.pop_dialog()
            await runs.run(list(window.enabled), 'check')
            if runs.live_results:
                await self.show()

        async def copy(_=None) -> None:
            try:
                await ft.Clipboard().set(doctor.report(checks, runs.live_results))
            except Exception as exc:
                window.error(f'Could not copy to the clipboard: {exc}')
                return
            runs.summary.value = 'Diagnostics copied. They contain folder paths but no chats.'
            window.page.update()

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            title='Diagnostics',
            content=ft.Container(width=660, content=ft.Column(
                [ft.Text('Run live check logs in to each enabled provider and lists its '
                         'chats; it saves nothing.'), *rows, *self._capture_controls()],
                spacing=10, scroll=ft.ScrollMode.AUTO, height=440)),
            actions=[ft.Button('Run live check', on_click=live, key='diagnostics-live',
                               disabled=runs.running or window.blocked or not window.enabled),
                     ft.Button('Copy diagnostics', on_click=copy, key='diagnostics-copy'),
                     ft.Button('Open log folder', on_click=window.open_logs,
                               key='diagnostics-open-logs'),
                     ft.FilledButton('Close', on_click=lambda _: window.page.pop_dialog(),
                                     key='diagnostics-close')]))

    def _capture_controls(self) -> list[ft.Control]:
        """The 'Capture a chat' section."""
        window, runs = self.window, self.window.runs
        provider_field = ft.Dropdown(
            label='Provider', value=self._capture_provider, width=210,
            options=[ft.DropdownOption(key=name, text=DISPLAY_NAMES[name])
                     for name in ALL_PROVIDERS if uses_browser(name)],
            key='capture-provider')
        url_field = ft.TextField(label='Chat URL', value=self._capture_url,
                                 expand=True, key='capture-url')

        async def capture_chat(_=None) -> None:
            provider = provider_field.value or ''
            url = (url_field.value or '').strip()
            self._capture_provider = provider
            self._capture_url = url
            if not provider or not url:
                window.error('Choose a provider and enter a chat URL.')
                return
            window.page.pop_dialog()
            await runs.run([provider], 'capture', url=url)
            if runs.captured_path is not None:
                await self.show()

        controls: list[ft.Control] = [
            ft.Divider(),
            ft.Text('Capture a chat', weight=ft.FontWeight.BOLD),
            ft.Text('Record one chat’s provider responses with the chat’s text replaced, '
                    'to attach to a bug report. Open the file and check it before sharing.'),
            ft.Row([provider_field, url_field,
                    ft.Button('Capture', on_click=capture_chat, key='diagnostics-capture',
                              disabled=runs.running or window.blocked)]),
        ]
        if runs.captured_path is not None:
            folder = runs.captured_path.parent
            controls.append(ft.Row([
                ft.Text(f'Saved capture: {runs.captured_path}',
                        selectable=True, expand=True, key='capture-saved'),
                ft.Button('Open folder', on_click=lambda _: window.open(folder),
                          key='capture-open-folder'),
            ]))
        return controls
