"""First-run onboarding view: guided setup shown only before first configuration."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import browser, chromium, config, database, discover, logs
from ..core.service import present, uses_browser
from .text import CLOUD_PROVIDERS, DISPLAY_NAMES, DISPLAY_ORDER, LOCAL_PROVIDERS, browser_status_text
from .theme import brand_badge, card, ft

if TYPE_CHECKING:
    from .window import ReclaimWindow


class OnboardingView:
    """Clean centered welcome screen shown only on a fresh, unconfigured installation."""

    def __init__(self, window: ReclaimWindow):
        assert ft is not None
        self.window = window
        self._chosen_discovery: tuple[Path, str, str | None] | None = None

        self.found_column = ft.Column([], spacing=6, visible=False, key='setup-found-list')
        self.archive_field = ft.TextField(
            label='Database folder',
            value=str(config.default_archive(window.root)),
            expand=True, key='setup-archive',
        )
        self.browse_btn = ft.OutlinedButton(
            'Browse', icon=ft.Icons.FOLDER_OPEN,
            on_click=self._pick_archive, key='setup-browse-archive',
        )
        self.browser_status = ft.Text(browser_status_text(window.root), size=13,
                                      selectable=True, expand=True, key='setup-chrome-status')
        self.download_chromium_btn = ft.OutlinedButton(
            f'Download Chromium ({chromium.SIZE})', icon=ft.Icons.DOWNLOAD,
            on_click=self._download_chromium, visible=False, key='setup-download-chromium',
        )
        self.download_progress = ft.ProgressBar(value=0, visible=False,
                                                key='setup-download-progress')
        self.download_note = ft.Text('', size=12, color=ft.Colors.ON_SURFACE_VARIANT,
                                     visible=False, selectable=True, key='setup-download-note')
        self.provider_switches: dict[str, Any] = {
            name: ft.Switch(
                label=DISPLAY_NAMES[name],
                value=(uses_browser(name) or present(name)),
                scale=0.85,
                key=f'setup-{name}',
            )
            for name in DISPLAY_ORDER
        }
        self.finish_btn = ft.OutlinedButton(
            'Finish setup', on_click=self._finish(sync_now=False), key='setup-save',
        )
        self.finish_sync_btn = ft.FilledButton(
            'Finish & sync now', icon=ft.Icons.SYNC,
            on_click=self._finish(sync_now=True), key='setup-save-sync',
        )
        self.root = self._build_layout()

    def _source_tile(self, name: str) -> Any:
        assert ft is not None
        return ft.Container(
            content=ft.Row([
                brand_badge(name, size=22),
                self.provider_switches[name],
            ], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            width=215,
        )

    def _build_layout(self) -> Any:
        assert ft is not None
        hero = ft.Column([
            ft.Row([
                brand_badge('reclaim', size=42, key='onboarding-app-icon'),
                ft.Column([
                    ft.Text('Welcome to Reclaim My Chats', size=24, weight=ft.FontWeight.BOLD),
                    ft.Text('Choose where to keep your local chat database and which sources '
                            'to sync.', size=13, color=ft.Colors.ON_SURFACE_VARIANT),
                ], spacing=2, expand=True),
            ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=4)

        storage_card = card(ft.Column([
            ft.Text('1. Database location', size=15, weight=ft.FontWeight.W_600),
            self.found_column,
            ft.Row([self.archive_field, self.browse_btn], spacing=8),
        ], spacing=10))

        browser_card = card(ft.Column([
            ft.Text('2. Browser for cloud services', size=15, weight=ft.FontWeight.W_600),
            ft.Row([self.browser_status, self.download_chromium_btn], spacing=10,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER),
            self.download_progress,
            self.download_note,
        ], spacing=8))

        sources_card = card(ft.Column([
            ft.Text('3. Sources to include', size=15, weight=ft.FontWeight.W_600),
            ft.Text('Cloud services', size=12, weight=ft.FontWeight.W_600,
                    color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Row([self._source_tile(n) for n in CLOUD_PROVIDERS],
                   wrap=True, spacing=4, run_spacing=2),
            ft.Text('Local coding agents', size=12, weight=ft.FontWeight.W_600,
                    color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Row([self._source_tile(n) for n in LOCAL_PROVIDERS],
                   wrap=True, spacing=4, run_spacing=2),
        ], spacing=8))

        actions = ft.Row(
            [self.finish_btn, self.finish_sync_btn],
            alignment=ft.MainAxisAlignment.END, spacing=10,
        )
        cards_scroll = ft.Column(
            [storage_card, browser_card, sources_card],
            spacing=12, scroll=ft.ScrollMode.AUTO, expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        inner = ft.Container(
            width=720,
            expand=True,
            content=ft.Column(
                [hero, cards_scroll, actions],
                spacing=14, expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )
        return ft.Container(
            expand=True,
            padding=ft.Padding.all(24),
            alignment=ft.Alignment(0, 0),
            content=inner,
            visible=False,
            key='view-onboarding',
        )

    def set_busy(self, running: bool) -> None:
        self.download_chromium_btn.disabled = running
        self.finish_btn.disabled = running
        self.finish_sync_btn.disabled = running
        self.browse_btn.disabled = running

    def update_download_progress(self, progress: float, note: str, *, visible: bool) -> None:
        self.download_progress.value = progress
        self.download_progress.visible = visible
        self.download_note.value = note
        self.download_note.visible = visible and bool(note)

    def refresh_browser_status(self) -> None:
        self.browser_status.value = browser_status_text(self.window.root)
        try:
            avail = browser.available(self.window.root)
        except config.SettingsError:
            avail = None
        self.download_chromium_btn.visible = avail is None

    async def prepare(self) -> None:
        """Scan for existing databases on this computer to offer one-click reuse."""
        assert ft is not None
        window = self.window
        self._chosen_discovery = None
        self.archive_field.value = str(window.database_path() or config.default_archive(window.root))
        self.refresh_browser_status()
        for name, sw in self.provider_switches.items():
            sw.value = uses_browser(name) or present(name)
        try:
            found = await asyncio.to_thread(discover.find, window.root)
        except Exception as exc:
            with contextlib.suppress(OSError):
                logs.get_logger(window.root).warning('Searching for databases failed: %s', exc)
            found = []
        if not found:
            self.found_column.visible = False
            self.found_column.controls = []
            return
        rows: list[Any] = [
            ft.Text('Existing database found on this computer:', size=12,
                    weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY),
        ]
        for i, item in enumerate(found[:3]):
            def use(entry: discover.Found):
                def handler(_=None) -> None:
                    self.archive_field.value = str(entry.database)
                    profile = str(entry.profile) if entry.profile else ''
                    self._chosen_discovery = (
                        config.resolve_folder(window.root, str(entry.database)), profile,
                        entry.local_agents_subdir,
                    )
                    window.page.update()
                return handler

            login = ' · includes saved logins' if item.profile else ''
            rows.append(ft.Container(
                bgcolor=ft.Colors.PRIMARY_CONTAINER,
                border_radius=ft.BorderRadius.all(8),
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                content=ft.Row([
                    ft.Text(f'{item.database} · {item.chats:,} chats{login}',
                            size=12, color=ft.Colors.ON_PRIMARY_CONTAINER,
                            selectable=True, expand=True, key=f'setup-found-text-{i}'),
                    ft.FilledButton('Use this', on_click=use(item), key=f'setup-found-{i}'),
                ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ))
        self.found_column.controls = rows
        self.found_column.visible = True

    async def _pick_archive(self, _=None) -> None:
        await self.window.settings_view.pick_folder(self.archive_field, 'Choose database folder')

    async def _download_chromium(self, _=None) -> None:
        await self.window.runs.download_chromium()
        self.refresh_browser_status()
        self.window.page.update()

    def _finish(self, *, sync_now: bool):
        async def handler(_=None) -> None:
            chosen = [n for n in DISPLAY_ORDER if self.provider_switches[n].value]
            archive = (self.archive_field.value or '').strip()
            profile = ''
            local_sub: str | None = None
            if self._chosen_discovery is not None and archive:
                chosen_db, chosen_profile, chosen_sub = self._chosen_discovery
                if config.resolve_folder(self.window.root, archive) == chosen_db:
                    profile = chosen_profile
                    local_sub = chosen_sub
            await self.apply(chosen, archive, profile, local_agents_subdir=local_sub,
                             sync_now=sync_now)
        return handler

    async def apply(self, enabled: list[str], archive: str, profile: str = '', *,
                    local_agents_subdir: str | None = None,
                    sync_now: bool = False) -> None:
        window = self.window
        if not enabled or not archive:
            window.error('Choose at least one source and a database folder.')
            return
        target = config.resolve_folder(window.root, archive)
        choice = None if target == config.default_archive(window.root) else archive
        state = await asyncio.to_thread(database.inspect, target)
        if state.kind in ('foreign', 'newer', 'file'):
            window.error(state.message())
            return
        try:
            if state.kind in ('missing', 'empty'):
                await asyncio.to_thread(database.init, target)
            config.save(window.root, providers=enabled, archive=choice, profile=profile,
                        local_agents_subdir=local_agents_subdir)
            window.decided(enabled)
        except (database.DatabaseError, OSError, ValueError) as exc:
            window.error(str(exc))
            return
        window.settings_error = None
        window.reload_providers()
        window.show_shell()
        await window.refresh_archive()
        if sync_now:
            await window.runs.run(enabled, 'update')
