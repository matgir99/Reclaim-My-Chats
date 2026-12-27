"""Downloading Chromium for a computer without a usable browser.

A stand-in for Playwright's installer prints what the real one prints and
creates the browser file, so nothing is downloaded."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim import __main__ as cli
from reclaim.core import browser, chromium, config
from reclaim.core.events import ProgressEvent
from reclaim.core.service import ArchiveController

INSTALLER = '''
import sys, time
from pathlib import Path
sys.stdout.reconfigure(encoding='utf-8')  # as the real installer (Node) writes
print('Downloading Chrome for Testing 1.0 (playwright chromium v1) from https://example.invalid/chrome.zip')
print('|                                                                                |   0% of 199.3 MiB')
print('|■■■■■■■■■■                                                      |  40% of 199.3 MiB', flush=True)
mode, target = sys.argv[1], Path(sys.argv[2])
if mode == 'fail':
    print('Error: getaddrinfo ENOTFOUND example.invalid')
    sys.exit(1)
if mode == 'slow':
    time.sleep(30)
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text('chrome')
print(f'Chrome for Testing 1.0 (playwright chromium v1) downloaded to {target.parent}')
print('Downloading FFmpeg (playwright ffmpeg v1) from https://example.invalid/ffmpeg.zip')
print('|■■■■■                                                           |  50% of 2.2 MiB')
'''


class TestInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = self.root / 'ms-playwright' / 'chromium-1' / 'chrome-linux64' / 'chrome'
        self.events: list[ProgressEvent] = []

    def install(self, mode: str, stop: threading.Event | None = None) -> str | None:
        command = [sys.executable, '-c', INSTALLER, mode, str(self.target)]
        def found():
            return str(self.target) if self.target.is_file() else None
        with (patch.object(chromium, '_command', return_value=command),
              patch.object(chromium.browser, 'find_playwright_chromium', side_effect=found),
              patch.object(chromium, 'emit',
                           lambda _p, kind, **kw: self.events.append(ProgressEvent(kind, **kw)))):
            return chromium.install(stop)

    def messages(self) -> list[str]:
        return [event.message for event in self.events]

    def test_the_download_reports_progress_and_returns_the_browser(self):
        self.assertEqual(self.install('ok'), str(self.target))
        said = self.messages()
        self.assertIn('Downloading Chromium (about 200 MB) for this computer...', said[0])
        self.assertIn('Downloaded 40% of 199.3 MiB', said)
        self.assertIn('Downloading FFmpeg (playwright ffmpeg v1) from https://example.invalid/ffmpeg.zip', said)
        self.assertNotIn('Downloaded 50% of 2.2 MiB', said)  # only the browser's progress
        self.assertEqual(said[-1], f'Chromium is ready: {self.target}')

    def test_a_failed_download_says_what_the_installer_said(self):
        with self.assertRaisesRegex(browser.BrowserUnavailableError,
                                    'could not be downloaded: .*ENOTFOUND'):
            self.install('fail')
        self.assertFalse(self.target.exists())

    def test_stop_ends_the_download(self):
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        self.assertIsNone(self.install('slow', stop))
        self.assertEqual(self.messages()[-1], 'The Chromium download was stopped.')
        self.assertFalse(self.target.exists())

    def test_a_driver_that_cannot_start_is_reported(self):
        with (patch.object(chromium, '_command', return_value=[str(self.root / 'no-node')]),
              patch.object(chromium, 'emit')):
            with self.assertRaisesRegex(browser.BrowserUnavailableError,
                                        'Playwright driver did not start'):
                chromium.install()

    def test_a_packaged_app_installs_where_it_looks(self):
        """Not into the app's own folder, which is read-only once installed."""
        with (patch.object(chromium.sys, 'frozen', True, create=True),
              patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': '0'})):
            env = chromium._environment()
            self.assertEqual(env['PLAYWRIGHT_BROWSERS_PATH'], str(browser.user_browsers_dir()))
            self.assertEqual(browser._playwright_cache_dir(), browser.user_browsers_dir())
        with patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': '/chosen'}):
            self.assertEqual(chromium._environment()['PLAYWRIGHT_BROWSERS_PATH'], '/chosen')

    def test_the_command_runs_the_bundled_playwright_installer(self):
        """Uses Playwright's private driver helpers: an upgrade that moves them fails here."""
        node, cli_js, *args = chromium._command()
        self.assertTrue(Path(node).is_file(), node)
        self.assertTrue(Path(cli_js).is_file(), cli_js)
        self.assertEqual(args, ['install', '--no-shell', '--no-remove', 'chromium'])
        self.assertIn('PW_LANG_NAME', chromium._environment())


class TestFrontEnds(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_the_controller_routes_the_download_to_the_window_and_the_log(self):
        def install(_stop):
            chromium.emit(None, 'notice', message='Downloaded 40% of 199.3 MiB')
            return '/chrome'

        events: list[ProgressEvent] = []
        controller = ArchiveController(self.root)
        with patch.object(chromium, 'install', side_effect=install):
            self.assertEqual(controller.install_browser(events.append), '/chrome')
        self.assertEqual([e.message for e in events], ['Downloaded 40% of 199.3 MiB'])
        self.assertFalse(controller.busy)
        log = (self.root / 'logs' / 'reclaim.log').read_text(encoding='utf-8')
        self.assertIn('download Chromium: started', log)
        self.assertIn('Downloaded 40% of 199.3 MiB', log)

    def test_the_command_prints_progress_and_exits_by_outcome(self):
        def run(outcome):
            def install(_stop):
                chromium.emit(None, 'notice', message='Downloaded 40% of 199.3 MiB')
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            out, err = io.StringIO(), io.StringIO()
            with (patch.object(config, 'default_root', return_value=self.root),
                  patch.object(chromium, 'install', side_effect=install),
                  contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
                code = cli.main(['install-browser'])
            return code, out.getvalue(), err.getvalue()

        code, out, _ = run('/chrome')
        self.assertEqual(code, 0)
        self.assertIn('Downloaded 40% of 199.3 MiB', out)
        code, _, err = run(browser.BrowserUnavailableError('Chromium could not be downloaded: x'))
        self.assertEqual((code, err.strip()), (2, 'error: Chromium could not be downloaded: x'))
        self.assertEqual(run(None)[0], 130)


if __name__ == '__main__':
    unittest.main()
