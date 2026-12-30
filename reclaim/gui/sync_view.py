"""Sync (Home) view: unified sources list and single-click sync."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from ..core import browser, chromium, config, database, status
from ..core.events import ProgressEvent
from ..core.service import present, uses_browser
from .text import (CLOUD_PROVIDERS, DISPLAY_NAMES, DISPLAY_ORDER, LOCAL_PROVIDERS, error_text,
                   inactive_text, initial_badge, last_sync_summary, login_comes_later,
                   ordered_providers, status_details, status_text)
from .theme import banner_row, brand_badge, ft, section_label, status_pill, style_pill

if TYPE_CHECKING:
    from .window import ReclaimWindow

KEPT_STATUS = ('Connection test:', 'Capture:', 'Needs login:', 'Error:', 'Synced —')

_ACTIVE_BADGES = {'dry-run': 'Checking', 'check': 'Checking', 'capture': 'Capturing'}
_ACTIVE_TEXTS = {
    'dry-run': 'Checking for new chats…',
    'check': 'Checking connection…',
    'capture': 'Capturing…',
}
_DONE_TEXTS = {'dry-run': 'Checked', 'check': 'Checked', 'capture': 'Captured'}


class _SourceRow:
    """One aligned source card on the Sync screen."""

    def __init__(self, view: SyncView, name: str, active: bool):
        assert ft is not None
        self.view = view
        self.name = name
        self.is_cloud = uses_browser(name)
        self.switch = ft.Switch(
            value=active,
            scale=0.82,
            on_change=lambda e: view.on_toggle_source(name, bool(e.control.value)),
            tooltip='Include in Sync all',
            key=f'provider-{name}',
        )
        self.pill_box, self.pill_text = status_pill(
            'Loading' if active else ('Off' if (self.is_cloud or present(name))
                                      else 'Not detected'),
            key=f'provider-chip-{name}',
        )
        self.status = ft.Text(
            'Loading…' if active else inactive_text(name),
            size=11, color=ft.Colors.ON_SURFACE_VARIANT,
            overflow=ft.TextOverflow.ELLIPSIS, max_lines=1, selectable=True,
            key=f'provider-status-{name}',
        )
        self.sync_btn = ft.TextButton(
            'Sync', icon=ft.Icons.SYNC,
            on_click=view.action(name, 'update'),
            tooltip=f'Sync {DISPLAY_NAMES[name]} now',
            key=f'provider-sync-{name}',
        )
        self.menu = self._build_menu()
        icon_tile = brand_badge(name, size=30, key=f'provider-icon-{name}')
        info_col = ft.Column([
            ft.Text(DISPLAY_NAMES[name], size=13, weight=ft.FontWeight.W_600,
                    no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
            self.status,
        ], spacing=1, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        pill_slot = ft.Container(content=self.pill_box, width=96,
                                 alignment=ft.Alignment(1, 0))
        self.container = ft.Container(
            content=ft.Row([
                self.switch,
                icon_tile,
                info_col,
                pill_slot,
                self.sync_btn,
                self.menu,
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
            opacity=1.0 if active else 0.72,
            key=f'provider-row-{name}',
        )

    def _build_menu(self) -> Any:
        assert ft is not None
        view, name = self.view, self.name
        test_label = 'Sign in / test connection' if self.is_cloud else 'Check local folder'
        items: list[Any] = [
            ft.PopupMenuItem(content='Preview changes', icon=ft.Icons.VISIBILITY,
                             on_click=view.action(name, 'dry-run'),
                             key=f'provider-preview-{name}'),
            ft.PopupMenuItem(content=test_label,
                             icon=ft.Icons.LOGIN if self.is_cloud else ft.Icons.CHECK_CIRCLE,
                             on_click=view.action(name, 'check'),
                             key=f'provider-test-{name}'),
            ft.PopupMenuItem(content='Open saved folder', icon=ft.Icons.FOLDER_OPEN,
                             on_click=lambda _: view.open_provider_folder(name),
                             key=f'provider-open-{name}'),
            ft.PopupMenuItem(content='Re-download all chats…', icon=ft.Icons.REFRESH,
                             on_click=lambda _: view.window.runs.confirm_rebuild([name]),
                             key=f'provider-rebuild-{name}'),
        ]
        if name == 'kimi':
            self.kimi_region_item = ft.PopupMenuItem(
                content=self._kimi_toggle_label(),
                icon=ft.Icons.PUBLIC,
                on_click=lambda _: view.toggle_kimi_region(),
                key='kimi-region-toggle',
            )
            items.append(self.kimi_region_item)
        else:
            self.kimi_region_item = None
        return ft.PopupMenuButton(
            items=items, icon=ft.Icons.MORE_VERT, icon_size=18,
            tooltip=f'More actions for {DISPLAY_NAMES[name]}',
            key=f'provider-menu-{name}',
        )

    def _kimi_toggle_label(self) -> str:
        try:
            region = config.kimi_region(self.view.window.root)
        except config.SettingsError:
            region = 'international'
        if region == 'mainland':
            return 'Region: Mainland (switch to kimi.ai)'
        return 'Region: International (switch to kimi.com)'

    def refresh_kimi_label(self) -> None:
        if self.kimi_region_item is not None:
            self.kimi_region_item.content = self._kimi_toggle_label()

    def set_pill(self, label: str) -> None:
        style_pill(self.pill_box, self.pill_text, label)
        self._offer_sign_in(label == 'Needs login')

    def _offer_sign_in(self, needed: bool) -> None:
        """The row's button signs in while the source needs a login, and syncs otherwise."""
        assert ft is not None
        name = DISPLAY_NAMES[self.name]
        self.sync_btn.content = 'Sign in' if needed else 'Sync'
        self.sync_btn.icon = ft.Icons.LOGIN if needed else ft.Icons.SYNC
        self.sync_btn.tooltip = (f'Open the browser to sign in to {name}' if needed
                                 else f'Sync {name} now')
        self.sync_btn.on_click = self.view.action(self.name, 'check' if needed else 'update')

    def set_active_style(self, active: bool) -> None:
        self.switch.value = active
        self.container.opacity = 1.0 if active else 0.72


