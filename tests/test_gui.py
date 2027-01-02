"""Offline Flet GUI control tests with a fake controller."""

from __future__ import annotations

import inspect
import os
import sys
import tempfile
import unittest
from datetime import datetime
from functools import partial
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import patch

from reclaim import gui
from reclaim.core import (autostart, browser, chromium, config, database, discover,
                          locks, logs, releases, status)
from reclaim.core.events import ProgressEvent
from reclaim.core.service import ALL_PROVIDERS, RunSummary, uses_browser
from reclaim.gui import text as gui_text
from reclaim.gui import window as gui_window

_LOCAL = tempfile.TemporaryDirectory()
_LOCAL_ENV = patch.dict('os.environ', {
    'RECLAIM_ANTIGRAVITY_DIR': str(Path(_LOCAL.name) / 'antigravity'),
    'RECLAIM_CLAUDE_CODE_DIR': str(Path(_LOCAL.name) / 'claude'),
    'RECLAIM_CODEX_DIR': str(Path(_LOCAL.name) / 'codex'),
})
_NOTHING_FOUND = patch.object(discover, 'find', return_value=[])


def setUpModule():
    for folder in ('antigravity/conversations', 'claude/projects', 'codex/sessions'):
        (Path(_LOCAL.name) / folder).mkdir(parents=True, exist_ok=True)
    _LOCAL_ENV.start()
    _NOTHING_FOUND.start()


def tearDownModule():
    _NOTHING_FOUND.stop()
    _LOCAL_ENV.stop()
    _LOCAL.cleanup()


class _Window:
    on_event: Any = None


class _Page:
    def __init__(self):
        self.window = _Window()
        self.controls = []
        self.dialog = None
        self.on_disconnect: Any = None
        self.on_close: Any = None
        self.theme: Any = None
        self.dark_theme: Any = None
        self.theme_mode: Any = None

    def add(self, *controls):
        self.controls.extend(controls)

    def update(self, *_):
        pass

    def show_dialog(self, dialog):
        self.dialog = dialog

    def pop_dialog(self):
        previous = self.dialog
        self.dialog = None
        return previous


def by_key(root, key: str) -> Any:
    """Find the control under `root` carrying `key`."""
    stack = [root]
    while stack:
        control = stack.pop()
        if getattr(control, 'key', None) == key:
            return control
        for attr in ('content', 'controls', 'actions', 'items'):
            child = getattr(control, attr, None)
            if isinstance(child, list):
                stack.extend(child)
            elif child is not None and not isinstance(child, str):
                stack.append(child)
    raise LookupError(key)


async def press(control: Any) -> None:
    """Invoke a control's click handler (async or sync)."""
    res = control.on_click(None)
    if inspect.isawaitable(res):
        await res


class _Controller:
    busy = False

    def __init__(self, fail=False):
        self.calls = []
        self.capture_calls = []
        self.only_ids = None
        self.only_ids_by_provider = None
        self.stopped = False
        self.brought_forward = False
        self.fail = fail

    def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
            only_ids_by_provider=None):
        self.calls.append((list(providers), mode))
        if only_ids is not None:
            self.only_ids = list(only_ids)
        if only_ids_by_provider is not None:
            self.only_ids_by_provider = {k: list(v) for k, v in only_ids_by_provider.items()}
        assert sink is not None
        sink(ProgressEvent('run_started', total=len(providers), message=mode))
        sink(ProgressEvent('provider_started', providers[0], current=1, total=len(providers)))
        sink(ProgressEvent('chat_started', providers[0], 'Example', 1, 1))
        sink(ProgressEvent('error' if self.fail else 'chat_completed',
                           providers[0], 'Example', 1, 1,
                           'Synthetic failure' if self.fail else ''))
        sink(ProgressEvent('provider_completed', providers[0], current=1,
                           total=len(providers),
                           message='exit 2' if self.fail else 'exit 0'))
        sink(ProgressEvent('run_completed', current=len(providers),
                           total=len(providers),
                           message='exit 2' if self.fail else 'exit 0'))
        return RunSummary(((providers[0], 2 if self.fail else 0),))

    def capture(self, provider, url, sink=None, destination=None):
        self.capture_calls.append((provider, url, destination))
        assert sink is not None
        path = Path(destination or (Path(tempfile.gettempdir()) / f'{provider}-capture.json'))
        sink(ProgressEvent('run_started', total=1, message='capture'))
        sink(ProgressEvent('provider_started', provider, current=1, total=1))
        sink(ProgressEvent('captured', provider, message='1 response recorded', detail=str(path)))
        sink(ProgressEvent('provider_completed', provider, current=1, total=1, message='exit 0'))
        sink(ProgressEvent('run_completed', current=1, total=1, message='exit 0'))
        return RunSummary(((provider, 0),))

    def install_browser(self, sink=None):
        self.calls.append(([], 'install-browser'))
        assert sink is not None
        sink(ProgressEvent('notice', message='Downloaded 40% of 199.3 MiB'))
        if self.fail:
            raise browser.BrowserUnavailableError('Chromium could not be downloaded: offline')
        return '/cache/ms-playwright/chromium-1/chrome-linux64/chrome'

    def stop(self) -> None:
        self.stopped = True

    def bring_browser_forward(self) -> bool:
        self.brought_forward = True
        return True


