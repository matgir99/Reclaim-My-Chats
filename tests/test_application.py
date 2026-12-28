"""Offline tests for the shared native-provider application boundary."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from reclaim.core import browser, config, engine, fsutil, locks, logs
from reclaim.core import status
from reclaim.core.events import ProgressEvent
from reclaim.core.manifest import SyncState, report_dry_run
from reclaim.core.manifest import write_attempt, write_manifest
from reclaim.core.service import ArchiveController, BusyOperationError, RunSummary


class TestApplicationConfig(unittest.TestCase):
    def test_settings_round_trip_preserves_unknown_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / '.reclaim.json').write_text(json.dumps({'future': 42}))
            config.save(root, providers=['chatgpt'], archive='archive', profile='old-profile')
            self.assertEqual(config.load(root), {
                'future': 42, 'version': config.SETTINGS_VERSION,
                'providers': ['chatgpt'],
                'archive': 'archive', 'profile': 'old-profile',
            })
            self.assertEqual(config.archive_root(root), root / 'archive')
            self.assertEqual(config.profile_root(root), root / 'old-profile')

    def test_invalid_settings_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / '.reclaim.json'
            path.write_text('{bad json')
            with self.assertRaises(ValueError):
                config.save(root, providers=['kimi'], archive='chats')
            self.assertEqual(path.read_text(), '{bad json')
            with self.assertRaises(ValueError):
                config.save(root, providers=[], archive='chats')

    def test_home_override_preserves_existing_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict('os.environ', {'RECLAIM_HOME': temp}):
                self.assertEqual(config.default_root(), Path(temp).resolve())

    def test_frozen_app_uses_writable_data_home(self):
        with tempfile.TemporaryDirectory() as temp:
            with (patch.object(config.sys, 'frozen', True, create=True),
                  patch.dict('os.environ', {'XDG_DATA_HOME': temp}, clear=True)):
                if config.os.name == 'posix' and config.sys.platform == 'linux':
                    self.assertEqual(config.default_root(), Path(temp) / 'ReclaimMyChats')

    def test_missing_browser_has_an_actionable_error(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = SimpleNamespace(chromium=SimpleNamespace(
                executable_path=str(Path(temp) / 'missing-chromium')))
            with (patch('reclaim.core.browser.find_chrome', return_value=None),
                  patch('reclaim.core.browser.find_playwright_chromium', return_value=None),
                  patch('reclaim.core.browser.flatpak_browser', return_value=None)):
                with self.assertRaisesRegex(browser.BrowserUnavailableError,
                                            'Use Download Chromium in the window'):
                    browser.launch(fake, profile_dir=Path(temp) / 'profile')

    def test_a_packaged_app_falls_back_to_the_cached_playwright_chromium(self):
        """Inside a packaged app Playwright expects Chromium in the app folder,
        which has none; the Chromium in the user's Playwright cache still works."""
        with tempfile.TemporaryDirectory() as temp:
            cached = Path(temp) / 'ms-playwright' / 'chromium-1' / 'chrome-linux64' / 'chrome'
            launched = {}

            def launch_persistent_context(**kwargs):
                launched.update(kwargs)
                return SimpleNamespace(pages=['page'], new_page=lambda: 'page')

            fake = SimpleNamespace(chromium=SimpleNamespace(
                executable_path=str(Path(temp) / 'app' / '.local-browsers' / 'chrome'),
                launch_persistent_context=launch_persistent_context))
            with (patch('reclaim.core.browser.find_chrome', return_value=None),
                  patch('reclaim.core.browser.find_playwright_chromium',
                        return_value=str(cached))):
                _ctx, page = browser.launch(fake, profile_dir=Path(temp) / 'profile')
            browser.clear_active_page()
        self.assertEqual(page, 'page')
        self.assertEqual(launched['executable_path'], str(cached))

    def test_a_flatpak_browser_is_named_in_the_error(self):
        with tempfile.TemporaryDirectory() as temp:
            exported = Path(temp) / 'flatpak' / 'exports' / 'bin' / 'com.google.Chrome'
            exported.parent.mkdir(parents=True)
            exported.write_text('#!/bin/sh\n')
            with (patch.object(browser.sys, 'platform', 'linux'),
                  patch.dict('os.environ', {'XDG_DATA_HOME': temp})):
                self.assertEqual(browser.flatpak_browser(), 'Google Chrome')
                message = browser.no_browser_message()
            self.assertIn('Google Chrome is installed as a Flatpak', message)
            self.assertIn('reclaim install-browser', message)
            with (patch.object(browser.sys, 'platform', 'darwin'),
                  patch.dict('os.environ', {'XDG_DATA_HOME': temp})):
                self.assertIsNone(browser.flatpak_browser())


