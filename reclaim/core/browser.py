"""Browser helpers shared by scrape-mode providers.

Wraps Playwright persistent-context launch (shared profile, anti-detection
flags, on-screen window minimized until login needed) and CDP window management
so the window stays out of the way by default while opening on screen when
clicked on the taskbar or when a human login is needed.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import config
from .events import emit

_active_page: Any = None
_active_owner: int | None = None
_active_lock = threading.Lock()
_bring_forward_requested = threading.Event()
_no_wait = threading.local()
_login_gate = threading.Lock()
_login_state_lock = threading.Lock()
_login_state_cond = threading.Condition(_login_state_lock)
_login_waiters = 0
_login_active = False
_login_completed_seq = 0

_PLAYWRIGHT_CHROMIUM_PATHS = (
    ('chrome-linux64', 'chrome'),
    ('chrome-linux-arm64', 'chrome'),
    ('chrome-linux', 'chrome'),
    ('chrome-mac-arm64', 'Google Chrome for Testing.app', 'Contents', 'MacOS',
     'Google Chrome for Testing'),
    ('chrome-mac-x64', 'Google Chrome for Testing.app', 'Contents', 'MacOS',
     'Google Chrome for Testing'),
    ('chrome-mac', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
    ('chrome-win64', 'chrome.exe'),
    ('chrome-win', 'chrome.exe'),
)


class LoginRequiredError(RuntimeError):
    """Raised when login is needed inside a `no_login_wait()` block."""


class LoginCancelledError(RuntimeError):
    """Raised when the user stops the run while waiting for a manual login."""


class ProviderNavigationError(RuntimeError):
    """The provider's login page could not be reached."""


def _should_stop() -> bool:
    from . import engine
    return engine.should_stop()


@contextmanager
def no_login_wait() -> Iterator[None]:
    """Fail immediately instead of waiting for a manual login. A run of several
    providers does this first, and asks for the logins after the others are done."""
    prev = getattr(_no_wait, 'active', False)
    _no_wait.active = True
    try:
        yield
    finally:
        _no_wait.active = prev


@contextmanager
def quiet_login() -> Iterator[None]:
    """Wait for a login without putting the browser in front of what the user is
    doing (the check on startup): the window's prompt has a button for that."""
    prev = getattr(_no_wait, 'quiet', False)
    _no_wait.quiet = True
    try:
        yield
    finally:
        _no_wait.quiet = prev


def login_wait_disabled() -> bool:
    """True inside a `no_login_wait()` block."""
    return bool(getattr(_no_wait, 'active', False))

LAUNCH_ARGS = [
    '--disable-blink-features=AutomationControlled',
    '--disable-features=AutomationControlled',
    '--disable-dev-shm-usage',
    '--window-position=100,100',        # on-screen bounds; minimized below until login needed
]


class BrowserUnavailableError(RuntimeError):
    """No usable system or Playwright Chromium installation was found."""


def _is_windows() -> bool:
    return os.name == 'nt'