class _EventObj:
    def __init__(self, control):
        self.control = control


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGui(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        database.init(config.default_archive(self.root))
        self.page = _Page()
        self.controller = _Controller()
        self.notify_patch = patch.object(autostart, 'notify_desktop', return_value=True)
        self.notify_mock = self.notify_patch.start()
        self.window = gui.ReclaimWindow(self.page, self.root, self.controller)
        await self.window.refresh_archive()

    async def asyncTearDown(self):
        self.notify_patch.stop()
        logs.close_logger()
        self.temp.cleanup()

    async def test_without_a_browser_the_window_offers_to_download_chromium(self):
        with (patch.object(browser, 'available', return_value=None),
              patch.object(browser, 'flatpak_browser', return_value='Google Chrome')):
            await self.window.refresh_archive()
        self.assertTrue(self.window.browser_banner.visible)
        self.assertIn('Google Chrome is installed as a Flatpak',
                      self.window.browser_banner_text.value)
        self.assertIn(chromium.SIZE, str(self.window.download_chromium_button.content))

        found = '/cache/ms-playwright/chromium-1/chrome-linux64/chrome'
        with patch.object(browser, 'available', return_value=found):
            await self.window.runs.download_chromium()
        self.assertEqual(self.controller.calls[-1], ([], 'install-browser'))
        self.assertEqual(self.window.summary.value, f'Chromium is ready: {found}')
        self.assertEqual(self.window.progress.value, 0.4)
        self.assertIn('Downloaded 40% of 199.3 MiB', self.window.log.value or '')
        self.assertFalse(self.window.browser_banner.visible)
        self.assertFalse(self.window.runs.running)

    async def test_a_failed_chromium_download_is_reported_and_offered_again(self):
        self.window.controller = _Controller(fail=True)
        with patch.object(browser, 'available', return_value=None):
            await self.window.runs.download_chromium()
        self.assertIn('Chromium could not be downloaded: offline', self.window.summary.value)
        assert self.page.dialog is not None
        self.assertTrue(self.window.browser_banner.visible)
        self.assertFalse(self.window.runs.running)

    async def test_no_download_is_offered_when_no_enabled_provider_needs_a_browser(self):
        self.window.enabled = ['antigravity']
        with patch.object(browser, 'available', return_value=None):
            self.window.refresh_browser_banner()
        self.assertFalse(self.window.browser_banner.visible)
        self.window.enabled = ['chatgpt']
        with patch.object(browser, 'available', return_value='/usr/bin/chrome'):
            self.window.refresh_browser_banner()
        self.assertFalse(self.window.browser_banner.visible)

    async def test_opens_with_all_providers_in_sidebar_shell(self):
        self.assertEqual(len(self.window.checks), len(ALL_PROVIDERS))
        self.assertEqual(len(ALL_PROVIDERS), 9)
        self.assertEqual(self.window.archive_path.value, str(self.root / 'chats'))
        self.assertEqual(self.window.archive_total.value, '0 chats in the database')
        self.assertTrue(self.window.shell.visible)
        self.assertFalse(self.window.onboarding.root.visible)

    async def test_direct_source_toggle_persists_immediately_without_settings(self):
        self.window.sync_view.on_toggle_source('kimi', False)
        self.assertNotIn('kimi', self.window.enabled)
        self.assertEqual(config.load(self.root)['providers'],
                         [p for p in gui_text.DISPLAY_ORDER if p != 'kimi'])
        await press(self.window.sync_view.sync_all_btn)
        self.assertEqual(self.controller.calls[0],
                         ([p for p in gui_text.DISPLAY_ORDER if p != 'kimi'], 'update'))
        # Turning Kimi back on works immediately too
        self.window.sync_view.on_toggle_source('kimi', True)
        self.assertIn('kimi', self.window.enabled)
        self.assertIn('kimi', config.load(self.root)['providers'])

    async def test_one_off_row_sync_runs_even_when_source_toggled_off(self):
        self.window.sync_view.on_toggle_source('deepseek', False)
        self.assertNotIn('deepseek', self.window.enabled)
        row = self.window.sync_view.rows['deepseek']
        self.assertFalse(row.sync_btn.disabled)
        await press(row.sync_btn)
        self.assertEqual(self.controller.calls[0], (['deepseek'], 'update'))

    async def test_kimi_region_toggles_from_provider_menu(self):
        self.assertEqual(config.kimi_region(self.root), 'international')
        self.window.sync_view.toggle_kimi_region()
        self.assertEqual(config.kimi_region(self.root), 'mainland')
        self.window.sync_view.toggle_kimi_region()
        self.assertEqual(config.kimi_region(self.root), 'international')

    async def test_cannot_toggle_off_last_active_source(self):
        config.save(self.root, providers=['chatgpt'], archive=None)
        self.window.reload_providers()
        self.window.sync_view.on_toggle_source('chatgpt', False)
        self.assertEqual(self.window.enabled, ['chatgpt'])
        self.assertTrue(self.window.checks['chatgpt'].value)

    async def test_preview_with_no_changes_reports_up_to_date(self):
        await press(self.window.sync_view.preview_btn)
        self.assertEqual(self.controller.calls[0][1], 'dry-run')
        self.assertIsNone(self.page.dialog)
        self.assertEqual(self.window.current.value, 'Synced — no new or changed chats')
        self.assertEqual(self.window.sync_view.rows['chatgpt'].pill_text.value, 'Synced')

    async def test_summary_and_notification_say_what_a_run_filed_and_replaced(self):
        class _Filing(_Controller):
            def run(self, providers, mode='update', sink=None, **kwargs):
                summary = super().run(providers, mode, sink, **kwargs)
                assert sink is not None
                sink(ProgressEvent('moved', providers[0], total=3,
                                   message='filed 3 chats (1 as archived, 2 as deleted)'))
                sink(ProgressEvent('replaced', providers[0], total=2,
                                   message='replaced 2 older copies of chats that were saved '
                                           'in more than one folder'))
                sink(ProgressEvent('moved', providers[0], total=0, message=''))
                return summary

        self.window.controller = _Filing()
        await press(self.window.sync_view.sync_all_btn)
        name = gui.DISPLAY_NAMES[gui_text.DISPLAY_ORDER[0]]
        summary = self.window.summary.value
        self.assertIn(f'{name}: filed 3 chats (1 as archived, 2 as deleted)', summary)
        self.assertIn(f'{name}: replaced 2 older copies', summary)
        self.notify_mock.assert_called_once_with('Reclaim My Chats', summary)

    async def test_rebuild_requires_confirmation(self):
        self.window.runs.confirm_rebuild(['chatgpt'])
        assert self.page.dialog is not None
        self.assertEqual(self.controller.calls, [])
        await press(by_key(self.page.dialog, 'confirm-rebuild'))
        self.assertEqual(self.controller.calls, [(['chatgpt'], 'rebuild')])

    async def test_settings_view_persists_all_preferences_and_theme(self):
        target = self.root / 'my-chats'
        database.init(target)
        profile = self.root / 'shared-profile'
        with patch.object(autostart, 'set_autostart') as auto_mock:
            await self.window.settings_view.save_settings(
                archive=str(target),
                profile=str(profile),
                chrome_path='/opt/chrome/chrome',
                login_timeout='180',
                check_on_startup=True,
                start_at_login=True,
                theme='dark',
                archived_action='keep',
                deleted_action='delete',
            )
        auto_mock.assert_called_once_with(True)
        self.assertEqual(config.archive_root(self.root), target)
        self.assertEqual(config.profile_root(self.root), profile)
        self.assertEqual(config.chrome_path(self.root), '/opt/chrome/chrome')
        self.assertEqual(config.login_timeout(self.root), 180)
        self.assertTrue(config.check_on_startup(self.root))
        self.assertTrue(config.start_at_login(self.root))
        self.assertEqual(config.theme(self.root), 'dark')
        self.assertEqual(config.archived_action(self.root), 'keep')
        self.assertEqual(config.deleted_action(self.root), 'delete')
        assert gui.ft is not None
        self.assertEqual(self.page.theme_mode, gui.ft.ThemeMode.DARK)

        # Direct dropdown change updates config immediately and reloads cleanly
        self.window.settings_view._change_archived_action(
            SimpleNamespace(control=SimpleNamespace(value='delete')))
        self.window.settings_view._change_deleted_action(
            SimpleNamespace(control=SimpleNamespace(value='keep')))
        self.assertEqual(config.archived_action(self.root), 'delete')
        self.assertEqual(config.deleted_action(self.root), 'keep')
        self.window.settings_view.load_values()
        self.assertEqual(self.window.settings_view.archived_action_dropdown.value, 'delete')
        self.assertEqual(self.window.settings_view.deleted_action_dropdown.value, 'keep')

    async def test_defaults_selection_area_section_headers_and_live_toggle_status(self):
        assert gui.ft is not None
        self.assertNotIsInstance(self.page.controls[0], gui.ft.SelectionArea)
        self.assertTrue(self.window.version_text.selectable)
        self.assertTrue(self.window.archive_path.selectable)
        self.assertTrue(self.window.current.selectable)
        self.assertTrue(self.window.summary.selectable)
        self.assertTrue(self.window.sync_view.rows['chatgpt'].status.selectable)
        self.assertTrue(config.check_on_startup(self.root))
        self.assertTrue(config.compress_raw(self.root))
        await self.window.settings_view.save_settings(
            archive=str(self.root / 'chats'),
            check_on_startup=False,
        )
        self.assertFalse(config.check_on_startup(self.root))

        # Toggling an inactive local source ON clears the "Off — toggle on..." message immediately
        with (patch('reclaim.gui.sync_view.present', return_value=True),
              patch('reclaim.gui.text.present', return_value=True)):
            self.window.sync_view.on_toggle_source('codex', False)
            codex_row = self.window.sync_view.rows['codex']
            self.assertEqual(codex_row.pill_text.value, 'Off')
            self.assertEqual(codex_row.status.value, 'Off · toggle on to include in Sync all')
            self.window.sync_view.on_toggle_source('codex', True)
            self.assertEqual(codex_row.pill_text.value, 'Never synced')
            self.assertEqual(codex_row.status.value, 'No chats saved yet')
            self.window.sync_view.on_toggle_source('codex', False)
            self.assertEqual(codex_row.pill_text.value, 'Off')
            self.assertEqual(codex_row.status.value, 'Off · toggle on to include in Sync all')

        # Section labels omit "browser sign-in" and "files on this computer"
        texts: list[str] = []
        stack: list[Any] = [self.window.sync_view.root]
        while stack:
            ctrl = stack.pop()
            if isinstance(ctrl, gui.ft.Text) and isinstance(ctrl.value, str):
                texts.append(ctrl.value)
            for attr in ('content', 'controls'):
                child = getattr(ctrl, attr, None)
                if isinstance(child, list):
                    stack.extend(child)
                elif child is not None and not isinstance(child, str):
                    stack.append(child)
        self.assertIn('Cloud services', texts)
        self.assertIn('Local coding agents', texts)
        self.assertFalse(any('browser sign-in' in t or 'files on this computer' in t for t in texts))

    async def test_settings_find_existing_database_offers_one_click_use(self):
        other = discover.Found(self.root / 'other-chats', chats=42,
                               profile=self.root / 'other-profile',
                               local_agents_subdir='Work computer')
        with patch.object(discover, 'find', return_value=[other]):
            await self.window.settings_view._find_existing()
        self.assertTrue(self.window.settings_view.found_column.visible)
        by_key(self.window.settings_view.found_column, 'settings-found-0').on_click(None)
        self.assertEqual(self.window.settings_view.archive_field.value, str(other.database))
        self.assertEqual(self.window.settings_view.profile_field.value, str(other.profile))
        self.assertEqual(self.window.settings_view.local_subdir_field.value, 'Work computer')

    async def test_settings_find_existing_survives_search_failure(self):
        with patch.object(discover, 'find', side_effect=OSError('permission denied')):
            await self.window.settings_view._find_existing()
        self.assertTrue(self.window.settings_view.found_column.visible)
        self.assertIsNone(self.page.dialog)

    async def test_onboarding_shown_on_fresh_home_and_discovers_database(self):
        fresh = self.root / 'fresh-home'
        other_db = self.root / 'existing-chats'
        database.init(other_db)
        found = discover.Found(other_db, chats=17, profile=self.root / 'existing-profile',
                               local_agents_subdir='Work computer')
        page = _Page()
        win = gui.ReclaimWindow(page, fresh, _Controller())
        with patch.object(discover, 'find', return_value=[found]):
            await win.refresh_archive()
        self.assertTrue(win.onboarding.root.visible)
        self.assertFalse(win.shell.visible)
        by_key(win.onboarding.root, 'setup-found-0').on_click(None)
        self.assertEqual(win.onboarding.archive_field.value, str(other_db))
        await press(win.onboarding.finish_btn)
        self.assertTrue(win.shell.visible)
        self.assertFalse(win.onboarding.root.visible)
        self.assertEqual(config.archive_root(fresh), other_db)
        self.assertEqual(config.profile_root(fresh), self.root / 'existing-profile')
        self.assertEqual(config.local_agents_subdir(fresh), 'Work computer')

    async def test_database_view_compresses_raw_files_and_cleans_duplicates(self):
        chat_dir = self.root / 'chats' / 'ChatGPT' / 'Old chat'
        chat_dir.mkdir(parents=True)
        (chat_dir / 'chat.json').write_text('{"id": "c1", "turns": []}', encoding='utf-8')
        (chat_dir / 'raw.json').write_text('{"messages": ["x"]}', encoding='utf-8')

        await self.window.database_view.refresh()
        self.assertFalse(self.window.database_view.compress_now_btn.disabled)
        await press(self.window.database_view.compress_now_btn)
        self.assertFalse((chat_dir / 'raw.json').exists())
        self.assertTrue((chat_dir / 'raw.json.gz').is_file())
        self.assertIn('Compressed 1 file(s)', self.window.summary.value)

        # Compression toggle in Database -> Storage & cleanup persists immediately
        self.window.database_view.compress_switch.value = False
        self.window.database_view._toggle_compress_raw(
            _EventObj(self.window.database_view.compress_switch))
        self.assertFalse(config.compress_raw(self.root))
        self.window.database_view.compress_switch.value = True
        self.window.database_view._toggle_compress_raw(
            _EventObj(self.window.database_view.compress_switch))
        self.assertTrue(config.compress_raw(self.root))

    async def test_preview_dialog_applies_subset_and_disables_apply_at_zero(self):
        class _PlannedController(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                self.calls.append((list(providers), mode))
                if only_ids is not None:
                    self.only_ids = list(only_ids)
                if only_ids_by_provider is not None:
                    self.only_ids_by_provider = {
                        k: list(v) for k, v in only_ids_by_provider.items()
                    }
                assert sink is not None
                sink(ProgressEvent('run_started', total=len(providers), message=mode))
                for idx, prov in enumerate(providers, 1):
                    sink(ProgressEvent('provider_started', prov, current=idx,
                                       total=len(providers)))
                    if mode == 'dry-run':
                        sink(ProgressEvent('chat_planned', prov, 'Chat A', 1, 2,
                                           'fetch (new)', detail='id-a'))
                        sink(ProgressEvent('chat_planned', prov, 'Chat B', 2, 2,
                                           'fetch (updated)', detail='id-b'))
                    sink(ProgressEvent('provider_completed', prov, current=idx,
                                       total=len(providers), message='exit 0'))
                sink(ProgressEvent('run_completed', current=len(providers),
                                   total=len(providers), message='exit 0'))
                return RunSummary(tuple((p, 0) for p in providers))

        ctrl = _PlannedController()
        self.window.controller = ctrl
        await self.window.runs.run(['chatgpt'], 'dry-run')
        assert self.page.dialog is not None
        self.assertEqual(self.page.dialog.key, 'review-plan-dialog')
        cb0 = by_key(self.page.dialog, 'plan-chat-0')
        cb1 = by_key(self.page.dialog, 'plan-chat-1')
        apply_btn = by_key(self.page.dialog, 'review-apply-selected')
        cb0.value = False
        cb1.value = False
        cb1.on_change(None)
        self.assertTrue(apply_btn.disabled)
        cb0.value = True
        cb0.on_change(None)
        self.assertFalse(apply_btn.disabled)
        await press(apply_btn)
        self.assertEqual(ctrl.calls[-1], (['chatgpt'], 'update'))
        self.assertEqual(ctrl.only_ids, ['id-a'])

    async def test_normal_sync_surfaces_mass_change_brake_automatically(self):
        class _BrakedSyncController(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                self.calls.append((list(providers), mode))
                if only_ids is not None:
                    self.only_ids = list(only_ids)
                if only_ids_by_provider is not None:
                    self.only_ids_by_provider = {
                        k: list(v) for k, v in only_ids_by_provider.items()
                    }
                assert sink is not None
                sink(ProgressEvent('run_started', total=1, message=mode))
                sink(ProgressEvent('provider_started', 'chatgpt', current=1, total=1))
                if mode == 'update' and not only_ids:
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'Removed chat', 1, 1,
                                       'move (deleted)', detail='cid-del'))
                    sink(ProgressEvent('warning', 'chatgpt',
                                       message='Mass-change brake: 10 moves exceed safety limit'))
                sink(ProgressEvent('provider_completed', 'chatgpt', current=1, total=1,
                                   message='exit 0'))
                sink(ProgressEvent('run_completed', current=1, total=1, message='exit 0'))
                return RunSummary((('chatgpt', 0),))

        ctrl = _BrakedSyncController()
        self.window.controller = ctrl
        await self.window.runs.run(['chatgpt'], 'update')
        assert self.page.dialog is not None
        self.assertEqual(self.page.dialog.key, 'review-plan-dialog')
        self.assertIn('Mass-change brake', by_key(self.page.dialog, 'review-brake-0').value)
        await press(by_key(self.page.dialog, 'review-apply-all'))
        self.assertEqual(ctrl.only_ids, ['cid-del'])

    async def test_startup_check_updates_badges_quietly_without_modal(self):
        class _StartupController(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                self.calls.append((list(providers), mode))
                self.quiet = getattr(browser._no_wait, 'quiet', False)
                self.waits = not browser.login_wait_disabled()
                assert sink is not None
                sink(ProgressEvent('run_started', total=2, message=mode))
                sink(ProgressEvent('provider_started', 'chatgpt', current=1, total=2))
                sink(ProgressEvent('chat_planned', 'chatgpt', 'New chat', 1, 1,
                                   'fetch (new)', detail='id-1'))
                sink(ProgressEvent('provider_completed', 'chatgpt', current=1, total=2,
                                   message='exit 0'))
                sink(ProgressEvent('provider_started', 'claude', current=2, total=2))
                sink(ProgressEvent('login_needed', 'claude',
                                   message='Claude requires a login.'))
                sink(ProgressEvent('provider_completed', 'claude', current=2, total=2,
                                   message='exit 2'))
                sink(ProgressEvent('run_completed', current=2, total=2, message='exit 2'))
                return RunSummary((('chatgpt', 0), ('claude', 2)))

        config.save(self.root, providers=['chatgpt', 'claude'], archive=None, check_on_startup=True)
        self.window.reload_providers()
        ctrl = _StartupController()
        self.window.controller = ctrl
        await self.window.run_startup_check_if_enabled()
        self.assertTrue(ctrl.waits and ctrl.quiet)  # waits for a login, without a window popping up
        self.assertIsNone(self.page.dialog)  # quiet startup check never ambushes with a modal
        self.assertEqual(self.window.sync_view.rows['chatgpt'].pill_text.value, '1 new')
        self.assertEqual(self.window.sync_view.rows['claude'].pill_text.value, 'Needs login')
        self.assertEqual(self.window.current.value,
                         '1 new or updated chat ready to sync · Claude was not checked')

    async def test_startup_check_claims_synced_only_when_every_source_was_checked(self):
        class _Outcomes(_Controller):
            def __init__(self):
                super().__init__()
                self.codes: dict[str, int] = {}
                self.cancelled = ''

            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                assert sink is not None
                sink(ProgressEvent('run_started', total=len(providers), message=mode))
                for i, (name, code) in enumerate(self.codes.items(), 1):
                    sink(ProgressEvent('provider_started', name, current=i, total=len(providers)))
                    if name == self.cancelled:
                        sink(ProgressEvent('stopped', name, message='Stopped'))
                    sink(ProgressEvent('provider_completed', name, current=i,
                                       total=len(providers), message=f'exit {code}'))
                return RunSummary(tuple(self.codes.items()))

        ctrl = self.window.controller = _Outcomes()
        for codes, cancelled, pending, expected in (
                ({'chatgpt': 0, 'claude': 0}, '', {}, 'Everything is synced'),
                ({'chatgpt': 0, 'claude': 2}, '', {},
                 'No new or changed chats found · Claude was not checked'),
                ({'chatgpt': 2, 'claude': 2}, '', {}, 'No sources were checked'),
                # Stopped during the first source: the second never started.
                ({'chatgpt': 0}, 'chatgpt', {}, 'No sources were checked'),
                # A count from an earlier check stays for the source that was stopped.
                ({'chatgpt': 0, 'claude': 0}, 'claude', {'claude': 3},
                 '3 new or updated chats ready to sync · Claude was not checked')):
            with self.subTest(codes=codes, cancelled=cancelled):
                ctrl.codes, ctrl.cancelled = codes, cancelled
                self.window.runs.pending = dict(pending)
                await self.window.runs.run(['chatgpt', 'claude'], 'dry-run', silent_startup=True)
                self.assertEqual(self.window.current.value, expected)

    async def test_startup_check_that_cannot_start_keeps_its_own_message(self):
        class _Locked(_Controller):
            def run(self, *args, **kwargs):
                raise RuntimeError('Synthetic failure')

        self.window.controller = _Locked()
        await self.window.runs.run(['chatgpt'], 'dry-run', silent_startup=True)
        self.assertEqual(self.window.current.value, 'Preview failed')

    async def test_database_view_archived_deleted_restores_and_deletes(self):
        archive = self.root / 'chats'
        pdir = archive / 'ChatGPT'
        archived = pdir / '_Archived' / 'Saved chat'
        archived.mkdir(parents=True)
        (archived / 'chat.json').write_text(
            '{"id": "c1", "title": "Saved chat", "state": "archived", "markdown": "Saved chat.md"}',
            encoding='utf-8',
        )
        (archived / 'Saved chat.md').write_text('# Saved chat\n', encoding='utf-8')
        deleted = pdir / '_Deleted' / 'Gone chat'
        deleted.mkdir(parents=True)
        (deleted / 'chat.json').write_text(
            '{"id": "c2", "title": "Gone chat", "state": "deleted", "markdown": "Gone chat.md"}',
            encoding='utf-8',
        )
        (deleted / 'Gone chat.md').write_text('# Gone chat\n', encoding='utf-8')

        await self.window.database_view.refresh()
        self.assertTrue(self.window.database_view.restore_btn.disabled)
        self.assertTrue(self.window.database_view.delete_btn.disabled)

        cb1 = by_key(self.window.database_view.entries_list, 'state-chat-chatgpt-c1')
        cb1.value = True
        cb1.on_change(None)
        self.assertFalse(self.window.database_view.restore_btn.disabled)
        await press(self.window.database_view.restore_btn)
        self.assertTrue((pdir / 'Saved chat' / 'chat.json').is_file())

        cb2 = by_key(self.window.database_view.entries_list, 'state-chat-chatgpt-c2')
        cb2.value = True
        cb2.on_change(None)
        self.window.database_view._ask_delete_selected()
        assert self.page.dialog is not None
        self.assertEqual(self.page.dialog.key, 'confirm-permanent-delete')
        await press(by_key(self.page.dialog, 'confirm-delete-now'))
        self.assertFalse(deleted.exists())

    async def test_release_notice_has_clickable_url_and_status_helpers(self):
        url = 'https://example.invalid/releases/v9.9.9'
        with patch.object(releases, 'app_version', return_value='3.3.11'):
            await self.window.check_release_update(
                fetcher=lambda _api: {'tag_name': 'v9.9.9', 'html_url': url})
        self.assertTrue(self.window.release_notice.visible)
        self.assertIn('v9.9.9', self.window.release_notice_text.value)
        self.assertEqual(self.window.sync_view.release_open_btn.url, url)

        now = datetime(2026, 11, 29, 18, 0, 0)
        info = status.ProviderStatus(
            provider='chatgpt', dir='ChatGPT', present=True,
            chats=17, chat_folders=17, archived_chats=0, deleted_chats=0,
            last_sync='2026-11-29 15:15:23', last_checked='2026-11-29 15:15:23',
            last_run={'ok': 17, 'failed': 0}, last_error=None,
        )
        self.assertEqual(gui.status_text(info, now=now), '17 chats · synced today 15:15')
        self.assertIn('Last sync: 2026-11-29 15:15:23', gui.status_details(info))
        self.assertEqual(gui_text.format_bytes(1536), '1.5 KB')

    async def test_failure_is_visible_and_stop_works_on_close(self):
        self.window.controller = _Controller(fail=True)
        await press(self.window.sync_view.sync_all_btn)
        self.assertIn('completed with errors', self.window.summary.value)
        self.assertIn('Synthetic failure', self.window.log.value or '')

        self.window.runs.running = True
        self.window._stop_on_close()
        self.assertTrue(self.window.controller.stopped)

    async def test_partial_preview_failure_keeps_error_pill_and_warns_in_dialog(self):
        class _PartialPreview(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                self.calls.append((list(providers), mode))
                assert sink is not None
                sink(ProgressEvent('run_started', total=len(providers), message=mode))
                sink(ProgressEvent('provider_started', 'chatgpt', current=1, total=len(providers)))
                if mode == 'dry-run' and not self.fail:
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'Chat A', 1, 1,
                                       'fetch (new)', detail='id-a'))
                sink(ProgressEvent('provider_completed', 'chatgpt', current=1,
                                   total=len(providers), message='exit 0'))
                sink(ProgressEvent('provider_started', 'googlegemini', current=2,
                                   total=len(providers)))
                sink(ProgressEvent('error', 'googlegemini', message='connection failed'))
                sink(ProgressEvent('provider_completed', 'googlegemini', current=2,
                                   total=len(providers), message='exit 2'))
                sink(ProgressEvent('run_completed', current=len(providers),
                                   total=len(providers), message='exit 2'))
                return RunSummary((('chatgpt', 0), ('googlegemini', 2)))

        # With planned changes on chatgpt: dialog explicitly warns about Google Gemini.
        ctrl = _PartialPreview()
        self.window.controller = ctrl
        await self.window.runs.run(['chatgpt', 'googlegemini'], 'dry-run')
        self.assertEqual(self.window.sync_view.rows['googlegemini'].pill_text.value, 'Error')
        assert self.page.dialog is not None
        self.assertIn('Google Gemini',
                      by_key(self.page.dialog, 'review-failed-providers').value)
        self.page.pop_dialog()

        # With zero planned changes on chatgpt: never falsely report synced.
        ctrl.fail = True
        await self.window.runs.run(['chatgpt', 'googlegemini'], 'dry-run')
        self.assertNotIn('no new or changed chats', self.window.current.value)
        self.assertEqual(self.window.sync_view.rows['googlegemini'].pill_text.value, 'Error')

    async def test_connection_test_preserves_connected_pill_after_refresh(self):
        class _CheckOk(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                assert sink is not None
                sink(ProgressEvent('run_started', total=1, message=mode))
                sink(ProgressEvent('provider_started', providers[0], current=1, total=1))
                sink(ProgressEvent('checked', providers[0], message='logged in · 4 conversations listed'))
                sink(ProgressEvent('provider_completed', providers[0], current=1, total=1,
                                   message='exit 0'))
                sink(ProgressEvent('run_completed', current=1, total=1, message='exit 0'))
                return RunSummary(((providers[0], 0),))

        self.window.controller = _CheckOk()
        await self.window.runs.run(['claude'], 'check')
        self.assertEqual(self.window.sync_view.rows['claude'].pill_text.value, 'Connected')
        self.assertIn('Connection test:', self.window.sync_view.rows['claude'].status.value)


class _RaisingController(_Controller):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
            only_ids_by_provider=None):
        raise self.exc


class _WarningController(_Controller):
    def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
            only_ids_by_provider=None):
        assert sink is not None
        sink(ProgressEvent('warning', providers[0], 'Chat A', message='raw.json not written'))
        return super().run(providers, mode, sink, log=log, only_ids=only_ids,
                           only_ids_by_provider=only_ids_by_provider)


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGuiSafeguards(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.page = _Page()
        self.controller = _Controller()
        self.notify_patch = patch.object(autostart, 'notify_desktop', return_value=True)
        self.notify_patch.start()

    async def asyncTearDown(self):
        self.notify_patch.stop()
        logs.close_logger()
        self.temp.cleanup()

    async def _open(self, controller=None):
        win = gui.ReclaimWindow(self.page, self.root, controller or self.controller)
        await win.refresh_archive()
        return win

    async def test_invalid_settings_show_notice_and_reset(self):
        (self.root / '.reclaim.json').write_text('{bad', encoding='utf-8')
        win = await self._open()
        self.assertTrue(win.blocked)
        self.assertTrue(win.notice.visible)
        self.assertTrue(win.sync_view.sync_all_btn.disabled)
        await press(by_key(win.notice, 'notice-reset-settings'))
        self.assertFalse(win.blocked)
        self.assertTrue(list(self.root.glob('.reclaim.json.invalid-*')))

    async def test_missing_database_offers_retry_choose_and_create(self):
        missing = self.root / 'unmounted'
        (self.root / '.reclaim.json').write_text(
            f'{{"version": 2, "archive": "{missing.as_posix()}"}}', encoding='utf-8')
        win = await self._open()
        self.assertTrue(win.blocked)
        by_key(win.notice, 'notice-retry')
        by_key(win.notice, 'notice-choose-folder')
        by_key(win.notice, 'notice-create-database').on_click(None)
        assert self.page.dialog is not None
        await press(by_key(self.page.dialog, 'confirm-create-database'))
        self.assertTrue((missing / database.MARKER).is_file())
        self.assertFalse(win.blocked)

    async def test_locked_database_shows_dialog_and_can_be_unlocked(self):
        database.init(self.root / 'chats')
        lock_file = self.root / 'chats' / locks.LOCK_NAME
        lock_file.write_text('{"host": "other", "pid": 99}', encoding='utf-8')
        err = locks.LockedError(self.root / 'chats',
                                {'host': 'other', 'pid': 99, 'purpose': 'update'},
                                removable=True)
        win = await self._open(_RaisingController(err))
        await press(win.sync_view.sync_all_btn)
        assert self.page.dialog is not None
        by_key(self.page.dialog, 'remove-lock').on_click(None)
        self.assertEqual(lock_file.read_text(encoding='utf-8'), '')

    async def test_warnings_appear_in_summary(self):
        database.init(self.root / 'chats')
        win = await self._open(_WarningController())
        await press(win.sync_view.sync_all_btn)
        self.assertIn('1 warning', win.summary.value)
        self.assertIn('raw.json not written', win.log.value or '')

    async def test_choosing_empty_folder_confirms_database_creation(self):
        database.init(self.root / 'chats')
        win = await self._open()
        empty = self.root / 'new-empty'
        empty.mkdir()
        await win.settings_view.save_settings(archive=str(empty))
        assert self.page.dialog is not None
        await press(by_key(self.page.dialog, 'confirm-create-database'))
        self.assertTrue((empty / database.MARKER).is_file())
        self.assertEqual(config.archive_root(self.root), empty)


class _CheckController(_Controller):
    def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
            only_ids_by_provider=None):
        self.calls.append((list(providers), mode))
        assert sink is not None
        for idx, p in enumerate(providers, 1):
            sink(ProgressEvent('provider_started', p, current=idx, total=len(providers)))
            msg = '2 conversations found' if not uses_browser(p) else 'logged in · 4 chats listed'
            sink(ProgressEvent('checked', p, message=msg))
            sink(ProgressEvent('provider_completed', p, current=idx,
                               total=len(providers), message='exit 0'))
        return RunSummary(tuple((p, 0) for p in providers))


