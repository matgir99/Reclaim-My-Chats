"""Exercise page-side provider JavaScript in a disposable, isolated browser.

Run separately from the fast unit suite:
    python -m playwright install --only-shell chromium
    python -m unittest discover -s tests -p browser_protocols.py -v

Every page request is intercepted. All account IDs, tokens, and records below
are synthetic. This never opens the user's persistent browser profile.
"""

from __future__ import annotations

import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Playwright, Route, sync_playwright

from reclaim.core import browser as reclaim_browser
from reclaim.core import retry
from reclaim.core.browser_async import AsyncBrowserHub
from reclaim.core.events import ProgressEvent, routed
from reclaim.core.service import ArchiveController
from reclaim.providers import chatgpt, claude, deepseek


class TestBrowserProtocols(unittest.TestCase):
    playwright: ClassVar[Playwright]
    browser: ClassVar[Browser]

    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch(headless=True)
        except Exception:
            cls.playwright.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.responses: dict[str, dict | list] = {}
        self.requests: list[dict] = []
        self.unexpected: list[str] = []
        self.context = self.browser.new_context(service_workers='block')
        self.context.route('**/*', self.route)
        self.page = self.context.new_page()

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.unexpected, [], 'All browser traffic must use synthetic responses')

    def route(self, route: Route):
        request = route.request
        self.requests.append({'url': request.url, 'headers': request.all_headers(), 'method': request.method})
        path = urlsplit(request.url).path
        if path in ('/', '/favicon.ico'):
            route.fulfill(status=200, content_type='text/html', body='<html><body>Synthetic page</body></html>')
        elif path in self.responses:
            route.fulfill(status=200, content_type='application/json', body=json.dumps(self.responses[path]))
        else:
            self.unexpected.append(path)
            route.abort()

    def test_chatgpt_personal_session_headers(self):
        path = '/backend-api/conversations'
        self.responses[path] = {'items': []}
        self.page.goto('https://chatgpt.com/')
        self.assertEqual(chatgpt._get(self.page, 'synthetic-token', 'https://chatgpt.com' + path), {'items': []})
        headers = self.requests[-1]['headers']
        self.assertEqual(headers['authorization'], 'Bearer synthetic-token')
        self.assertEqual(headers['x-authorization'], 'Bearer synthetic-token')
        self.assertNotIn('chatgpt-account-id', headers)

    def test_workspace_cookie_resolves_to_account_id_and_applies_to_file_metadata(self):
        check_path = '/backend-api/accounts/check/v4-2023-04-27'
        self.responses[check_path] = {'accounts': {
            'synthetic-workspace': {'account': {'account_id': 'synthetic-account-id'}}}}
        self.responses['/backend-api/conversations'] = {'items': []}
        self.responses['/backend-api/files/download/file-synthetic'] = {'status': 'success'}
        self.context.add_cookies([{'name': '_account', 'value': 'synthetic-workspace',
                                  'domain': 'chatgpt.com', 'path': '/'}])
        self.page.goto('https://chatgpt.com/')
        for path in ('/backend-api/conversations', '/backend-api/files/download/file-synthetic'):
            chatgpt._get(self.page, 'synthetic-token', 'https://chatgpt.com' + path)
            self.assertEqual(self.requests[-1]['headers']['chatgpt-account-id'], 'synthetic-account-id')
        checks = [request for request in self.requests if urlsplit(request['url']).path == check_path]
        self.assertEqual(len(checks), 1)
        self.assertNotIn('chatgpt-account-id', checks[0]['headers'])

    def test_personal_workspace_cookie_resolves_by_account_structure(self):
        # Current shape: cookie "personal", accounts keyed by account id and "default".
        personal = {'account': {'account_id': 'synthetic-personal-id', 'structure': 'personal'}}
        self.responses['/backend-api/accounts/check/v4-2023-04-27'] = {
            'accounts': {'synthetic-personal-id': personal, 'default': personal,
                         'synthetic-team-id': {'account': {'account_id': 'synthetic-team-id',
                                                           'structure': 'workspace'}}},
            'account_ordering': ['synthetic-personal-id', 'synthetic-team-id']}
        self.responses['/backend-api/conversations'] = {'items': []}
        self.context.add_cookies([{'name': '_account', 'value': 'personal',
                                  'domain': 'chatgpt.com', 'path': '/'}])
        self.page.goto('https://chatgpt.com/')
        chatgpt._get(self.page, 'synthetic-token', 'https://chatgpt.com/backend-api/conversations')
        self.assertEqual(self.requests[-1]['headers']['chatgpt-account-id'], 'synthetic-personal-id')
        self.page.evaluate('delete window.__reclaimAccount')
        self.context.add_cookies([{'name': '_account', 'value': 'synthetic-team-id',
                                  'domain': 'chatgpt.com', 'path': '/'}])
        chatgpt._get(self.page, 'synthetic-token', 'https://chatgpt.com/backend-api/conversations')
        self.assertEqual(self.requests[-1]['headers']['chatgpt-account-id'], 'synthetic-team-id')

    def test_unresolved_workspace_stops_before_fetching_another_accounts_chats(self):
        self.responses['/backend-api/accounts/check/v4-2023-04-27'] = {'accounts': {}}
        self.context.add_cookies([{'name': '_account', 'value': 'synthetic-missing',
                                  'domain': 'chatgpt.com', 'path': '/'}])
        self.page.goto('https://chatgpt.com/')
        with self.assertRaisesRegex(RuntimeError, 'workspace could not be resolved'):
            chatgpt._get(self.page, 'synthetic-token', 'https://chatgpt.com/backend-api/conversations')
        self.assertFalse(any(urlsplit(request['url']).path == '/backend-api/conversations'
                             for request in self.requests))

    def _refuse_until_login(self, pattern: str, header: str, valid: str,
                            status: int = 401, refusal: dict | None = None) -> None:
        """Refuse `pattern` unless the request carries the new login."""
        def answer(route: Route):
            accepted = valid in (route.request.all_headers().get(header) or '')
            route.fulfill(status=200 if accepted else status, content_type='application/json',
                          body=json.dumps({'items': []} if accepted else refusal or
                                          {'detail': 'Synthetic: the login has ended'}))
        self.context.route(pattern, answer)

    def test_chatgpt_login_the_server_has_ended_asks_for_a_new_one(self):
        # Live failure: the page kept giving a token that every request then got a 401 for,
        # so the app reported a login and never asked for a new one.
        self._refuse_until_login('**/backend-api/conversations?*', 'authorization', 'new-token')
        self.responses['/api/auth/session'] = {'accessToken': 'ended-token'}
        events: list[ProgressEvent] = []

        def log_in(_interval, _page=None):
            self.responses['/api/auth/session'] = {'accessToken': 'new-token'}
            return False

        with (routed(events.append),
              patch.object(reclaim_browser, '_sleep_stopping', side_effect=log_in) as waits):
            with reclaim_browser.no_login_wait(), self.assertRaises(reclaim_browser.LoginRequiredError):
                chatgpt.ensure_logged_in(self.page)
            self.assertEqual(chatgpt.ensure_logged_in(self.page), 'new-token')
        self.assertEqual(waits.call_count, 1)
        self.assertEqual([e.kind for e in events], ['login_needed', 'login_needed', 'logged_in'])
        self.assertIn('no longer accepts the saved login', events[1].message)

    def test_chatgpt_refused_workspace_lookup_also_asks_for_a_login(self):
        self.context.add_cookies([{'name': '_account', 'value': 'personal',
                                   'domain': 'chatgpt.com', 'path': '/'}])
        self._refuse_until_login('**/backend-api/accounts/check/**', 'authorization', 'new-token')
        self.responses['/api/auth/session'] = {'accessToken': 'ended-token'}
        with (routed(lambda _: None),
              reclaim_browser.no_login_wait(),
              self.assertRaises(reclaim_browser.LoginRequiredError)):
            chatgpt.ensure_logged_in(self.page)
        with self.assertRaisesRegex(retry.AuthError, 'Synthetic: the login has ended'):
            chatgpt._get(self.page, 'ended-token', 'https://chatgpt.com/backend-api/conversations')

    def test_claude_login_the_server_has_ended_asks_for_a_new_one(self):
        # The answer claude.ai gave an invalid login on 28 December 2026.
        self._refuse_until_login('**/api/organizations', 'cookie', 'sessionKey=new-session', 403, {
            'type': 'error', 'error': {'type': 'permission_error', 'message': 'Invalid authorization',
                                       'details': {'error_code': 'account_session_invalid'}}})

        def save(name: str, value: str) -> None:
            self.context.add_cookies([{'name': name, 'value': value,
                                       'domain': 'claude.ai', 'path': '/'}])
        save('sessionKey', 'ended-session')
        save('lastActiveOrg', 'synthetic-org')

        def log_in(_interval, _page=None):
            save('sessionKey', 'new-session')
            return False

        events: list[ProgressEvent] = []
        with (routed(events.append),
              patch.object(reclaim_browser, '_sleep_stopping', side_effect=log_in)):
            self.assertEqual(claude.ensure_logged_in(self.page), 'synthetic-org')
        self.assertEqual([e.kind for e in events], ['login_needed', 'logged_in'])

    def test_deepseek_login_the_server_has_ended_asks_for_a_new_one(self):
        # DeepSeek refuses a login inside an HTTP 200 answer.
        def answer(route: Route):
            accepted = 'new-token' in (route.request.all_headers().get('authorization') or '')
            route.fulfill(status=200, content_type='application/json', body=json.dumps(
                {'code': 0, 'data': {'biz_code': 0, 'biz_data': {}}} if accepted
                else {'code': 40003, 'msg': 'Authorization Failed', 'data': None}))
        self.context.route('**/api/v0/chat_session/fetch_page?*', answer)
        save = "value => localStorage.setItem('userToken', JSON.stringify({value}))"
        self.page.goto('https://chat.deepseek.com/')
        self.page.evaluate(save, 'ended-token')

        def log_in(_interval, _page=None):
            self.page.evaluate(save, 'new-token')
            return False

        events: list[ProgressEvent] = []
        with (routed(events.append),
              patch.object(reclaim_browser, '_sleep_stopping', side_effect=log_in) as waits):
            deepseek.ensure_logged_in(self.page)
        self.assertEqual(waits.call_count, 1)
        self.assertEqual([e.kind for e in events], ['login_needed', 'logged_in'])

    def test_claude_403_for_another_reason_does_not_ask_for_a_login(self):
        self.context.route('**/api/organizations', lambda route: route.fulfill(
            status=403, content_type='text/html', body='<html>Just a moment...</html>'))
        self.context.add_cookies([
            {'name': 'sessionKey', 'value': 'synthetic-session', 'domain': 'claude.ai', 'path': '/'},
            {'name': 'lastActiveOrg', 'value': 'synthetic-org', 'domain': 'claude.ai', 'path': '/'}])
        with reclaim_browser.no_login_wait():
            self.assertEqual(claude.ensure_logged_in(self.page), 'synthetic-org')

    def test_claude_existing_session_opens_claude_before_page_requests(self):
        # Live failure: with a saved session the page stayed on about:blank.
        self.context.add_cookies([
            {'name': 'sessionKey', 'value': 'synthetic-session', 'domain': 'claude.ai', 'path': '/'},
            {'name': 'lastActiveOrg', 'value': 'synthetic-org', 'domain': 'claude.ai', 'path': '/'}])
        path = '/api/organizations/synthetic-org/chat_conversations'
        self.responses[path] = []
        self.responses['/api/organizations'] = []
        self.assertEqual(self.page.url, 'about:blank')
        self.assertEqual(claude.ensure_logged_in(self.page), 'synthetic-org')
        self.assertEqual(claude._get(self.page, 'https://claude.ai' + path + '?limit=1'), [])
        self.assertEqual(urlsplit(self.page.url).hostname, 'claude.ai')

    def test_blocked_providers_fail_before_sign_in_and_the_next_provider_runs(self):
        self.context.route('https://chat.deepseek.com/**',
                           lambda route: route.fulfill(status=451, body='Network restriction'))
        self.context.route('https://www.kimi.ai/**', lambda route: route.abort('connectionreset'))
        self.context.add_cookies([
            {'name': 'sessionKey', 'value': 'synthetic-session', 'domain': 'claude.ai', 'path': '/'},
            {'name': 'lastActiveOrg', 'value': 'synthetic-org', 'domain': 'claude.ai', 'path': '/'}])
        self.responses['/api/organizations/synthetic-org/chat_conversations'] = []
        self.responses['/api/organizations'] = []
        events: list[ProgressEvent] = []
        with (TemporaryDirectory() as root,
              patch('playwright.sync_api.sync_playwright', return_value=nullcontext()),
              patch('reclaim.providers.kimi.base_url', return_value='https://www.kimi.ai'),
              patch.object(reclaim_browser, 'launch', return_value=(Mock(), self.page)),
              patch.object(reclaim_browser, 'ask_for_login',
                           side_effect=AssertionError('unexpected sign-in prompt')) as ask):
            result = ArchiveController(Path(root)).run(
                ['deepseek', 'kimi', 'claude'], 'check', events.append)
        ask.assert_not_called()
        errors = {e.provider: e.message for e in events if e.kind == 'error'}
        self.assertEqual(result.codes, (('deepseek', 2), ('kimi', 2), ('claude', 0)), errors)
        self.assertEqual(result.exit_code, 2)
        self.assertIn('HTTP 451', errors['deepseek'])
        self.assertIn('ERR_CONNECTION_RESET', errors['kimi'])
        self.assertTrue(any(e.kind == 'checked' and e.provider == 'claude' for e in events))

    def test_deepseek_token_is_read_in_page_and_api_envelope_unwrapped(self):
        self.responses['/api/v0/chat_session/fetch_page'] = {
            'code': 0, 'data': {'biz_code': 0, 'biz_data': {'chat_sessions': [], 'has_more': False}}}
        self.page.goto('https://chat.deepseek.com/')
        self.assertFalse(self.page.evaluate(deepseek._HAS_TOKEN_JS))
        self.page.evaluate("localStorage.setItem('userToken', JSON.stringify({value: 'synthetic-token'}))")
        self.assertTrue(self.page.evaluate(deepseek._HAS_TOKEN_JS))
        data = deepseek._api_get(self.page, 'chat_session/fetch_page', {'lte_cursor.pinned': 'false'})
        self.assertEqual(data, {'chat_sessions': [], 'has_more': False})
        self.assertEqual(self.requests[-1]['headers']['authorization'], 'Bearer synthetic-token')

    def test_missing_deepseek_cache_does_not_create_a_database_or_hang(self):
        self.page.goto('https://chat.deepseek.com/')
        self.assertEqual(deepseek.read_summaries(self.page), [])
        databases = self.page.evaluate('async () => (await indexedDB.databases()).map(db => db.name)')
        self.assertNotIn('deepseek-chat', databases)

    def test_existing_deepseek_cache_returns_only_summary_fields(self):
        self.page.goto('https://chat.deepseek.com/')
        self.page.evaluate("""() => new Promise((resolve, reject) => {
            const req = indexedDB.open('deepseek-chat', 1);
            req.onupgradeneeded = () => req.result.createObjectStore('history-message', {autoIncrement: true});
            req.onerror = reject;
            req.onsuccess = () => {
                const db = req.result;
                const tx = db.transaction('history-message', 'readwrite');
                tx.objectStore('history-message').add({data: {
                    chat_session: {id: 'synthetic-cached', title: 'Synthetic cached title', updated_at: 100},
                    chat_messages: [{content: 'Synthetic cached body'}],
                }});
                tx.oncomplete = () => { db.close(); resolve(); };
                tx.onerror = reject;
            };
        })""")
        self.assertEqual(deepseek.read_summaries(self.page),
                         [{'id': 'synthetic-cached', 'title': 'Synthetic cached title', 'updated_at': 100}])

    def test_playwright_chromium_lookup_agrees_with_playwright(self):
        """Diagnostics locate Playwright's Chromium without starting Node, and
        Playwright's own answer is the truth. A mismatch after a Playwright
        upgrade would bring back a false "No Chrome or Chromium was found" in
        Diagnostics and the setup wizard. The path is computed, so the browser
        need not be installed (CI installs only the headless shell)."""
        revision = reclaim_browser._playwright_chromium_revision()
        cache_dir = reclaim_browser._playwright_cache_dir()
        self.assertIsNotNone(revision, 'browsers.json no longer lists a chromium revision')
        self.assertIsNotNone(cache_dir, 'the Playwright browser cache folder was not located')
        assert cache_dir is not None
        install_dir = cache_dir / f'chromium-{revision}'
        candidates = [install_dir.joinpath(*parts).resolve()
                      for parts in reclaim_browser._PLAYWRIGHT_CHROMIUM_PATHS]
        expected = Path(self.playwright.chromium.executable_path).resolve()
        self.assertIn(expected, candidates)


