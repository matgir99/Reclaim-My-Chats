"""Settings view: full-page storage, browser, startup, and appearance preferences."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from ..core import autostart, chromium, config, database, discover, logs
from .text import browser_status_text
from .theme import apply_theme, card, collapsible_section, ft

if TYPE_CHECKING:
    from .window import ReclaimWindow


class SettingsView:
    """Replaces both the old Settings modal and the duplicate Setup modal."""

    def __init__(self, window: ReclaimWindow):
        assert ft is not None
        self.window = window
        self.dirty = False

        self.archive_field = ft.TextField(
            label='Database folder', expand=True, on_change=self._mark_dirty,
            key='settings-archive',
        )
        self.local_subdir_field = ft.TextField(
            label='Local coding agents subfolder (optional)',
            hint_text='e.g. Work computer — stores Antigravity, Claude Code & Codex separately',
            expand=True, on_change=self._mark_dirty, key='settings-local-subdir',
        )
        self.browse_archive_btn = ft.OutlinedButton(
            'Browse', icon=ft.Icons.FOLDER_OPEN,
            on_click=self._pick_archive, key='settings-browse-archive',
        )
        self.find_existing_btn = ft.TextButton(
            'Find existing database on this computer', icon=ft.Icons.SEARCH,
            on_click=self._find_existing, key='settings-find-existing',
        )
        self.found_column = ft.Column([], spacing=6, visible=False, key='settings-found-list')

        self.archived_action_dropdown = ft.Dropdown(
            value='move', width=260, dense=True,
            options=[
                ft.DropdownOption(key='move', text='Keep backup in _Archived folder'),
                ft.DropdownOption(key='keep', text='Keep backup in active folder'),
                ft.DropdownOption(key='delete', text='Delete local copy too'),
            ],
            on_select=self._change_archived_action,
            key='settings-archived-action',
        )
        self.archived_delete_note = ft.Text(
            'Newly archived chats will be permanently removed from your database on Sync.',
            size=11, color=ft.Colors.ERROR, visible=False, key='settings-archived-delete-note',
        )
        self.deleted_action_dropdown = ft.Dropdown(
            value='move', width=260, dense=True,
            options=[
                ft.DropdownOption(key='move', text='Keep backup in _Deleted folder'),
                ft.DropdownOption(key='keep', text='Keep backup in active folder'),
                ft.DropdownOption(key='delete', text='Delete local copy too'),
            ],
            on_select=self._change_deleted_action,
            key='settings-deleted-action',
        )
        self.deleted_delete_note = ft.Text(
            'Confirmed deleted chats will be permanently removed from your database on Sync.',
            size=11, color=ft.Colors.ERROR, visible=False, key='settings-deleted-delete-note',
        )

        self.browser_status = ft.Text(browser_status_text(window.root), size=13,
                                      selectable=True, key='settings-chrome-status', expand=True)
        self.download_chromium_btn = ft.FilledButton(
            f'Download Chromium ({chromium.SIZE})', icon=ft.Icons.DOWNLOAD,
            on_click=self._download_chromium, visible=False, key='settings-download-chromium',
        )
        self.chrome_field = ft.TextField(
            label='Custom Chromium browser path (optional)',
            hint_text='Chrome, Edge, Brave, Vivaldi, or Chromium — leave blank for auto-detection',
            expand=True, on_change=self._mark_dirty, key='settings-chrome-path',
        )
        self.timeout_field = ft.TextField(
            label='Browser sign-in wait (seconds)',
            hint_text='120', width=220, on_change=self._mark_dirty,
            key='settings-login-timeout',
        )
        self.profile_field = ft.TextField(
            label='Browser session folder (optional)',
            hint_text=f'Default: {window.root / ".playwright-profile"}',
            expand=True, on_change=self._mark_dirty, key='settings-profile',
        )
        self.browse_profile_btn = ft.OutlinedButton(
            'Browse', icon=ft.Icons.FOLDER_OPEN,
            on_click=self._pick_profile, key='settings-browse-profile',
        )

        self.startup_check = ft.Switch(
            label='Check for new chats quietly on startup',
            value=True, on_change=self._mark_dirty, key='settings-check-on-startup',
        )
        self.autostart_check = ft.Switch(
            label='Start Reclaim My Chats when I sign in to this computer',
            value=False, on_change=self._mark_dirty, key='settings-start-at-login',
        )
        self.theme_picker = ft.SegmentedButton(
            selected={'system'},
            segments=[
                ft.Segment(value='system', label=ft.Text('System'),
                           icon=ft.Icon(ft.Icons.BRIGHTNESS_AUTO)),
                ft.Segment(value='light', label=ft.Text('Light'),
                           icon=ft.Icon(ft.Icons.LIGHT_MODE)),
                ft.Segment(value='dark', label=ft.Text('Dark'),
                           icon=ft.Icon(ft.Icons.DARK_MODE)),
            ],
            on_change=self._change_theme,
            key='settings-theme',
        )

        self.save_btn = ft.FilledButton(
            'Save changes', icon=ft.Icons.CHECK_CIRCLE,
            on_click=self._save, key='save-settings',
        )
        self.saved_note = ft.Text('', size=12, color=ft.Colors.ON_SURFACE_VARIANT,
                                  selectable=True, key='settings-saved-note')
        self.root = self._build_layout()

    def _build_layout(self) -> Any:
        assert ft is not None
        header = ft.Row([
            ft.Column([
                ft.Text('Settings', size=24, weight=ft.FontWeight.BOLD),
                ft.Text('Storage folders, browser setup, startup behavior, and appearance',
                        size=13, color=ft.Colors.ON_SURFACE_VARIANT),
            ], spacing=2, expand=True),
            ft.Row([self.saved_note, self.save_btn], spacing=10,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER, tight=True),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER)

        storage_card = card(ft.Column([
            ft.Text('Storage', size=15, weight=ft.FontWeight.W_600),
            ft.Row([self.archive_field, self.browse_archive_btn], spacing=8),
            ft.Row([self.local_subdir_field]),
            ft.Row([self.find_existing_btn]),
            self.found_column,
        ], spacing=10), key='settings-storage-card')

        lifecycle_card = card(ft.Column([
            ft.Text('Archived & deleted chats', size=15, weight=ft.FontWeight.W_600),
            ft.Text(
                'Choose what Sync does to your saved local backup when you archive or delete a '
                'chat in a source app.',
                size=12, color=ft.Colors.ON_SURFACE_VARIANT,
            ),
            ft.Row([
                ft.Column([
                    ft.Text('When a chat is archived in a source app', size=13,
                            weight=ft.FontWeight.W_500),
                    ft.Text('Applies on Sync when a source marks a saved chat as archived',
                            size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    self.archived_delete_note,
                ], spacing=1, expand=True),
                self.archived_action_dropdown,
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=12),
            ft.Row([
                ft.Column([
                    ft.Text('When a chat is deleted in a source app', size=13,
                            weight=ft.FontWeight.W_500),
                    ft.Text('Applies on Sync when a source confirms a saved chat was deleted',
                            size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    self.deleted_delete_note,
                ], spacing=1, expand=True),
                self.deleted_action_dropdown,
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=12),
        ], spacing=10), key='settings-lifecycle-card')

        advanced_session = collapsible_section(
            'Advanced: Browser session folder',
            'Reuse saved browser logins from another Reclaim installation',
            ft.Row([self.profile_field, self.browse_profile_btn], spacing=8),
            self.window.page,
            key='settings-advanced-session',
        )
        browser_card = card(ft.Column([
            ft.Text('Browser & sign-in', size=15, weight=ft.FontWeight.W_600),
            ft.Row([self.browser_status, self.download_chromium_btn], spacing=10,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Row([self.chrome_field]),
            ft.Row([self.timeout_field]),
            advanced_session,
        ], spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            key='settings-browser-card')

        behavior_card = card(ft.Column([
            ft.Text('Behavior & appearance', size=15, weight=ft.FontWeight.W_600),
            self.startup_check,
            ft.Text('Updates new-chat badges quietly on the Sync screen without popping up modals.',
                    size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            self.autostart_check,
            ft.Row([
                ft.Text('Theme', size=13, weight=ft.FontWeight.W_500, expand=True),
                self.theme_picker,
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=10), key='settings-behavior-card')

        body = ft.Column([storage_card, lifecycle_card, browser_card, behavior_card],
                         spacing=14, scroll=ft.ScrollMode.AUTO, expand=True,
                         horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        return ft.Column([header, body], spacing=14, expand=True,
                         horizontal_alignment=ft.CrossAxisAlignment.STRETCH, key='view-settings')

    def load_values(self) -> None:
        """Populate controls from `.reclaim.json` without raising on broken config."""
        window = self.window
        try:
            raw = config.load(window.root)
        except config.SettingsError:
            return
        self.archive_field.value = str(window.database_path() or config.default_archive(window.root))
        self.local_subdir_field.value = str(raw.get('local_agents_subdir') or '')
        self.profile_field.value = str(raw.get('profile') or '')
        self.chrome_field.value = str(raw.get('chrome_path') or '')
        self.timeout_field.value = str(raw.get('login_timeout') or config.DEFAULT_LOGIN_TIMEOUT)
        self.startup_check.value = config.check_on_startup(window.root)
        self.autostart_check.value = config.start_at_login(window.root)
        self.theme_picker.selected = {config.theme(window.root)}
        self.archived_action_dropdown.value = config.archived_action(window.root)
        self.deleted_action_dropdown.value = config.deleted_action(window.root)
        self._update_delete_notes()
        self.dirty = False
        self.saved_note.value = ''
        self.refresh_browser_status()

    def _mark_dirty(self, _=None) -> None:
        self.dirty = True
        self.saved_note.value = 'Unsaved changes'

    def _update_delete_notes(self) -> None:
        self.archived_delete_note.visible = self.archived_action_dropdown.value == 'delete'
        self.deleted_delete_note.visible = self.deleted_action_dropdown.value == 'delete'

    def refresh_browser_status(self) -> None:
        self.browser_status.value = browser_status_text(self.window.root)
        avail = self.window.browser_available()
        self.download_chromium_btn.visible = avail is None

    def set_busy(self, running: bool) -> None:
        disabled = running or self.window.settings_error is not None
        self.save_btn.disabled = disabled
        self.archived_action_dropdown.disabled = disabled
        self.deleted_action_dropdown.disabled = disabled
        self.download_chromium_btn.disabled = running

    async def pick_folder(self, field: Any, title: str) -> None:
        assert ft is not None
        try:
            picked = await ft.FilePicker().get_directory_path(dialog_title=title)
        except Exception as exc:
            self.window.error(f'Folder picker unavailable: {exc}. Enter the path directly.')
            return
        if picked:
            field.value = picked
            if field in (self.archive_field, self.profile_field):
                self._mark_dirty()
            self.window.page.update()

    async def _pick_archive(self, _=None) -> None:
        await self.pick_folder(self.archive_field, 'Choose database folder')

    async def _pick_profile(self, _=None) -> None:
        await self.pick_folder(self.profile_field, 'Choose browser session folder')

    async def _download_chromium(self, _=None) -> None:
        self.window.navigate('sync')
        await self.window.runs.download_chromium()

    async def _find_existing(self, _=None) -> None:
        assert ft is not None
        window = self.window
        self.found_column.visible = True
        self.found_column.controls = [
            ft.Text('Searching this computer…', size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        ]
        window.page.update()
        try:
            found = await asyncio.to_thread(discover.find, window.root)
        except Exception as exc:
            with contextlib.suppress(OSError):
                logs.get_logger(window.root).warning('Searching for databases failed: %s', exc)
            found = []
        if not found:
            self.found_column.controls = [
                ft.Text('No other Reclaim databases were found on this computer.',
                        size=12, color=ft.Colors.ON_SURFACE_VARIANT)
            ]
            window.page.update()
            return
        rows: list[Any] = []
        for i, item in enumerate(found[:4]):
            def use(entry: discover.Found):
                def handler(_=None) -> None:
                    self.archive_field.value = str(entry.database)
                    if entry.profile is not None:
                        self.profile_field.value = str(entry.profile)
                    if entry.local_agents_subdir is not None or entry.home is not None:
                        self.local_subdir_field.value = entry.local_agents_subdir or ''
                    self._mark_dirty()
                    window.page.update()
                return handler

            login = f' · session: {entry_profile}' if (entry_profile := item.profile) else ''
            rows.append(ft.Row([
                ft.Text(f'{item.database} ({item.chats:,} chats{login})',
                        size=12, selectable=True, expand=True, key=f'settings-found-text-{i}'),
                ft.OutlinedButton('Use this', on_click=use(item), key=f'settings-found-{i}'),
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=8))
        self.found_column.controls = rows
        window.page.update()

    def _save_lifecycle_action(self, *, archived_action: str | None = None,
                               deleted_action: str | None = None) -> None:
        try:
            config.update(self.window.root, archived_action=archived_action,
                          deleted_action=deleted_action)
        except (OSError, ValueError) as exc:
            self.window.error(str(exc))
            return
        self.window.settings_error = None
        self._update_delete_notes()
        self.saved_note.value = 'Saved'
        self.window.page.update()

    def _change_archived_action(self, e) -> None:
        self._save_lifecycle_action(archived_action=e.control.value or 'move')

    def _change_deleted_action(self, e) -> None:
        self._save_lifecycle_action(deleted_action=e.control.value or 'move')

    def _change_theme(self, e) -> None:
        chosen = next(iter(e.control.selected), 'system')
        apply_theme(self.window.page, chosen)
        with contextlib.suppress(OSError, ValueError):
            config.update(self.window.root, theme=chosen)
        self.window.page.update()

    async def _save(self, _=None) -> None:
        await self.save_settings(
            archive=(self.archive_field.value or '').strip(),
            local_agents_subdir=(self.local_subdir_field.value or '').strip(),
            profile=(self.profile_field.value or '').strip(),
            chrome_path=(self.chrome_field.value or '').strip(),
            login_timeout=(self.timeout_field.value or '').strip(),
            check_on_startup=bool(self.startup_check.value),
            start_at_login=bool(self.autostart_check.value),
            theme=next(iter(self.theme_picker.selected), 'system'),
            archived_action=self.archived_action_dropdown.value or 'move',
            deleted_action=self.deleted_action_dropdown.value or 'move',
        )

    @staticmethod
    def _parse_login_timeout(login_timeout: str | int) -> int | None:
        try:
            timeout = int(str(login_timeout).strip() or config.DEFAULT_LOGIN_TIMEOUT)
        except ValueError:
            return None
        return timeout if timeout >= 30 else None

    async def _commit_settings(self, *, choice: str | None, local_agents_subdir: str | None,
                               profile: str, chrome_path: str,
                               login_timeout: int, check_on_startup: bool | None,
                               start_at_login: bool | None, theme: str | None,
                               archived_action: str | None,
                               deleted_action: str | None) -> None:
        window = self.window
        try:
            config.update(
                window.root, archive=choice, local_agents_subdir=local_agents_subdir,
                profile=profile, chrome_path=chrome_path,
                login_timeout=login_timeout, check_on_startup=check_on_startup,
                start_at_login=start_at_login, theme=theme,
                archived_action=archived_action, deleted_action=deleted_action,
            )
            if start_at_login is not None:
                with contextlib.suppress(OSError):
                    autostart.set_autostart(start_at_login)
        except (OSError, ValueError) as exc:
            window.error(str(exc))
            return
        window.settings_error = None
        self.dirty = False
        self._update_delete_notes()
        self.saved_note.value = 'Saved'
        if theme is not None:
            apply_theme(window.page, theme)
        window.reload_providers()
        await window.refresh_archive()
        self.refresh_browser_status()
        window.page.update()

    async def save_settings(self, *, archive: str,
                            local_agents_subdir: str | None = None,
                            profile: str = '', chrome_path: str = '',
                            login_timeout: str | int = config.DEFAULT_LOGIN_TIMEOUT,
                            check_on_startup: bool | None = None,
                            start_at_login: bool | None = None,
                            theme: str | None = None,
                            archived_action: str | None = None,
                            deleted_action: str | None = None) -> None:
        window = self.window
        if not archive:
            window.error('Choose a database folder.')
            return
        if local_agents_subdir is not None and (
                err := config._validate_local_subdir(local_agents_subdir)):
            window.error(f'Local coding agents subfolder {err}.')
            return
        timeout = self._parse_login_timeout(login_timeout)
        if timeout is None:
            window.error('Sign-in wait must be a whole number of at least 30 seconds.')
            return
        target = config.resolve_folder(window.root, archive)
        choice = None if target == config.default_archive(window.root) else archive
        state = await asyncio.to_thread(database.inspect, target)
        if state.kind in ('foreign', 'newer', 'file'):
            window.error(state.message())
            return

        async def commit() -> None:
            await self._commit_settings(
                choice=choice, local_agents_subdir=local_agents_subdir,
                profile=profile, chrome_path=chrome_path, login_timeout=timeout,
                check_on_startup=check_on_startup, start_at_login=start_at_login,
                theme=theme, archived_action=archived_action, deleted_action=deleted_action,
            )

        if state.kind in ('missing', 'empty') and choice is not None:
            window.confirm_create(target, then=commit)
            return
        await commit()