class _Clipboard:
    copied: ClassVar[list[str]] = []

    async def set(self, value: str) -> None:
        self.copied.append(value)


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGuiDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        database.init(self.root / 'chats')
        config.save(self.root, providers=['chatgpt', 'antigravity'], archive=None)
        self.page = _Page()
        self.controller = _CheckController()
        self.window = gui.ReclaimWindow(self.page, self.root, self.controller)
        await self.window.refresh_archive()

    async def asyncTearDown(self):
        logs.close_logger()
        self.temp.cleanup()

    async def test_diagnostics_view_runs_health_checks_and_connection_tests(self):
        await self.window.diagnostics_view.refresh()
        self.assertGreaterEqual(len(self.window.diagnostics_view.health_rows.controls), 5)
        await press(self.window.diagnostics_view.test_btn)
        self.assertEqual(self.controller.calls[-1], (['chatgpt', 'antigravity'], 'check'))
        self.assertEqual([c.area for c in self.window.runs.live_results],
                         ['chatgpt', 'antigravity'])
        self.assertEqual(self.window.sync_view.rows['chatgpt'].pill_text.value, 'Connected')
        self.assertEqual(self.window.sync_view.rows['antigravity'].pill_text.value, 'Checked')

    async def test_run_controls_stay_visible_on_every_screen(self):
        win, seen = self.window, {}

        class _LoginWait(_CheckController):
            def run(self, providers, mode='update', sink=None, **kwargs):
                assert sink is not None
                sink(ProgressEvent('login_needed', 'chatgpt', message='Sign in to ChatGPT.'))
                return super().run(providers, mode, sink, **kwargs)

        def on_event(event):
            show(event)
            if event.kind == 'login_needed':
                seen['diagnostics'] = (win.login_banner.visible, win.progress.visible,
                                       win.runs.stop_button.visible)
                win.navigate('sync')  # which has its own Stop
                seen['sync'] = (win.runs.stop_button.visible, win.sync_view.stop_button.visible)
                win.navigate('database')
                by_key(win.shell, 'activity-stop').on_click(None)
                seen['stopped'] = (ctrl.stopped, win.runs.stop_button.disabled)

        ctrl = win.controller = _LoginWait()
        show = win.runs.event
        win.navigate('diagnostics')
        with patch.object(win.runs, 'event', on_event):
            await press(win.diagnostics_view.test_btn)
        self.assertEqual(seen, {'diagnostics': (True, True, True), 'sync': (False, True),
                                'stopped': (True, True)})
        self.assertFalse(win.runs.stop_button.visible)
        for key in ('login-banner', 'activity-bar', 'activity-stop'):
            by_key(win.shell, key)
            for view in win._views.values():  # a hidden view would hide them
                with self.assertRaises(LookupError):
                    by_key(view, key)

    async def test_database_work_shows_progress_but_no_stop_that_would_do_nothing(self):
        win, seen = self.window, []

        def work():
            for view in ('database', 'sync'):
                win.navigate(view)
                seen.append((win.progress.visible, win.progress.value, win.current.value,
                             win.runs.stop_button.visible, win.sync_view.stop_button.visible,
                             win.sync_view.sync_all_btn.visible,
                             win.sync_view.sync_all_btn.disabled))
            win.runs.stop()

        await win.database_view._run_locked(work, status_text='Compressing…')
        self.assertEqual(seen, [(True, None, 'Compressing…', False, False, True, True)] * 2)
        self.assertFalse(self.controller.stopped)
        self.assertFalse(win.progress.visible)
        self.assertFalse(win.sync_view.sync_all_btn.disabled)

    async def test_copy_report_copies_diagnostics_text(self):
        _Clipboard.copied.clear()
        with patch.object(gui.ft, 'Clipboard', _Clipboard):
            await self.window.diagnostics_view._copy_report()
        self.assertEqual(len(_Clipboard.copied), 1)
        self.assertIn('Reclaim My Chats', _Clipboard.copied[0])

    async def test_capture_chat_runs_controller_and_shows_result(self):
        self.window.diagnostics_view.capture_provider.value = 'chatgpt'
        self.window.diagnostics_view.capture_url.value = 'https://chatgpt.com/c/123'
        await self.window.diagnostics_view._capture_chat()
        self.assertEqual(self.controller.capture_calls[0][:2],
                         ('chatgpt', 'https://chatgpt.com/c/123'))
        self.assertTrue(self.window.diagnostics_view.capture_result.visible)
        # Local agents are not offered in capture dropdown
        option_keys = [o.key for o in (self.window.diagnostics_view.capture_provider.options or [])]
        self.assertNotIn('antigravity', option_keys)
        self.assertNotIn('claudecode', option_keys)
        self.assertNotIn('codex', option_keys)


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGuiLoginRequest(unittest.IsolatedAsyncioTestCase):
    async def test_login_banner_appears_and_brings_browser_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            page = _Page()
            ctrl = _Controller()
            win = gui.ReclaimWindow(page, root, ctrl)
            await win.refresh_archive()
            win.runs.event(ProgressEvent('login_needed', 'chatgpt',
                                         message='Sign in to ChatGPT in the browser window.'))
            self.assertTrue(win.login_banner.visible)
            self.assertEqual(win.sync_view.rows['chatgpt'].pill_text.value, 'Needs login')
            await press(win.bring_browser_button)
            self.assertTrue(ctrl.brought_forward)
            win.runs.event(ProgressEvent('logged_in', 'chatgpt'))
            self.assertFalse(win.login_banner.visible)

    async def test_a_source_that_needs_a_login_offers_sign_in_on_its_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            ctrl = _Controller()
            win = gui.ReclaimWindow(_Page(), root, ctrl)
            await win.refresh_archive()
            row = win.sync_view.rows['chatgpt']
            self.assertEqual(row.sync_btn.content, 'Sync')
            win.runs.event(ProgressEvent('login_needed', 'chatgpt',
                                         message='ChatGPT requires a login.'))
            win.runs.event(ProgressEvent('provider_completed', 'chatgpt', current=1, total=1,
                                         message='exit 2'))
            await win.refresh_archive(keep=win.sync_view.kept_prefixes())
            self.assertEqual(row.sync_btn.content, 'Sign in')
            await press(row.sync_btn)
            self.assertEqual(ctrl.calls, [(['chatgpt'], 'check')])
            self.assertEqual(row.sync_btn.content, 'Sync')  # signed in
            await press(row.sync_btn)
            self.assertEqual(ctrl.calls[-1], (['chatgpt'], 'update'))

    async def test_waiting_for_a_login_shows_what_the_other_sources_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            win = gui.ReclaimWindow(_Page(), root, _Controller())
            await win.refresh_archive()
            rows = win.sync_view.rows

            def send(*args, **kwargs):
                event = ProgressEvent(*args, **kwargs)
                win.runs.events.append(event)
                win.runs.event(event)

            send('run_started', total=2, message='dry-run')
            send('login_needed', 'chatgpt', message='ChatGPT requires a login.')
            self.assertFalse(win.login_banner.visible)  # its turn comes after Claude
            self.assertEqual(rows['chatgpt'].sync_btn.content, 'Sign in')
            send('chat_planned', 'claude', 'New chat', 1, 1, 'fetch (new)', detail='id-1')
            send('provider_completed', 'claude', current=1, total=2, message='exit 0')
            send('login_needed', 'chatgpt',
                 message='Log in to ChatGPT in the browser window. Waiting up to 5 minutes...')
            self.assertTrue(win.login_banner.visible)
            self.assertEqual(rows['claude'].pill_text.value, '1 new')
            self.assertEqual(win.runs.pending, {'claude': 1})

    async def test_a_login_wait_that_ends_leaves_sign_in_on_the_row(self):
        for kind, message, code in (
            ('error', 'Login timeout for ChatGPT after 5 minutes.', 'exit 2'),
            ('stopped', 'Stopped while waiting for login', 'exit 0'),
        ):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                database.init(root / 'chats')
                win = gui.ReclaimWindow(_Page(), root, _Controller())
                await win.refresh_archive()
                row = win.sync_view.rows['chatgpt']
                win.runs.event(ProgressEvent('login_needed', 'chatgpt', message='Log in to ChatGPT.'))
                win.runs.event(ProgressEvent(kind, 'chatgpt', message=message))
                win.runs.event(ProgressEvent('provider_completed', 'chatgpt', current=1, total=1,
                                             message=code))
                await win.refresh_archive(keep=win.sync_view.kept_prefixes())
                self.assertEqual(row.status.value, f'Needs login: {message}')
                self.assertEqual(row.sync_btn.content, 'Sign in')

    async def test_a_failed_request_shows_its_reason_before_its_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            win = gui.ReclaimWindow(_Page(), root, _Controller())
            await win.refresh_archive()
            row = win.sync_view.rows['chatgpt']
            for message, reason in (
                ('ChatGPT GET https://chatgpt.com/backend-api/x?y=0: HTTP 403, the login was refused.',
                 'HTTP 403, the login was refused.'),
                ('ChatGPT GET https://chatgpt.com/backend-api/x?y=0 failed: HTTP 500: Oops',
                 'HTTP 500: Oops'),
                ('Gemini RPC list failed: HTTP 500', 'Gemini RPC list failed: HTTP 500'),
            ):
                with self.subTest(message=message):
                    win.runs.event(ProgressEvent('error', 'chatgpt', message=message))
                    self.assertEqual(row.status.value, f'Error: {reason}')
                    await win.refresh_archive(keep=win.sync_view.kept_prefixes())
                    self.assertEqual(row.status.tooltip, message)
            win.runs.event(ProgressEvent('checked', 'chatgpt', message='logged in'))
            await win.refresh_archive(keep=win.sync_view.kept_prefixes())
            self.assertEqual(row.status.value, 'Connection test: logged in')
            self.assertNotIn('HTTP', str(row.status.tooltip))

    async def test_row_labels_distinguish_dry_run_check_and_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            win = gui.ReclaimWindow(_Page(), root, _Controller())
            await win.refresh_archive()
            row = win.sync_view.rows['chatgpt']

            win.runs.event(ProgressEvent('run_started', message='dry-run'))
            win.runs.event(ProgressEvent('provider_started', 'chatgpt', current=1, total=1))
            self.assertEqual(row.pill_text.value, 'Checking')
            self.assertEqual(row.status.value, 'Checking for new chats…')
            win.runs.event(ProgressEvent('provider_completed', 'chatgpt', current=1, total=1,
                                         message='exit 0'))
            self.assertEqual(row.pill_text.value, 'Synced')
            self.assertEqual(row.status.value, 'Synced — no new or changed chats')

            win.runs.event(ProgressEvent('run_started', message='check'))
            win.runs.event(ProgressEvent('provider_started', 'chatgpt', current=1, total=1))
            self.assertEqual(row.pill_text.value, 'Checking')
            self.assertEqual(row.status.value, 'Checking connection…')

            win.runs.event(ProgressEvent('run_started', message='update'))
            win.runs.event(ProgressEvent('provider_started', 'chatgpt', current=1, total=1))
            self.assertEqual(row.pill_text.value, 'Syncing')
            self.assertEqual(row.status.value, 'Syncing…')
            win.runs.event(ProgressEvent('provider_completed', 'chatgpt', current=1, total=1,
                                         message='exit 0'))
            self.assertEqual(row.pill_text.value, 'Synced')
            self.assertEqual(row.status.value, 'Synced')

            win.runs.event(ProgressEvent('run_started', message='capture'))
            win.runs.event(ProgressEvent('provider_started', 'chatgpt', current=1, total=1))
            self.assertEqual(row.pill_text.value, 'Capturing')
            self.assertEqual(row.status.value, 'Capturing…')
            win.runs.event(ProgressEvent('provider_completed', 'chatgpt', current=1, total=1,
                                         message='exit 0'))
            self.assertEqual(row.pill_text.value, 'Captured')
            self.assertEqual(row.status.value, 'Captured')

    async def test_startup_loading_checking_amber_badges_and_cancel_recovery(self):
        assert gui.ft is not None
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            config.save(root, providers=['chatgpt', 'claude'], archive=None,
                        check_on_startup=True)
            win: gui.ReclaimWindow | None = None
            queued_state_seen: tuple[str | None, str | None] = (None, None)

            class _QueuedPreview(_Controller):
                stop_second = False

                def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                        only_ids_by_provider=None):
                    nonlocal queued_state_seen
                    assert sink is not None and win is not None
                    if mode == 'dry-run' and not self.stop_second:
                        # Before provider #2 starts, it must already show Checking.
                        claude_row = win.sync_view.rows['claude']
                        queued_state_seen = (claude_row.pill_text.value, claude_row.status.value)
                    sink(ProgressEvent('run_started', total=len(providers), message=mode))
                    sink(ProgressEvent('provider_started', 'chatgpt', current=1,
                                       total=len(providers)))
                    if mode == 'dry-run' and not self.stop_second:
                        sink(ProgressEvent('chat_planned', 'chatgpt', 'New chat', 1, 1,
                                           'fetch (new)', detail='cg-1'))
                    if mode == 'update':
                        pdir = root / 'chats' / 'ChatGPT'
                        pdir.mkdir(parents=True, exist_ok=True)
                        (pdir / '.reclaim_manifest.json').write_text(
                            '{"started": "2026-12-27 12:00:00", "totals": {"ok": 1, "failed": 0}}',
                            encoding='utf-8',
                        )
                    sink(ProgressEvent('provider_completed', 'chatgpt', current=1,
                                       total=len(providers), message='exit 0'))
                    if len(providers) > 1:
                        if self.stop_second:
                            sink(ProgressEvent('stopped', 'claude', message='Stopped'))
                            sink(ProgressEvent('run_completed', current=1,
                                               total=len(providers), message='exit 130'))
                            return RunSummary((('chatgpt', 0), ('claude', 130)))
                        sink(ProgressEvent('provider_started', 'claude', current=2,
                                           total=len(providers)))
                        sink(ProgressEvent('provider_completed', 'claude', current=2,
                                           total=len(providers), message='exit 0'))
                    sink(ProgressEvent('run_completed', current=len(providers),
                                       total=len(providers), message='exit 0'))
                    return RunSummary(tuple((p, 0) for p in providers))

            ctrl = _QueuedPreview()
            with patch('reclaim.gui.sync_view.present', return_value=False):
                win = gui.ReclaimWindow(_Page(), root, ctrl)
                self.assertEqual(win.sync_view.rows['chatgpt'].pill_text.value, 'Loading')
                self.assertEqual(win.sync_view.rows['chatgpt'].status.value, 'Loading…')
                self.assertEqual(win.sync_view.rows['deepseek'].pill_text.value, 'Off')
                self.assertEqual(win.sync_view.rows['codex'].pill_text.value, 'Not detected')

            await win.refresh_archive()
            await win.run_startup_check_if_enabled()
            self.assertEqual(queued_state_seen, ('Checking', 'Checking for new chats…'))
            self.assertEqual(win.sync_view.rows['chatgpt'].pill_text.value, '1 new')
            self.assertEqual(win.sync_view.rows['claude'].pill_text.value, 'Synced')
            self.assertEqual(win.sync_view.rows['claude'].status.value,
                             'Synced — no new or changed chats')
            nav_sync = win._nav_items['sync']
            self.assertEqual(nav_sync.badge.bgcolor, gui.ft.Colors.TERTIARY_CONTAINER)
            self.assertEqual(nav_sync.badge_text.color, gui.ft.Colors.ON_TERTIARY_CONTAINER)
            nav_db = win._nav_items['database']
            self.assertEqual(nav_db.badge.bgcolor, gui.ft.Colors.SURFACE_CONTAINER_HIGHEST)
            self.assertEqual(nav_db.badge_text.color, gui.ft.Colors.ON_SURFACE_VARIANT)

            await win.runs.run(['chatgpt'], 'update')
            self.assertEqual(win.sync_view.rows['chatgpt'].pill_text.value, 'Synced')
            self.assertEqual(win.sync_view.rows['claude'].pill_text.value, 'Synced')

            # If a dry-run stops before finishing a queued provider, refresh restores its state.
            ctrl.stop_second = True
            await win.runs.run(['chatgpt', 'claude'], 'dry-run', silent_startup=True)
            self.assertEqual(win.sync_view.rows['claude'].pill_text.value, 'Never synced')

    async def test_cancelled_preview_provider_with_exit_zero_keeps_pending_badge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            config.save(root, providers=['chatgpt', 'claude'], archive=None)

            class _CancelledPreview(_Controller):
                cancelled = False

                def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                        only_ids_by_provider=None):
                    assert sink is not None
                    sink(ProgressEvent('run_started', total=len(providers), message=mode))
                    sink(ProgressEvent('provider_started', 'chatgpt', current=1,
                                       total=len(providers)))
                    sink(ProgressEvent('provider_completed', 'chatgpt', current=1,
                                       total=len(providers), message='exit 0'))
                    sink(ProgressEvent('provider_started', 'claude', current=2,
                                       total=len(providers)))
                    if self.cancelled:
                        sink(ProgressEvent('stopped', 'claude',
                                           message='Stopped while waiting for login'))
                    else:
                        sink(ProgressEvent('chat_planned', 'claude', 'Pending chat', 1, 1,
                                           'fetch (new)', detail='cl-1'))
                    sink(ProgressEvent('provider_completed', 'claude', current=2,
                                       total=len(providers), message='exit 0'))
                    sink(ProgressEvent('run_completed', current=len(providers),
                                       total=len(providers), message='exit 0'))
                    return RunSummary((('chatgpt', 0), ('claude', 0)))

            ctrl = _CancelledPreview()
            win = gui.ReclaimWindow(_Page(), root, ctrl)
            await win.refresh_archive()
            await win.runs.run(['chatgpt', 'claude'], 'dry-run', silent_startup=True)
            self.assertEqual(win.sync_view.rows['claude'].pill_text.value, '1 new')

            ctrl.cancelled = True
            await win.runs.run(['chatgpt', 'claude'], 'dry-run', silent_startup=False)
            self.assertEqual(win.sync_view.rows['chatgpt'].pill_text.value, 'Synced')
            self.assertEqual(win.sync_view.rows['claude'].pill_text.value, '1 new')
            self.assertEqual(win.runs.pending.get('claude'), 1)
            self.assertNotIn('no new or changed chats', win.current.value)


