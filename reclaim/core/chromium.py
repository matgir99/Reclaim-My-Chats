"""Download the Chromium that this version's Playwright drives.

For computers without a usable Chrome or Chromium. Playwright's own
installer, run through the driver bundled with the app, picks the build for
this operating system and processor and saves it in the user's Playwright
browser folder (~/.cache/ms-playwright on Linux), where browser.launch
finds it. It never removes other browsers in that folder.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Iterable, Iterator

from . import browser
from .events import emit

SIZE = 'about 200 MB'


def _command() -> list[str]:
    """The installer command, through the Playwright driver this app bundles."""
    from playwright._impl._driver import compute_driver_executable
    node, cli = compute_driver_executable()
    return [node, cli, 'install', '--no-shell', '--no-remove', 'chromium']


def _environment() -> dict[str, str]:
    """The installer's environment. It installs where browser.launch looks:
    in a packaged app always the user's own Playwright folder. (Playwright
    sets PLAYWRIGHT_BROWSERS_PATH=0 only for its own driver connection, which
    would mean the app's folder, read-only once installed.)"""
    from playwright._impl._driver import get_driver_env
    env = get_driver_env()
    if getattr(sys, 'frozen', False) and env.get('PLAYWRIGHT_BROWSERS_PATH', '').strip() in ('', '0'):
        env['PLAYWRIGHT_BROWSERS_PATH'] = str(browser.user_browsers_dir())
    return env


def _lines(output: Iterable[str]) -> Iterator[str]:
    """The installer's lines worth showing: each step, and the progress of the
    browser's download (a progress bar shortened to its numbers), not FFmpeg's."""
    browser_download = False
    for raw in output:
        line = raw.strip()
        if line.startswith('Downloading '):
            browser_download = 'FFmpeg' not in line
        if line.startswith('|') and line.count('|') >= 2:
            if not browser_download:
                continue
            line = 'Downloaded ' + line.rsplit('|', 1)[1].strip()
        if line:
            yield line


def _stop_when_asked(process: subprocess.Popen, stop: threading.Event) -> None:
    while process.poll() is None:
        if stop.wait(0.5):
            process.terminate()
            return


def _start() -> subprocess.Popen:
    try:
        return subprocess.Popen(
            _command(), env=_environment(), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding='utf-8', errors='replace',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except Exception as exc:  # no driver, or it cannot start
        raise browser.BrowserUnavailableError(
            f'Chromium could not be downloaded: the Playwright driver did not start ({exc}).'
        ) from exc


def install(stop: threading.Event | None = None) -> str | None:
    """Download Chromium and return its path, or None when `stop` ended the download.

    Progress is reported as notices. Fails with BrowserUnavailableError and the
    installer's last lines when it does not finish."""
    stop = stop or threading.Event()
    emit(None, 'notice', message=f'Downloading Chromium ({SIZE}) for this computer...')
    tail: list[str] = []
    with _start() as process:
        threading.Thread(target=_stop_when_asked, args=(process, stop), daemon=True).start()
        assert process.stdout is not None
        for line in _lines(process.stdout):
            tail = [*tail[-3:], line]
            emit(None, 'notice', message=line)
        code = process.wait()
    if stop.is_set() and code != 0:
        emit(None, 'notice', message='The Chromium download was stopped.')
        return None
    found = browser.find_playwright_chromium()
    if code != 0 or found is None:
        said = ' '.join(tail) or f'exit {code}'
        raise browser.BrowserUnavailableError(f'Chromium could not be downloaded: {said}')
    emit(None, 'notice', message=f'Chromium is ready: {found}')
    return found
