"""Offline Flet control tests with a fake archive controller."""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime
from functools import partial
import unittest
from io import StringIO
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import patch

from reclaim.core import (autostart, browser, chromium, config, database, discover, lifecycle, locks,
                          logs, releases, status)
from reclaim.core.events import ProgressEvent
from reclaim.core.service import ALL_PROVIDERS, RunSummary, uses_browser
from reclaim import gui
import reclaim.gui.window as gui_window

# The folders the providers that read this computer's files look for.
_LOCAL = tempfile.TemporaryDirectory()
_LOCAL_ENV = patch.dict('os.environ', {
    'RECLAIM_ANTIGRAVITY_DIR': str(Path(_LOCAL.name) / 'antigravity'),
    'RECLAIM_CLAUDE_CODE_DIR': str(Path(_LOCAL.name) / 'claude'),
    'RECLAIM_CODEX_DIR': str(Path(_LOCAL.name) / 'codex')})


# Setup's search for a database elsewhere finds nothing, whatever this computer holds.
_NOTHING_FOUND = patch.object(discover, 'find', return_value=[])


def setUpModule():
    # Every computer the same: Antigravity, Claude Code and Codex are present,
    # so every provider is on.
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
    """The control under `root` (a dialog, row or container) with this key."""
    stack = [root]
    while stack:
        control = stack.pop()
        if getattr(control, 'key', None) == key:
            return control
        for attr in ('content', 'controls', 'actions'):
            child = getattr(control, attr, None)
            if isinstance(child, list):
                stack.extend(child)
            elif child is not None and not isinstance(child, str):
                stack.append(child)
    raise LookupError(key)


async def press(control: Any) -> None:
    """What a tap on `control` does: its click handler."""
    await control.on_click(None)


