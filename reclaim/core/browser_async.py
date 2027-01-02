"""Async-backed multi-tab browser hub with thread-safe synchronous proxies.

Runs Playwright's `async_api` persistent browser context on one dedicated
background asyncio event-loop thread so multiple provider worker threads can
drive dedicated tabs and concurrent `fetch()` / `request.get()` calls in
parallel while keeping the existing synchronous `page` API across providers.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

from . import browser
from .concurrency import ContextSnapshot

T = TypeVar('T')
_UNSET: Any = object()


class RequestProxy:
    """Thread-safe sync wrapper over an async Playwright `Request`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    @property
    def url(self) -> str:
        return self._raw.url

    @property
    def headers(self) -> dict[str, str]:
        return self._raw.headers

    @property
    def method(self) -> str:
        return self._raw.method

    def all_headers(self) -> dict[str, str]:
        return self._hub._submit(self._raw.all_headers())


class ResponseProxy:
    """Thread-safe sync wrapper over an async Playwright `Response`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    @property
    def url(self) -> str:
        return self._raw.url

    @property
    def status(self) -> int:
        return self._raw.status

    @property
    def headers(self) -> dict[str, str]:
        return self._raw.headers

    def body(self) -> bytes:
        return self._hub._submit(self._raw.body())

    def json(self) -> Any:
        return self._hub._submit(self._raw.json())

    def text(self) -> str:
        return self._hub._submit(self._raw.text())


class APIResponseProxy:
    """Thread-safe sync wrapper over an async Playwright `APIResponse`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    @property
    def url(self) -> str:
        return self._raw.url

    @property
    def status(self) -> int:
        return self._raw.status

    @property
    def headers(self) -> dict[str, str]:
        return self._raw.headers

    def body(self) -> bytes:
        return self._hub._submit(self._raw.body())

    def json(self) -> Any:
        return self._hub._submit(self._raw.json())

    def text(self) -> str:
        return self._hub._submit(self._raw.text())

    def dispose(self) -> None:
        self._hub._submit(self._raw.dispose())


class APIRequestProxy:
    """Thread-safe sync wrapper over an async `APIRequestContext`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    def get(self, url: str, **kwargs: Any) -> APIResponseProxy:
        return APIResponseProxy(self._hub._submit(self._raw.get(url, **kwargs)), self._hub)


class RouteProxy:
    """Thread-safe sync wrapper over an async Playwright `Route`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    @property
    def request(self) -> RequestProxy:
        return RequestProxy(self._raw.request, self._hub)

    def fulfill(self, **kwargs: Any) -> None:
        self._hub._submit(self._raw.fulfill(**kwargs))

    def abort(self, error_code: str | None = None) -> None:
        coro = self._raw.abort(error_code) if error_code is not None else self._raw.abort()
        self._hub._submit(coro)

    def continue_(self, **kwargs: Any) -> None:
        self._hub._submit(self._raw.continue_(**kwargs))


class CDPSessionProxy:
    """Thread-safe sync wrapper over an async Playwright `CDPSession`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        coro = self._raw.send(method) if params is None else self._raw.send(method, params)
        return self._hub._submit(coro)

    def detach(self) -> None:
        self._hub._submit(self._raw.detach())


class JSHandleProxy:
    """Thread-safe sync wrapper over an async Playwright `JSHandle`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    def as_element(self) -> ElementHandleProxy | None:
        element = self._raw.as_element()
        return ElementHandleProxy(element, self._hub) if element is not None else None

    def dispose(self) -> None:
        self._hub._submit(self._raw.dispose())


class ElementHandleProxy(JSHandleProxy):
    """Thread-safe sync wrapper over an async Playwright `ElementHandle`."""

    def screenshot(self, **kwargs: Any) -> bytes:
        return self._hub._submit(self._raw.screenshot(**kwargs))