def _windows_chrome_candidates(localappdata: str | None = None) -> list[str]:
    candidates = [
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files\Chromium\Application\chrome.exe',
    ]
    base = os.environ.get('LOCALAPPDATA') if localappdata is None else localappdata
    if base:
        candidates.extend([
            str(Path(base) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'),
            str(Path(base) / 'Chromium' / 'Application' / 'chrome.exe'),
        ])
    return candidates


def _windows_edge_candidates() -> list[str]:
    return [
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    ]


def _windows_chromium_fallback_candidates(localappdata: str | None = None) -> list[str]:
    base = os.environ.get('LOCALAPPDATA') if localappdata is None else localappdata
    candidates = [*_windows_edge_candidates()]
    for rel in (
        Path('BraveSoftware') / 'Brave-Browser' / 'Application' / 'brave.exe',
        Path('Vivaldi') / 'Application' / 'vivaldi.exe',
    ):
        candidates.extend([
            str(Path(r'C:\Program Files') / rel),
            str(Path(r'C:\Program Files (x86)') / rel),
        ])
        if base:
            candidates.append(str(Path(base) / rel))
    return candidates


def _other_chromium_candidates() -> list[str]:
    if _is_windows():
        return _windows_chromium_fallback_candidates()
    return [
        '/usr/bin/microsoft-edge',
        '/usr/bin/microsoft-edge-stable',
        '/usr/bin/brave-browser',
        '/usr/bin/brave',
        '/usr/bin/vivaldi',
        '/usr/bin/vivaldi-stable',
        '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
        '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser',
        '/Applications/Vivaldi.app/Contents/MacOS/Vivaldi',
    ]


def browser_label(path: str) -> str:
    """Friendly name for a detected Chromium-based browser executable."""
    basename = path.replace('\\', '/').rsplit('/', 1)[-1].lower()
    if basename.startswith(('msedge', 'microsoft-edge')):
        return 'Microsoft Edge'
    if basename.startswith('brave'):
        return 'Brave'
    if basename.startswith('vivaldi'):
        return 'Vivaldi'
    if basename.startswith('chromium'):
        return 'Chromium'
    return 'Chrome'


def _first_existing(paths: list[str]) -> str | None:
    for candidate in paths:
        if Path(candidate).exists():
            return candidate
    return None


def configured_chrome(root: Path | None = None) -> str | None:
    """Explicit browser path from `RECLAIM_CHROME_PATH` or saved settings."""
    env = os.environ.get('RECLAIM_CHROME_PATH', '').strip()
    if env:
        return env
    with contextlib.suppress(config.SettingsError):
        configured = config.chrome_path(root)
        if configured:
            return configured
    return None


def chrome_exists(path: str) -> bool:
    """True when `path` exists as a file or resolves on `PATH`."""
    return Path(path).is_file() or bool(shutil.which(path))


def _which_first(names: tuple[str, ...]) -> str | None:
    for name in names:
        if found := shutil.which(name):
            return found
    return None


def find_chrome(root: Path | None = None) -> str | None:
    """Locate a system Chromium-based binary, or None to use Playwright's bundled one.

    Order: RECLAIM_CHROME_PATH env var -> saved settings -> Chrome/Chromium OS paths
    -> Chrome/Chromium on PATH -> Edge/Brave/Vivaldi OS paths -> Edge/Brave/Vivaldi on PATH.
    """
    explicit = configured_chrome(root)
    if explicit:
        return explicit
    candidates = [
        '/usr/bin/google-chrome-stable',
        '/usr/bin/google-chrome',
        '/usr/bin/chromium',
        '/usr/bin/chromium-browser',
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        '/Applications/Chromium.app/Contents/MacOS/Chromium',
        *(_windows_chrome_candidates() if _is_windows() else []),
    ]
    found = _first_existing(candidates)
    if found:
        return found
    found = _which_first(('google-chrome-stable', 'google-chrome', 'chromium',
                          'chromium-browser', 'chrome'))
    if found:
        return found
    found = _first_existing(_other_chromium_candidates())
    if found:
        return found
    return _which_first(('msedge', 'microsoft-edge', 'microsoft-edge-stable',
                         'brave-browser', 'brave', 'vivaldi', 'vivaldi-stable'))


def _playwright_package_dir() -> Path | None:
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        frozen_pkg = Path(meipass) / 'playwright'
        if frozen_pkg.is_dir():
            return frozen_pkg
    with contextlib.suppress(ValueError):
        spec = importlib.util.find_spec('playwright')
        if spec is not None and spec.origin and spec.origin != 'frozen':
            return Path(spec.origin).resolve().parent
    return None


def _playwright_chromium_revision() -> str | None:
    pkg_dir = _playwright_package_dir()
    if pkg_dir is None:
        return None
    manifest = pkg_dir / 'driver' / 'package' / 'browsers.json'
    with contextlib.suppress(OSError, ValueError, TypeError):
        entries = json.loads(manifest.read_text(encoding='utf-8')).get('browsers') or []
        for entry in entries:
            if entry.get('name') == 'chromium' and entry.get('revision'):
                return str(entry['revision'])
    return None


def _playwright_cache_dir() -> Path | None:
    """Where Playwright's browsers are: PLAYWRIGHT_BROWSERS_PATH, else the
    user's own folder. `0` means inside the Playwright package, except in a
    packaged app, whose folder may be read-only (and holds no browser)."""
    env = os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '').strip()
    if env == '0' and not getattr(sys, 'frozen', False):
        pkg_dir = _playwright_package_dir()
        return (pkg_dir / 'driver' / 'package' / '.local-browsers') if pkg_dir else None
    if env and env != '0':
        return Path(env).expanduser().resolve()
    return user_browsers_dir()