class _Controller:
    busy = False

    def __init__(self, fail=False):
        self.calls = []
        self.capture_calls = []
        self.only_ids = None
        self.stopped = False
        self.brought_forward = False
        self.fail = fail

    def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None):
        self.calls.append((list(providers), mode))
        if only_ids is not None:
            self.only_ids = list(only_ids)
        assert sink is not None
        sink(ProgressEvent('run_started', total=len(providers), message=mode))
        sink(ProgressEvent('provider_started', providers[0], current=1,
                           total=len(providers)))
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


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGui(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.page = _Page()
        self.controller = _Controller()
        self.notify_patch = patch.object(autostart, 'notify_desktop', return_value=True)
        self.notify_mock = self.notify_patch.start()
        self.window = gui.ReclaimWindow(self.page, self.root, self.controller)
        await self.window.refresh_archive()

    async def asyncTearDown(self):
        self.notify_patch.stop()
        logs.close_logger()  # a test that logs keeps reclaim.log open; Windows cannot delete it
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
        with patch.object(browser, 'available', return_value=found):  # after it
            await self.window._download_chromium()
        self.assertEqual(self.controller.calls[-1], ([], 'install-browser'))
        self.assertEqual(self.window.summary.value, f'Chromium is ready: {found}')
        self.assertEqual(self.window.progress.value, 0.4)
        self.assertIn('Downloaded 40% of 199.3 MiB', self.window.log.value)
        self.assertFalse(self.window.browser_banner.visible)
        self.assertFalse(self.window.runs.running)

    async def test_a_failed_chromium_download_is_reported_and_offered_again(self):
        self.window.controller = _Controller(fail=True)
        with patch.object(browser, 'available', return_value=None):
            await self.window._download_chromium()
        self.assertIn('Chromium was not downloaded: Chromium could not be downloaded: offline',
                      self.window.summary.value)
        assert self.page.dialog is not None
        self.assertEqual(self.page.dialog.title, 'Error')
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

    async def test_opens_with_all_providers_and_archive_path(self):
        self.assertEqual(len(self.window.checks), len(ALL_PROVIDERS))
        self.assertEqual(len(ALL_PROVIDERS), 9)
        self.assertEqual(self.window.archive_path.value, str(self.root / 'chats'))
        self.assertEqual(self.window.archive_total.value, '0 chats in the database')

    async def test_selected_update_and_dry_run_use_selection(self):
        self.window.checks['kimi'].value = False
        await self.window._update_selected()
        self.assertEqual(self.controller.calls[0],
                         ([p for p in ALL_PROVIDERS if p != 'kimi'], 'update'))
        await self.window._dry_run()
        self.assertEqual(self.controller.calls[1][1], 'dry-run')
        self.assertEqual(self.window.progress.value, 1)
        self.assertIn('completed successfully', self.window.summary.value)

    async def test_update_all_ignores_temporary_selection(self):
        self.window.checks['kimi'].value = False
        await self.window._update_all()
        self.assertEqual(self.controller.calls[0], (ALL_PROVIDERS, 'update'))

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
                sink(ProgressEvent('moved', providers[0], total=0, message=''))  # nothing: not shown
                return summary

        self.window.controller = _Filing()
        await self.window._update_all()
        name = gui.DISPLAY_NAMES[ALL_PROVIDERS[0]]
        summary = self.window.summary.value
        self.assertIn(f' · {name}: filed 3 chats (1 as archived, 2 as deleted)', summary)
        self.assertIn(f' · {name}: replaced 2 older copies of chats', summary)
        self.assertNotIn(f'{name}:  ·', summary)
        self.assertIn('filed 3 chats', self.notify_mock.call_args.args[1])  # the notification says it too
        details = self.window.log.value
        self.assertIn('filed 3 chats (1 as archived, 2 as deleted)', details)

    async def test_a_run_that_changed_nothing_keeps_the_plain_summary(self):
        await self.window._update_all()
        self.assertEqual(self.window.runs.changes_text(), '')
        self.assertNotIn('filed', self.window.summary.value)

    async def test_rebuild_requires_confirmation(self):
        self.window._confirm_rebuild()
        self.assertEqual(self.controller.calls, [])
        assert self.page.dialog is not None
        await by_key(self.page.dialog, 'confirm-rebuild').on_click(None)
        self.assertEqual(self.controller.calls[0][1], 'rebuild')

    async def test_settings_persist(self):
        self.window._settings()
        dialog = self.page.dialog
        assert dialog is not None
        assert dialog.actions is not None
        field = partial(by_key, dialog)
        field('settings-googleaistudio').value = False
        field('settings-kimi-region').value = 'mainland'
        field('settings-chrome-path').value = '/usr/bin/chrome'
        field('settings-login-timeout').value = '180'
        field('settings-check-on-startup').value = True
        field('settings-start-at-login').value = True
        self.assertFalse(field('settings-retire-older-copies').value)
        field('settings-retire-older-copies').value = True
        with patch.object(autostart, 'set_autostart') as set_auto:
            await field('save-settings').on_click(None)
        set_auto.assert_called_once_with(True)
        saved = config.load(self.root)
        self.assertTrue(saved['retire_older_copies'])
        self.assertNotIn('googleaistudio', saved['providers'])
        self.assertEqual(saved['kimi_region'], 'mainland')
        self.assertEqual(saved['chrome_path'], '/usr/bin/chrome')
        self.assertEqual(saved['login_timeout'], 180)
        self.assertTrue(saved['check_on_startup'])
        self.assertTrue(saved['start_at_login'])
        self.assertTrue(self.window.checks['googleaistudio'].disabled)

    async def test_setup_offers_a_database_found_on_this_computer(self):
        elsewhere = self.root / 'synced' / 'chats'
        login = self.root / 'checkout' / '.playwright-profile'
        found = [discover.Found(elsewhere, 607, login, self.root / 'checkout')]
        with patch.object(discover, 'find', return_value=found):
            await self.window._setup_wizard()
        dialog = self.page.dialog
        assert dialog is not None
        self.assertIn('607 chats', by_key(dialog, 'setup-found-text-0').value)
        self.assertIn(str(login), by_key(dialog, 'setup-found-text-0').value)
        by_key(dialog, 'setup-found-0').on_click(None)
        self.assertEqual(by_key(dialog, 'setup-archive').value, str(elsewhere))
        self.assertEqual(by_key(dialog, 'setup-profile').value, str(login))

    async def test_setup_opens_when_the_search_fails(self):
        with patch.object(discover, 'find', side_effect=PermissionError('denied')):
            await self.window._setup_wizard()
        dialog = self.page.dialog
        assert dialog is not None
        self.assertEqual(dialog.title, 'Setup Reclaim My Chats')
        with self.assertRaises(LookupError):
            by_key(dialog, 'setup-found-0')

    async def test_turning_on_compression_offers_to_compress_the_saved_raw_files(self):
        from reclaim.core import writer
        from reclaim.core.model import Chat, Turn
        db = self.root / 'chats'
        database.init(db)
        saved = writer.write_chat(Chat('c1', 'Saved', 'https://x/c1', [Turn('user', 'hi')],
                                       provider='chatgpt'), db / 'ChatGPT', updated_at='1')
        writer.write_raw(saved['dir'], {'text': 'an answer ' * 500})
        self.window._settings()
        dialog = self.page.dialog
        assert dialog is not None
        by_key(dialog, 'settings-compress-raw').value = True
        await by_key(dialog, 'save-settings').on_click(None)
        self.assertTrue(config.compress_raw(self.root))
        offer = self.page.dialog
        assert offer is not None
        self.assertEqual(offer.title, 'Compress the raw.json files saved before?')
        await by_key(offer, 'compress-existing').on_click(None)
        self.assertEqual(sorted(p.name for p in saved['dir'].glob('raw.json*')), ['raw.json.gz'])
        self.assertIn('Compressed 1 raw.json files', self.window.summary.value)
        self.assertFalse(self.window.runs.running)
        self.window._settings()  # saving again, with it on already, asks nothing
        settings = self.page.dialog
        assert settings is not None
        await by_key(settings, 'save-settings').on_click(None)
        self.assertIsNone(self.page.dialog)

    async def test_review_dialog_merges_subset_and_startup_check(self):
        class _PlanController(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None):
                self.calls.append((list(providers), mode))
                if only_ids is not None:
                    self.only_ids = list(only_ids)
                assert sink is not None
                if mode == 'dry-run':
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'Chat One', 1, 2,
                                       'fetch (new)', detail='id-1'))
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'Chat Two', 2, 2,
                                       'fetch (changed)', detail='id-2'))
                return RunSummary(((providers[0], 0),))

        ctrl = _PlanController()
        self.window.controller = ctrl
        for k, v in self.window.checks.items():
            v.value = k == 'chatgpt'
        await self.window._dry_run()
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        self.assertEqual(dialog.title, 'Review updates')
        by_key(dialog, 'plan-chat-1').value = False  # uncheck Chat Two
        await by_key(dialog, 'review-merge-selected').on_click(None)
        self.assertEqual(ctrl.calls[-1], (['chatgpt'], 'update'))
        self.assertEqual(ctrl.only_ids, ['id-1'])

        config.save(self.root, providers=['chatgpt'], archive=None, check_on_startup=True)
        ctrl.calls.clear()
        self.page.pop_dialog()
        await self.window.run_startup_check_if_enabled()
        self.assertEqual(ctrl.calls[-1], (['googleaistudio', 'deepseek', 'kimi', 'chatgpt',
                                           'claude', 'googlegemini', 'antigravity',
                                           'claudecode', 'codex'],
                                          'dry-run'))

    async def test_review_dialog_shows_moves_pairs_restore_and_confirms_brake(self):
        class _MoveController(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None):
                self.calls.append((list(providers), mode))
                if only_ids is not None:
                    self.only_ids = list(only_ids)
                assert sink is not None
                if mode == 'dry-run':
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'Gone Chat', 1, 2,
                                       'move (deleted)', detail='id-gone'))
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'Restored Chat', 2, 2,
                                       'move (active)', detail='id-rest'))
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'Restored Chat', 1, 1,
                                       'fetch (restored)', detail='id-rest'))
                    sink(ProgressEvent('warning', 'chatgpt',
                                       message='Mass-change brake: 1 of 5 chats would move to archived/deleted; review required.'))
                return RunSummary(((providers[0], 0),))

        ctrl = _MoveController()
        self.window.controller = ctrl
        for k, v in self.window.checks.items():
            v.value = k == 'chatgpt'
        await self.window._dry_run()
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        controls = by_key(dialog, 'review-items').controls
        self.assertEqual(controls[0].key, 'review-brake-0')
        self.assertIn('Mass-change brake', controls[0].value)
        # Three planned events collapse to two checkboxes (Gone Chat + combined Restored Chat).
        self.assertEqual(len(controls), 3)
        self.assertIn('move (deleted)', controls[1].label)
        self.assertIn('move (active) + fetch (restored)', controls[2].label)
        await by_key(dialog, 'review-merge-all').on_click(None)  # passes confirmed IDs past brake
        self.assertEqual(ctrl.only_ids, ['id-gone', 'id-rest'])

    async def test_merge_all_skips_providers_that_failed_the_check(self):
        class _PartialController(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None):
                self.calls.append((list(providers), mode))
                assert sink is not None
                if mode == 'dry-run':
                    sink(ProgressEvent('chat_planned', 'kimi', 'Incomplete result', 1, 1,
                                       'fetch (new)', detail='kimi-id'))
                    sink(ProgressEvent('error', 'kimi', message='Connection reset'))
                    sink(ProgressEvent('chat_planned', 'chatgpt', 'New result', 1, 1,
                                       'fetch (new)', detail='chatgpt-id'))
                    return RunSummary((('kimi', 2), ('chatgpt', 0)))
                return RunSummary((('chatgpt', 0),))

        ctrl = _PartialController()
        self.window.controller = ctrl
        await self.window.runs.run(['kimi', 'chatgpt'], 'dry-run')
        self.assertIn('Connection reset', self.window.provider_status['kimi'].value)
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        planned = by_key(dialog, 'review-items').controls
        self.assertEqual(len(planned), 1)
        self.assertIn('New result', planned[0].label)
        await by_key(dialog, 'review-merge-all').on_click(None)
        self.assertEqual(ctrl.calls[-1], (['chatgpt'], 'update'))

    async def test_startup_check_disables_login_wait_in_worker_and_keeps_needs_login(self):
        observed_wait_disabled: list[bool] = []

        class _StartupController(_Controller):
            def run(self, providers, mode='update', sink=None, *, log=False, only_ids=None):
                observed_wait_disabled.append(browser.login_wait_disabled())
                assert sink is not None
                sink(ProgressEvent('run_started', total=len(providers), message=mode))
                sink(ProgressEvent('provider_started', 'chatgpt', current=1, total=len(providers)))
                sink(ProgressEvent('login_needed', 'chatgpt', message='ChatGPT requires a login.'))
                sink(ProgressEvent('provider_completed', 'chatgpt', current=1,
                                   total=len(providers), message='exit 2'))
                sink(ProgressEvent('run_completed', current=1, total=len(providers),
                                   message='exit 2'))
                return RunSummary((('chatgpt', 2),))

        config.save(self.root, providers=['chatgpt'], archive=None, check_on_startup=True)
        self.window.reload_providers()
        self.window.controller = _StartupController()
        await self.window.run_startup_check_if_enabled()
        self.assertEqual(observed_wait_disabled, [True])
        self.assertEqual(self.window.provider_chips['chatgpt'].value, 'Needs login')
        self.assertEqual(self.window.provider_status['chatgpt'].value,
                         'Needs login: ChatGPT requires a login.')

    async def test_archived_deleted_dialog_restores_and_deletes(self):
        from reclaim.core.model import Chat, Turn
        db = self.root / 'chats'
        database.init(db)
        pdir = db / 'ChatGPT'
        pdir.mkdir()
        sync = lifecycle.SyncState(pdir, 'chatgpt')
        for cid, name, state in (('a1', 'Arch Chat', 'archived'), ('d1', 'Del Chat', 'deleted')):
            stats = lifecycle.writer.write_chat(
                Chat(cid, name, f'https://x/{cid}', [Turn('user', 'hi')], provider='chatgpt'),
                pdir, updated_at='1')
            sync.mark(cid, '1', str(stats['md']), title=name)
            lifecycle.move_chat_folder(pdir, sync, cid, state, reason=state)

        await self.window._archived_deleted_dialog()
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        by_key(dialog, 'state-chat-chatgpt-a1').value = True
        await by_key(dialog, 'restore-selected').on_click(None)
        self.assertIn('Restored 1 chat', self.window.summary.value)
        self.assertEqual(len(lifecycle.list_state_chats(db)), 1)

        await self.window._archived_deleted_dialog()
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        by_key(dialog, 'state-chat-chatgpt-d1').value = True
        by_key(dialog, 'delete-selected').on_click(None)  # asks first
        confirm = self.page.dialog
        assert confirm is not None
        self.assertEqual(confirm.title, 'Delete permanently?')
        await by_key(confirm, 'confirm-delete-now').on_click(None)
        self.assertIn('Permanently deleted 1', self.window.summary.value)
        self.assertEqual(lifecycle.list_state_chats(db), [])

    async def test_plain_labels_version_release_notice_and_separate_check_status(self):
        self.assertEqual(self.window.dry_run.content, 'Check for new chats')
        self.assertEqual(self.window.rebuild.content, 'Download everything again')
        self.assertTrue(bool(self.window.version_text.value))
        self.assertFalse(self.window.release_notice.visible)

        with patch.object(releases, 'app_version', return_value='3.3.4'):
            await self.window.check_release_update(
                fetcher=lambda _u: {'tag_name': 'v3.4.0',
                                    'html_url': 'https://example.test/v3.4.0'})
        self.assertTrue(self.window.release_notice.visible)
        self.assertIn('v3.4.0', self.window.release_notice_text.value)

        info = status.ProviderStatus(
            provider='chatgpt', dir=str(self.root / 'chats' / 'ChatGPT'),
            present=True, chats=2, chat_folders=2,
            last_sync='2026-11-01 10:00:00',
            last_checked='2026-11-17 12:00:00')
        now = datetime(2026, 11, 17, 18, 0)
        self.assertEqual(gui.status_text(info, now), '2 chats · updated 1 Nov 10:00 · '
                                                     'checked today 12:00')
        details = gui.status_details(info)
        self.assertIn('Last download: 2026-11-01 10:00:00', details)
        self.assertIn('Last checked: 2026-11-17 12:00:00', details)

    async def test_status_lines_are_short_with_the_rest_in_the_tooltip(self):
        now = datetime(2026, 11, 29, 18, 0)
        self.assertEqual(gui.when('2026-11-29 09:05:00', now), 'today 09:05')
        self.assertEqual(gui.when('2026-11-28 23:59:00', now), 'yesterday 23:59')
        self.assertEqual(gui.when('2026-03-03 10:00:00', now), '3 Mar 10:00')
        self.assertEqual(gui.when('2025-03-03 10:00:00', now), '3 Mar 2025')
        self.assertEqual(gui.when('soon', now), 'soon')
        info = status.ProviderStatus(
            provider='codex', dir='x', present=True, chats=48, chat_folders=58,
            archived_chats=9, last_sync='2026-11-29 15:15:25',
            last_checked='2026-11-29 15:15:25', last_run={'ok': 55, 'failed': 2},
            last_error='disk full')
        self.assertEqual(gui.status_text(info, now),
                         '48 chats · 1 older copies · 9 archived · updated today 15:15 · '
                         '2 failed last time · last attempt failed')
        details = gui.status_details(info)
        self.assertIn('Last run: 55 saved, 2 failed', details)
        self.assertIn('Last attempt failed: disk full', details)
        empty = status.ProviderStatus(provider='kimi', dir='x', present=False)
        self.assertEqual(gui.status_text(empty, now), 'No chats saved yet')

    async def test_providers_found_later_are_offered_once(self):
        web = [p for p in ALL_PROVIDERS if uses_browser(p)]
        config.save(self.root, providers=web, archive=None)
        await self.window.refresh_archive()
        self.assertTrue(self.window.offer_banner.visible)
        self.assertIn('Not in your providers yet: Google Antigravity, Claude Code and Codex, '
                      'found on this computer.', self.window.offer_text.value)
        await by_key(self.window.offer_banner, 'enable-offered').on_click(None)
        saved = config.load(self.root)
        self.assertEqual(saved['providers'], [*web, 'antigravity', 'claudecode', 'codex'])
        self.assertEqual(saved['offered_providers'], ['antigravity', 'claudecode', 'codex'])
        self.assertFalse(self.window.offer_banner.visible)
        self.assertIn('codex', self.window.enabled)
        self.assertIn('Added Google Antigravity, Claude Code and Codex', self.window.summary.value)

    async def test_a_declined_provider_is_not_offered_again(self):
        config.save(self.root, providers=['chatgpt', 'claude'], archive='elsewhere')
        await self.window.refresh_archive()
        offered = list(self.window._offered)
        self.assertIn('codex', offered)
        await by_key(self.window.offer_banner, 'dismiss-offered').on_click(None)
        saved = config.load(self.root)
        self.assertEqual(saved['providers'], ['chatgpt', 'claude'])
        self.assertEqual(saved['archive'], 'elsewhere')  # other settings kept
        self.assertEqual(saved['offered_providers'], sorted(offered))
        await self.window.refresh_archive()
        self.assertFalse(self.window.offer_banner.visible)

    async def test_a_provider_unticked_in_settings_is_not_offered_back(self):
        self.window._settings()
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        by_key(dialog, 'settings-kimi').value = False
        await by_key(dialog, 'save-settings').on_click(None)
        saved = config.load(self.root)
        self.assertNotIn('kimi', saved['providers'])
        self.assertIn('kimi', saved['offered_providers'])
        self.assertFalse(self.window.offer_banner.visible)

    async def test_without_a_providers_list_nothing_is_offered(self):
        await self.window.refresh_archive()
        self.assertFalse(self.window.offer_banner.visible)

    async def test_failure_is_visible(self):
        self.controller.fail = True
        await self.window._update_selected()
        self.assertIn('completed with errors', self.window.summary.value)
        self.assertIn('Synthetic failure', self.window.log.value)

    async def test_stop_button_stops_running_update_after_current_chat(self):
        self.assertTrue(self.window.stop_button.disabled)
        seen_enabled = []

        class _InteractiveStopController(_Controller):
            def __init__(self, window: gui.ReclaimWindow):
                super().__init__()
                self.window = window

            def run(self, providers, mode='update', sink=None, *, log=False,
                    only_ids=None):
                assert sink is not None
                seen_enabled.append(not self.window.stop_button.disabled)
                sink(ProgressEvent('run_started', total=len(providers), message=mode))
                sink(ProgressEvent('provider_started', providers[0], current=1,
                                   total=len(providers)))
                self.window._stop_run()
                sink(ProgressEvent('stopped', providers[0], current=1, total=2,
                                   message='Stopped after 1 of 2 chats'))
                sink(ProgressEvent('provider_completed', providers[0], current=1,
                                   total=len(providers), message='exit 0'))
                sink(ProgressEvent('run_completed', current=len(providers),
                                   total=len(providers), message='exit 0'))
                return RunSummary(((providers[0], 0),))

        controller = _InteractiveStopController(self.window)
        self.window.controller = controller
        for name, check in self.window.checks.items():
            check.value = name == 'chatgpt'
        await self.window._update_selected()
        self.assertEqual(seen_enabled, [True])
        self.assertTrue(controller.stopped)
        self.assertTrue(self.window.stop_button.disabled)
        self.assertTrue(self.window.summary.value.startswith('Update stopped · ChatGPT: ok'))
        self.assertIn('Stopped after 1 of 2 chats', self.window.log.value)

        # Before refresh_archive runs (or in dry-run), completed event keeps the Stopped row.
        self.window.runs.event(ProgressEvent('stopped', 'kimi', message='Stopped after 1 of 2 chats'))
        self.window.runs.event(ProgressEvent('provider_completed', 'kimi', current=1, total=1,
                                         message='exit 0'))
        self.assertEqual(self.window.provider_status['kimi'].value, 'Stopped after 1 of 2 chats')


