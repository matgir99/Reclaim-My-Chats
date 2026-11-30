"""The main window, top to bottom: the title with Setup, Diagnostics and
Settings; banners for a new release, first-run setup, a missing browser,
providers found later, a problem that stops runs, and a login; the provider
table with the run buttons; the progress section; and the database section.

The window owns the layout, the banners and what stops runs (`blocked`); the
provider table (parts.ProviderTable), the runs (runs.Runs) and the dialogs
(settings, diagnostics, database_dialogs) each have a module of their own.
Controls that tests or code look up carry a `key`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Protocol

from ..core import browser, chromium, config, database, locks, logs, releases, status
from ..core.events import EventSink
from ..core.service import ALL_PROVIDERS, ArchiveController, RunSummary, present, uses_browser
from .database_dialogs import DatabaseDialogs
from .diagnostics import Diagnostics
from .parts import ProviderTable, banner_row, ft, open_directory
from .runs import Runs
from .settings import SettingsDialogs
from .text import DISPLAY_NAMES, configured_providers, names_text


class Controller(Protocol):
    @property
    def busy(self) -> bool: ...

    def run(self, providers: list[str], mode: str = 'update',
            sink: EventSink | None = None, *, log: bool = False,
            only_ids: list[str] | None = None) -> RunSummary: ...

    def capture(self, provider: str, url: str, sink: EventSink | None = None,
                destination: Path | None = None) -> RunSummary: ...

    def install_browser(self, sink: EventSink | None = None) -> str | None: ...

    def stop(self) -> None: ...

    def bring_browser_forward(self) -> bool: ...


class ReclaimWindow:
    def __init__(self, page, root: Path | None = None,
                 controller: Controller | None = None):
        if ft is None:
            raise RuntimeError('Flet is required for the GUI')
        self.page = page
        self.root = Path(root) if root is not None else config.default_root()
        self.controller = controller or ArchiveController(self.root)
        self.settings_error: config.SettingsError | None = None
        try:
            self.enabled = configured_providers(self.root)
        except config.SettingsError as exc:
            self.settings_error = exc
            self.enabled = []
        self.blocked = False  # a settings or database problem stops runs
        self._offered: list[str] = []
        self.runs = Runs(self)
        self.settings_dialogs = SettingsDialogs(self)
        self.diagnostics = Diagnostics(self)
        self.database_dialogs = DatabaseDialogs(self)
        self._build()

    # The layout

    def _build(self) -> None:
        page = self.page
        page.title = 'Reclaim My Chats'
        page.window.width = 820
        page.window.height = 650
        page.window.min_width = 650
        page.window.min_height = 550
        page.scroll = ft.ScrollMode.AUTO
        page.on_disconnect = self._stop_on_close
        page.on_close = self._stop_on_close
        if hasattr(page, 'window'):
            page.window.on_event = self._on_window_event

        self.table = ProviderTable(self.enabled, self.selection_changed, self._provider_action)
        # The table's and the run's controls, under the names the window has always used.
        self.checks = self.table.checks
        self.provider_status = self.table.status
        self.provider_chips = self.table.chips
        self.provider_login_buttons = self.table.login_buttons
        self.provider_review_buttons = self.table.review_buttons
        runs = self.runs
        self.progress, self.current, self.summary, self.log = (
            runs.progress, runs.current, runs.summary, runs.log)
        self.login_banner, self.login_banner_text = runs.login_banner, runs.login_text
        self.bring_browser_button = runs.bring_browser_button

        self.archive_path = ft.Text(str(self.database_path() or ''),
                                    selectable=True, key='archive-path')
        self.archive_total = ft.Text('Loading database status', key='archive-total')
        self._build_buttons()
        self._build_banners()

        page.add(ft.Container(
            padding=20,
            content=ft.Column([
                self._header(),
                self.release_notice,
                self.setup_banner,
                self.browser_banner,
                self.offer_banner,
                self.notice,
                self.login_banner,
                ft.Divider(),
                ft.Text('Providers', size=20, weight=ft.FontWeight.BOLD),
                self.table.column,
                ft.Row([self.update_selected, self.update_all, self.stop_button], wrap=True),
                ft.Row([self.dry_run, self.rebuild], wrap=True),
                ft.Divider(),
                ft.Text('Progress', size=20, weight=ft.FontWeight.BOLD),
                self.progress,
                self.current,
                self.summary,
                ft.Divider(),
                ft.Text('Database', size=20, weight=ft.FontWeight.BOLD),
                self.archive_total,
                self.archive_path,
                ft.Row([self.open_archive, self.open_logs_button, self.tidy_button,
                        self.review_states_button], wrap=True),
                ft.ExpansionTile(title='Details', controls=[self.log], key='details'),
            ], spacing=12),
        ))
        self.selection_changed()

    def _header(self) -> ft.Row:
        """Title and tagline on the left, the dialogs' buttons beside them
        (`tight` rows: a full-width one would push them below)."""
        ver = releases.app_version()
        self.version_text = ft.Text(ver if ver == 'dev' else f'v{ver}',
                                    color=ft.Colors.ON_SURFACE_VARIANT, key='app-version')
        self.setup_button = ft.Button('Setup', on_click=self._setup_wizard, key='setup-wizard')
        self.settings_button = ft.Button('Settings', on_click=self._settings, key='settings')
        self.diagnostics_button = ft.Button('Diagnostics', on_click=self._diagnostics,
                                            key='diagnostics')
        return ft.Row([
            ft.Column([
                ft.Row([ft.Text('Reclaim My Chats', size=28, weight=ft.FontWeight.BOLD),
                        self.version_text],
                       vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=10, tight=True),
                ft.Text('Save and synchronize your AI conversations in a local database'),
            ], spacing=2, tight=True),
            ft.Row([self.setup_button, self.diagnostics_button, self.settings_button],
                   wrap=True, expand=True, alignment=ft.MainAxisAlignment.END),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER, key='header')

    def _build_buttons(self) -> None:
        self.update_selected = ft.FilledButton('Update selected', on_click=self._update_selected,
                                               key='update-selected')
        self.update_all = ft.Button('Update all', on_click=self._update_all, key='update-all')
        self.stop_button = ft.OutlinedButton('Stop', on_click=self._stop_run,
                                             key='stop-run', disabled=True)
        self.dry_run = ft.Button('Check for new chats', on_click=self._dry_run, key='dry-run')
        self.rebuild = ft.OutlinedButton('Download everything again',
                                         on_click=self._confirm_rebuild, key='rebuild')
        self.open_archive = ft.Button('Open database folder', on_click=self._open_archive,
                                      key='open-archive')
        self.open_logs_button = ft.Button('Open log folder', on_click=self.open_logs,
                                          key='open-logs')
        self.tidy_button = ft.Button('Tidy duplicates', on_click=self._tidy_dialog,
                                     key='tidy-database')
        self.review_states_button = ft.Button('Archived & deleted',
                                              on_click=self._archived_deleted_dialog,
                                              key='review-archived-deleted')

    def _build_banners(self) -> None:
        self.release_notice_text = ft.Text('', selectable=True, key='release-notice-text',
                                           color=ft.Colors.ON_SECONDARY_CONTAINER)
        self.release_notice = ft.Container(
            content=self.release_notice_text,
            bgcolor=ft.Colors.SECONDARY_CONTAINER, padding=10, border_radius=8,
            visible=False, key='release-notice')
        self.setup_banner_text = ft.Text(
            'New here or moving your database? Run First-run setup to choose providers, '
            'folders, and browser; it also finds a database already on this computer.',
            color=ft.Colors.ON_PRIMARY_CONTAINER, key='setup-banner-text', expand=True)
        self.setup_banner = ft.Container(
            content=ft.Row([
                self.setup_banner_text,
                ft.FilledButton('First-run setup', on_click=self._setup_wizard,
                                key='start-setup'),
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            bgcolor=ft.Colors.PRIMARY_CONTAINER, padding=12, border_radius=8,
            visible=False, key='setup-banner')
        self.browser_banner = self._browser_banner()
        self.offer_banner = self._offer_banner()
        self.notice_text = ft.Text('', selectable=True, key='notice-text',
                                   color=ft.Colors.ON_ERROR_CONTAINER)
        self.notice_actions = ft.Row([], wrap=True, key='notice-actions')
        self.notice = ft.Container(
            content=ft.Column([self.notice_text, self.notice_actions], spacing=10),
            bgcolor=ft.Colors.ERROR_CONTAINER, padding=14, border_radius=8,
            visible=False, key='notice')

    # The database's state

    def database_path(self) -> Path | None:
        """The database folder, or None while the settings file is invalid."""
        try:
            return config.archive_root(self.root)
        except config.SettingsError as exc:
            self.settings_error = exc
            return None

    async def refresh_archive(self, *, keep: tuple[str, ...] = ()) -> None:
        """Re-read settings and database state, then the saved chat counts
        (leaving a row whose status line starts with one of `keep`)."""
        archive = self.database_path()
        if archive is None or self.settings_error is not None:
            assert self.settings_error is not None
            self.show_settings_problem(self.settings_error)
            self.page.update()
            return
        self.archive_path.value = str(archive)
        try:
            state = await asyncio.to_thread(database.inspect, archive)
            infos = await asyncio.to_thread(status.scan, archive, checks_root=self.root)
        except Exception as exc:
            self.error(f'Could not read database status: {exc}')
            return
        first_use = state.kind in ('missing', 'empty') and config.uses_default_database(self.root)
        if state.usable or first_use:
            self._hide_notice()
        else:
            self.show_database_problem(state)
        self.setup_banner.visible = config.needs_first_run_setup(self.root) and not self.blocked
        self.refresh_browser_banner()
        self._refresh_offer_banner()
        self.archive_total.value = (
            f'{sum(i.chats + i.archived_chats + i.deleted_chats for i in infos):,} '
            'chats in the database')
        self.table.refresh(infos, self.enabled, keep)
        self.page.update()

    async def check_release_update(self, *, fetcher=None) -> None:
        """Check non-blockingly for a newer GitHub release and show a notice if found."""
        info = await asyncio.to_thread(releases.check_for_update, fetcher=fetcher)
        if info is not None:
            self.release_notice_text.value = f'New release available: v{info.version} ({info.url})'
            self.release_notice.visible = True
            self.page.update()

    async def run_startup_check_if_enabled(self) -> None:
        """Run a non-blocking update check on startup when opted in by settings."""
        if not self.blocked and self.enabled and config.check_on_startup(self.root):
            await self.runs.run(list(self.enabled), 'dry-run', no_login_wait=True)

    # Problems that stop runs, shown in the banner under the title

    def _show_notice(self, text: str, actions: list) -> None:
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
        self._show_notice(str(exc), [
            ft.Button('Open settings folder', key='notice-open-settings',
                      on_click=lambda _: self.open(exc.path.parent)),
            ft.FilledButton('Reset settings', key='notice-reset-settings',
                            on_click=self._reset_settings),
        ])

    def show_database_problem(self, state: database.DatabaseState) -> None:
        actions = []
        if state.kind == 'missing':
            actions.append(ft.FilledButton('Retry', key='notice-retry',
                                           on_click=self._retry))
        if state.kind in ('missing', 'empty', 'foreign', 'file'):
            actions.append(ft.Button('Choose folder', key='notice-choose-folder',
                                     on_click=self._settings))
        if state.kind in ('missing', 'empty'):
            actions.append(ft.Button('Create database here', key='notice-create-database',
                                     on_click=lambda _: self.confirm_create(state.path)))
        self._show_notice(state.message(), actions)

    async def _retry(self, _=None) -> None:
        await self.refresh_archive()

    async def _reset_settings(self, _=None) -> None:
        try:
            backup = config.reset(self.root)
        except OSError as exc:
            self.error(f'Could not reset the settings: {exc}')
            return
        self.settings_error = None
        self.reload_providers()
        await self.refresh_archive()
        if backup is not None:
            self.summary.value = (f'Settings reset to the defaults. The old file was kept as '
                                  f'{backup.name}.')
            self.page.update()

    def reload_providers(self) -> None:
        try:
            self.enabled = configured_providers(self.root)
        except config.SettingsError as exc:
            self.settings_error = exc
            self.enabled = []
        self.table.set_enabled(self.enabled)
        self.selection_changed()

    def confirm_create(self, path: Path, then=None) -> None:
        """Ask before creating a database, then run `then` (async) if given."""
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
            title='Create a new database?',
            content=ft.Text(f'This creates an empty Reclaim My Chats database in {path}. '
                            'If your existing database is on a drive or in a synced folder '
                            'that is not connected, cancel, connect it, and press Retry.'),
            actions=[ft.OutlinedButton('Cancel', on_click=lambda _: self.page.pop_dialog(),
                                       key='cancel-create-database'),
                     ft.FilledButton('Create database', on_click=create,
                                     key='confirm-create-database')]))

    def lock_dialog(self, exc: locks.LockedError) -> None:
        def remove(_=None) -> None:
            self.page.pop_dialog()
            try:
                locks.remove(exc.path)
            except OSError as error:
                self.error(f'Could not remove the lock: {error}')
                return
            self.summary.value = 'Lock removed. Start the update again.'
            self.page.update()

        actions: list[ft.Control] = [
            ft.OutlinedButton('Close', on_click=lambda _: self.page.pop_dialog(), key='close-lock')]
        if exc.removable:
            actions.append(ft.FilledButton('Remove lock', on_click=remove, key='remove-lock'))
        self.page.show_dialog(ft.AlertDialog(modal=True, title='Another run is using it',
                                             content=ft.Text(str(exc)), actions=actions))

    def error(self, message: str) -> None:
        self.page.show_dialog(ft.AlertDialog(
            title='Error', content=ft.Text(message),
            actions=[ft.Button('Close', on_click=lambda _: self.page.pop_dialog(),
                               key='close-error')]))

    # What can be pressed

    def selected(self) -> list[str]:
        return self.table.selected(self.enabled)

    def selection_changed(self, _=None) -> None:
        running = self.runs.running
        selected = bool(self.selected())
        busy = running or self.blocked
        self.update_selected.disabled = busy or not selected
        self.dry_run.disabled = busy or not selected
        self.rebuild.disabled = busy or not selected
        self.update_all.disabled = busy or not self.enabled
        self.stop_button.disabled = not running or self.runs.stopping
        self.table.set_busy(busy, self.enabled)
        # Settings cannot be edited while the settings file itself is broken.
        self.settings_button.disabled = running or self.settings_error is not None
        self.setup_button.disabled = running
        self.download_chromium_button.disabled = running
        self.tidy_button.disabled = busy
        self.review_states_button.disabled = busy
        self.page.update()

    def _stop_on_close(self, _=None) -> None:
        self.runs.stop_on_close()

    def _on_window_event(self, event) -> None:
        if getattr(event, 'type', None) == ft.WindowEventType.CLOSE:
            self._stop_on_close()

    # Buttons

    def _provider_action(self, provider: str, mode: str):
        async def act(_=None) -> None:
            await self.runs.run([provider], mode)
        return act

    async def _update_selected(self, _=None) -> None:
        await self.runs.run(self.selected(), 'update')

    async def _update_all(self, _=None) -> None:
        await self.runs.run(list(self.enabled), 'update')

    async def _dry_run(self, _=None) -> None:
        await self.runs.run(self.selected(), 'dry-run')

    def _confirm_rebuild(self, _=None) -> None:
        self.runs.confirm_rebuild()

    def _stop_run(self, _=None) -> None:
        self.runs.stop()

    async def _download_chromium(self, _=None) -> None:
        await self.runs.download_chromium()

    def _settings(self, _=None) -> None:
        self.settings_dialogs.show_settings()

    async def _setup_wizard(self, _=None) -> None:
        await self.settings_dialogs.show_setup()

    async def _diagnostics(self, _=None) -> None:
        await self.diagnostics.show()

    async def _tidy_dialog(self, _=None) -> None:
        await self.database_dialogs.tidy()

    async def _archived_deleted_dialog(self, _=None) -> None:
        await self.database_dialogs.archived_deleted()

    def open(self, path: Path) -> None:
        try:
            open_directory(path)
        except Exception as exc:
            self.error(str(exc))

    def _open_archive(self, _=None) -> None:
        path = self.database_path()
        if path is not None:
            self.open(path)

    def open_logs(self, _=None) -> None:
        folder = logs.log_dir(self.root)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.error(f'Could not open the log folder: {exc}')
            return
        self.open(folder)

    # Providers that became available after the settings were made

    def _offer_banner(self) -> ft.Container:
        self.offer_text = ft.Text('', color=ft.Colors.ON_SECONDARY_CONTAINER,
                                  key='offer-banner-text', expand=True)
        return ft.Container(
            content=banner_row(self.offer_text, [
                ft.FilledButton('Add', on_click=self._enable_offered, key='enable-offered'),
                ft.Button('Not now', on_click=self._dismiss_offered, key='dismiss-offered')]),
            bgcolor=ft.Colors.SECONDARY_CONTAINER, padding=12, border_radius=8,
            visible=False, key='offer-banner')

    def _refresh_offer_banner(self) -> None:
        """Offer, once each, providers the settings do not list that are here now
        (one added by an update, or a program installed since)."""
        try:
            self._offered = config.not_offered(self.root, ALL_PROVIDERS, present)
        except config.SettingsError:
            self._offered = []
        if self._offered:
            names = names_text([DISPLAY_NAMES[p] for p in self._offered])
            here = ', found on this computer' if not any(map(uses_browser, self._offered)) else ''
            self.offer_text.value = (f'Not in your providers yet: {names}{here}. '
                                     'Add them to your updates?')
        self.offer_banner.visible = bool(self._offered)

    def decided(self, enabled: list[str]) -> None:
        """Settings and Setup show every provider: those left unticked were
        decided, so the banner does not offer them back."""
        left_out = [p for p in ALL_PROVIDERS if p not in enabled]
        if left_out:
            config.record_offer(self.root, left_out, enable=False)

    async def _enable_offered(self, _=None) -> None:
        await self._record_offer(enable=True)

    async def _dismiss_offered(self, _=None) -> None:
        await self._record_offer(enable=False)

    async def _record_offer(self, *, enable: bool) -> None:
        names = list(self._offered)
        if not names or self.runs.running:
            return
        try:
            config.record_offer(self.root, names, enable=enable)
        except (OSError, ValueError) as exc:
            self.error(f'Could not save the settings: {exc}')
            return
        self.reload_providers()
        await self.refresh_archive()
        if enable:
            self.summary.value = (f'Added {names_text([DISPLAY_NAMES[p] for p in names])} '
                                  'to your providers.')
            self.page.update()

    # A computer without a usable browser

    def _browser_banner(self) -> ft.Container:
        self.browser_banner_text = ft.Text('', color=ft.Colors.ON_TERTIARY_CONTAINER,
                                           key='browser-banner-text', expand=True)
        self.download_chromium_button = ft.FilledButton(
            f'Download Chromium ({chromium.SIZE})', on_click=self._download_chromium,
            key='download-chromium')
        return ft.Container(
            content=banner_row(self.browser_banner_text, [
                self.download_chromium_button,
                ft.Button('Choose a browser', on_click=self._settings, key='choose-browser')]),
            bgcolor=ft.Colors.TERTIARY_CONTAINER, padding=12, border_radius=8,
            visible=False, key='browser-banner')

    def refresh_browser_banner(self) -> None:
        """Offer to download Chromium while an enabled provider needs a browser
        and none is found."""
        needed = any(uses_browser(name) for name in self.enabled)
        missing = needed and browser.available(self.root) is None
        if missing:
            sandboxed = browser.flatpak_browser()
            found = (f'{sandboxed} is installed as a Flatpak, which this app cannot use.'
                     if sandboxed else 'No Chrome or Chromium was found.')
            self.browser_banner_text.value = (
                f'{found} The web providers need a browser: Reclaim My Chats can download '
                'Chromium for this computer, or you can choose a browser in Settings.')
        self.browser_banner.visible = missing