class SyncView:
    """Primary workspace: grouped sources, top action bar, and alerts."""

    def __init__(self, window: ReclaimWindow):
        assert ft is not None
        self.window = window
        self.hide_inactive = False
        self._infos: dict[str, status.ProviderStatus] = {}
        self.rows: dict[str, _SourceRow] = {
            name: _SourceRow(self, name, name in window.enabled)
            for name in DISPLAY_ORDER
        }
        self.subtitle = ft.Text('Loading database status…', size=13,
                                color=ft.Colors.ON_SURFACE_VARIANT, selectable=True,
                                key='archive-total')
        self.sync_all_btn = ft.FilledButton(
            'Sync all', icon=ft.Icons.SYNC,
            on_click=self._sync_all, key='sync-all',
        )
        self.preview_btn = ft.OutlinedButton(
            'Preview changes', icon=ft.Icons.VISIBILITY,
            on_click=self._preview_all, key='preview-changes',
        )
        self.stop_button = ft.OutlinedButton(
            'Stop', icon=ft.Icons.STOP,
            on_click=self._stop_run, key='stop-run', visible=False,
        )
        self.filter_btn = ft.TextButton(
            'Hide inactive', on_click=self._toggle_hide_inactive,
            key='toggle-inactive-sources', visible=False,
        )
        self._build_banners()
        self.root = self._build_layout()

    def _build_banners(self) -> None:
        assert ft is not None
        self.notice_text = ft.Text('', selectable=True, key='notice-text',
                                   color=ft.Colors.ON_ERROR_CONTAINER, expand=True)
        self.notice_actions = ft.Row([], spacing=8, tight=True, key='notice-actions')
        self.notice = ft.Container(
            content=ft.Column([
                ft.Row([
                    ft.Icon(ft.Icons.ERROR_OUTLINE, size=20, color=ft.Colors.ON_ERROR_CONTAINER),
                    self.notice_text,
                ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.START),
                self.notice_actions,
            ], spacing=10),
            bgcolor=ft.Colors.ERROR_CONTAINER,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(10),
            visible=False,
            key='notice',
        )
        self.browser_banner_text = ft.Text('', color=ft.Colors.ON_TERTIARY_CONTAINER,
                                           selectable=True, key='browser-banner-text', expand=True)
        self.download_chromium_button = ft.FilledButton(
            f'Download Chromium ({chromium.SIZE})', icon=ft.Icons.DOWNLOAD,
            on_click=self._download_chromium, key='download-chromium',
        )
        self.browser_banner = ft.Container(
            content=banner_row(
                self.browser_banner_text,
                [
                    self.download_chromium_button,
                    ft.OutlinedButton('Choose browser',
                                      on_click=lambda _: self.window.navigate('settings'),
                                      key='choose-browser'),
                ],
                icon=ft.Icons.WARNING_AMBER,
                icon_color=ft.Colors.ON_TERTIARY_CONTAINER,
            ),
            bgcolor=ft.Colors.TERTIARY_CONTAINER,
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(10),
            visible=False,
            key='browser-banner',
        )
        self.release_notice_text = ft.Text('', selectable=True, key='release-notice-text',
                                           color=ft.Colors.ON_PRIMARY_CONTAINER, expand=True)
        self.release_open_btn = ft.TextButton('Open release', icon=ft.Icons.OPEN_IN_NEW,
                                              key='release-open-link')
        self.release_notice = ft.Container(
            content=banner_row(
                self.release_notice_text,
                [self.release_open_btn],
                icon=ft.Icons.NEW_RELEASES,
                icon_color=ft.Colors.ON_PRIMARY_CONTAINER,
            ),
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border_radius=ft.BorderRadius.all(10),
            visible=False,
            key='release-notice',
        )
        self.offer_text = ft.Text('', color=ft.Colors.ON_SECONDARY_CONTAINER,
                                  selectable=True, key='offer-banner-text', expand=True)
        self.offer_banner = ft.Container(
            content=banner_row(
                self.offer_text,
                [
                    ft.FilledButton('Add', on_click=lambda _: self.window.enable_offered(),
                                    key='enable-offered'),
                    ft.OutlinedButton('Not now', on_click=lambda _: self.window.dismiss_offered(),
                                      key='dismiss-offered'),
                ],
                icon=ft.Icons.ADD_CIRCLE_OUTLINE,
                icon_color=ft.Colors.ON_SECONDARY_CONTAINER,
            ),
            bgcolor=ft.Colors.SECONDARY_CONTAINER,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border_radius=ft.BorderRadius.all(10),
            visible=False,
            key='offer-banner',
        )

    def _build_layout(self) -> Any:
        assert ft is not None
        header = ft.Row([
            ft.Column([
                ft.Text('Sync', size=24, weight=ft.FontWeight.BOLD),
                self.subtitle,
            ], spacing=2, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            ft.Row([self.preview_btn, self.sync_all_btn, self.stop_button],
                   spacing=8, tight=True),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER, key='sync-header')

        cloud_header = ft.Row([
            section_label('Cloud services', icon=ft.Icons.CLOUD),
            self.filter_btn,
        ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
        cloud_list = ft.Column([self.rows[n].container for n in CLOUD_PROVIDERS],
                               spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                               key='cloud-provider-rows')
        local_list = ft.Column([self.rows[n].container for n in LOCAL_PROVIDERS],
                               spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                               key='local-provider-rows')

        scrollable = ft.Column([
            self.notice,
            self.browser_banner,
            self.offer_banner,
            self.release_notice,
            cloud_header,
            cloud_list,
            ft.Container(height=2),
            section_label('Local coding agents', icon=ft.Icons.TERMINAL),
            local_list,
        ], spacing=6, scroll=ft.ScrollMode.AUTO, expand=True,
           horizontal_alignment=ft.CrossAxisAlignment.STRETCH, key='provider-rows')

        return ft.Column([
            header,
            scrollable,
        ], spacing=10, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
           key='view-sync')

    @property
    def checks(self) -> dict[str, Any]:
        return {name: row.switch for name, row in self.rows.items()}

    def kept_prefixes(self) -> tuple[str, ...]:
        return KEPT_STATUS

    def action(self, provider: str, mode: str):
        async def act(_=None) -> None:
            await self.window.runs.run([provider], mode)
        return act

    def open_provider_folder(self, name: str) -> None:
        archive = self.window.database_path()
        if archive is None:
            return
        local_sub = None
        with contextlib.suppress(config.SettingsError, ValueError):
            local_sub = config.local_agents_subdir(self.window.root)
        folder = database.provider_dir(archive, name, local_subdir=local_sub)
        self.window.open(folder if folder.is_dir() else archive)

    def toggle_kimi_region(self) -> None:
        current = config.kimi_region(self.window.root)
        target = 'mainland' if current == 'international' else 'international'
        try:
            config.update(self.window.root, kimi_region=target)
        except (OSError, ValueError) as exc:
            self.window.error(f'Could not update Kimi region: {exc}')
            return
        self.rows['kimi'].refresh_kimi_label()
        label = 'Mainland China (kimi.com)' if target == 'mainland' else 'International (kimi.ai)'
        self.window.runs.set_summary(f'Kimi region switched to {label}.')
        self.window.page.update()

    def on_toggle_source(self, name: str, active: bool) -> None:
        if self.window.runs.running or self.window.settings_error is not None:
            self.rows[name].switch.value = name in self.window.enabled
            self.window.page.update()
            return
        new_enabled = ordered_providers(
            [*self.window.enabled, name] if active
            else [p for p in self.window.enabled if p != name]
        )
        if not new_enabled:
            self.rows[name].switch.value = True
            self.window.runs.set_summary(
                'Keep at least one active source for Sync all (you can still run any '
                'single source directly).'
            )
            self.window.page.update()
            return
        try:
            config.update(self.window.root, providers=new_enabled)
            self.window.decided(new_enabled)
        except (OSError, ValueError) as exc:
            self.rows[name].switch.value = name in self.window.enabled
            self.window.error(f'Could not save active sources: {exc}')
            return
        self.window.enabled = new_enabled
        self._refresh_row_state(name, self.rows[name], active)
        self._apply_visibility_and_counts()
        self.update_badges(self.window.runs.pending)
        self.window.refresh_browser_banner()
        self.window.selection_changed()

    def _toggle_hide_inactive(self, _=None) -> None:
        self.hide_inactive = not self.hide_inactive
        self._apply_visibility_and_counts()
        self.window.page.update()

    def _refresh_row_state(self, name: str, row: _SourceRow, active: bool, *,
                           keep: tuple[str, ...] = ()) -> None:
        row.set_active_style(active)
        row.refresh_kimi_label()
        info = self._infos.get(name)
        current = str(row.status.value or '')
        kept = bool(keep) and current.startswith(keep)
        if info is not None and not (kept and current.startswith('Error:')):
            row.status.tooltip = status_details(info)  # a kept error keeps its full message
        if kept:
            return
        if info is not None:
            row.status.value = status_text(info) if (active or info.present) else inactive_text(name)
            pending = self.window.runs.pending.get(name, 0)
            row.set_pill(f'{pending} new' if (active and pending) else initial_badge(info, active))
            return
        if active:
            row.status.value = 'No chats saved yet'
            row.set_pill('Never synced')
        else:
            row.status.value = inactive_text(name)
            row.set_pill('Off' if (row.is_cloud or present(name)) else 'Not detected')

    def _apply_visibility_and_counts(self) -> None:
        inactive_count = 0
        for name, row in self.rows.items():
            active = name in self.window.enabled
            row.set_active_style(active)
            if not active:
                inactive_count += 1
            row.container.visible = active or not self.hide_inactive
        self.filter_btn.visible = inactive_count > 0
        self.filter_btn.content = (
            f'Show inactive ({inactive_count})' if self.hide_inactive
            else f'Hide inactive ({inactive_count})'
        )
        count = len(self.window.enabled)
        self.sync_all_btn.content = f'Sync all ({count})' if count else 'Sync all'

    def set_enabled(self, enabled: list[str]) -> None:
        for name, row in self.rows.items():
            self._refresh_row_state(name, row, name in enabled)
        self._apply_visibility_and_counts()
        self.update_badges(self.window.runs.pending)

    def set_busy(self, busy: bool, running: bool) -> None:
        has_active = bool(self.window.enabled)
        can_stop = self.window.runs.can_stop
        self.sync_all_btn.visible = not can_stop
        self.sync_all_btn.disabled = busy or not has_active
        self.preview_btn.disabled = busy or not has_active
        self.stop_button.visible = can_stop
        self.stop_button.disabled = not can_stop or self.window.runs.stopping
        self.download_chromium_button.disabled = running
        for name, row in self.rows.items():
            row.switch.disabled = running or self.window.settings_error is not None
            local_missing = not row.is_cloud and not self.window.provider_present(name)
            row.sync_btn.disabled = busy or local_missing
            row.menu.disabled = busy

    def refresh(self, infos: list[status.ProviderStatus], enabled: list[str],
                keep: tuple[str, ...] = ()) -> None:
        self.subtitle.value = last_sync_summary(infos)
        self._infos = {info.provider: info for info in infos}
        for name, row in self.rows.items():
            self._refresh_row_state(name, row, name in enabled, keep=keep)
        self._apply_visibility_and_counts()

    def mark_checking(self, providers: list[str], mode: str) -> None:
        if mode not in ('dry-run', 'check'):
            return
        text = _ACTIVE_TEXTS[mode]
        for name in providers:
            row = self.rows.get(name)
            if row is not None:
                row.set_pill('Checking')
                row.status.value = text

    def apply_pending(self, pending: dict[str, int], checked: list[str]) -> None:
        for name in checked:
            row = self.rows.get(name)
            if row is None:
                continue
            count = pending.get(name, 0)
            if count:
                row.set_pill(f'{count} new')
                plural = 'change' if count == 1 else 'changes'
                row.status.value = f'{count} {plural} ready to sync'
            else:
                row.set_pill('Synced')
                row.status.value = 'Synced — no new or changed chats'
        self.update_badges(pending)

    def update_badges(self, pending: dict[str, int]) -> None:
        total = sum(v for k, v in pending.items() if k in self.window.enabled)
        self.window.set_nav_badge('sync', str(total) if total else '')

    def show_event(self, event: ProgressEvent, *, mode: str = '') -> None:
        row = self.rows.get(event.provider)
        if row is None:
            return
        text = self._event_text(event, row, mode=mode)
        if text is not None:
            row.status.value = text
        if event.kind == 'error':
            row.status.tooltip = event.message
        badge = self._event_badge(event, row, mode=mode)
        if badge is not None:
            row.set_pill(badge)

    @staticmethod
    def _login_ended(event: ProgressEvent, row: _SourceRow) -> bool:
        """The wait for a login ran out or was stopped, so the login is still needed."""
        return event.kind in ('error', 'stopped') and row.pill_text.value == 'Needs login'

    def _event_badge(self, event: ProgressEvent, row: _SourceRow, *, mode: str = '') -> str | None:
        if self._login_ended(event, row):
            return None
        checked = 'Connected' if row.is_cloud else 'Checked'
        active_badge = _ACTIVE_BADGES.get(mode, 'Syncing')
        done_badge = {
            'dry-run': 'Checked',
            'check': checked,
            'capture': 'Captured',
        }.get(mode, 'Synced')
        label = {
            'provider_started': active_badge,
            'logged_in': active_badge,
            'login_needed': 'Needs login',
            'error': 'Error',
            'checked': checked,
            'stopped': 'Stopped',
        }.get(event.kind)
        if label is not None:
            return label
        if event.kind == 'provider_completed':
            if event.message == 'exit 0':
                if row.pill_text.value not in ('Connected', 'Checked', 'Captured',
                                                 'Stopped', 'Synced', 'Needs login'):
                    return done_badge
                return None
            if row.pill_text.value in ('Error', 'Needs login', 'Stopped'):
                return None
            return 'Error'
        return None

    def _completed_text(self, current: str, message: str, mode: str) -> str | None:
        if message == 'exit 0':
            return None if current.startswith((*KEPT_STATUS, 'Stopped')) else _DONE_TEXTS.get(mode, 'Synced')
        if current.startswith(('Error:', 'Needs login:')):
            return None
        return f'Error: failed ({message})'

    def _event_text(self, event: ProgressEvent, row: _SourceRow, *, mode: str = '') -> str | None:
        kind = event.kind
        if kind in ('provider_started', 'logged_in'):
            return _ACTIVE_TEXTS.get(mode, 'Syncing…')
        if kind == 'login_needed':
            if login_comes_later(event):
                return f'Needs login: {event.message}'
            return 'Waiting for sign-in in the browser window…'
        if self._login_ended(event, row):
            return f'Needs login: {event.message}'
        prefixes = {'error': 'Error', 'checked': 'Connection test', 'captured': 'Capture'}
        if kind in prefixes:
            return f'{prefixes[kind]}: {error_text(event.message)}'
        if kind == 'stopped':
            return event.message or 'Stopped'
        if kind == 'provider_completed':
            return self._completed_text(str(row.status.value or ''), event.message, mode)
        return None

    def refresh_browser_banner(self) -> None:
        needed = any(uses_browser(name) for name in self.window.enabled)
        avail = self.window.browser_available()
        missing = needed and avail is None
        if missing:
            explicit = browser.configured_chrome(self.window.root)
            if explicit and not browser.chrome_exists(explicit):
                self.browser_banner_text.value = (
                    f'Configured browser was not found: {explicit}. '
                    'Update or clear Custom Chrome path in Settings, or unset RECLAIM_CHROME_PATH.'
                )
            else:
                sandboxed = browser.flatpak_browser()
                found = (f'{sandboxed} is installed as a Flatpak, which this app cannot use.'
                         if sandboxed else 'No Chromium-based browser was found.')
                self.browser_banner_text.value = (
                    f'{found} Cloud services need a browser — download Chromium or choose an '
                    'installed browser in Settings.'
                )
        self.browser_banner.visible = missing

    async def _sync_all(self, _=None) -> None:
        await self.window.runs.run(list(self.window.enabled), 'update')

    async def _preview_all(self, _=None) -> None:
        await self.window.runs.run(list(self.window.enabled), 'dry-run')

    def _stop_run(self, _=None) -> None:
        self.window.runs.stop()

    async def _download_chromium(self, _=None) -> None:
        await self.window.runs.download_chromium()