class _RaisingController(_Controller):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def run(self, providers, mode='update', sink=None, *, log=False,
            only_ids=None):
        self.calls.append((list(providers), mode))
        raise self.exc


class _WarningController(_Controller):
    def run(self, providers, mode='update', sink=None, *, log=False,
            only_ids=None):
        assert sink is not None
        sink(ProgressEvent('warning', providers[0], 'Example', message='raw.json was not saved'))
        return super().run(providers, mode, sink, log=log, only_ids=only_ids)


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGuiSafeguards(unittest.IsolatedAsyncioTestCase):
    """Phase 1 problems are explained in the window, with a way to fix them."""

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.page = _Page()
        self.notify_patch = patch.object(autostart, 'notify_desktop', return_value=True)
        self.notify_patch.start()

    async def asyncTearDown(self):
        self.notify_patch.stop()
        logs.close_logger()  # a test that logs keeps reclaim.log open; Windows cannot delete it
        self.temp.cleanup()

    async def open(self, controller=None):
        window = gui.ReclaimWindow(self.page, self.root, controller or _Controller())
        await window.refresh_archive()
        return window

    def actions(self, window) -> dict[str, Any]:
        return {str(control.key): control for control in window.notice_actions.controls}

    async def test_invalid_settings_show_a_banner_and_can_be_reset(self):
        (self.root / '.reclaim.json').write_text('{"providers": ["chatgpt"],}')
        window = await self.open()
        self.assertTrue(window.notice.visible)
        self.assertIn('is not valid JSON', window.notice_text.value)
        self.assertTrue(window.update_all.disabled)
        self.assertTrue(window.settings_button.disabled)
        await self.actions(window)['notice-reset-settings'].on_click(None)
        self.assertFalse(window.notice.visible)
        self.assertFalse(window.update_all.disabled)
        self.assertEqual(len(window.enabled), len(ALL_PROVIDERS))
        self.assertIn('old file was kept', window.summary.value)
        self.assertEqual(len(list(self.root.glob('.reclaim.json.invalid-*'))), 1)

    async def test_missing_database_offers_retry_choose_and_create(self):
        target = self.root / 'unmounted' / 'chats'
        config.save(self.root, providers=['chatgpt'], archive=str(target))
        controller = _Controller()
        window = await self.open(controller)
        self.assertTrue(window.notice.visible)
        self.assertIn('was not found', window.notice_text.value)
        self.assertEqual(sorted(self.actions(window)), ['notice-choose-folder',
                                                        'notice-create-database', 'notice-retry'])
        await window._update_all()
        self.assertEqual(controller.calls, [])  # blocked: no run starts
        self.actions(window)['notice-create-database'].on_click(None)
        assert self.page.dialog is not None
        await by_key(self.page.dialog, 'confirm-create-database').on_click(None)
        self.assertTrue((target / database.MARKER).exists())
        self.assertFalse(window.notice.visible)

    async def test_default_database_on_first_use_needs_no_banner(self):
        window = await self.open()
        self.assertFalse(window.notice.visible)
        self.assertFalse(window.update_all.disabled)

    async def test_locked_database_shows_who_holds_it_and_can_be_unlocked(self):
        folder = self.root / 'chats'
        database.init(folder)
        (folder / locks.LOCK_NAME).write_text('{"host": "laptop-elsewhere", "pid": 1}')
        holder = locks.read_holder(folder) or {}
        window = await self.open(_RaisingController(
            locks.LockedError(folder, holder, removable=True)))
        await window._update_all()
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        self.assertIn('laptop-elsewhere', dialog.content.value)
        by_key(dialog, 'remove-lock').on_click(None)
        self.assertIsNone(locks.read_holder(folder))
        self.assertIn('Lock removed', window.summary.value)

    async def test_warnings_appear_in_the_summary(self):
        window = await self.open(_WarningController())
        await window._update_all()
        self.assertIn('1 warning (see Details)', window.summary.value)
        self.assertIn('raw.json was not saved', window.log.value)

    async def test_choosing_an_empty_folder_creates_a_database_after_confirmation(self):
        window = await self.open()
        new_folder = self.root / 'synced' / 'Chats'
        window._settings()
        dialog = self.page.dialog
        assert dialog is not None and dialog.actions is not None
        by_key(dialog, 'settings-archive').value = str(new_folder)
        await by_key(dialog, 'save-settings').on_click(None)
        confirm = self.page.dialog
        assert confirm is not None
        self.assertEqual(confirm.title, 'Create a new database?')
        await by_key(confirm, 'confirm-create-database').on_click(None)
        self.assertTrue((new_folder / database.MARKER).exists())
        self.assertEqual(config.load(self.root)['archive'], str(new_folder))
        self.assertEqual(window.archive_path.value, str(new_folder))