class TestProgressEvents(unittest.TestCase):
    def test_a_later_cli_manifest_supersedes_an_older_failed_attempt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / 'ChatGPT'
            write_attempt(out, 10, 2, 'listing failed')
            self.assertEqual(status.describe('chatgpt', 'ChatGPT', root).last_error,
                             'listing failed')
            write_manifest(out, 'chatgpt', [{'ok': True}], 20)
            self.assertIsNone(status.describe('chatgpt', 'ChatGPT', root).last_error)

    def test_dry_run_emits_structured_plan_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = SyncState(root, 'chatgpt', migrate=False)
            state.mark('one', '1', 'one.md')
            events: list[ProgressEvent] = []
            chats = [{'id': 'one', 'title': 'Unchanged'},
                     {'id': 'two', 'title': 'New'}]
            report_dry_run(chats, {'one': '1', 'two': '2'}, state, True,
                           sink=events.append, provider='chatgpt')
            self.assertEqual([(e.kind, e.message, e.current, e.total)
                              for e in events], [
                                  ('chat_planned', 'skip (unchanged)', 1, 2),
                                  ('chat_planned', 'fetch (new)', 2, 2),
                                  ('plan', ('would fetch: 1 (1 new, 0 changed) · '
                                            'would skip: 1 unchanged'), 0, 1),
                              ])
            self.assertEqual(events[-1].detail, '  - New')
            self.assertEqual(list(root.iterdir()), [])


class _FakeContext:
    closed = False

    def close(self):
        self.closed = True


class _FakePlaywright:
    def __enter__(self):
        return object()

    def __exit__(self, *_):
        return False


class _FakeProvider(engine.Provider):
    def __init__(self, exit_code=0):
        self.argv = None
        self.exit_code = exit_code

    def parse_args(self, argv=None):
        self.argv = argv
        return super().parse_args(argv)

    def run_session(self, page, args, sink=None):
        if sink:
            sink(ProgressEvent('chat_completed', 'chatgpt', 'Example', 1, 1))
        return self.exit_code