def user_browsers_dir() -> Path:
    """Playwright's default browser folder for this user and system."""
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Caches' / 'ms-playwright'
    if _is_windows() or sys.platform in ('win32', 'nt', 'cygwin'):
        base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
        return Path(base) / 'ms-playwright'
    base = os.environ.get('XDG_CACHE_HOME') or str(Path.home() / '.cache')
    return Path(base) / 'ms-playwright'


def find_playwright_chromium() -> str | None:
    """Locate Playwright's cached Chromium binary for the current revision, if installed."""
    revision = _playwright_chromium_revision()
    cache_dir = _playwright_cache_dir()
    if not revision or cache_dir is None:
        return None
    install_dir = cache_dir / f'chromium-{revision}'
    for parts in _PLAYWRIGHT_CHROMIUM_PATHS:
        candidate = install_dir.joinpath(*parts)
        if candidate.is_file():
            return str(candidate)
    return None


_FLATPAK_BROWSERS = {'com.google.Chrome': 'Google Chrome', 'org.chromium.Chromium': 'Chromium'}


def flatpak_browser() -> str | None:
    """The name of a Chrome or Chromium installed as a Flatpak, if there is one.

    The app cannot use it: the sandbox cannot open the login data folder."""
    if not sys.platform.startswith('linux'):
        return None
    user = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share')
    for base in (user / 'flatpak', Path('/var/lib/flatpak')):
        for app, name in _FLATPAK_BROWSERS.items():
            if (base / 'exports' / 'bin' / app).exists():
                return name
    return None


def available(root: Path | None = None) -> str | None:
    """The browser a run would start, or None when there is none."""
    return find_chrome(root) or find_playwright_chromium()


def no_browser_message() -> str:
    """Why no browser can start, and how to fix it."""
    fix = ('Use Download Chromium in the window (or run: reclaim install-browser), or '
           'install Chrome or Chromium, then retry. A browser elsewhere can be entered '
           'in Settings (or set RECLAIM_CHROME_PATH).')
    sandboxed = flatpak_browser()
    if sandboxed:
        return (f'{sandboxed} is installed as a Flatpak, which Reclaim My Chats cannot use: '
                f'its sandbox cannot open the login data folder. {fix} For Chrome, use the '
                'download from google.com/chrome.')
    return f'No Chrome or Chromium browser was found. {fix}'


def _resolve_launch_kwargs(bundled_executable: str | None | Callable[[], str | None], *,
                           headless: bool = False,
                           profile_dir: Path | None = None,
                           root: Path | None = None) -> dict[str, Any]:
    """Build persistent-context launch kwargs shared by sync and async launchers."""
    profile = Path(profile_dir) if profile_dir is not None else config.profile_root(root)
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    explicit = configured_chrome(root)
    if explicit and not chrome_exists(explicit):
        raise BrowserUnavailableError(
            f'Configured browser was not found: {explicit}. Update or clear Custom Chrome '
            'path in Settings, or unset RECLAIM_CHROME_PATH.'
        )
    exe = find_chrome(root)
    bundled = (bundled_executable() if callable(bundled_executable) else bundled_executable
               if not exe else None)
    if exe:
        emit(None, 'notice', message=f'Using system browser: {exe}')
    elif bundled and Path(bundled).exists():
        emit(None, 'notice',
             message='No system Chrome/Chromium found — using Playwright bundled browser.')
    elif exe := find_playwright_chromium():
        # Inside a packaged app Playwright looks only in the app's own folder
        # (it sets PLAYWRIGHT_BROWSERS_PATH=0 there), which holds no browser.
        emit(None, 'notice', message=f'No system Chrome/Chromium found — using {exe}')
    else:
        raise BrowserUnavailableError(no_browser_message())
    kwargs: dict[str, Any] = {'user_data_dir': str(profile), 'headless': headless,
                              'args': LAUNCH_ARGS,
                              'viewport': {'width': 1400, 'height': 900}}
    if exe:
        kwargs['executable_path'] = exe
    return kwargs