class TestOptionalGui(unittest.TestCase):
    def test_cli_entry_explains_missing_extra(self):
        stderr = StringIO()
        with patch.object(gui, 'ft', None), patch.object(sys, 'stderr', stderr):
            self.assertEqual(gui.main(), 2)
        self.assertIn('pip install "reclaimmychats[gui]"', stderr.getvalue())

    def test_startup_error_omits_log_path_when_log_cannot_open(self):
        reported: list[str] = []
        with (patch.object(gui, 'ft', type('_Ft', (), {'run': staticmethod(
                partial(self._raise, RuntimeError('boom')))})()),
              patch.object(sys, 'stderr', None),
              patch.object(logs, 'get_logger', side_effect=OSError('read-only')),
              patch.object(gui, '_report_startup_error', side_effect=reported.append)):
            self.assertEqual(gui.main(), 1)
        self.assertEqual(reported, ['Reclaim My Chats could not start: boom'])

    def test_startup_exception_logs_and_reports_when_stderr_is_absent(self):
        reported: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'reclaim.log'
            with (patch.object(gui, 'ft', type('_Ft', (), {'run': staticmethod(
                    partial(self._raise, RuntimeError('boom')))})()),
                  patch.object(sys, 'stderr', None),
                  patch.dict(os.environ, {'RECLAIM_HOME': tmp}),
                  patch.object(logs, 'log_file', return_value=log_path),
                  patch.object(gui, '_report_startup_error', side_effect=reported.append)):
                self.assertEqual(gui.main(), 1)
            logs.close_logger()
        self.assertTrue(reported and str(log_path) in reported[0])

    @staticmethod
    def _raise(exc, *_args, **_kwargs):
        raise exc


