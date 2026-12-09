"""Help & Diagnostics view: health checks, connection tests, logs, and bug capture."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from ..core import doctor
from ..core.service import ALL_PROVIDERS, uses_browser
from .text import CLOUD_PROVIDERS, DISPLAY_NAMES
from .theme import card, ft, status_pill

if TYPE_CHECKING:
    from .window import ReclaimWindow


class DiagnosticsView:
    """Troubleshooting workspace tucked cleanly at the bottom of the sidebar."""

    def __init__(self, window: ReclaimWindow):
        assert ft is not None
        self.window = window
        self._checks: list[doctor.Check] = []
        capturable = [name for name in CLOUD_PROVIDERS if name in ALL_PROVIDERS]
        default_cap = next((n for n in window.enabled if n in capturable), capturable[0])

        self.test_btn = ft.FilledButton(
            'Test active connections', icon=ft.Icons.PLAY_ARROW,
            on_click=self._run_live_test, key='diagnostics-live',
        )
        self.copy_btn = ft.OutlinedButton(
            'Copy report', icon=ft.Icons.CONTENT_COPY,
            on_click=self._copy_report, key='diagnostics-copy',
        )
        self.logs_btn = ft.OutlinedButton(
            'Open logs', icon=ft.Icons.FOLDER_OPEN,
            on_click=window.open_logs, key='diagnostics-open-logs',
        )
        self.health_rows = ft.Column([], spacing=8, key='diagnostics-health-rows')
        self.live_rows = ft.Column(
            [ft.Text('Run a connection test to verify logins and chat counts without saving.',
                     size=12, color=ft.Colors.ON_SURFACE_VARIANT)],
            spacing=8, key='diagnostics-live-rows',
        )

        self.capture_provider = ft.Dropdown(
            label='Source', value=default_cap, width=190,
            options=[ft.DropdownOption(key=n, text=DISPLAY_NAMES[n])
                     for n in CLOUD_PROVIDERS if uses_browser(n)],
            key='capture-provider',
        )
        self.capture_url = ft.TextField(label='Chat URL', value='', expand=True,
                                        key='capture-url')
        self.capture_btn = ft.FilledButton(
            'Capture', icon=ft.Icons.BUG_REPORT,
            on_click=self._capture_chat, key='diagnostics-capture',
        )
        self.capture_result = ft.Row([], visible=False, key='capture-result-row')
        self.root = self._build_layout()

    def _build_layout(self) -> Any:
        assert ft is not None
        header = ft.Row([
            ft.Column([
                ft.Text('Help & Diagnostics', size=24, weight=ft.FontWeight.BOLD),
                ft.Text('Verify setup health, test provider logins, and gather bug reports',
                        size=13, color=ft.Colors.ON_SURFACE_VARIANT),
            ], spacing=2, expand=True),
            ft.Row([self.logs_btn, self.copy_btn, self.test_btn], spacing=8, tight=True),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER)

        health_card = card(ft.Column([
            ft.Text('System health', size=15, weight=ft.FontWeight.W_600),
            self.health_rows,
        ], spacing=10), key='diagnostics-health-card')

        live_card = card(ft.Column([
            ft.Text('Connection test results', size=15, weight=ft.FontWeight.W_600),
            self.live_rows,
        ], spacing=10), key='diagnostics-live-card')

        capture_card = card(ft.ExpansionTile(
            title=ft.Text('Advanced: Capture sanitized chat for a bug report', size=14,
                          weight=ft.FontWeight.W_600),
            subtitle=ft.Text(
                'Records API responses with chat text replaced. Review the file before sharing.',
                size=12,
            ),
            controls=[
                ft.Container(
                    padding=ft.Padding.only(top=10, bottom=4),
                    content=ft.Column([
                        ft.Row([self.capture_provider, self.capture_url, self.capture_btn],
                               spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        self.capture_result,
                    ], spacing=10),
                ),
            ],
            key='diagnostics-capture-tile',
        ), padding=8, key='diagnostics-capture-card')

        body = ft.Column([health_card, live_card, capture_card],
                         spacing=14, scroll=ft.ScrollMode.AUTO, expand=True,
                         horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        return ft.Column([header, body], spacing=14, expand=True,
                         horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                         key='view-diagnostics')

    def _check_row(self, check: doctor.Check) -> Any:
        assert ft is not None
        badge_map = {
            doctor.OK: 'Synced',
            doctor.WARNING: 'Needs login',
            doctor.PROBLEM: 'Error',
            doctor.INFO: 'Never synced',
        }
        label_map = {
            doctor.OK: 'OK',
            doctor.WARNING: 'Warning',
            doctor.PROBLEM: 'Problem',
            doctor.INFO: 'Info',
        }
        pill_box, pill_text = status_pill(badge_map.get(check.status, 'Never synced'))
        pill_text.value = label_map.get(check.status, check.status.upper())
        area = DISPLAY_NAMES.get(check.area, check.area)
        lines: list[Any] = [
            ft.Text(f'{area}: {check.detail}', size=13, selectable=True),
        ]
        if check.advice:
            lines.append(ft.Text(check.advice, size=12, italic=True,
                                 color=ft.Colors.ON_SURFACE_VARIANT, selectable=True))
        return ft.Row([
            ft.Container(content=pill_box, width=78, alignment=ft.Alignment(-1, 0)),
            ft.Column(lines, spacing=2, expand=True),
        ], vertical_alignment=ft.CrossAxisAlignment.START, spacing=10)

    def set_busy(self, busy: bool) -> None:
        self.test_btn.disabled = busy or not self.window.enabled
        self.capture_btn.disabled = busy

    async def refresh(self) -> None:
        assert ft is not None
        window, runs = self.window, self.window.runs
        try:
            self._checks = await asyncio.to_thread(doctor.run_checks, window.root)
        except Exception as exc:
            window.error(f'Could not run diagnostics: {exc}')
            return
        self.health_rows.controls = [self._check_row(c) for c in self._checks]
        if runs.live_results:
            self.live_rows.controls = [self._check_row(c) for c in runs.live_results]
        else:
            self.live_rows.controls = [
                ft.Text('Run a connection test to verify logins and chat counts without saving.',
                        size=12, color=ft.Colors.ON_SURFACE_VARIANT)
            ]
        if runs.captured_path is not None:
            folder = runs.captured_path.parent
            self.capture_result.controls = [
                ft.Text(f'Saved capture: {runs.captured_path}', size=12,
                        selectable=True, expand=True, key='capture-saved'),
                ft.OutlinedButton('Open folder', icon=ft.Icons.FOLDER_OPEN,
                                  on_click=lambda _: window.open(folder),
                                  key='capture-open-folder'),
            ]
            self.capture_result.visible = True
        else:
            self.capture_result.visible = False
        self.set_busy(runs.running or window.blocked)
        window.page.update()

    async def _run_live_test(self, _=None) -> None:
        await self.window.runs.run(list(self.window.enabled), 'check')

    async def _copy_report(self, _=None) -> None:
        assert ft is not None
        if not self._checks:
            await self.refresh()
        try:
            await ft.Clipboard().set(doctor.report(self._checks, self.window.runs.live_results))
        except Exception as exc:
            self.window.error(f'Could not copy report: {exc}')
            return
        self.window.runs.set_summary(
            'Diagnostics report copied. Contains folder paths, never chat content.'
        )
        self.window.page.update()

    async def _capture_chat(self, _=None) -> None:
        provider = self.capture_provider.value or ''
        url = (self.capture_url.value or '').strip()
        if not provider or not url:
            self.window.error('Choose a source and enter a chat URL.')
            return
        await self.window.runs.run([provider], 'capture', url=url)