class TestAsyncBrowserHub(unittest.TestCase):
    hub: ClassVar[AsyncBrowserHub]

    @classmethod
    def setUpClass(cls):
        cls.hub = AsyncBrowserHub.ephemeral(headless=True)
        cls.hub.start()

    @classmethod
    def tearDownClass(cls):
        cls.hub.close()

    def test_parallel_tabs_overlap_fetches_and_keep_anchor_open(self):
        tab1 = self.hub.acquire_tab()
        tab2 = self.hub.acquire_tab()

        def route(r):
            path = urlsplit(r.request.url).path
            if path == '/api/slow':
                time.sleep(0.25)
                r.fulfill(status=200, content_type='application/json', body='{"ok":true}')
            else:
                r.fulfill(status=200, content_type='text/html',
                          body='<html><body><div id="box">hi</div></body></html>')

        tab1.context.route('**/*', route)
        tab1.goto('https://parallel.test/')
        tab2.goto('https://parallel.test/')
        try:
            def work(tab, count):
                def fetch_one(_i):
                    return tab.evaluate(
                        "async () => (await fetch('/api/slow')).json()")
                with ThreadPoolExecutor(max_workers=count) as pool:
                    return list(pool.map(fetch_one, range(count)))

            t0 = time.monotonic()
            with ThreadPoolExecutor(max_workers=2) as pool:
                r1 = pool.submit(work, tab1, 2)
                r2 = pool.submit(work, tab2, 2)
                self.assertEqual(r1.result(), [{'ok': True}, {'ok': True}])
                self.assertEqual(r2.result(), [{'ok': True}, {'ok': True}])
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.85, f'expected overlapped fetches, took {elapsed:.2f}s')
        finally:
            self.hub.release_tab(tab1)
            self.hub.release_tab(tab2)
        self.assertFalse(self.hub.closed())

    def test_event_listeners_expect_response_handles_and_cdp_do_not_deadlock(self):
        tab = self.hub.acquire_tab()
        seen_body: dict[str, str] = {}
        seen_key: list[str] = []
        done = threading.Event()

        def route(r):
            path = urlsplit(r.request.url).path
            if path == '/api/payload':
                r.fulfill(status=200, content_type='application/json',
                          body='{"kind":"synthetic"}')
            else:
                r.fulfill(status=200, content_type='text/html',
                          body='<html><body><div id="shot" style="width:40px;height:40px;'
                               'background:#4f46e5">x</div></body></html>')

        tab.context.route('**/*', route)

        def on_request(req):
            if '/api/payload' in req.url:
                tab.evaluate('() => { window.__cbRan = true; }')
                seen_key.append('ran')

        def on_response(resp):
            if '/api/payload' in resp.url:
                seen_body['text'] = resp.body().decode('utf-8')
                done.set()

        tab.on('request', on_request)
        tab.on('response', on_response)
        try:
            with tab.expect_response(lambda r: '/api/payload' in r.url, timeout=10000) as info:
                tab.goto('https://events.test/')
                fetched = tab.evaluate("async () => (await fetch('/api/payload')).json()")
            self.assertEqual(fetched, {'kind': 'synthetic'})
            self.assertEqual(info.value.json(), {'kind': 'synthetic'})
            self.assertTrue(done.wait(timeout=5))
            self.assertEqual(json.loads(seen_body['text']), {'kind': 'synthetic'})
            self.assertEqual(seen_key, ['ran'])
            self.assertTrue(tab.evaluate('() => window.__cbRan'))

            handle = tab.evaluate_handle("() => document.querySelector('#shot')")
            png = handle.screenshot()  # type: ignore[attr-defined]
            handle.dispose()
            self.assertTrue(png.startswith(b'\x89PNG'))

            cdp = tab.context.new_cdp_session(tab)
            target = cdp.send('Target.getTargetInfo')
            self.assertIn('targetInfo', target)
            cdp.detach()

            class _Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    time.sleep(0.15)
                    body = b'{"kind":"synthetic"}'
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, format: str, *args: object) -> None:
                    pass

            server = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}/api/payload'
                t0 = time.monotonic()
                with ThreadPoolExecutor(max_workers=2) as pool:
                    responses = list(pool.map(lambda _: tab.request.get(url), range(2)))
                self.assertLess(time.monotonic() - t0, 0.28)
                for api_resp in responses:
                    self.assertEqual(api_resp.status, 200)
                    self.assertEqual(api_resp.json(), {'kind': 'synthetic'})
                    api_resp.dispose()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
        finally:
            tab.remove_listener('request', on_request)
            tab.remove_listener('response', on_response)
            self.hub.release_tab(tab)

    def test_chatgpt_workspace_lookup_deduplicates_concurrent_requests(self):
        tab1 = self.hub.acquire_tab()
        checks = 0
        lock = threading.Lock()

        def route(r):
            nonlocal checks
            path = urlsplit(r.request.url).path
            if path == '/backend-api/accounts/check/v4-2023-04-27':
                with lock:
                    checks += 1
                time.sleep(0.15)
                r.fulfill(status=200, content_type='application/json', body=json.dumps({
                    'accounts': {'ws-1': {'account': {'account_id': 'acc-1'}}}}))
            elif path.startswith('/backend-api/item'):
                acct = r.request.all_headers().get('chatgpt-account-id')
                r.fulfill(status=200, content_type='application/json',
                          body=json.dumps({'acct': acct}))
            else:
                r.fulfill(status=200, content_type='text/html', body='<html></html>')

        tab1.context.route('**/*', route)
        tab1.context.add_cookies([{'name': '_account', 'value': 'ws-1',
                                   'domain': 'chatgpt.com', 'path': '/'}])
        tab1.goto('https://chatgpt.com/')
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(
                    lambda i: chatgpt._get(tab1, 'tok', f'https://chatgpt.com/backend-api/item/{i}'),
                    range(3)))
            self.assertEqual(checks, 1)
            self.assertEqual([r['acct'] for r in results], ['acc-1', 'acc-1', 'acc-1'])
        finally:
            self.hub.release_tab(tab1)


if __name__ == '__main__':
    unittest.main()