class TestGuiModuleExports(unittest.TestCase):
    def test_expected_exports_present(self):
        from reclaim.gui.icons import _ICONS_B64, icon_bytes

        self.assertIs(gui.ReclaimWindow, gui_window.ReclaimWindow)
        self.assertEqual(set(gui_text.DISPLAY_ORDER), set(ALL_PROVIDERS))
        for name in ('reclaim', *ALL_PROVIDERS):
            self.assertIn(name, _ICONS_B64)
            self.assertTrue(icon_bytes(name).startswith(b'\x89PNG\r\n\x1a\n'))

    def test_config_update_and_theme_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config.save(root, providers=['chatgpt'], archive=None, kimi_region='mainland')
            config.update(root, theme='dark', retire_older_copies=True)
            self.assertEqual(config.theme(root), 'dark')
            self.assertEqual(config.kimi_region(root), 'mainland')
            self.assertTrue(config.retire_older_copies(root))
            config.update(root, theme='system')
            self.assertEqual(config.theme(root), 'system')
            self.assertNotIn('theme', config.load(root))
            (root / '.reclaim.json').write_text('{"version": 2, "theme": "neon"}',
                                                encoding='utf-8')
            with self.assertRaises(config.SettingsError):
                config.load(root)

    def test_review_items_labels_permanent_deletion(self):
        items, warnings = gui_text.review_items([
            ProgressEvent('chat_planned', 'chatgpt', 'Gone', 1, 1,
                          'move (permanently_deleted)', detail='cid-1'),
        ])
        self.assertEqual(warnings, [])
        self.assertEqual(items[0][1], 'Delete local copy')

    def test_combined_review_pill_colors_keep_highest_severity(self):
        from reclaim.gui import theme as gui_theme

        with patch.object(gui_theme, 'ft') as fake_ft:
            fake_ft.Colors.ERROR_CONTAINER = 'err-bg'
            fake_ft.Colors.ON_ERROR_CONTAINER = 'err-fg'
            fake_ft.Colors.TERTIARY_CONTAINER = 'warn-bg'
            fake_ft.Colors.ON_TERTIARY_CONTAINER = 'warn-fg'
            fake_ft.Colors.PRIMARY_CONTAINER = 'act-bg'
            fake_ft.Colors.ON_PRIMARY_CONTAINER = 'act-fg'
            fake_ft.Colors.SECONDARY_CONTAINER = 'suc-bg'
            fake_ft.Colors.ON_SECONDARY_CONTAINER = 'suc-fg'
            fake_ft.Colors.SURFACE_CONTAINER_HIGHEST = 'neu-bg'
            fake_ft.Colors.ON_SURFACE_VARIANT = 'neu-fg'
            self.assertEqual(gui_theme.pill_colors('Delete local copy · Updated'),
                             ('err-bg', 'err-fg'))
            self.assertEqual(gui_theme.pill_colors('Move to Archived · Updated'),
                             ('warn-bg', 'warn-fg'))
            self.assertEqual(gui_theme.pill_colors('New'), ('act-bg', 'act-fg'))
            self.assertEqual(gui_theme.pill_colors('15 new'), ('warn-bg', 'warn-fg'))
            self.assertEqual(gui_theme.pill_colors('2 pending'), ('warn-bg', 'warn-fg'))
            self.assertEqual(gui_theme.pill_colors('Loading'), ('neu-bg', 'neu-fg'))
            self.assertEqual(gui_theme.pill_colors('Checking'), ('act-bg', 'act-fg'))
            self.assertEqual(gui_theme.pill_colors('Synced'), ('suc-bg', 'suc-fg'))

    def test_browser_status_text_warns_on_missing_explicit_chrome(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = str(root / 'missing-chrome')
            config.save(root, providers=['chatgpt'], archive=None, chrome_path=missing)
            text = gui_text.browser_status_text(root)
            self.assertIn('Configured browser not found', text)
            self.assertIn(missing, text)

    def test_browser_status_text_labels_non_chrome_chromium_browsers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for exe, expected in (
                ('/opt/brave/brave-browser', 'Brave detected: /opt/brave/brave-browser'),
                ('/opt/vivaldi/vivaldi', 'Vivaldi detected: /opt/vivaldi/vivaldi'),
                (r'C:\Edge\msedge.exe', r'Microsoft Edge detected: C:\Edge\msedge.exe'),
            ):
                with patch.object(browser, 'find_chrome', return_value=exe):
                    self.assertEqual(gui_text.browser_status_text(root), expected)

    def test_offer_banner_and_decided_skip_uninstalled_local_agents(self):
        import asyncio

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                database.init(root / 'chats')
                config.save(root, providers=['chatgpt'], archive=None)
                page = _Page()
                with patch.object(gui_window, 'present', side_effect=lambda p: p == 'codex'):
                    win = gui.ReclaimWindow(page, root, _Controller())
                    await win.refresh_archive()
                    self.assertTrue(win.sync_view.offer_banner.visible)
                    self.assertIn('Codex', win.sync_view.offer_text.value)
                    win.dismiss_offered()
                    self.assertFalse(win.sync_view.offer_banner.visible)
                    self.assertIn('codex', config.load(root)['offered_providers'])
                    # Uninstalled local agents are not marked declined by decided().
                    win.decided(['chatgpt'])
                    self.assertNotIn('claudecode', config.load(root)['offered_providers'])

        asyncio.run(run())

    def test_nonzero_provider_completed_sets_error_badge_and_settings_keeps_dirty(self):
        import asyncio

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                database.init(root / 'chats')
                win = gui.ReclaimWindow(_Page(), root, _Controller())
                await win.refresh_archive()
                row = win.sync_view.rows['chatgpt']
                win.runs.event(ProgressEvent('run_started', message='update'))
                win.runs.event(ProgressEvent('provider_started', 'chatgpt', current=1, total=1))
                win.runs.event(ProgressEvent('provider_completed', 'chatgpt', current=1, total=1,
                                             message='exit 1'))
                self.assertEqual(row.pill_text.value, 'Error')

                win.settings_view.chrome_field.value = '/custom/new'
                win.settings_view._mark_dirty()
                await win.refresh_archive()
                self.assertEqual(win.settings_view.chrome_field.value, '/custom/new')

        asyncio.run(run())

    def test_onboarding_clears_stale_profile_and_disables_buttons_when_busy(self):
        import asyncio
        from reclaim.core import discover

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                other_db = root / 'other-db'
                other_prof = root / 'other-prof'
                database.init(other_db)
                other_prof.mkdir()
                page = _Page()
                win = gui.ReclaimWindow(page, root, _Controller())
                found = [discover.Found(database=other_db, chats=1, profile=other_prof)]
                with patch.object(discover, 'find', return_value=found):
                    await win.onboarding.prepare()
                btn = by_key(win.onboarding.root, 'setup-found-0')
                btn.on_click(None)
                # User changes archive path manually -> stale profile must NOT be saved.
                chosen_db = root / 'fresh-db'
                win.onboarding.archive_field.value = str(chosen_db)
                await win.onboarding._finish(sync_now=False)(None)
                self.assertNotIn('profile', config.load(root))
                win.onboarding.set_busy(True)
                self.assertTrue(win.onboarding.download_chromium_btn.disabled)
                self.assertTrue(win.onboarding.finish_btn.disabled)

        asyncio.run(run())

    def test_database_restore_surfaces_file_exists_and_refuses_while_running(self):
        import asyncio
        from reclaim.core import lifecycle

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                archive = root / 'chats'
                database.init(archive)
                config.save(root, providers=['chatgpt'], archive=str(archive))
                page = _Page()
                win = gui.ReclaimWindow(page, root, _Controller())
                await win.refresh_archive()
                entry = lifecycle.StateChatEntry(
                    provider='chatgpt', chat_id='c1', title='Chat 1',
                    state='archived', folder=archive / 'ChatGPT' / '_Archived' / 'Chat 1',
                    md=archive / 'ChatGPT' / '_Archived' / 'Chat 1' / 'Chat 1.md',
                )
                cb = SimpleNamespace(value=True)
                win.database_view._entry_checks = [(entry, cb)]

                with patch.object(lifecycle, 'restore_state_chat',
                                  side_effect=FileExistsError('destination already exists')):
                    await win.database_view._restore_selected()
                assert page.dialog is not None
                self.assertIn('destination already exists', page.dialog.content.content.value)
                page.pop_dialog()

                win.database_view._entry_checks = [(entry, cb)]
                win.runs.running = True
                with patch.object(lifecycle, 'restore_state_chat') as restore_mock:
                    await win.database_view._restore_selected()
                restore_mock.assert_not_called()
                assert page.dialog is not None
                self.assertIn('already running', page.dialog.content.content.value)

        asyncio.run(run())

    def test_review_apply_all_only_runs_planned_providers_with_only_ids_by_provider(self):
        import asyncio

        class _MultiPlanned(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                self.calls.append((list(providers), mode))
                if only_ids is not None:
                    self.only_ids = list(only_ids)
                if only_ids_by_provider is not None:
                    self.only_ids_by_provider = {
                        k: list(v) for k, v in only_ids_by_provider.items()
                    }
                assert sink is not None
                sink(ProgressEvent('run_started', total=len(providers), message=mode))
                for idx, prov in enumerate(providers, 1):
                    sink(ProgressEvent('provider_started', prov, current=idx,
                                       total=len(providers)))
                    if mode == 'dry-run':
                        if prov == 'chatgpt':
                            sink(ProgressEvent('chat_planned', prov, 'A', 1, 2,
                                               'fetch (new)', detail='cg-1'))
                        elif prov == 'claude':
                            sink(ProgressEvent('chat_planned', prov, 'B', 2, 2,
                                               'fetch (updated)', detail='cl-2'))
                    sink(ProgressEvent('provider_completed', prov, current=idx,
                                       total=len(providers), message='exit 0'))
                sink(ProgressEvent('run_completed', current=len(providers),
                                   total=len(providers), message='exit 0'))
                return RunSummary(tuple((p, 0) for p in providers))

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                archive = root / 'chats'
                database.init(archive)
                config.save(root, providers=['chatgpt', 'claude', 'codex'], archive=str(archive))
                page = _Page()
                ctrl = _MultiPlanned()
                win = gui.ReclaimWindow(page, root, ctrl)
                await win.refresh_archive()
                await win.runs.run(['chatgpt', 'claude', 'codex'], 'dry-run')
                assert page.dialog is not None
                self.assertEqual(page.dialog.key, 'review-plan-dialog')
                await press(by_key(page.dialog, 'review-apply-all'))
                self.assertEqual(ctrl.calls[-1], (['chatgpt', 'claude'], 'update'))
                self.assertEqual(ctrl.only_ids_by_provider,
                                 {'chatgpt': ['cg-1'], 'claude': ['cl-2']})

        asyncio.run(run())

    def test_settings_save_allowed_when_database_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config.save(root, providers=['chatgpt'], archive=str(root / 'missing-db'))
            win = gui.ReclaimWindow(_Page(), root, _Controller())
            win.blocked = True
            win.settings_error = None
            win.selection_changed()
            self.assertFalse(win.settings_view.save_btn.disabled)
            self.assertFalse(win.settings_view.archived_action_dropdown.disabled)
            self.assertTrue(win.sync_view.sync_all_btn.disabled)

            win.runs.running = True
            win.selection_changed()
            self.assertTrue(win.settings_view.save_btn.disabled)

            win.runs.running = False
            win.settings_error = config.SettingsError(root / '.reclaim.json', 'bad json')
            win.selection_changed()
            self.assertTrue(win.settings_view.save_btn.disabled)

    def test_update_clears_pending_pill_and_nav_badge_before_refresh(self):
        import asyncio

        class _DryThenUpdate(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None,
                    only_ids_by_provider=None):
                assert sink is not None
                sink(ProgressEvent('run_started', total=len(providers), message=mode))
                for idx, prov in enumerate(providers, 1):
                    sink(ProgressEvent('provider_started', prov, current=idx,
                                       total=len(providers)))
                    if mode == 'dry-run':
                        sink(ProgressEvent('chat_planned', prov, 'New chat', 1, 1,
                                           'fetch (new)', detail='cg-1'))
                    sink(ProgressEvent('provider_completed', prov, current=idx,
                                       total=len(providers), message='exit 0'))
                sink(ProgressEvent('run_completed', current=len(providers),
                                   total=len(providers), message='exit 0'))
                return RunSummary(tuple((p, 0) for p in providers))

        async def run():
            for mode in ('update', 'rebuild'):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    archive = root / 'chats'
                    database.init(archive)
                    config.save(root, providers=['chatgpt'], archive=str(archive))
                    win = gui.ReclaimWindow(_Page(), root, _DryThenUpdate())
                    await win.refresh_archive()
                    await win.runs.run(['chatgpt'], 'dry-run')
                    self.assertEqual(win.sync_view.rows['chatgpt'].pill_text.value, '1 new')
                    self.assertEqual(win._nav_items['sync'].badge_text.value, '1')
                    win.page.pop_dialog()

                    await win.runs.run(['chatgpt'], mode)
                    self.assertNotIn('chatgpt', win.runs.pending)
                    self.assertEqual(win._nav_items['sync'].badge_text.value, '')
                    self.assertNotEqual(win.sync_view.rows['chatgpt'].pill_text.value, '1 new')

        asyncio.run(run())

    def test_collapsible_sections_toggle_visibility_and_chevron(self):
        assert gui.ft is not None

        def find_parent(root: Any, target: Any) -> Any:
            stack = [root]
            while stack:
                control = stack.pop()
                children = getattr(control, 'controls', None)
                if isinstance(children, list) and target in children:
                    return control
                for attr in ('content', 'controls', 'actions', 'items'):
                    child = getattr(control, attr, None)
                    if isinstance(child, list):
                        stack.extend(child)
                    elif child is not None and not isinstance(child, str):
                        stack.append(child)
            raise LookupError(target)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            config.save(root, providers=['chatgpt'], archive=str(root / 'chats'))
            win = gui.ReclaimWindow(_Page(), root, _Controller())
            for view_root, key in (
                (win.settings_view.root, 'settings-advanced-session'),
                (win.diagnostics_view.root, 'diagnostics-capture-tile'),
            ):
                header = by_key(view_root, key)
                parent = find_parent(view_root, header)
                body = parent.controls[1]
                chevron = header.content.controls[1]
                self.assertFalse(body.visible)
                self.assertEqual(chevron.icon, gui.ft.Icons.EXPAND_MORE)
                header.on_click(None)
                self.assertTrue(body.visible)
                self.assertEqual(chevron.icon, gui.ft.Icons.EXPAND_LESS)
                header.on_click(None)
                self.assertFalse(body.visible)
                self.assertEqual(chevron.icon, gui.ft.Icons.EXPAND_MORE)

    def test_settings_local_agents_subdir_save_load_and_validation(self):
        import asyncio

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                archive = root / 'chats'
                database.init(archive)
                config.save(root, providers=['chatgpt', 'codex'], archive=str(archive))
                page = _Page()
                win = gui.ReclaimWindow(page, root, _Controller())
                win.settings_view.load_values()
                self.assertEqual(win.settings_view.local_subdir_field.value, '')

                await win.settings_view.save_settings(
                    archive=str(archive),
                    local_agents_subdir='Work computer',
                )
                self.assertEqual(config.local_agents_subdir(root), 'Work computer')
                win.settings_view.load_values()
                self.assertEqual(win.settings_view.local_subdir_field.value, 'Work computer')

                await win.settings_view.save_settings(
                    archive=str(archive),
                    local_agents_subdir='../bad',
                )
                assert page.dialog is not None
                self.assertIn('local_agents_subdir', page.dialog.content.content.value)

        asyncio.run(run())