def launch(p, headless: bool = False, profile_dir: Path | None = None, *,
           root: Path | None = None):
    """Launch the shared persistent profile. Returns (ctx, page)."""
    kwargs = _resolve_launch_kwargs(lambda: p.chromium.executable_path, headless=headless,
                                    profile_dir=profile_dir, root=root)
    ctx = p.chromium.launch_persistent_context(**kwargs)
    page = ctx.new_page()
    close_other_tabs(ctx, page)
    if not headless:
        set_window_bounds(page, state='minimized')
    _register_active_page(page)
    return ctx, page


def close_other_tabs(ctx, page) -> None:
    """Leave `page` as the only tab. Chrome reopens the tabs of its last session
    and a run adds one, so without this each run left one more tab behind."""
    for tab in list(ctx.pages):
        if tab is not page:
            with contextlib.suppress(Exception):  # already closed
                tab.close()


def close(ctx, page) -> None:
    """Close the browser, leaving one empty tab for Chrome to reopen next time."""
    try:
        with contextlib.suppress(Exception):  # a stuck page; the browser still closes
            if not _page_closed(page):
                close_other_tabs(ctx, page)
                page.goto('about:blank', timeout=5000)
    finally:
        ctx.close()


def set_window_bounds(page, state='normal', left=None, top=None):
    """Set browser window state via CDP ('normal' to show, 'minimized' to hide).

    Restoring from 'minimized' and repositioning are sent as two separate CDP
    calls because Chromium silently ignores left/top when combined with a state
    transition from minimized.
    """
    cdp = None
    try:
        cdp = page.context.new_cdp_session(page)
        target = cdp.send('Browser.getWindowForTarget')
        wid = target['windowId']
        cdp.send('Browser.setWindowBounds',
                 {'windowId': wid, 'bounds': {'windowState': state}})
        if state == 'normal' and (left is not None or top is not None):
            pos: dict[str, int] = {}
            if left is not None:
                pos['left'] = left
            if top is not None:
                pos['top'] = top
            cdp.send('Browser.setWindowBounds', {'windowId': wid, 'bounds': pos})
    except Exception:
        pass
    finally:
        if cdp is not None:
            with contextlib.suppress(Exception):
                cdp.detach()


def on_host(host: str) -> Callable[[str], bool]:
    """Match a page on `host` itself. A URL glob such as
    `**/aistudio.google.com/**` also matches Google's sign-in page, whose
    address carries the destination in `?continue=`."""
    return lambda url: urlsplit(url).hostname == host


def open_login_page(page, url: str) -> None:
    """Open the provider before asking for sign-in."""
    from playwright.sync_api import Error

    try:
        response = page.goto(url, wait_until='domcontentloaded', timeout=60000)
    except Error as exc:
        raise ProviderNavigationError(str(exc)) from exc
    if response is not None and response.status == 451:
        raise ProviderNavigationError(
            f'Access to {urlsplit(url).hostname} is blocked (HTTP 451).')


def login_timeout(root: Path | None = None) -> int:
    """Seconds to wait for a login in the browser window (`RECLAIM_LOGIN_TIMEOUT` or settings)."""
    return config.login_timeout(root)


def _register_active_page(page) -> None:
    global _active_page, _active_owner
    with _active_lock:
        _active_page = page
        _active_owner = threading.get_ident()
        _bring_forward_requested.clear()


def replace_failed_page(page):
    """Use a fresh tab so Chromium's pending error page cannot interrupt navigation."""
    replacement = page.context.new_page()
    page.close()
    _register_active_page(replacement)
    return replacement


def clear_active_page() -> None:
    """Clear the active Playwright page reference when a browser session ends."""
    global _active_page, _active_owner
    with _active_lock:
        _active_page = None
        _active_owner = None
        _bring_forward_requested.clear()