class _CheckController(_Controller):
    def run(self, providers, mode='update', sink=None, *, log=False,
            only_ids=None):
        self.calls.append((list(providers), mode))
        assert sink is not None
        for name in providers:
            sink(ProgressEvent('checked', name, message='logged in · 3 chats listed'))
        return RunSummary(tuple((name, 0) for name in providers))


class _Clipboard:
    copied: ClassVar[list[str]] = []  # what the fake clipboard received

    async def set(self, value):
        _Clipboard.copied.append(value)


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGuiDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.page = _Page()
        self.controller = _CheckController()
        self.window = gui.ReclaimWindow(self.page, self.root, self.controller)
        await self.window.refresh_archive()

    async def asyncTearDown(self):
        self.temp.cleanup()

    def dialog_actions(self):
        dialog = self.page.dialog
        assert dialog is not None
        return {a.key: a for a in dialog.actions}

    def dialog_text(self):
        dialog = self.page.dialog
        assert dialog is not None
        texts = []

        def walk(control):
            if isinstance(control, gui.ft.Text) and control.value:
                texts.append(control.value)
            for attr in ('controls', 'content'):
                child = getattr(control, attr, None)
                if isinstance(child, list):
                    for item in child:
                        walk(item)
                elif child is not None:
                    walk(child)

        walk(dialog.content)
        return ' '.join(texts)

    def dialog_control(self, key: str) -> Any:
        dialog = self.page.dialog
        assert dialog is not None
        pending = [dialog.content]
        while pending:
            control = pending.pop()
            if getattr(control, 'key', None) == key:
                return control
            for attr in ('controls', 'content'):
                child = getattr(control, attr, None)
                if isinstance(child, list):
                    pending.extend(child)
                elif child is not None:
                    pending.append(child)
        raise AssertionError(f'missing control {key}')

    async def test_panel_shows_checks_and_runs_the_live_check(self):
        await self.window._diagnostics()
        self.assertIn('Settings: defaults (no settings file)', self.dialog_text())
        actions = self.dialog_actions()
        await actions['diagnostics-live'].on_click(None)
        self.assertEqual(self.controller.calls[0][1], 'check')
        self.assertIn('Live check completed successfully', self.window.summary.value)
        self.assertIn('ChatGPT: logged in · 3 chats listed', self.dialog_text())
        self.assertEqual(self.window.provider_status['kimi'].value,
                         'Live check: logged in · 3 chats listed')

    async def test_per_provider_live_checks_accumulate_in_provider_order(self):
        await press(self.window.provider_login_buttons['chatgpt'])
        await press(self.window.provider_login_buttons['googleaistudio'])
        await press(self.window.provider_login_buttons['chatgpt'])
        self.assertEqual([c.area for c in self.window.runs.live_results],
                         ['googleaistudio', 'chatgpt'])
        await self.window._diagnostics()
        text = self.dialog_text()
        self.assertIn('Google AI Studio: logged in · 3 chats listed', text)
        self.assertIn('ChatGPT: logged in · 3 chats listed', text)

    async def test_copy_diagnostics(self):
        await self.window._diagnostics()
        actions = self.dialog_actions()
        with patch.object(gui.ft, 'Clipboard', _Clipboard):
            await actions['diagnostics-copy'].on_click(None)
        self.assertIn('Reclaim My Chats diagnostics', _Clipboard.copied[-1])
        self.assertIn('Diagnostics copied', self.window.summary.value)

    async def test_antigravity_is_checked_not_logged_in_and_cannot_be_captured(self):
        # Antigravity's conversations are files on this computer: no login, nothing to capture.
        self.assertEqual(self.window.provider_login_buttons['antigravity'].content, 'Check')
        self.assertEqual(self.window.provider_login_buttons['chatgpt'].content, 'Log in')
        self.window.table.chip_for_event(ProgressEvent('checked', 'antigravity'))
        self.assertEqual(self.window.provider_chips['antigravity'].value, 'Checked')
        self.window.table.chip_for_event(ProgressEvent('checked', 'chatgpt'))
        self.assertEqual(self.window.provider_chips['chatgpt'].value, 'Logged in')
        await self.window._diagnostics()
        options = [o.key for o in self.dialog_control('capture-provider').options]
        self.assertNotIn('antigravity', options)
        self.assertIn('chatgpt', options)

    async def test_capture_a_chat_runs_controller_and_shows_open_folder(self):
        await self.window._diagnostics()
        provider = self.dialog_control('capture-provider')
        url = self.dialog_control('capture-url')
        capture_btn = self.dialog_control('diagnostics-capture')
        self.assertFalse(capture_btn.disabled)
        provider.value = 'claude'
        url.value = 'https://claude.ai/chat/1234'
        await capture_btn.on_click(None)
        self.assertEqual(self.controller.capture_calls,
                         [('claude', 'https://claude.ai/chat/1234', None)])
        self.assertIn('Capture completed successfully', self.window.summary.value)
        self.assertEqual(self.window.provider_status['claude'].value,
                         'Capture: 1 response recorded')
        saved = self.dialog_control('capture-saved')
        self.assertIn('claude-capture.json', saved.value)
        open_btn = self.dialog_control('capture-open-folder')
        with patch.object(gui_window, 'open_directory') as opener:
            open_btn.on_click(None)
        opener.assert_called_once_with(Path(tempfile.gettempdir()))

    async def test_capture_disabled_when_blocked_and_requires_url(self):
        self.window.blocked = True
        await self.window._diagnostics()
        self.assertTrue(self.dialog_control('diagnostics-capture').disabled)
        self.window.blocked = False
        await self.window._diagnostics()
        await self.dialog_control('diagnostics-capture').on_click(None)
        self.assertEqual(self.controller.capture_calls, [])
        assert self.page.dialog is not None
        self.assertEqual(self.page.dialog.title, 'Error')


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestGuiLoginRequest(unittest.IsolatedAsyncioTestCase):
    async def test_login_request_shows_in_the_status_and_the_provider_row(self):
        with tempfile.TemporaryDirectory() as temp:
            page = _Page()
            window = gui.ReclaimWindow(page, Path(temp), _Controller())
            await window.refresh_archive()
            request = 'Log in to Kimi in the browser window. Waiting up to 120 seconds...'
            window.runs.event(ProgressEvent('provider_started', 'kimi', current=1, total=1))
            window.runs.event(ProgressEvent('login_needed', 'kimi', message=request))
            self.assertEqual(window.current.value, f'Kimi: {request}')
            self.assertEqual(window.provider_status['kimi'].value,
                             'Waiting for login in the browser window')
            self.assertIn(f'Kimi: {request}', window.log.value)
            window.runs.event(ProgressEvent('logged_in', 'kimi', message='Logged in.'))
            self.assertEqual(window.provider_status['kimi'].value, 'Running')
            window.runs.event(ProgressEvent('chat_started', 'kimi', 'Example', 1, 2))
            self.assertNotIn('Example', window.log.value)  # progress, not Details

    async def test_login_banner_provider_table_and_first_run_setup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = _Page()
            controller = _Controller()
            window = gui.ReclaimWindow(page, root, controller)
            await window.refresh_archive()
            self.assertTrue(window.setup_banner.visible)

            # Login banner + Bring browser forward button
            window.runs.event(ProgressEvent('login_needed', 'chatgpt', message='Log in to ChatGPT...'))
            self.assertTrue(window.login_banner.visible)
            self.assertEqual(window.provider_chips['chatgpt'].value, 'Needs login')
            bring_handler: Any = window.bring_browser_button.on_click
            assert bring_handler is not None
            bring_handler(None)
            self.assertTrue(controller.brought_forward)
            window.runs.event(ProgressEvent('logged_in', 'chatgpt', message='Logged in.'))
            self.assertFalse(window.login_banner.visible)

            # Per-row Log in & Review buttons
            await press(window.provider_login_buttons['chatgpt'])
            self.assertEqual(controller.calls[-1], (['chatgpt'], 'check'))
            await press(window.provider_review_buttons['chatgpt'])
            self.assertEqual(controller.calls[-1], (['chatgpt'], 'dry-run'))

            # First-run setup wizard (chrome check + Playwright fallback + save + login)
            with (patch.object(browser, 'find_chrome', return_value=None),
                  patch.object(browser, 'find_playwright_chromium',
                               return_value='/cache/ms-playwright/chromium-1248/chrome-linux64/chrome')):
                await window._setup_wizard()
            fallback_dialog = page.dialog
            assert fallback_dialog is not None
            self.assertIn('Playwright Chromium detected:',
                          by_key(fallback_dialog, 'setup-chrome-status').value)
            page.pop_dialog()

            with (patch.object(browser, 'find_chrome', return_value=None),
                  patch.object(browser, 'find_playwright_chromium', return_value=None),
                  patch.object(browser, 'flatpak_browser', return_value='Google Chrome')):
                await window._setup_wizard()
            flatpak_dialog = page.dialog
            assert flatpak_dialog is not None
            self.assertIn('Google Chrome is installed as a Flatpak',
                          by_key(flatpak_dialog, 'setup-chrome-status').value)
            page.pop_dialog()

            with patch.object(browser, 'find_chrome', return_value=r'C:\Program Files\Microsoft\Edge\Application\msedge.exe'):
                await window._setup_wizard()
            edge_dialog = page.dialog
            assert edge_dialog is not None
            self.assertIn('Microsoft Edge detected:',
                          by_key(edge_dialog, 'setup-chrome-status').value)
            page.pop_dialog()

            # Window close/disconnect stops an active run.
            window.runs.running = True
            page.on_disconnect(None)
            self.assertTrue(controller.stopped)
            window.runs.running = False

            with patch.object(browser, 'find_chrome', return_value='/usr/bin/chrome'):
                await window._setup_wizard()
            dialog = page.dialog
            assert dialog is not None and dialog.actions is not None
            self.assertIn('/usr/bin/chrome', by_key(dialog, 'setup-chrome-status').value)
            await by_key(dialog, 'setup-save-login').on_click(None)
            self.assertTrue((root / 'chats' / database.MARKER).exists())
            self.assertTrue((root / '.reclaim.json').exists())
            self.assertFalse(window.setup_banner.visible)
            self.assertEqual(controller.calls[-1][1], 'check')


