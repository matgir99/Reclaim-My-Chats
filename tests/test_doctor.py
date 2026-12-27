"""Diagnostics (core/doctor.py), the live check mode and `reclaim doctor`. Offline."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim import __main__ as cli
from reclaim.core import config, database, doctor, engine, locks
from reclaim.core.events import ProgressEvent
from reclaim.core.service import ArchiveController
from reclaim.core.writer import write_chat
from reclaim.core.model import Chat, Turn


class _Context:
    def close(self):
        pass


class _Playwright:
    def __enter__(self):
        return object()

    def __exit__(self, *_):
        return False


class _Spec(engine.Provider):
    name = 'chatgpt'
    noun = 'conversations'

    def open(self, page):
        return None

    def listing(self, session):
        return [engine.ChatRef(id='a'), engine.ChatRef(id='b')]

    def run_session(self, *_args, **_kwargs):
        raise AssertionError('a live check must not run an update')


class TestDoctor(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name).resolve()  # macOS /var, Windows short names
        # A first start's search for a database elsewhere finds nothing, whatever this computer holds.
        nothing = patch.object(doctor.discover, 'find', return_value=[])
        nothing.start()
        self.addCleanup(nothing.stop)

    def tearDown(self):
        self._temp.cleanup()

    def by_area(self, checks):
        return {c.area: c for c in checks}

    def test_first_use_is_in_order(self):
        with patch.object(doctor.browser, 'find_chrome', return_value='/usr/bin/chrome'):
            checks = self.by_area(doctor.run_checks(self.root))
        self.assertEqual(checks['Database'].status, doctor.INFO)  # created by the first update
        self.assertEqual(checks['Browser'].status, doctor.OK)
        self.assertFalse(any(c.status == doctor.PROBLEM for c in checks.values()))

    def test_a_first_start_names_a_database_found_elsewhere(self):
        found = [doctor.discover.Found(self.root / 'synced' / 'chats', 607,
                                       self.root / 'checkout' / '.playwright-profile')]
        with (patch.object(doctor.discover, 'find', return_value=found),
              patch.object(doctor.browser, 'find_chrome', return_value='/usr/bin/chrome')):
            checks = self.by_area(doctor.run_checks(self.root))
        other = checks['Found database']
        self.assertEqual(other.status, doctor.INFO)
        self.assertIn('607 chats · login data', other.detail)
        self.assertIn('"archive"', other.advice)
        with (patch.object(doctor.discover, 'find', side_effect=PermissionError('denied')),
              patch.object(doctor.browser, 'find_chrome', return_value='/usr/bin/chrome')):
            failed = self.by_area(doctor.run_checks(self.root))
        self.assertEqual(failed['Found database'].detail, 'Could not look for one: denied')
        config.save(self.root, providers=['chatgpt'], archive=None)
        database.init(self.root / 'chats')
        with patch.object(doctor.discover, 'find', side_effect=AssertionError('not searched')):
            doctor.run_checks(self.root)  # a database of its own: nothing is searched

    def test_fresh_nonexistent_root_reports_writable_log_file(self):
        fresh = self.root / 'fresh-user-data' / 'ReclaimMyChats'
        with patch.object(doctor.browser, 'find_chrome', return_value='/usr/bin/chrome'):
            checks = self.by_area(doctor.run_checks(fresh))
        self.assertEqual(checks['Log file'].status, doctor.OK)

    def test_problems_come_with_advice(self):
        (self.root / '.reclaim.json').write_text('{"archive": 42}')
        with (patch.object(doctor.browser, 'find_chrome', return_value=None),
              patch.object(doctor.browser, 'find_playwright_chromium', return_value=None)):
            checks = doctor.run_checks(self.root)
        areas = self.by_area(checks)
        self.assertEqual(areas['Settings'].status, doctor.PROBLEM)
        self.assertIn('Reset settings', areas['Settings'].advice)
        self.assertEqual(areas['Database'].detail, 'Not checked until the settings are fixed.')
        self.assertEqual(areas['Browser'].status, doctor.WARNING)
        text = doctor.report(checks)
        self.assertIn('PROBLEM  Settings', text)
        self.assertIn('→ Use Download Chromium in the window', text)

    def test_the_database_count_includes_archived_chats_as_the_window_does(self):
        infos = [doctor.status.ProviderStatus(provider='codex', dir='x', present=True, chats=48,
                                              archived_chats=9),
                 doctor.status.ProviderStatus(provider='kimi', dir='y', present=True, chats=30,
                                              deleted_chats=2)]
        doctor.database.init(doctor.config.default_archive(self.root))
        with patch.object(doctor.status, 'scan', return_value=infos):
            checks = self.by_area(doctor.run_checks(self.root))
        self.assertIn('89 chats (9 archived, 2 deleted)', checks['Database'].detail)

    def test_a_flatpak_browser_is_reported_as_unusable(self):
        with (patch.object(doctor.browser, 'find_chrome', return_value=None),
              patch.object(doctor.browser, 'find_playwright_chromium', return_value=None),
              patch.object(doctor.browser, 'flatpak_browser', return_value='Google Chrome')):
            checks = self.by_area(doctor.run_checks(self.root))
        self.assertEqual(checks['Browser'].status, doctor.WARNING)
        self.assertIn('Only a Flatpak Google Chrome was found', checks['Browser'].detail)

    def test_playwright_chromium_fallback_is_reported_as_ok(self):
        with (patch.object(doctor.browser, 'find_chrome', return_value=None),
              patch.object(doctor.browser, 'find_playwright_chromium',
                           return_value='/cache/ms-playwright/chromium-1248/chrome-linux64/chrome')):
            checks = self.by_area(doctor.run_checks(self.root))
        self.assertEqual(checks['Browser'].status, doctor.OK)
        self.assertIn('Playwright Chromium', checks['Browser'].detail)
        self.assertIn('RECLAIM_CHROME_PATH', checks['Browser'].advice)

    def test_find_playwright_chromium_reads_cache(self):
        exe = self.root / 'ms-playwright' / 'chromium-9999' / 'chrome-linux64' / 'chrome'
        exe.parent.mkdir(parents=True)
        exe.write_text('stub')
        with (patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': str(self.root / 'ms-playwright')}),
              patch.object(doctor.browser, '_playwright_chromium_revision', return_value='9999')):
            self.assertEqual(doctor.browser.find_playwright_chromium(), str(exe))
        with (patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': str(self.root / 'empty')}),
              patch.object(doctor.browser, '_playwright_chromium_revision', return_value='9999')):
            self.assertIsNone(doctor.browser.find_playwright_chromium())

    def test_find_playwright_chromium_supports_frozen_and_relative_env_path(self):
        frozen_pkg = self.root / 'meipass' / 'playwright'
        frozen_pkg.mkdir(parents=True)
        with patch.object(doctor.browser.sys, '_MEIPASS', str(self.root / 'meipass'), create=True):
            self.assertEqual(doctor.browser._playwright_package_dir(), frozen_pkg)

        exe = self.root / 'rel-cache' / 'chromium-9999' / 'chrome-linux64' / 'chrome'
        exe.parent.mkdir(parents=True)
        exe.write_text('stub')
        with (patch.dict(os.environ, {'HOME': str(self.root),
                                      'USERPROFILE': str(self.root),
                                      'PLAYWRIGHT_BROWSERS_PATH': '~/rel-cache'}),
              patch.object(doctor.browser, '_playwright_chromium_revision', return_value='9999')):
            self.assertEqual(doctor.browser.find_playwright_chromium(), str(exe.resolve()))

    def test_windows_find_chrome_checks_localappdata_and_edge_fallback(self):
        edge = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
        local_chrome = str(self.root / 'Google' / 'Chrome' / 'Application' / 'chrome.exe')
        existing = {edge, local_chrome}

        def fake_exists(path_obj: Path) -> bool:
            return str(path_obj) in existing

        with (patch.dict(os.environ, {'LOCALAPPDATA': str(self.root), 'RECLAIM_CHROME_PATH': ''},
                         clear=False),
              patch.object(doctor.browser, '_is_windows', return_value=True),
              patch.object(doctor.browser.Path, 'exists', autospec=True, side_effect=fake_exists),
              patch.object(doctor.browser.shutil, 'which', return_value=None)):
            self.assertEqual(doctor.browser.find_chrome(self.root), local_chrome)
            existing.remove(local_chrome)
            self.assertEqual(doctor.browser.find_chrome(self.root), edge)

    def test_find_chrome_falls_back_to_brave_and_vivaldi_and_labels_browsers(self):
        brave = str(self.root / 'BraveSoftware' / 'Brave-Browser' / 'Application' / 'brave.exe')
        vivaldi = str(self.root / 'Vivaldi' / 'Application' / 'vivaldi.exe')
        existing = {brave, vivaldi}

        def fake_exists(path_obj: Path) -> bool:
            return str(path_obj) in existing

        with (patch.dict(os.environ, {'LOCALAPPDATA': str(self.root), 'RECLAIM_CHROME_PATH': ''},
                         clear=False),
              patch.object(doctor.browser, '_is_windows', return_value=True),
              patch.object(doctor.browser.Path, 'exists', autospec=True, side_effect=fake_exists),
              patch.object(doctor.browser.shutil, 'which', return_value=None)):
            self.assertEqual(doctor.browser.find_chrome(self.root), brave)
            existing.remove(brave)
            self.assertEqual(doctor.browser.find_chrome(self.root), vivaldi)

        self.assertEqual(doctor.browser.browser_label(r'C:\Edge\msedge.exe'), 'Microsoft Edge')
        self.assertEqual(doctor.browser.browser_label('/usr/bin/microsoft-edge'), 'Microsoft Edge')
        self.assertEqual(doctor.browser.browser_label(brave), 'Brave')
        self.assertEqual(doctor.browser.browser_label(vivaldi), 'Vivaldi')
        self.assertEqual(doctor.browser.browser_label('/usr/bin/chromium'), 'Chromium')
        self.assertEqual(doctor.browser.browser_label('/usr/bin/google-chrome'), 'Chrome')

    def test_database_locks_and_synced_login_data(self):
        db = self.root / 'chats'
        write_chat(Chat(id='a', title='A', source_url='', provider='test',
                        turns=[Turn('user', 'q')]), db / 'ChatGPT')
        database.init(db)
        (db / locks.LOCK_NAME).write_text(json.dumps({'host': 'laptop-elsewhere', 'started': 'noon'}))
        profile = self.root / 'Sync' / 'profile'
        (self.root / 'Sync' / '.stfolder').mkdir(parents=True)
        profile.mkdir()
        os.chmod(profile, 0o755)
        config.save(self.root, providers=['chatgpt'], archive=None, profile=str(profile))
        checks = doctor.run_checks(self.root)
        areas = {(c.area, c.status) for c in checks}
        self.assertIn(('Database', doctor.OK), areas)
        self.assertIn(('Database lock', doctor.WARNING), areas)
        details = ' '.join(c.detail for c in checks if c.area == 'Login data')
        self.assertIn('synced by Syncthing', details)
        if os.name != 'nt':
            self.assertIn('Other users of this computer can read it.', details)

    def test_live_check_lists_without_writing(self):
        events: list[ProgressEvent] = []
        with (patch('reclaim.core.service.provider', return_value=_Spec()),
              patch('reclaim.core.service.browser.launch', return_value=(_Context(), object())),
              patch('playwright.sync_api.sync_playwright', return_value=_Playwright()),
              contextlib.redirect_stdout(io.StringIO())):
            summary = ArchiveController(self.root).run(['chatgpt'], 'check', events.append)
        self.assertEqual(summary.exit_code, 0)
        self.assertFalse((self.root / 'chats').exists())  # no database, no records
        checks = doctor.checks_from_events(events)
        self.assertEqual([(c.area, c.status, c.detail) for c in checks],
                         [('chatgpt', doctor.OK, 'logged in · 2 conversations listed')])
        failed = doctor.checks_from_events([ProgressEvent('error', 'kimi', message='HTTP 401')])
        self.assertEqual(failed[0].status, doctor.PROBLEM)

    def test_command_exit_code_follows_problems(self):
        out = io.StringIO()
        with (patch.dict(os.environ, {'RECLAIM_HOME': str(self.root)}),
              patch.object(doctor.browser, 'find_chrome', return_value='/usr/bin/chrome'),
              contextlib.redirect_stdout(out)):
            self.assertEqual(cli.main(['doctor']), 0)
            (self.root / '.reclaim.json').write_text('{bad')
            self.assertEqual(cli.main(['doctor']), 1)
        self.assertIn('Reclaim My Chats diagnostics', out.getvalue())

    def test_missing_explicit_chrome_path_reports_problem_and_fails_launch(self):
        missing = str(self.root / 'no-such-chrome')
        config.save(self.root, providers=['chatgpt'], archive=None, chrome_path=missing)
        checks = {c.area: c for c in doctor.run_checks(self.root)}
        self.assertEqual(checks['Browser'].status, doctor.PROBLEM)
        self.assertIn(missing, checks['Browser'].detail)
        with self.assertRaisesRegex(doctor.browser.BrowserUnavailableError, 'not found'):
            doctor.browser.launch(object(), profile_dir=self.root / 'prof', root=self.root)

    def test_invalid_login_timeout_env_raises_value_error(self):
        with patch.dict(os.environ, {'RECLAIM_LOGIN_TIMEOUT': 'abc'}):
            with self.assertRaisesRegex(ValueError, 'RECLAIM_LOGIN_TIMEOUT'):
                config.login_timeout(self.root)
        with patch.dict(os.environ, {'RECLAIM_LOGIN_TIMEOUT': '5'}):
            with self.assertRaisesRegex(ValueError, 'RECLAIM_LOGIN_TIMEOUT'):
                config.login_timeout(self.root)

    def test_tidy_ignores_undownloaded_raw_gz_attachment(self):
        from reclaim.core import tidy

        db = self.root / 'chats'
        database.init(db)
        chat_dir = db / 'ChatGPT' / 'With Gz Att'
        chat_dir.mkdir(parents=True)
        (chat_dir / 'raw.json').write_text('{}', encoding='utf-8')
        (chat_dir / 'chat.json').write_text(json.dumps({
            'id': 'g1', 'title': 'With Gz Att',
            'turns': [{'role': 'user', 'text': 'hi', 'images': [],
                       'attachments': [{'filename': 'raw.json.gz', 'saved': False}]}],
        }), encoding='utf-8')
        self.assertEqual(tidy.plain_raw_files(db), [])

    def test_haevn_md_export_includes_project_subfolders(self):
        import zipfile
        from reclaim.exporters import haevn_md

        db = self.root / 'chats'
        chat_dir = db / 'ChatGPT' / 'My Project' / 'Project Chat'
        chat_dir.mkdir(parents=True)
        (chat_dir / 'chat.json').write_text(json.dumps({
            'id': 'p1', 'title': 'Project Chat', 'provider': 'chatgpt',
            'source_url': 'https://chatgpt.com/c/p1',
            'turns': [{'role': 'user', 'text': 'Hello project', 'images': [], 'attachments': []}],
        }), encoding='utf-8')
        out_zip = self.root / 'export.zip'
        stats = haevn_md.export_zip(db, out_zip)
        self.assertEqual(stats['chats'], 1)
        with zipfile.ZipFile(out_zip) as zf:
            self.assertIn('ChatGPT/My Project/Project Chat.md', zf.namelist())

    def test_haevn_md_export_excludes_nested_lifecycle_folders(self):
        import zipfile
        from reclaim.exporters import haevn_md

        db = self.root / 'chats'
        for rel, cid, title in (
            ('Work computer/Codex/Active Thread', 'a1', 'Active Thread'),
            ('Work computer/Codex/_Archived/Old Thread', 'a2', 'Old Thread'),
            ('Devices/Work computer/Codex/_Deleted/Gone Thread', 'a3', 'Gone Thread'),
        ):
            chat_dir = db / rel
            chat_dir.mkdir(parents=True)
            (chat_dir / 'chat.json').write_text(json.dumps({
                'id': cid, 'title': title, 'provider': 'codex', 'source_url': '',
                'turns': [{'role': 'user', 'text': 'Hello', 'images': [], 'attachments': []}],
            }), encoding='utf-8')
        legacy_dir = db / 'Custom output' / 'Old Chat'
        legacy_dir.mkdir(parents=True)
        (legacy_dir / 'Old Chat.md').write_text(
            '# Old Chat\n\n## User\n\nHello legacy\n', encoding='utf-8')
        out_zip = self.root / 'export-nested.zip'
        stats = haevn_md.export_zip(db, out_zip)
        self.assertEqual(stats['chats'], 2)
        self.assertEqual(stats['skipped'], 0)
        with zipfile.ZipFile(out_zip) as zf:
            self.assertEqual(sorted(zf.namelist()), [
                'Custom output/Old Chat.md',
                'Work computer/Codex/Active Thread.md',
            ])

    def test_local_agents_subdir_config_paths_status_lifecycle_tidy_discover_and_mega(self):
        from reclaim.core import discover, lifecycle, status, tidy

        # Validation rejects absolute paths, drive colons, empty/dot segments,
        # hidden/reserved prefixes, and top-level names overlapping provider or lifecycle folders.
        for bad in ('/abs', r'\abs', 'C:drive', '../escape', 'a/../b', 'a//b', '.',
                    '.Work', '__Laptop',
                    'ChatGPT', 'chatgpt/Work', 'Codex', '_Archived', '_deleted/pc'):
            with self.assertRaises(ValueError, msg=bad):
                config.save(self.root, providers=['codex'], archive=None, local_agents_subdir=bad)
        config.save(self.root, providers=['chatgpt', 'codex'], archive=None,
                    local_agents_subdir='Work computer')
        self.assertEqual(config.local_agents_subdir(self.root), 'Work computer')
        with patch.dict(os.environ, {'RECLAIM_LOCAL_AGENTS_SUBDIR': 'Laptop'}):
            self.assertEqual(config.local_agents_subdir(self.root), 'Laptop')

        db = self.root / 'chats'
        database.init(db)
        cloud_dir = database.provider_dir(db, 'chatgpt', local_subdir='Work computer')
        local_dir = database.provider_dir(db, 'codex', local_subdir='Work computer')
        self.assertEqual(cloud_dir, db / 'ChatGPT')
        self.assertEqual(local_dir, db / 'Work computer' / 'Codex')

        # Save one active cloud chat and one deleted local chat under the computer subfolder.
        write_chat(Chat(id='cg-1', title='Cloud', source_url='', provider='chatgpt',
                        turns=[Turn('user', 'hi')]), cloud_dir)
        del_dir = local_dir / '_Deleted' / 'Old Thread'
        del_dir.mkdir(parents=True)
        (del_dir / 'Old Thread.md').write_text('# Old Thread\n', encoding='utf-8')
        (del_dir / 'raw.json').write_text('{}', encoding='utf-8')
        (del_dir / 'chat.json').write_text(json.dumps({
            'id': 'cx-1', 'title': 'Old Thread', 'state': 'deleted',
            'markdown': 'Old Thread.md', 'turns': [{'role': 'user', 'text': 'q', 'images': []}],
        }), encoding='utf-8')
        (local_dir / '.last_sync_codex.json').write_text(json.dumps({
            'cx-1': {'md': '_Deleted/Old Thread/Old Thread.md', 'state': 'deleted'},
        }), encoding='utf-8')
        (cloud_dir / '.last_sync_chatgpt.json').write_text(json.dumps({
            'cg-1': {'md': 'Cloud/Cloud.md', 'state': 'active'},
        }), encoding='utf-8')

        self.assertEqual(database.inspect(db).kind, 'ready')
        self.assertEqual(discover._chats(db), 2)
        infos = {i.provider: i for i in status.scan(db, checks_root=self.root)}
        self.assertEqual(infos['chatgpt'].chats, 1)
        self.assertEqual(infos['codex'].deleted_chats, 1)
        self.assertEqual(Path(infos['codex'].dir), local_dir)

        raw_files = tidy.plain_raw_files(db, local_subdir='Work computer')
        self.assertEqual(raw_files, [del_dir / 'raw.json'])

        entries = lifecycle.list_state_chats(db, local_subdir='Work computer')
        self.assertEqual([(e.provider, e.chat_id) for e in entries], [('codex', 'cx-1')])
        restored = lifecycle.restore_state_chat(db, entries[0], local_subdir='Work computer')
        assert restored is not None
        self.assertTrue(restored.is_relative_to(local_dir))

        # Blank clears the setting cleanly.
        config.update(self.root, local_agents_subdir='   ')
        self.assertIsNone(config.local_agents_subdir(self.root))
        self.assertNotIn('local_agents_subdir', config.load(self.root))

        # Doctor recognizes MEGA synced login data folders.
        mega_prof = self.root / 'MEGA' / 'profile'
        mega_prof.mkdir(parents=True)
        config.update(self.root, profile=str(mega_prof))
        checks = doctor.run_checks(self.root)
        details = ' '.join(c.detail for c in checks if c.area == 'Login data')
        self.assertIn('synced by MEGA', details)

    def test_cli_run_resolves_local_agents_subdir_and_locks_database_root(self):
        from reclaim.core import service
        from reclaim.providers import codex

        db = self.root / 'chats'
        database.init(db)
        config.save(self.root, providers=['codex'], archive=str(db),
                    local_agents_subdir='Work computer')
        expected = db / 'Work computer' / 'Codex'
        with config.use_root(self.root):
            args = codex.SPEC.parse_args([])
            self.assertEqual(Path(args.output_dir), expected)

        ctrl = service.ArchiveController(self.root)
        seen: dict = {}

        def fake_exec(chosen, parsed, mode, sink, roots, *, readonly):
            seen['out'] = Path(parsed['codex'].output_dir)
            seen['roots'] = set(roots)
            return service.RunSummary((('codex', 0),))

        with patch.object(ctrl, '_execute', side_effect=fake_exec):
            ctrl.run_cli(['codex'], ['--dry-run'], headers=False)
        self.assertEqual(seen['out'], expected)
        self.assertEqual(seen['roots'], {db})

        # Equivalent relative path to the configured local-agent folder still locks db root.
        rel_out = str(expected.relative_to(self.root))
        with contextlib.chdir(self.root), patch.object(ctrl, '_execute', side_effect=fake_exec):
            ctrl.run_cli(['codex'], ['--dry-run', '-o', rel_out], headers=False)
        self.assertEqual(seen['roots'], {db})


if __name__ == '__main__':
    unittest.main()