def _clear_active_page_if(page) -> None:
    global _active_page, _active_owner
    with _active_lock:
        if _active_page is page:
            _active_page = None
            _active_owner = None
            _bring_forward_requested.clear()


def login_completed_seq() -> int:
    """Monotonic counter incremented each time an interactive login completes."""
    with _login_state_lock:
        return _login_completed_seq


def wait_for_login_idle(stop: Callable[[], bool] | None = None) -> None:
    """Pause background tab creation while an interactive login holds focus."""
    with _login_state_cond:
        while _login_active:
            if (stop is not None and stop()) or _should_stop():
                return
            _login_state_cond.wait(timeout=0.2)


def _should_minimize_after_login() -> bool:
    with _login_state_lock:
        return _login_waiters <= 1


def _set_login_active(active: bool) -> None:
    global _login_active
    with _login_state_cond:
        _login_active = active
        _login_state_cond.notify_all()


@contextmanager
def _counted_login_waiter() -> Iterator[None]:
    global _login_waiters
    with _login_state_cond:
        _login_waiters += 1
    try:
        yield
    finally:
        with _login_state_cond:
            _login_waiters = max(0, _login_waiters - 1)
            _login_state_cond.notify_all()


def _acquire_login_gate(page, service: str) -> bool:
    """Acquire the global sign-in mutex; True when this thread had to wait."""
    if _login_gate.acquire(blocking=False):
        return False
    while not _login_gate.acquire(timeout=0.2):
        if _should_stop() or _page_closed(page):
            raise LoginCancelledError(f'{service} login stopped by user')
    return True


def _focus_page(page) -> bool:
    with contextlib.suppress(Exception):
        set_window_bounds(page, state='normal', left=100, top=100)
        page.bring_to_front()
        return True
    return False


def _flush_bring_forward(page) -> None:
    if page is not None and _bring_forward_requested.is_set():
        _bring_forward_requested.clear()
        _focus_page(page)


def bring_browser_forward(page=None) -> bool:
    """Bring the active Playwright browser window to the front.

    When called from outside the Playwright worker thread (such as the GUI
    event loop), queue the focus request for the active login wait loop instead
    of touching the sync Playwright object cross-thread.
    """
    if page is not None:
        _bring_forward_requested.clear()
        return _focus_page(page)
    with _active_lock:
        target, owner = _active_page, _active_owner
        if target is None:
            return False
        if owner is not None and threading.get_ident() != owner:
            _bring_forward_requested.set()
            return True
    _bring_forward_requested.clear()
    return _focus_page(target)


def ask_for_login(page, provider: str, service: str, seconds: int, *,
                  refused: bool = False) -> None:
    """Bring the browser window forward and ask the user to log in to
    `service` (a login_needed event: the window and the terminal show it).
    `refused`: there is a saved login, but the service no longer accepts it."""
    _register_active_page(page)
    if not getattr(_no_wait, 'quiet', False):
        bring_browser_forward(page)
    request = (f'{service} no longer accepts the saved login. Log in again in the browser window '
               '(if it still shows you as logged in, log out there first).' if refused
               else f'Log in to {service} in the browser window.')
    emit(None, 'login_needed', provider,
         message=f'{request} Waiting up to {_duration(seconds)}...')


def _duration(seconds: int) -> str:
    minutes, rest = divmod(seconds, 60)
    return f'{minutes} minutes' if minutes > 1 and not rest else f'{seconds} seconds'


def login_done(page, provider: str, *, minimize: bool = True) -> None:
    """Report a completed login and hide the browser window when no other login waits."""
    emit(None, 'logged_in', provider, message='Logged in. Hiding the browser window.')
    if minimize:
        set_window_bounds(page, state='minimized')
    time.sleep(2 if minimize else 0.5)


def _page_closed(page) -> bool:
    check = getattr(page, 'is_closed', None)
    if not callable(check):
        return False
    with contextlib.suppress(Exception):
        return check() is True
    return False


def _is_closed_error(exc: BaseException) -> bool:
    return 'TargetClosedError' in type(exc).__name__ or 'has been closed' in str(exc).lower()