class TestArchiveController(unittest.TestCase):
    def test_status_write_failure_cannot_be_reported_as_success(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = _FakeProvider()
            events: list[ProgressEvent] = []
            with (patch('reclaim.core.service.provider', return_value=fake),
                  patch('reclaim.core.service.write_attempt', side_effect=PermissionError('read only')),
                  patch('reclaim.core.service.browser.launch', return_value=(_FakeContext(), object())),
                  patch('playwright.sync_api.sync_playwright', return_value=_FakePlaywright())):
                result = ArchiveController(Path(temp)).run(['chatgpt'], sink=events.append)
            self.assertEqual(result.exit_code, 2)
            self.assertTrue(any(e.kind == 'error' and 'Could not save run status' in e.message
                                for e in events))

    def test_failed_dry_run_does_not_write_attempt_or_archive_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake = _FakeProvider()
            with (patch('reclaim.core.service.provider', return_value=fake),
                  patch.object(fake, 'run_session', side_effect=RuntimeError('listing failed')),
                  patch('reclaim.core.service.browser.launch', return_value=(_FakeContext(), object())),
                  patch('playwright.sync_api.sync_playwright', return_value=_FakePlaywright())):
                result = ArchiveController(root).run(['chatgpt'], 'dry-run')
            self.assertEqual(result.exit_code, 2)
            # A preview writes no database, records or lock leftovers; only the
            # log file and the login data folder the browser uses.
            self.assertFalse((root / 'chats').exists())
            self.assertEqual(sorted(p.name for p in root.iterdir()), ['.playwright-profile', 'logs'])
            self.assertEqual([p.name for p in (root / '.playwright-profile').iterdir()],
                             ['.reclaim.lock'])
            self.assertEqual((root / '.playwright-profile' / '.reclaim.lock').read_text(), '')
            self.assertIn('listing failed', (root / 'logs' / 'reclaim.log').read_text())

    def test_provider_exception_is_reported_persisted_and_does_not_stop_other_providers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            controller = ArchiveController(root)
            failed, good = _FakeProvider(), _FakeProvider()
            out = root / 'chats' / 'ChatGPT'
            out.mkdir(parents=True)
            manifest = write_manifest(out, 'chatgpt', [{'ok': True}, {'ok': True}], 1)
            previous = manifest.read_bytes()
            ctx = _FakeContext()
            events: list[ProgressEvent] = []
            with (patch('reclaim.core.service.provider',
                        side_effect=lambda name: failed if name == 'chatgpt' else good),
                  patch.object(failed, 'run_session', side_effect=RuntimeError('listing failed')),
                  patch('reclaim.core.service.browser.launch', return_value=(ctx, object())),
                  patch('playwright.sync_api.sync_playwright', return_value=_FakePlaywright())):
                result = controller.run(['chatgpt', 'claude'], sink=events.append)
            self.assertEqual(result.codes, (('chatgpt', 2), ('claude', 0)))
            self.assertEqual(result.exit_code, 2)
            self.assertTrue(any(e.kind == 'error' and e.message == 'listing failed'
                                for e in events))
            infos = status.scan(root / 'chats')
            info = next(i for i in infos if i.provider == 'chatgpt')
            self.assertEqual(info.last_error, 'listing failed')
            self.assertEqual(info.last_run['chats'], 2)
            self.assertEqual(manifest.read_bytes(), previous)
            self.assertTrue(ctx.closed)
            self.assertFalse(controller.busy)

    def test_mode_translation_and_events(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            controller = ArchiveController(root)
            fake = _FakeProvider()
            ctx = _FakeContext()
            events: list[ProgressEvent] = []
            with (patch('reclaim.core.service.provider', return_value=fake),
                  patch('reclaim.core.service.browser.launch', return_value=(ctx, object())),
                  patch('playwright.sync_api.sync_playwright', return_value=_FakePlaywright())):
                summary = controller.run(['chatgpt'], 'dry-run', events.append)
            self.assertIsInstance(summary, RunSummary)
            self.assertEqual(summary.exit_code, 0)
            assert fake.argv is not None
            self.assertIn('--dry-run', fake.argv)
            self.assertEqual(fake.argv[fake.argv.index('-o') + 1],
                             str(root / 'chats' / 'ChatGPT'))
            self.assertEqual([e.kind for e in events], [
                'run_started', 'provider_started', 'chat_completed',
                'provider_completed', 'run_completed',
            ])
            self.assertTrue(ctx.closed)

    def test_busy_operation_rejected(self):
        controller = ArchiveController()
        self.assertTrue(controller._lock.acquire(blocking=False))
        try:
            with self.assertRaises(BusyOperationError):
                controller.run(['chatgpt'])
        finally:
            controller._lock.release()

    def test_invalid_selection_rejected_before_browser(self):
        controller = ArchiveController()
        for names in ([], ['unknown']):
            with self.assertRaises(ValueError):
                controller.run(names)

    def test_nested_log_capture_and_case_normalized_locks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with logs.capture(root, 'outer'):
                with logs.capture(root, 'inner'):
                    print('inside nested capture')
                print('after inner capture')
            text = logs.log_file(root).read_text(encoding='utf-8')
            self.assertIn('inside nested capture', text)
            self.assertIn('after inner capture', text)
            self.assertIn('=== outer: finished', text)

            db = root / 'chats'
            with locks.hold(db, 'update'):
                self.assertTrue(locks.held_here(db))
                alt = root / '.' / ('CHATS' if config.os.name == 'nt' else 'chats')
                self.assertTrue(locks.held_here(alt))

            attempts = 0

            def flaky_rename() -> None:
                nonlocal attempts
                attempts += 1
                if attempts < 2:
                    err = PermissionError('locked by antivirus')
                    err.winerror = 5  # type: ignore[attr-defined]
                    raise err

            with (patch.object(fsutil, '_is_windows', return_value=True),
                  patch.object(fsutil.time, 'sleep')):
                fsutil.windows_retry_op(flaky_rename)
            self.assertEqual(attempts, 2)