class TestOptionalGui(unittest.TestCase):
    def test_cli_entry_explains_missing_extra(self):
        stderr = StringIO()
        with patch.object(gui, 'ft', None), patch.object(sys, 'stderr', stderr):
            self.assertEqual(gui.main(), 2)
        self.assertIn('reclaimmychats[gui]', stderr.getvalue())

    def test_startup_error_omits_log_path_when_log_cannot_open(self):
        reported = []
        fake_ft = type('FakeFt', (), {'run': staticmethod(lambda _: (_ for _ in ()).throw(RuntimeError('boom')))})()
        with (patch.object(gui, 'ft', fake_ft),
              patch.object(sys, 'stderr', None),
              patch.object(logs, 'get_logger', side_effect=PermissionError('read-only')),
              patch.object(gui, '_report_startup_error', side_effect=reported.append)):
            self.assertEqual(gui.main(), 1)
        self.assertEqual(len(reported), 1)
        self.assertIn('boom', reported[0])
        self.assertNotIn('Details were written to:', reported[0])

    def test_startup_exception_logs_and_reports_when_stderr_is_absent(self):
        with tempfile.TemporaryDirectory() as temp:
            fake_ft = type('FakeFt', (), {
                'run': staticmethod(lambda _app: (_ for _ in ()).throw(RuntimeError('boom'))),
            })
            with (patch.dict(os.environ, {'RECLAIM_HOME': temp}),
                  patch.object(gui, 'ft', fake_ft),
                  patch.object(sys, 'stderr', None),
                  patch.object(gui, '_report_startup_error') as report):
                self.assertEqual(gui.main(), 1)
            report.assert_called_once()
            message = report.call_args.args[0]
            self.assertIn('boom', message)
            self.assertIn('reclaim.log', message)
            logged = logs.log_file(Path(temp)).read_text(encoding='utf-8')
            self.assertIn('RuntimeError: boom', logged)

        stderr = StringIO()
        fake_ft = type('FakeFt', (), {
            'run': staticmethod(lambda _app: (_ for _ in ()).throw(RuntimeError('boom'))),
        })
        with tempfile.TemporaryDirectory() as temp:
            with (patch.dict(os.environ, {'RECLAIM_HOME': temp}),
                  patch.object(gui, 'ft', fake_ft),
                  patch.object(sys, 'stderr', stderr)):
                with self.assertRaisesRegex(RuntimeError, 'boom'):
                    gui.main()