def _try_probe(probe: Callable[[], Any], page=None) -> Any:
    if _page_closed(page):
        raise LoginCancelledError('browser window was closed')
    try:
        return probe()
    except Exception as exc:
        if _is_closed_error(exc) or _page_closed(page):
            raise LoginCancelledError('browser window was closed') from exc
        return None


def _sleep_stopping(interval: float, page=None) -> bool:
    """Sleep up to `interval` seconds while polling cancellation and focus requests; True when stopped."""
    _flush_bring_forward(page)
    if interval <= 0.2:
        if interval > 0:
            time.sleep(interval)
        _flush_bring_forward(page)
        return _should_stop() or _page_closed(page)
    end = time.monotonic() + interval
    while time.monotonic() < end:
        if _should_stop() or _page_closed(page):
            return True
        _flush_bring_forward(page)
        time.sleep(min(0.2, max(0.0, end - time.monotonic())))
    _flush_bring_forward(page)
    return _should_stop() or _page_closed(page)


def _login_timeout_error(page, service: str, seconds: int, *,
                         minimize: bool = True) -> RuntimeError:
    if minimize:
        set_window_bounds(page, state='minimized')
    return RuntimeError(f'Login timeout for {service} after {_duration(seconds)}. '
                        'Retry or increase the login wait in Settings or with RECLAIM_LOGIN_TIMEOUT.')


def wait_until_ready(page, probe: Callable[[], Any], *,
                     grace_s: float = 4.0, interval: float = 0.2) -> Any:
    """Poll `probe()` for up to `grace_s` seconds instead of a fixed startup sleep.

    Stops immediately when `probe()` succeeds, reports a refused login
    (`probe.refused`), the run is cancelled, or the tab closes.
    """
    result = _try_probe(probe, page)
    if result or getattr(probe, 'refused', False):
        return result
    deadline = time.monotonic() + max(0.0, grace_s)
    while time.monotonic() < deadline:
        if _should_stop() or _page_closed(page):
            return None
        remaining = max(0.0, deadline - time.monotonic())
        if remaining > 0:
            time.sleep(min(interval, remaining))
        if _should_stop() or _page_closed(page):
            return None
        result = _try_probe(probe, page)
        if result or getattr(probe, 'refused', False):
            return result
    return None


class LoginProbe:
    """A login check for `wait_for_login` that asks the service itself.

    A site can go on holding a saved login (a cookie, a token) after the service
    has ended it. Every request then fails with HTTP 401, and since the login
    looks present, nobody is asked to log in again. `find` returns the saved
    login, or nothing; `ask` sends one small request with it and returns the
    HTTP status, with 401 for a refused login however the service says it.
    A refused login is not sent again; only True, which does not tell one login
    from another, is."""

    def __init__(self, find: Callable[[], Any], ask: Callable[[Any], int]):
        self._find = find
        self._ask = ask
        self._ended: Any = None
        self.refused = False

    def __call__(self) -> Any:
        login = self._find()
        if not login or (login == self._ended and login is not True):
            return None
        try:
            status = self._ask(login)
        except Exception:
            if self.refused:
                raise  # such as a page that is changing during the login: ask again
            return login  # no answer about the login; the listing reports the problem
        if status == 200:
            return login
        if status == 401:
            self.refused, self._ended = True, login
        return None if self.refused else login


def _finish_login_success(page, provider: str) -> None:
    global _login_completed_seq
    with _login_state_lock:
        _login_completed_seq += 1
    _set_login_active(False)
    login_done(page, provider, minimize=_should_minimize_after_login())


def _cancel_login(page, service: str) -> LoginCancelledError:
    if _should_minimize_after_login():
        set_window_bounds(page, state='minimized')
    return LoginCancelledError(f'{service} login stopped by user')


def _poll_login(page, provider: str, service: str, probe: Callable[[], Any],
                timeout: int, interval: float) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _should_stop() or _page_closed(page):
            raise _cancel_login(page, service)
        _flush_bring_forward(page)
        result = _try_probe(probe, page)
        if result:
            _finish_login_success(page, provider)
            return result
        remaining = max(0.0, deadline - time.monotonic())
        if _sleep_stopping(min(interval, remaining), page):
            raise _cancel_login(page, service)
    raise _login_timeout_error(page, service, timeout, minimize=_should_minimize_after_login())


