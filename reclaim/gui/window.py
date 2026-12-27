"""Main desktop application shell: left sidebar navigation and four focused views.

Views:
  - `sync`: grouped Cloud & Local sources, direct toggles, one-click Sync
  - `database`: overview, archived & deleted manager, duplicates & storage compression
  - `settings`: storage folders (with existing-DB discovery), browser, startup & appearance
  - `diagnostics`: system health, connection tests, logs, and bug-report capture

The login prompt and the live activity bar surround the views, because a run
started on one screen goes on while any of them is open.

A genuine first run (neither settings nor database yet) displays the guided
`OnboardingView` instead of cluttering the workspace with setup banners.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Protocol

from ..core import browser, config, database, locks, logs, releases, status
from ..core.events import EventSink
from ..core.service import ALL_PROVIDERS, ArchiveController, RunSummary, present, uses_browser
from .database_view import DatabaseView
from .diagnostics_view import DiagnosticsView
from .onboarding import OnboardingView
from .runs import Runs
from .settings_view import SettingsView
from .sync_view import SyncView
from .text import DISPLAY_NAMES, configured_providers, names_text
from .theme import apply_theme, brand_badge, ft, open_directory


class Controller(Protocol):
    @property
    def busy(self) -> bool: ...

    def run(self, providers: list[str], mode: str = 'update',
            sink: EventSink | None = None, *, log: bool = False,
            only_ids: list[str] | None = None,
            only_ids_by_provider: dict[str, list[str]] | None = None) -> RunSummary: ...

    def capture(self, provider: str, url: str, sink: EventSink | None = None,
                destination: Path | None = None) -> RunSummary: ...

    def install_browser(self, sink: EventSink | None = None) -> str | None: ...

    def stop(self) -> None: ...

    def bring_browser_forward(self) -> bool: ...


class _NavItem:
    """One rounded sidebar navigation pill with optional live badge."""

    def __init__(self, key: str, label: str, icon: Any, on_click: Any, *,
                 badge_tone: str = 'neutral'):
        assert ft is not None
        self.key = key
        self.icon = ft.Icon(icon, size=18, color=ft.Colors.ON_SURFACE_VARIANT)
        self.label = ft.Text(label, size=13, weight=ft.FontWeight.W_500,
                             color=ft.Colors.ON_SURFACE_VARIANT, expand=True)
        if badge_tone == 'warning':
            badge_bg = ft.Colors.TERTIARY_CONTAINER
            badge_fg = ft.Colors.ON_TERTIARY_CONTAINER
        else:
            badge_bg = ft.Colors.SURFACE_CONTAINER_HIGHEST
            badge_fg = ft.Colors.ON_SURFACE_VARIANT
        self.badge_text = ft.Text('', size=11, weight=ft.FontWeight.W_600,
                                  color=badge_fg)
        self.badge = ft.Container(
            content=self.badge_text,
            bgcolor=badge_bg,
            padding=ft.Padding.symmetric(horizontal=7, vertical=2),
            border_radius=ft.BorderRadius.all(10),
            visible=False,
        )
        self.container = ft.Container(
            content=ft.Row([self.icon, self.label, self.badge], spacing=10,
                           vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.Padding.symmetric(horizontal=12, vertical=9),
            border_radius=ft.BorderRadius.all(10),
            ink=True,
            on_click=on_click,
            key=f'nav-{key}',
        )

    def set_selected(self, selected: bool) -> None:
        assert ft is not None
        if selected:
            self.container.bgcolor = ft.Colors.PRIMARY_CONTAINER
            self.icon.color = ft.Colors.ON_PRIMARY_CONTAINER
            self.label.color = ft.Colors.ON_PRIMARY_CONTAINER
            self.label.weight = ft.FontWeight.W_600
        else:
            self.container.bgcolor = ft.Colors.TRANSPARENT
            self.icon.color = ft.Colors.ON_SURFACE_VARIANT
            self.label.color = ft.Colors.ON_SURFACE_VARIANT
            self.label.weight = ft.FontWeight.W_500

    def set_badge(self, text: str) -> None:
        self.badge_text.value = text
        self.badge.visible = bool(text)


class ReclaimWindow:
    def __init__(self, page: Any, root: Path | None = None,
                 controller: Controller | None = None):
        if ft is None:
            raise RuntimeError('Flet is required for the GUI')
        self.page = page
        self.root = Path(root) if root is not None else config.default_root()
        self.controller = controller or ArchiveController(self.root)
        self.settings_error: config.SettingsError | None = None
        self.theme_mode = 'system'
        try:
            self.enabled = configured_providers(self.root)
            self.theme_mode = config.theme(self.root)
        except config.SettingsError as exc:
            self.settings_error = exc
            self.enabled = []
        self.blocked = False
        self.active_view = 'sync'
        self._onboarding_active = False
        self._offered: list[str] = []
        self._browser_avail: str | None = None
        self._browser_probed = False
        self._present_map: dict[str, bool] = {}
        self.runs = Runs(self)
        self.sync_view = SyncView(self)
        self.database_view = DatabaseView(self)
        self.settings_view = SettingsView(self)
        self.diagnostics_view = DiagnosticsView(self)
        self.onboarding = OnboardingView(self)
        self._build()

    def _build(self) -> None:
        assert ft is not None
        page = self.page
        page.title = 'Reclaim My Chats'
        page.window.width = 980
        page.window.height = 680
        page.window.min_width = 740
        page.window.min_height = 540
        page.padding = 0
        page.scroll = None
        page.on_disconnect = self._stop_on_close
        page.on_close = self._stop_on_close
        if hasattr(page, 'window'):
            page.window.on_event = self._on_window_event
        apply_theme(page, self.theme_mode)

        # Compatibility aliases used by desktop_smoke.py and tests.
        self.checks = self.sync_view.checks
        self.progress = self.runs.progress
        self.current = self.runs.current
        self.summary = self.runs.summary
        self.log = self.runs.log
        self.login_banner = self.runs.login_banner
        self.login_banner_text = self.runs.login_text
        self.bring_browser_button = self.runs.bring_browser_button
        self.archive_path = self.database_view.archive_path
        self.archive_total = self.sync_view.subtitle
        self.browser_banner = self.sync_view.browser_banner
        self.browser_banner_text = self.sync_view.browser_banner_text
        self.download_chromium_button = self.sync_view.download_chromium_button
        self.release_notice = self.sync_view.release_notice
        self.release_notice_text = self.sync_view.release_notice_text
        self.notice = self.sync_view.notice
        self.notice_text = self.sync_view.notice_text
        self.notice_actions = self.sync_view.notice_actions

        self._nav_items: dict[str, _NavItem] = {
            'sync': _NavItem('sync', 'Sync', ft.Icons.SYNC, self._nav_handler('sync'),
                             badge_tone='warning'),
            'database': _NavItem('database', 'Database', ft.Icons.STORAGE,
                                 self._nav_handler('database')),
            'settings': _NavItem('settings', 'Settings', ft.Icons.SETTINGS,
                                 self._nav_handler('settings')),
            'diagnostics': _NavItem('diagnostics', 'Help & Diagnostics',
                                    ft.Icons.HEALTH_AND_SAFETY,
                                    self._nav_handler('diagnostics')),
        }
        self._views: dict[str, Any] = {
            'sync': self.sync_view.root,
            'database': self.database_view.root,
            'settings': self.settings_view.root,
            'diagnostics': self.diagnostics_view.root,
        }
        for name, view in self._views.items():
            view.visible = name == 'sync'
        self._nav_items['sync'].set_selected(True)

        self.sidebar_total = ft.Text('0 chats saved', size=11,
                                     color=ft.Colors.ON_SURFACE_VARIANT, selectable=True,
                                     key='sidebar-total')
        sidebar = self._build_sidebar()
        content_host = ft.Container(
            content=ft.Column([self.runs.login_banner, *self._views.values(),
                               self.runs.activity_bar], expand=True),
            padding=ft.Padding.symmetric(horizontal=24, vertical=18),
            expand=True,
        )
        self.shell = ft.Row(
            [sidebar, ft.VerticalDivider(width=1, thickness=1), content_host],
            spacing=0, expand=True, key='app-shell',
        )
        page.add(ft.Container(
            content=ft.Column([self.onboarding.root, self.shell], spacing=0, expand=True),
            expand=True,
        ))
        self.settings_view.load_values()
        self.selection_changed()

    def _build_sidebar(self) -> Any:
        assert ft is not None
        ver = releases.app_version()
        self.version_text = ft.Text(
            ver if ver == 'dev' else f'v{ver}', size=11,
            color=ft.Colors.ON_SURFACE_VARIANT, selectable=True, key='app-version',
        )
        brand = ft.Row([
            brand_badge('reclaim', size=32, key='sidebar-app-icon'),
            ft.Column([
                ft.Text('Reclaim My Chats', size=14, weight=ft.FontWeight.BOLD, no_wrap=True),
                self.version_text,
            ], spacing=0, expand=True),
        ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)

        return ft.Container(
            width=216,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            padding=ft.Padding.symmetric(horizontal=12, vertical=16),
            content=ft.Column([
                brand,
                ft.Container(height=14),
                self._nav_items['sync'].container,
                self._nav_items['database'].container,
                self._nav_items['settings'].container,
                ft.Container(expand=True),
                ft.Divider(height=1),
                self._nav_items['diagnostics'].container,
                ft.Container(
                    padding=ft.Padding.only(left=12, top=6),
                    content=self.sidebar_total,
                ),
            ], spacing=4, expand=True),
            key='sidebar',
        )

    def _nav_handler(self, target: str) -> Any:
        async def handle(_=None) -> None:
            self.navigate(target)
            await self._refresh_view(target)
        return handle

    def navigate(self, target: str) -> None:
        if target not in self._views:
            return
        self.active_view = target
        for name, view in self._views.items():
            view.visible = name == target
            self._nav_items[name].set_selected(name == target)
        self.runs.refresh_stop_button()
        if target == 'settings' and not self.settings_view.dirty:
            self.settings_view.load_values()
        self.page.update()

    async def _refresh_view(self, target: str) -> None:
        if target == 'database':
            await self.database_view.refresh()
        elif target == 'diagnostics':
            await self.diagnostics_view.refresh()
        elif target == 'settings':
            if not self.settings_view.dirty:
                self.settings_view.load_values()
            self.page.update()

    def set_nav_badge(self, target: str, text: str) -> None:
        item = self._nav_items.get(target)
        if item is not None:
            item.set_badge(text)

    def show_shell(self) -> None:
        self._onboarding_active = False
        self.onboarding.root.visible = False
        self.shell.visible = True
        self.page.update()

    async def show_onboarding(self) -> None:
        self._onboarding_active = True
        await self.onboarding.prepare()
        self.onboarding.root.visible = True
        self.shell.visible = False
        self.page.update()

    # Database and startup state

    def database_path(self) -> Path | None:
        try:
            return config.archive_root(self.root)
        except config.SettingsError as exc:
            self.settings_error = exc
            return None

    def _probe_environment(self) -> tuple[str | None, dict[str, bool]]:
        try:
            explicit = browser.configured_chrome(self.root)
            if explicit and not browser.chrome_exists(explicit):
                avail = None
            else:
                avail = browser.available(self.root)
        except config.SettingsError:
            avail = None
        return avail, {name: present(name) for name in ALL_PROVIDERS}

    def browser_available(self) -> str | None:
        if not self._browser_probed:
            self._browser_avail, self._present_map = self._probe_environment()
            self._browser_probed = True
        return self._browser_avail

    def provider_present(self, name: str) -> bool:
        if name not in self._present_map:
            self._present_map[name] = present(name)
        return self._present_map[name]

    def _refresh_offer_banner(self) -> None:
        try:
            self._offered = config.not_offered(self.root, ALL_PROVIDERS, self.provider_present)
        except config.SettingsError:
            self._offered = []
        if self._offered:
            names = names_text([DISPLAY_NAMES[p] for p in self._offered])
            here = ' (found on this computer)' if not any(map(uses_browser, self._offered)) else ''
            self.sync_view.offer_text.value = (
                f'Not in your active sources yet: {names}{here}. Add to Sync all?'
            )
        self.sync_view.offer_banner.visible = bool(self._offered)

    def enable_offered(self) -> None:
        if not self._offered:
            return
        try:
            config.record_offer(self.root, self._offered, enable=True)
        except (OSError, ValueError) as exc:
            self.error(f'Could not save active sources: {exc}')
            return
        self.reload_providers()
        self._refresh_offer_banner()
        self.page.update()

    def dismiss_offered(self) -> None:
        if not self._offered:
            return
        try:
            config.record_offer(self.root, self._offered, enable=False)
        except (OSError, ValueError) as exc:
            self.error(f'Could not save active sources: {exc}')
            return
        self._refresh_offer_banner()
        self.page.update()

    async def refresh_archive(self, *, keep: tuple[str, ...] = ()) -> None:
        archive = self.database_path()
        if archive is None or self.settings_error is not None:
            assert self.settings_error is not None
            self.show_shell()
            self.show_settings_problem(self.settings_error)
            self.page.update()
            return
        try:
            state = await asyncio.to_thread(database.inspect, archive)
            local_sub = config.local_agents_subdir(self.root)
            infos = await asyncio.to_thread(status.scan, archive, checks_root=self.root,
                                            local_subdir=local_sub)
            self._browser_avail, self._present_map = await asyncio.to_thread(self._probe_environment)
            self._browser_probed = True
        except Exception as exc:
            self.error(f'Could not read database status: {exc}')
            return
        first_use = state.kind in ('missing', 'empty') and config.uses_default_database(self.root)
        if state.usable or first_use:
            self._hide_notice()
        else:
            self.show_database_problem(state)
        self.refresh_browser_banner(probe=False)
        self._refresh_offer_banner()
        total = sum(i.chats + i.archived_chats + i.deleted_chats for i in infos)
        self.sidebar_total.value = f'{total:,} {"chat" if total == 1 else "chats"} saved'
        self.sync_view.refresh(infos, self.enabled, keep)
        self.database_view.update_overview(archive, infos)
        if not self.settings_view.dirty:
            self.settings_view.load_values()
        if config.needs_first_run_setup(self.root) and not self.blocked:
            await self.show_onboarding()
            return
        if self._onboarding_active:
            self.show_shell()
        if self.active_view == 'database':
            await self.database_view.refresh()
        self.page.update()

    async def check_release_update(self, *, fetcher=None) -> None:
        info = await asyncio.to_thread(releases.check_for_update, fetcher=fetcher)
        if info is not None:
            self.release_notice_text.value = f'New version available: v{info.version}'
            self.sync_view.release_open_btn.url = info.url
            self.release_notice.visible = True
            self.page.update()

    async def run_startup_check_if_enabled(self) -> None:
        if (not self.blocked and not self._onboarding_active
                and self.enabled and config.check_on_startup(self.root)):
            await self.runs.run(list(self.enabled), 'dry-run',
                                no_login_wait=True, silent_startup=True)

    # Notices and dialogs for problems / locks

    def _show_notice(self, text: str, actions: list[Any]) -> None:
        self.blocked = True
        self.notice_text.value = text
        self.notice_actions.controls = actions
        self.notice.visible = True
        self.selection_changed()

    def _hide_notice(self) -> None:
        self.blocked = False
        self.notice.visible = False
        self.notice_actions.controls = []
        self.selection_changed()

    def show_settings_problem(self, exc: config.SettingsError) -> None:
        assert ft is not None
        self._show_notice(str(exc), [
            ft.OutlinedButton('Open settings folder', key='notice-open-settings',
                              on_click=lambda _: self.open(exc.path.parent)),
            ft.FilledButton('Reset settings', key='notice-reset-settings',
                            on_click=self._reset_settings),
        ])

    def show_database_problem(self, state: database.DatabaseState) -> None:
        assert ft is not None
        actions: list[Any] = []
        if state.kind == 'missing':
            actions.append(ft.FilledButton('Retry', key='notice-retry', on_click=self._retry))
        if state.kind in ('missing', 'empty', 'foreign', 'file'):
            actions.append(ft.OutlinedButton('Choose folder', key='notice-choose-folder',
                                             on_click=lambda _: self.navigate('settings')))
        if state.kind in ('missing', 'empty'):
            actions.append(ft.OutlinedButton('Create database here', key='notice-create-database',
                                             on_click=lambda _: self.confirm_create(state.path)))
        self._show_notice(state.message(), actions)

    async def _retry(self, _=None) -> None:
        await self.refresh_archive()

    async def _reset_settings(self, _=None) -> None:
        try:
            backup = config.reset(self.root)
        except OSError as exc:
            self.error(f'Could not reset settings: {exc}')
            return
        self.settings_error = None
        self.reload_providers()
        await self.refresh_archive()
        if backup is not None:
            self.runs.set_summary(f'Settings reset to defaults. Previous file saved as '
                                  f'{backup.name}.')
            self.page.update()

    def reload_providers(self) -> None:
        try:
            self.enabled = configured_providers(self.root)
        except config.SettingsError as exc:
            self.settings_error = exc
            self.enabled = []
        self.sync_view.set_enabled(self.enabled)
        self.selection_changed()

    def decided(self, enabled: list[str]) -> None:
        left_out = [p for p in ALL_PROVIDERS if p not in enabled
                    and (uses_browser(p) or self.provider_present(p))]
        if left_out:
            config.record_offer(self.root, left_out, enable=False)

    def confirm_create(self, path: Path, then=None) -> None:
        assert ft is not None

        async def create(_=None) -> None:
            self.page.pop_dialog()
            try:
                await asyncio.to_thread(database.init, path)
            except (database.DatabaseError, OSError) as exc:
                self.error(str(exc))
                return
            if then is not None:
                await then()
            await self.refresh_archive()

        self.page.show_dialog(ft.AlertDialog(
            modal=True,
            title=ft.Text('Create a new database?'),
            content=ft.SelectionArea(content=ft.Text(
                f'This creates an empty Reclaim My Chats database in {path}. '
                'If your existing database is on a disconnected drive or synced folder, '
                'cancel, connect it, and click Retry.'
            )),
            actions=[
                ft.OutlinedButton('Cancel', on_click=lambda _: self.page.pop_dialog(),
                                  key='cancel-create-database'),
                ft.FilledButton('Create database', on_click=create,
                                key='confirm-create-database'),
            ],
        ))

    def lock_dialog(self, exc: locks.LockedError) -> None:
        assert ft is not None

        def remove(_=None) -> None:
            self.page.pop_dialog()
            try:
                locks.remove(exc.path)
            except OSError as error:
                self.error(f'Could not remove lock: {error}')
                return
            self.runs.set_summary('Lock removed. Start your sync again.')
            self.page.update()

        actions: list[Any] = [
            ft.OutlinedButton('Close', on_click=lambda _: self.page.pop_dialog(), key='close-lock'),
        ]
        if exc.removable:
            actions.append(ft.FilledButton('Remove lock', on_click=remove, key='remove-lock'))
        self.page.show_dialog(ft.AlertDialog(
            modal=True,
            title=ft.Text('Another run is using this folder'),
            content=ft.SelectionArea(content=ft.Text(str(exc))),
            actions=actions,
        ))

    def error(self, message: str) -> None:
        assert ft is not None
        self.page.show_dialog(ft.AlertDialog(
            title=ft.Text('Notice'),
            content=ft.SelectionArea(content=ft.Text(message)),
            actions=[ft.FilledButton('Close', on_click=lambda _: self.page.pop_dialog(),
                                     key='close-error')],
        ))

    def selection_changed(self, _=None) -> None:
        running = self.runs.running
        busy = running or self.blocked
        self.sync_view.set_busy(busy, running)
        self.database_view.set_busy(busy)
        self.settings_view.set_busy(running)
        self.diagnostics_view.set_busy(busy)
        self.onboarding.set_busy(running)
        self.runs.refresh_stop_button()
        self.page.update()

    def refresh_browser_banner(self, *, probe: bool = True) -> None:
        if probe:
            self._browser_probed = False
        self.sync_view.refresh_browser_banner()
        self.settings_view.refresh_browser_status()

    def _stop_on_close(self, _=None) -> None:
        self.runs.stop_on_close()

    def _on_window_event(self, event: Any) -> None:
        assert ft is not None
        if getattr(event, 'type', None) == ft.WindowEventType.CLOSE:
            self._stop_on_close()

    def open(self, path: Path) -> None:
        try:
            open_directory(path)
        except Exception as exc:
            self.error(str(exc))

    def open_logs(self, _=None) -> None:
        folder = logs.log_dir(self.root)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.error(f'Could not open the log folder: {exc}')
            return
        self.open(folder)


__all__ = ['DISPLAY_NAMES', 'Controller', 'ReclaimWindow']
