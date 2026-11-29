"""The Settings and Setup dialogs, which share the folder and browser fields.

Setup is for a first start or a move: the browser it found, the folders and
the providers, and it can go straight on to logging in. Settings has every
option. Both keep the database folder a database only after the user agrees
to create one (`window.confirm_create`).
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import autostart, config, database, discover, locks, logs, tidy
from ..core.service import ALL_PROVIDERS
from .parts import ft, provider_grid
from .text import DISPLAY_NAMES, browser_status_text

if TYPE_CHECKING:
    from .window import ReclaimWindow


@dataclass
class _Fields:
    """The fields Settings and Setup both have; keys start with the dialog's name."""
    archive: ft.TextField
    profile: ft.TextField
    chrome: ft.TextField
    providers: dict[str, ft.Checkbox]

    def chosen(self) -> list[str]:
        return [name for name in ALL_PROVIDERS if self.providers[name].value]


class SettingsDialogs:
    def __init__(self, window: ReclaimWindow):
        self.window = window

    def _load(self) -> dict[str, Any] | None:
        """The settings file, or None after showing why it cannot be used."""
        window = self.window
        try:
            return config.load(window.root)
        except config.SettingsError as exc:
            window.settings_error = exc
            window.show_settings_problem(exc)
            return None

    def _fields(self, prefix: str, raw: dict[str, Any], ticked) -> _Fields:
        window = self.window
        return _Fields(
            archive=ft.TextField(
                label='Database folder',
                value=str(window.database_path() or config.default_archive(window.root)),
                key=f'{prefix}-archive', expand=True),
            profile=ft.TextField(
                label='Login data folder (optional)', value=str(raw.get('profile') or ''),
                hint_text=f'Default: {window.root / ".playwright-profile"}',
                key=f'{prefix}-profile', expand=True),
            chrome=ft.TextField(
                label='Chrome or Chromium location (optional)',
                value=str(raw.get('chrome_path') or ''),
                hint_text='Default: automatic detection', key=f'{prefix}-chrome-path'),
            providers={name: ft.Checkbox(label=DISPLAY_NAMES[name], value=name in ticked,
                                         key=f'{prefix}-{name}')
                       for name in ALL_PROVIDERS})

    def _folder_rows(self, prefix: str, fields: _Fields) -> list[ft.Control]:
        async def pick_archive(_=None) -> None:
            await self.pick_folder(fields.archive, 'Choose database folder')

        async def pick_profile(_=None) -> None:
            await self.pick_folder(fields.profile, 'Choose login data folder')

        return [ft.Row([fields.archive, ft.Button('Browse', on_click=pick_archive,
                                                  key=f'{prefix}-browse-archive')]),
                ft.Row([fields.profile, ft.Button('Browse', on_click=pick_profile,
                                                  key=f'{prefix}-browse-profile')])]

    async def pick_folder(self, field, title: str) -> None:
        """Fill `field` with a folder chosen in the system dialog."""
        try:
            picked = await ft.FilePicker().get_directory_path(dialog_title=title)
        except Exception as exc:
            self.window.error(f'Directory picker unavailable: {exc}. Enter the path above.')
            return
        if picked:
            field.value = picked
            self.window.page.update()

    async def _check_folder(self, enabled: list[str],
                            archive: str) -> tuple[Path, str | None, database.DatabaseState] | None:
        """The chosen database folder, the value to save for it (None for the
        default, which may then be created on first use) and its state; None
        after showing why it cannot be used."""
        window = self.window
        if not enabled or not archive:
            window.error('Choose at least one provider and a database folder.')
            return None
        target = config.resolve_folder(window.root, archive)
        choice = None if target == config.default_archive(window.root) else archive
        state = await asyncio.to_thread(database.inspect, target)
        if state.kind in ('foreign', 'newer', 'file'):
            window.error(state.message())
            return None
        return target, choice, state

    async def _saved(self) -> None:
        window = self.window
        window.settings_error = None
        window.reload_providers()
        await window.refresh_archive()

    # Settings: every option

    def show_settings(self) -> None:
        window = self.window
        raw = self._load()
        if raw is None:
            return
        fields = self._fields('settings', raw, window.enabled)
        kimi_field = ft.Dropdown(
            label='Kimi region', value=config.kimi_region(window.root),
            options=[ft.DropdownOption(key='international', text='International (kimi.ai)'),
                     ft.DropdownOption(key='mainland', text='Mainland China (kimi.com)')],
            key='settings-kimi-region')
        timeout_field = ft.TextField(
            label='Login wait (seconds)',
            value=str(raw.get('login_timeout') or config.DEFAULT_LOGIN_TIMEOUT),
            key='settings-login-timeout')
        startup_check = ft.Checkbox(label='Check for new chats when the app starts',
                                    value=config.check_on_startup(window.root),
                                    key='settings-check-on-startup')
        autostart_check = ft.Checkbox(label='Start Reclaim My Chats when I log in',
                                      value=config.start_at_login(window.root),
                                      key='settings-start-at-login')
        retire_check = ft.Checkbox(
            label='Replace older copies of a chat automatically after an update',
            value=config.retire_older_copies(window.root), key='settings-retire-older-copies')
        # A checkbox's label does not wrap: longer than the dialog is wide, it
        # overflows, which Flutter reports as an error (the device test fails).
        compress_check = ft.Checkbox(
            label='Compress each chat’s raw.json (about a sixth of the size)',
            value=config.compress_raw(window.root), key='settings-compress-raw')

        async def save(_=None) -> None:
            await self.save_settings(
                fields.chosen(), fields.archive.value.strip(), fields.profile.value.strip(),
                kimi_region=kimi_field.value or 'international',
                chrome_path=(fields.chrome.value or '').strip(),
                login_timeout=(timeout_field.value or '').strip(),
                check_on_startup=bool(startup_check.value),
                start_at_login=bool(autostart_check.value),
                retire_older_copies=bool(retire_check.value),
                compress_raw=bool(compress_check.value))

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            title='Settings',
            content=ft.Container(width=570, content=ft.Column([
                ft.Text('Enabled providers'),
                provider_grid(fields.providers.values()),
                *self._folder_rows('settings', fields),
                ft.Text('The login data folder stores browser login sessions. Leave it '
                        'blank to use this app’s folder.'),
                kimi_field,
                fields.chrome,
                timeout_field,
                startup_check,
                autostart_check,
                retire_check,
                compress_check,
            ], scroll=ft.ScrollMode.AUTO, height=430)),
            actions=[ft.OutlinedButton('Cancel', on_click=lambda _: window.page.pop_dialog(),
                                       key='settings-cancel'),
                     ft.FilledButton('Save', on_click=save, key='save-settings')]))

    async def save_settings(self, enabled: list[str], archive: str, profile: str, *,
                            kimi_region: str = 'international', chrome_path: str = '',
                            login_timeout: str | int = config.DEFAULT_LOGIN_TIMEOUT,
                            check_on_startup: bool | None = None,
                            start_at_login: bool | None = None,
                            retire_older_copies: bool | None = None,
                            compress_raw: bool | None = None) -> None:
        """Check the chosen database folder, then save. A new or empty folder
        becomes a database only after the user confirms. Turning on
        compression offers to compress the raw.json files saved before."""
        window = self.window
        if not enabled or not archive:
            window.error('Choose at least one provider and a database folder.')
            return
        try:
            timeout = int(str(login_timeout).strip() or config.DEFAULT_LOGIN_TIMEOUT)
        except ValueError:
            timeout = 0
        if timeout < 30:
            window.error('Login wait must be a whole number of at least 30 seconds.')
            return
        checked = await self._check_folder(enabled, archive)
        if checked is None:
            return
        target, choice, state = checked
        compressing = bool(compress_raw) and not config.compress_raw(window.root)

        async def commit() -> None:
            try:
                config.save(window.root, providers=enabled, archive=choice, profile=profile,
                            kimi_region=kimi_region, chrome_path=chrome_path,
                            login_timeout=timeout, check_on_startup=check_on_startup,
                            start_at_login=start_at_login,
                            retire_older_copies=retire_older_copies,
                            compress_raw=compress_raw)
                window.decided(enabled)
                if start_at_login is not None:
                    with contextlib.suppress(OSError):
                        autostart.set_autostart(start_at_login)
            except (OSError, ValueError) as exc:
                window.error(str(exc))
                return
            await self._saved()
            if compressing:
                await self._offer_compression()

        window.page.pop_dialog()
        if state.kind in ('missing', 'empty') and choice is not None:
            window.confirm_create(target, then=commit)
            return
        await commit()

    async def _offer_compression(self) -> None:
        """Offer to compress the raw.json files saved before compression was on."""
        window = self.window
        archive = window.database_path()
        if archive is None or not database.inspect(archive).usable:
            return
        files = await asyncio.to_thread(tidy.plain_raw_files, archive)
        if not files:
            return
        size = await asyncio.to_thread(lambda: sum(f.stat().st_size for f in files) / 1e6)

        async def compress(_=None) -> None:
            window.page.pop_dialog()
            await self._compress(archive, files)

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            title='Compress the raw.json files saved before?',
            content=ft.Text(f'{len(files):,} chats have a raw.json, {size:,.0f} MB in all. '
                            'Compressing replaces each with raw.json.gz, which holds the same '
                            'content in about a sixth of the space. Chats saved from now on are '
                            'compressed either way.'),
            actions=[ft.OutlinedButton('Not now', on_click=lambda _: window.page.pop_dialog(),
                                       key='compress-later'),
                     ft.FilledButton('Compress', on_click=compress, key='compress-existing')]))

    async def _compress(self, archive: Path, files: list[Path]) -> None:
        window, runs = self.window, self.window.runs

        def work() -> tuple[int, int]:
            with locks.hold(archive, 'update'):
                return tidy.compress_raw_files(archive, files)

        runs.set_running(True)
        runs.current.value = 'Compressing raw.json files...'
        window.page.update()
        try:
            count, saved = await asyncio.to_thread(work)
        except locks.LockedError as exc:
            window.lock_dialog(exc)
            return
        except OSError as exc:
            window.error(f'Could not compress the raw.json files: {exc}')
            return
        finally:
            runs.current.value = 'Ready'
            runs.set_running(False)
        runs.summary.value = (f'Compressed {count:,} raw.json files; the database is '
                              f'{saved / 1e6:,.0f} MB smaller.')
        window.page.update()

    # Setup: a first start, or a move to another computer or folder

    async def show_setup(self) -> None:
        """The browser found, the folders and the providers; then save, and log
        in. A database found elsewhere on this computer is offered first."""
        window = self.window
        raw = self._load()
        if raw is None:
            return
        try:
            found = await asyncio.to_thread(discover.find, window.root)
        except Exception as exc:  # an extra: Setup opens without it
            with contextlib.suppress(OSError):
                logs.get_logger(window.root).warning(
                    'Looking for a database on this computer failed: %s', exc)
            found = []
        ticked = raw.get('providers') or window.enabled or ALL_PROVIDERS
        fields = self._fields('setup', raw, ticked)

        def save(login_after: bool):
            async def handler(_=None) -> None:
                await self.apply_setup(fields.chosen(), fields.archive.value.strip(),
                                       fields.profile.value.strip(),
                                       (fields.chrome.value or '').strip(),
                                       login_after=login_after)
            return handler

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            title='Setup Reclaim My Chats',
            content=ft.Container(width=580, content=ft.Column([
                *self._found_rows(found, fields),
                ft.Text(browser_status_text(window.root), key='setup-chrome-status'),
                *self._folder_rows('setup', fields),
                fields.chrome,
                ft.Text('Providers to synchronize'),
                provider_grid(fields.providers.values()),
            ], scroll=ft.ScrollMode.AUTO, height=430)),
            actions=[
                ft.OutlinedButton('Cancel', on_click=lambda _: window.page.pop_dialog(),
                                  key='setup-cancel'),
                ft.Button('Save setup', on_click=save(False), key='setup-save'),
                ft.FilledButton('Save & log in', on_click=save(True), key='setup-save-login'),
            ]))

    def _found_rows(self, found: list[discover.Found], fields: _Fields) -> list[ft.Control]:
        """A row per database found on this computer, with Use this."""
        if not found:
            return []

        def use(item: discover.Found):
            def handler(_=None) -> None:
                fields.archive.value = str(item.database)
                if item.profile is not None:
                    fields.profile.value = str(item.profile)
                self.window.page.update()
            return handler

        rows: list[ft.Control] = [ft.Text('Found on this computer', weight=ft.FontWeight.BOLD)]
        for i, item in enumerate(found[:3]):
            login = f'\nLogin data: {item.profile}' if item.profile else ''
            rows.append(ft.Row([
                ft.Text(f'{item.database} · {item.chats:,} chats{login}', selectable=True,
                        expand=True, key=f'setup-found-text-{i}'),
                ft.Button('Use this', on_click=use(item), key=f'setup-found-{i}')]))
        return rows

    async def apply_setup(self, enabled: list[str], archive: str, profile: str,
                          chrome_path: str, *, login_after: bool) -> None:
        window = self.window
        checked = await self._check_folder(enabled, archive)
        if checked is None:
            return
        target, choice, state = checked
        window.page.pop_dialog()
        try:
            if state.kind in ('missing', 'empty'):
                await asyncio.to_thread(database.init, target)
            config.save(window.root, providers=enabled, archive=choice,
                        profile=profile, chrome_path=chrome_path)
            window.decided(enabled)
        except (database.DatabaseError, OSError, ValueError) as exc:
            window.error(str(exc))
            return
        await self._saved()
        if login_after:
            await window.runs.run(enabled, 'check')