class EventInfoProxy:
    """Sync context-manager wrapper over `Page.expect_response`."""

    def __init__(self, cm: Any, hub: AsyncBrowserHub):
        self._cm = cm
        self._hub = hub
        self._info: Any = None

    def __enter__(self) -> EventInfoProxy:
        self._info = self._hub._submit(self._cm.__aenter__())
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._hub._submit(self._cm.__aexit__(exc_type, exc, tb))

    @property
    def value(self) -> ResponseProxy:
        if self._info is None:
            raise RuntimeError('expect_response value read before entering context')
        return ResponseProxy(self._hub._submit(self._info.value), self._hub)


class ContextProxy:
    """Thread-safe sync wrapper over an async Playwright `BrowserContext`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub

    @property
    def pages(self) -> list[PageProxy]:
        return [PageProxy(p, self._hub) for p in list(self._raw.pages)]

    def new_page(self) -> PageProxy:
        browser.wait_for_login_idle()
        return PageProxy(self._hub._submit(self._raw.new_page()), self._hub)

    def cookies(self, urls: str | list[str] | None = None) -> list[dict[str, Any]]:
        coro = self._raw.cookies() if urls is None else self._raw.cookies(urls)
        return self._hub._submit(coro)

    def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
        self._hub._submit(self._raw.add_cookies(cookies))

    def route(self, url: Any, handler: Callable[..., Any], **kwargs: Any) -> None:
        snapshot = ContextSnapshot.capture()

        def dispatch(route: Any) -> None:
            self._hub._dispatch_callback(snapshot, handler, RouteProxy(route, self._hub))

        self._hub._submit(self._raw.route(url, dispatch, **kwargs))

    def new_cdp_session(self, page: Any) -> CDPSessionProxy:
        target = page._raw if isinstance(page, PageProxy) else page
        return CDPSessionProxy(self._hub._submit(self._raw.new_cdp_session(target)), self._hub)

    def close(self) -> None:
        self._hub._submit(self._raw.close())


class PageProxy:
    """Thread-safe sync wrapper over an async Playwright `Page`."""

    def __init__(self, raw: Any, hub: AsyncBrowserHub):
        self._raw = raw
        self._hub = hub
        self._listeners: dict[tuple[str, Any], Callable[..., Any]] = {}
        self._listeners_lock = threading.Lock()

    @property
    def url(self) -> str:
        return self._raw.url

    @property
    def context(self) -> ContextProxy:
        return ContextProxy(self._raw.context, self._hub)

    @property
    def request(self) -> APIRequestProxy:
        return APIRequestProxy(self._raw.request, self._hub)

    def is_closed(self) -> bool:
        return bool(self._raw.is_closed())

    def goto(self, url: str, **kwargs: Any) -> ResponseProxy | None:
        resp = self._hub._submit(self._raw.goto(url, **kwargs))
        return ResponseProxy(resp, self._hub) if resp is not None else None

    def reload(self, **kwargs: Any) -> ResponseProxy | None:
        resp = self._hub._submit(self._raw.reload(**kwargs))
        return ResponseProxy(resp, self._hub) if resp is not None else None

    def content(self) -> str:
        return self._hub._submit(self._raw.content())

    def evaluate(self, expression: str, arg: Any = _UNSET) -> Any:
        coro = (self._raw.evaluate(expression) if arg is _UNSET
                else self._raw.evaluate(expression, arg))
        return self._hub._submit(coro)

    def evaluate_handle(self, expression: str, arg: Any = _UNSET) -> JSHandleProxy:
        coro = (self._raw.evaluate_handle(expression) if arg is _UNSET
                else self._raw.evaluate_handle(expression, arg))
        handle = self._hub._submit(coro)
        element = handle.as_element()
        return (ElementHandleProxy(element, self._hub) if element is not None
                else JSHandleProxy(handle, self._hub))

    def expect_response(self, url_or_predicate: Any, **kwargs: Any) -> EventInfoProxy:
        pred = url_or_predicate
        if callable(url_or_predicate):
            pred = lambda resp: url_or_predicate(ResponseProxy(resp, self._hub))  # noqa: E731

        async def create() -> Any:
            return self._raw.expect_response(pred, **kwargs)

        return EventInfoProxy(self._hub._submit(create()), self._hub)

    def bring_to_front(self) -> None:
        self._hub._submit(self._raw.bring_to_front())

    def close(self, **kwargs: Any) -> None:
        self._hub._submit(self._raw.close(**kwargs))

    def wait_for_selector(self, selector: str, **kwargs: Any) -> ElementHandleProxy | None:
        handle = self._hub._submit(self._raw.wait_for_selector(selector, **kwargs))
        return ElementHandleProxy(handle, self._hub) if handle is not None else None

    def wait_for_url(self, url: Any, **kwargs: Any) -> None:
        self._hub._submit(self._raw.wait_for_url(url, **kwargs))

    def _wrap_event_arg(self, event: str, arg: Any) -> Any:
        if event in ('request', 'requestfailed', 'requestfinished'):
            return RequestProxy(arg, self._hub)
        if event == 'response':
            return ResponseProxy(arg, self._hub)
        if event == 'popup':
            return PageProxy(arg, self._hub)
        return arg

    def on(self, event: str, callback: Callable[..., Any]) -> None:
        snapshot = ContextSnapshot.capture()

        def wrapper(*args: Any) -> None:
            wrapped = tuple(self._wrap_event_arg(event, a) for a in args)
            self._hub._dispatch_callback(snapshot, callback, *wrapped)

        with self._listeners_lock:
            self._listeners[(event, callback)] = wrapper

        async def attach() -> None:
            self._raw.on(event, wrapper)

        self._hub._submit(attach())

    def remove_listener(self, event: str, callback: Callable[..., Any]) -> None:
        with self._listeners_lock:
            wrapper = self._listeners.pop((event, callback), callback)

        async def detach() -> None:
            self._raw.remove_listener(event, wrapper)

        with contextlib.suppress(Exception):
            self._hub._submit(detach())


class AsyncBrowserHub:
    """Owns one Playwright async browser context on a background event-loop thread."""

    def __init__(self, *, profile_dir: Path | None = None, root: Path | None = None,
                 headless: bool = False, _ephemeral: bool = False):
        self.profile_dir = profile_dir
        self.root = root
        self.headless = headless
        self._ephemeral = _ephemeral
        self._init_lock = threading.Lock()
        self._tabs_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_tid: int | None = None
        self._thread: threading.Thread | None = None
        self._cb_pool: ThreadPoolExecutor | None = None
        self._playwright: Any = None
        self._browser: Any = None
        self._ctx: Any = None
        self._anchor: Any = None
        self._tabs: set[Any] = set()
        self._started = False
        self._closed = False
        self.error: Exception | None = None

    @classmethod
    def ephemeral(cls, *, headless: bool = True) -> AsyncBrowserHub:
        """Create an isolated non-persistent hub for automated browser protocol tests."""
        return cls(headless=headless, _ephemeral=True)

    def _submit(self, coro: Coroutine[Any, Any, T]) -> T:
        loop = self._loop
        if loop is None or loop.is_closed():
            raise RuntimeError('browser event loop is not running')
        if threading.get_ident() == self._loop_tid:
            raise RuntimeError('cannot block Playwright asyncio loop thread')
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    def _dispatch_callback(self, snapshot: ContextSnapshot,
                           callback: Callable[..., Any], *args: Any) -> None:
        pool = self._cb_pool
        if pool is None or self._closed:
            return
        with contextlib.suppress(RuntimeError):
            pool.submit(self._safe_callback, snapshot, callback, args)

    @staticmethod
    def _safe_callback(snapshot: ContextSnapshot, callback: Callable[..., Any],
                       args: tuple[Any, ...]) -> None:
        with contextlib.suppress(Exception):
            snapshot.run(callback, *args)

    def _start_loop(self) -> None:
        ready = threading.Event()

        def run_loop() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._loop_tid = threading.get_ident()
            ready.set()
            loop.run_forever()

        self._thread = threading.Thread(target=run_loop, daemon=True, name='reclaim-pw-loop')
        self._thread.start()
        ready.wait()
        self._cb_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='reclaim-pw-cb')

    async def _launch_persistent(self, kwargs: dict[str, Any]) -> tuple[Any, Any]:
        ctx = await self._playwright.chromium.launch_persistent_context(**kwargs)
        anchor = await ctx.new_page()
        for tab in list(ctx.pages):
            if tab is not anchor:
                with contextlib.suppress(Exception):
                    await tab.close()
        return ctx, anchor

    async def _launch_ephemeral(self) -> tuple[Any, Any, Any]:
        pw_browser = await self._playwright.chromium.launch(headless=self.headless)
        ctx = await pw_browser.new_context(service_workers='block')
        anchor = await ctx.new_page()
        return pw_browser, ctx, anchor

    def _minimize_anchor(self) -> None:
        if self._anchor is not None and not self.headless:
            browser.set_window_bounds(PageProxy(self._anchor, self), state='minimized')

    def start(self) -> None:
        """Lazily launch the shared browser context once under lock."""
        with self._init_lock:
            if self.error is not None:
                raise RuntimeError(f'the browser could not start: {self.error}')
            if self._started:
                return
            try:
                from playwright.async_api import async_playwright

                self._start_loop()
                self._playwright = self._submit(async_playwright().start())
                if self._ephemeral:
                    self._browser, self._ctx, self._anchor = self._submit(self._launch_ephemeral())
                else:
                    kwargs = browser._resolve_launch_kwargs(
                        self._playwright.chromium.executable_path,
                        headless=self.headless,
                        profile_dir=self.profile_dir,
                        root=self.root,
                    )
                    self._ctx, self._anchor = self._submit(self._launch_persistent(kwargs))
                    self._minimize_anchor()
                self._started = True
            except Exception as exc:
                self.error = exc
                self._teardown()
                raise

    def acquire_tab(self) -> PageProxy:
        """Open a dedicated tab for one provider worker."""
        self.start()
        browser.wait_for_login_idle()
        if browser._should_stop() or self.closed():
            raise browser.LoginCancelledError('stopped while waiting for browser tab')
        assert self._ctx is not None
        raw = self._submit(self._ctx.new_page())
        proxy = PageProxy(raw, self)
        with self._tabs_lock:
            self._tabs.add(proxy)
        return proxy

    def release_tab(self, page: PageProxy | None) -> None:
        """Close a provider's dedicated tab while keeping the anchor tab open."""
        if page is None:
            return
        with self._tabs_lock:
            self._tabs.discard(page)
        if page._raw is self._anchor:
            return
        with contextlib.suppress(Exception):
            if not page.is_closed():
                page.close()

    def closed(self) -> bool:
        """True once the anchor tab / browser window has been closed by the user."""
        return bool(self._started and self._anchor is not None and self._anchor.is_closed())

    async def _shutdown_playwright(self) -> None:
        ctx, anchor, pw_browser, pw = self._ctx, self._anchor, self._browser, self._playwright
        if ctx is not None:
            for tab in list(ctx.pages):
                if tab is not anchor:
                    with contextlib.suppress(Exception):
                        await tab.close()
            if anchor is not None and not anchor.is_closed():
                with contextlib.suppress(Exception):
                    await anchor.goto('about:blank', timeout=5000)
            with contextlib.suppress(Exception):
                await ctx.close()
        if pw_browser is not None:
            with contextlib.suppress(Exception):
                await pw_browser.close()
        if pw is not None:
            with contextlib.suppress(Exception):
                await pw.stop()

    def _teardown(self) -> None:
        self._closed = True
        if self._loop is not None and not self._loop.is_closed():
            with contextlib.suppress(Exception):
                self._submit(self._shutdown_playwright())
        self._ctx = None
        self._anchor = None
        self._browser = None
        self._playwright = None
        if self._cb_pool is not None:
            self._cb_pool.shutdown(wait=True)
            self._cb_pool = None
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None
        if self._loop is not None and not self._loop.is_closed():
            self._loop.close()
        self._loop = None
        self._loop_tid = None

    def close(self) -> None:
        """Close the browser context and stop the event-loop thread cleanly."""
        with self._init_lock:
            if self._closed:
                return
            browser.clear_active_page()
            self._teardown()