def wait_for_login(page, provider: str, service: str,
                   probe: Callable[[], Any], *, interval: float = 3.0,
                   reopen: Callable[[], Any] | None = None,
                   before_prompt: Callable[[], Any] | None = None) -> Any:
    """Return `probe()` once authenticated, serializing interactive logins across tabs."""
    result = _try_probe(probe, page)
    if result:
        return result
    if login_wait_disabled():
        emit(None, 'login_needed', provider, message=f'{service} requires a login.')
        raise LoginRequiredError(f'{service} login required')
    with _counted_login_waiter():
        waited = _acquire_login_gate(page, service)
        try:
            if _should_stop() or _page_closed(page):
                raise _cancel_login(page, service)
            if waited:
                if reopen is not None:
                    reopen()
                result = _try_probe(probe, page)
                if result:
                    if _should_minimize_after_login():
                        set_window_bounds(page, state='minimized')
                    return result
            if before_prompt is not None:
                before_prompt()
            _set_login_active(not getattr(_no_wait, 'quiet', False))
            timeout = login_timeout()
            ask_for_login(page, provider, service, timeout, refused=getattr(probe, 'refused', False))
            return _poll_login(page, provider, service, probe, timeout, interval)
        finally:
            _set_login_active(False)
            _clear_active_page_if(page)
            _login_gate.release()


def _wait_url_slice(page, ready_url: str | Callable[[str], bool], chunk_ms: int) -> bool:
    try:
        page.wait_for_url(ready_url, timeout=chunk_ms)
        return True
    except Exception as exc:
        if 'timeout' in str(exc).lower() or type(exc).__name__ == 'TimeoutError':
            return False
        if _is_closed_error(exc) or _page_closed(page):
            raise LoginCancelledError('browser window was closed') from exc
        raise


def _poll_url_login(page, provider: str, provider_name: str,
                    ready_url: str | Callable[[str], bool], wait_ms: int) -> None:
    deadline = time.monotonic() + (wait_ms / 1000)
    while (remaining_ms := int((deadline - time.monotonic()) * 1000)) > 0:
        if _should_stop() or _page_closed(page):
            raise _cancel_login(page, provider_name)
        _flush_bring_forward(page)
        if _wait_url_slice(page, ready_url, min(500, remaining_ms)):
            _finish_login_success(page, provider)
            return
    raise _login_timeout_error(page, provider_name, wait_ms // 1000,
                               minimize=_should_minimize_after_login())


def interactive_login(page, check_url_fragment: str, ready_url: str | Callable[[str], bool],
                      provider_name: str, timeout_ms: int | None = None, provider: str = '',
                      *, reopen: Callable[[], Any] | None = None):
    """Bring the window forward for a human login, serialized across concurrent tabs.

    No-op when the session is already authenticated (current URL doesn't
    contain check_url_fragment). `provider_name` is the service shown to the
    user ('Google'); `provider` the command the events belong to.
    """
    if check_url_fragment not in page.url:
        return
    if login_wait_disabled():
        emit(None, 'login_needed', provider, message=f'{provider_name} requires a login.')
        raise LoginRequiredError(f'{provider_name} login required')
    with _counted_login_waiter():
        waited = _acquire_login_gate(page, provider_name)
        try:
            if _should_stop() or _page_closed(page):
                raise _cancel_login(page, provider_name)
            if waited and reopen is not None:
                reopen()
            if check_url_fragment not in page.url:
                if waited and _should_minimize_after_login():
                    set_window_bounds(page, state='minimized')
                return
            _set_login_active(not getattr(_no_wait, 'quiet', False))
            wait_ms = timeout_ms if timeout_ms is not None else login_timeout() * 1000
            ask_for_login(page, provider, provider_name, wait_ms // 1000)
            _poll_url_login(page, provider, provider_name, ready_url, wait_ms)
        finally:
            _set_login_active(False)
            _clear_active_page_if(page)
            _login_gate.release()


_DEFAULT_LAUNCH = launch
