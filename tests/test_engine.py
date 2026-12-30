"""The provider engine, through a fake provider: filters, --list, --dry-run,
skipping unchanged chats, failure isolation, URL mode and the run manifest.
Offline and synthetic."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim.core import browser, config, engine, writer
from reclaim.core.events import ProgressEvent, routed
from reclaim.core.manifest import SyncState
from reclaim.core.model import Chat, Turn
from reclaim.core.service import ArchiveController, RunSummary


class FakeProvider(engine.Provider):
    name = 'fake'
    folder = 'Fake'
    description = 'A provider for tests.'
    pace = 0.0

    def __init__(self, chats: dict[str, tuple[str, str | None]], failing=()):
        self.chats = chats          # id -> (title, updated_at)
        self.failing = set(failing)
        self.fetched: list[str] = []
        self.opened = 0

    def open(self, page):
        self.opened += 1
        return {'page': page}

    def listing(self, session):
        return [engine.ChatRef(id=cid, title=title, updated_at=updated)
                for cid, (title, updated) in self.chats.items()]

    def from_url(self, session, url):
        return engine.ChatRef(id=url.rsplit('/', 1)[-1])

    def fetch(self, session, ref):
        self.fetched.append(ref.id)
        if ref.id in self.failing:
            raise RuntimeError(f'synthetic failure for {ref.id}')
        title = self.chats.get(ref.id, (f'Chat {ref.id}', None))[0]
        chat = Chat(id=ref.id, title=title, source_url=f'https://fake.test/{ref.id}',
                    provider='fake', turns=[Turn('user', 'question'), Turn('model', 'answer')])
        return engine.Fetched(chat, raw={'id': ref.id}, detail='fake detail', extra={'path': 'api'})


class TestEngine(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.out = Path(self._temp.name) / 'Fake'
        self.provider = FakeProvider({'a': ('Alpha notes', '1'), 'b': ('Beta', '1'),
                                      'c': ('Gamma notes', '1')})

    def tearDown(self):
        self._temp.cleanup()

    def run_engine(self, *argv):
        args = engine.parse_args(self.provider, [*argv, '-o', str(self.out)])
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(io.StringIO()):
            code = engine.run_session(self.provider, None, args)
        return code, buffer.getvalue()

    def test_update_saves_new_chats_then_skips_unchanged_ones(self):
        code, out = self.run_engine()
        self.assertEqual(code, 0)
        self.assertIn('Done: 3 ok, 0 failed', out)
        self.assertTrue((self.out / 'Beta' / 'Beta.md').exists())
        self.assertEqual(writer.read_raw(self.out / 'Beta'), {'id': 'b'})
        self.assertTrue((self.out / 'Beta' / 'raw.json.gz').is_file())
        manifest = json.loads((self.out / '.reclaim_manifest.json').read_text())
        self.assertEqual(manifest['chats'][0]['path'], 'api')
        self.provider.fetched.clear()
        self.provider.chats['b'] = ('Beta', '2')  # edited at the provider
        code, out = self.run_engine()
        self.assertEqual(self.provider.fetched, ['b'])

    def test_title_skip_and_limit_select_chats(self):
        self.run_engine('notes', '--limit', '1')
        self.assertEqual(self.provider.fetched, ['a'])
        self.provider.fetched.clear()
        self.run_engine('--rebuild', '--skip', '1')
        self.assertEqual(self.provider.fetched, ['b', 'c'])

    def test_list_and_dry_run_write_nothing(self):
        code, out = self.run_engine('--list')
        self.assertEqual(code, 0)
        self.assertIn('2. Beta', out)
        code, out = self.run_engine('--dry-run')
        self.assertEqual(code, 0)
        self.assertIn('would fetch: 3 (3 new, 0 changed)', out)
        self.assertEqual(self.provider.fetched, [])
        self.assertFalse(self.out.exists())

    def test_one_failure_does_not_stop_the_others_and_is_retried_later(self):
        self.provider.failing = {'b'}
        code, out = self.run_engine()
        self.assertEqual(code, 2)
        self.assertIn('Beta -> FAILED: synthetic failure for b', out)
        self.assertIn('Done: 2 ok, 1 failed', out)
        sync = SyncState(self.out, 'fake')
        self.assertIsNone(sync.known('b'))
        self.provider.failing.clear()
        self.provider.fetched.clear()
        self.run_engine()
        self.assertEqual(self.provider.fetched, ['b'])

    def test_a_chat_saved_without_a_file_is_tried_again_three_times(self):
        class _Missing(FakeProvider):
            missing: frozenset[str] = frozenset()

            def fetch(self, session, ref):
                got = super().fetch(session, ref)
                if ref.id in self.missing:
                    engine.missed('fake', 'image chart.png (HTTP 503)')
                return got

        provider = _Missing({'a': ('Alpha', '1'), 'b': ('Beta', '1')})
        provider.missing = frozenset({'b'})
        self.provider = provider

        def update() -> tuple[list[str], str, object]:
            self.provider.fetched.clear()
            code, out = self.run_engine()
            self.assertEqual(code, 0)  # saved without the file: not a failure
            return (self.provider.fetched, out,
                    (SyncState(self.out, 'fake').known('b') or {}).get('updated_at'))

        fetched, out, version = update()
        self.assertEqual(fetched, ['a', 'b'])
        self.assertIn('could not save image chart.png (HTTP 503) this time; the chat was saved '
                      'without it, and the next update tries again (1 of 3)', out)
        self.assertEqual(version, '1 · 1 file not saved (1 of 3)')
        self.assertTrue((self.out / 'Beta' / 'Beta.md').exists())
        for attempt in (2, 3):
            fetched, out, version = update()
            self.assertEqual(fetched, ['b'])  # only the chat with a missing file
            self.assertEqual(version, f'1 · 1 file not saved ({attempt} of 3)')
        fetched, out, version = update()  # the third retry: gives up, says so
        self.assertEqual(fetched, ['b'])
        self.assertIn('could not save image chart.png (HTTP 503) in 3 updates', out)
        self.assertEqual(version, '1')
        self.assertEqual(update()[0], [])  # and stays as it is

        self.provider.chats['b'] = ('Beta', '2')  # changed at the provider: tried afresh
        fetched, out, version = update()
        self.assertEqual((fetched, version), (['b'], '2 · 1 file not saved (1 of 3)'))
        provider.missing = frozenset()  # the file is there now
        fetched, out, version = update()
        self.assertEqual((fetched, version), (['b'], '2'))
        self.assertNotIn('could not save', out)
        self.assertEqual(update()[0], [])

    def test_without_a_timestamp_a_missed_file_is_retried_three_times(self):
        class _Undated(FakeProvider):
            def fetch(self, session, ref):
                engine.missed('fake', 'image chart.png (HTTP 503)')
                return super().fetch(session, ref)

        self.provider = _Undated({'a': ('Alpha', None)})
        code, out = self.run_engine()
        self.assertEqual(code, 0)
        self.assertIn('the next update tries again (1 of 3)', out)
        for attempt in (2, 3):
            self.provider.fetched.clear()
            code, out = self.run_engine()
            self.assertEqual((code, self.provider.fetched), (0, ['a']))
            self.assertIn(f'the next update tries again ({attempt} of 3)', out)
        self.provider.fetched.clear()
        code, out = self.run_engine()
        self.assertEqual((code, self.provider.fetched), (0, ['a']))
        self.assertIn('in 3 updates', out)
        self.assertIsNone((SyncState(self.out, 'fake').known('a') or {}).get('updated_at'))
        self.provider.fetched.clear()
        self.run_engine()
        self.assertEqual(self.provider.fetched, [])

    def test_a_missed_file_outside_an_update_is_a_warning(self):
        events: list[ProgressEvent] = []
        with routed(events.append):
            engine.missed('fake', 'attachment notes.pdf (HTTP 404)')
        self.assertEqual([(e.kind, e.provider, e.message) for e in events],
                         [('warning', 'fake', 'could not save attachment notes.pdf (HTTP 404)')])

    def test_url_and_no_match(self):
        code, _ = self.run_engine('--url', 'https://fake.test/c/zeta')
        self.assertEqual(code, 0)
        self.assertEqual(self.provider.fetched, ['zeta'])
        self.assertTrue((self.out / 'Chat zeta').exists())
        code, out = self.run_engine('no such title')
        self.assertEqual(code, 1)
        self.assertIn('No chats matched.', out)

    def test_title_and_url_together_are_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            engine.parse_args(self.provider, ['Alpha', '--url', 'https://fake.test/c/a'])

    def test_module_entry_point_uses_the_process_arguments(self):
        # `python -m reclaim.providers.<name> --dry-run` calls main() without argv.
        calls = []

        def run_cli(_controller, providers, argv, *, headers=True):
            calls.append(argv)
            return RunSummary(((providers[0], 0),))
        with (patch.object(ArchiveController, 'run_cli', run_cli),
              patch.object(sys, 'argv', ['chatgpt.py', '--dry-run', '--limit', '1'])):
            self.assertEqual(engine.main(self.provider), 0)
            self.assertEqual(engine.main(self.provider, []), 0)
        self.assertEqual(calls, [['--dry-run', '--limit', '1'], []])

    def test_log_mode_and_pacing(self):
        import time as real_time

        self.provider.pace = 0.08
        starts: list[float] = []
        original_fetch = self.provider.fetch

        def timed_fetch(session, ref):
            starts.append(real_time.monotonic())
            return original_fetch(session, ref)

        with patch.object(self.provider, 'fetch', side_effect=timed_fetch):
            _, out = self.run_engine('--log')
        self.assertIn('[2/3] Beta -> 2t,', out)
        self.assertIn('fake detail', out)
        self.assertEqual(len(starts), 3)
        self.assertGreaterEqual(starts[1] - starts[0], 0.06)
        self.assertGreaterEqual(starts[2] - starts[1], 0.06)

    def test_download_stops_after_current_chat_when_stop_is_set(self):
        stop = threading.Event()
        provider = FakeProvider({'a': ('Alpha', '1'), 'b': ('Beta', '1')})
        provider.pace = 0.5
        events: list[ProgressEvent] = []
        original_fetch = provider.fetch

        def stopping_fetch(session, ref):
            got = original_fetch(session, ref)
            stop.set()
            return got

        with (patch.object(provider, 'fetch', side_effect=stopping_fetch),
              patch.object(engine.time, 'sleep') as sleep):
            refs = provider.listing(None)
            results = engine.download(provider, None, refs, self.out,
                                      sink=events.append, stop=stop)
        self.assertEqual([r['id'] for r in results], ['a'])
        self.assertEqual(provider.fetched, ['a'])
        self.assertTrue((self.out / 'Alpha' / 'Alpha.md').exists())
        self.assertFalse((self.out / 'Beta').exists())
        self.assertIsNotNone(SyncState(self.out, 'fake').known('a'))
        self.assertIsNone(SyncState(self.out, 'fake').known('b'))
        # A provider read through the browser shows the same chats on every
        # computer, so its records name none.
        self.assertNotIn('computer', SyncState(self.out, 'fake').known('a') or {})
        sleep.assert_not_called()
        stopped = [e for e in events if e.kind == 'stopped']
        self.assertEqual(len(stopped), 1)
        self.assertEqual(stopped[0].message, 'Stopped after 1 of 2 chats')

    def test_controller_stop_ends_current_provider_and_skips_next(self):
        with tempfile.TemporaryDirectory() as root_dir:
            root = Path(root_dir)
            controller = ArchiveController(root)
            events: list[ProgressEvent] = []
            seen: list[str] = []

            class _FakeCtx:
                def close(self):
                    pass

            class _FakePlaywright:
                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

            class _StoppingProvider(engine.Provider):
                def __init__(self, prov_name: str):
                    self._spec = FakeProvider({'a': ('Alpha', '1'), 'b': ('Beta', '1')})
                    self._spec.name = prov_name
                    self._spec.folder = prov_name.capitalize()

                def parse_args(self, argv=None):
                    return engine.parse_args(self._spec, argv)

                def run_session(self, page, args, sink=None):
                    seen.append(self._spec.name)
                    original = self._spec.fetch

                    def fetch_and_stop(session, ref):
                        got = original(session, ref)
                        controller.stop()
                        return got

                    with patch.object(self._spec, 'fetch', side_effect=fetch_and_stop):
                        return engine.run_session(self._spec, page, args, sink)

            modules = {'chatgpt': _StoppingProvider('chatgpt'),
                       'claude': _StoppingProvider('claude')}
            with (patch('reclaim.core.service.provider', side_effect=modules.__getitem__),
                  patch('reclaim.core.service.browser.launch', return_value=(_FakeCtx(), object())),
                  patch('playwright.sync_api.sync_playwright', return_value=_FakePlaywright())):
                summary = controller.run(['chatgpt', 'claude'], sink=events.append)
            self.assertEqual(seen, ['chatgpt'])
            self.assertEqual(summary.codes, (('chatgpt', 0),))
            self.assertEqual(modules['chatgpt']._spec.fetched, ['a'])
            self.assertTrue((root / 'chats' / 'ChatGPT' / 'Alpha' / 'Alpha.md').exists())
            self.assertTrue(any(e.kind == 'stopped' and e.provider == 'chatgpt' for e in events))

    def _run_with_logins(self, names: list[str], needs_login: set[str], on_wait):
        """Run `names` through the controller; those in `needs_login` log in only when
        the browser waits for it. Returns the order of what happened, and the result."""
        happened: list[str] = []

        class _Provider(engine.Provider):
            def __init__(self, name: str):
                self.name, self.folder = name, name.capitalize()

            def run_session(self, page, args, sink=None):
                if self.name in needs_login:
                    browser.wait_for_login(page, self.name, self.name, lambda: None)
                happened.append(f'{self.name} listed')
                return 0

        def ask(_page, name, _service, seconds, **_):
            happened.append(f'{name} asked for {seconds}')
            on_wait(controller)
            needs_login.discard(name)
            raise browser.LoginCancelledError('synthetic') if controller._stop.is_set() else StopWaiting

        class StopWaiting(Exception):
            pass

        with tempfile.TemporaryDirectory() as root_dir:
            controller = ArchiveController(Path(root_dir))
            with (patch('reclaim.core.service.provider', side_effect=_Provider),
                  patch('reclaim.core.service.browser.launch', return_value=(object(), object())),
                  patch('reclaim.core.service.browser.close'),
                  patch.object(browser, 'ask_for_login', side_effect=ask),
                  patch('playwright.sync_api.sync_playwright', return_value=contextlib.nullcontext())):
                result = controller.run(names, 'dry-run', lambda event: happened.append(event.message)
                                        if event.kind == 'login_needed' else None)
        return happened, result

    def test_logins_are_asked_for_after_the_other_providers_are_done(self):
        # The check used to end with the browser closing before anyone could log in, and a
        # sync used to stand still at the first provider that needed a login.
        happened, result = self._run_with_logins(
            ['chatgpt', 'claude', 'googlegemini', 'codex'], {'chatgpt', 'googlegemini'},
            lambda _controller: None)
        self.assertEqual(happened, [
            'chatgpt requires a login.', 'claude listed', 'googlegemini requires a login.',
            'codex listed', 'chatgpt asked for 300', 'googlegemini asked for 300'])
        self.assertEqual([name for name, _ in result.codes],
                         ['chatgpt', 'claude', 'googlegemini', 'codex'])

        alone, _ = self._run_with_logins(['chatgpt'], {'chatgpt'}, lambda _controller: None)
        self.assertEqual(alone, ['chatgpt asked for 300'])

    def test_stopping_at_the_first_login_leaves_the_next_one_needed(self):
        happened, result = self._run_with_logins(
            ['chatgpt', 'claude', 'googlegemini', 'codex'], {'chatgpt', 'googlegemini'},
            lambda controller: controller.stop())
        self.assertNotIn('googlegemini asked for 300', happened)
        self.assertEqual(dict(result.codes), {'chatgpt': 0, 'claude': 0, 'googlegemini': 2, 'codex': 0})

    def test_quiet_login_leaves_the_browser_in_the_background(self):
        events: list[ProgressEvent] = []
        with (patch.object(browser, 'bring_browser_forward') as forward, routed(events.append)):
            with browser.quiet_login():
                browser.ask_for_login(object(), 'chatgpt', 'ChatGPT', 300)
            forward.assert_not_called()
            browser.ask_for_login(object(), 'chatgpt', 'ChatGPT', 90)
            forward.assert_called_once()
        browser.clear_active_page()
        self.assertIn('Waiting up to 5 minutes...', events[0].message)
        self.assertIn('Waiting up to 90 seconds...', events[1].message)

    def test_the_browser_starts_and_ends_with_one_tab(self):
        # Chrome reopens the tabs of its last session, and each run added one more.
        class _Tab:
            def __init__(self, ctx, broken=False):
                self.ctx, self.broken, self.url = ctx, broken, 'https://old.test'

            def close(self):
                self.ctx.pages.remove(self)
                if self.broken:
                    raise RuntimeError('synthetic: already closed')

            def goto(self, url, **_):
                self.url = url

        class _Ctx:
            def __init__(self):
                self.pages: list[_Tab] = [_Tab(self), _Tab(self, broken=True), _Tab(self)]
                self.closed = False

            def new_page(self):
                self.pages.append(_Tab(self))
                return self.pages[-1]

            def close(self):
                self.closed = True

        ctx = _Ctx()
        fake = type('_PW', (), {'chromium': type('_C', (), {
            'executable_path': '', 'launch_persistent_context': lambda _self, **_: ctx})()})()
        with (tempfile.TemporaryDirectory() as tmp, patch.object(browser, 'set_window_bounds'),
              patch.object(browser, 'find_chrome', return_value='/usr/bin/chrome'),
              patch.object(browser, 'configured_chrome', return_value=None), routed(lambda _: None)):
            _, page = browser.launch(fake, profile_dir=Path(tmp) / 'profile')
        browser.clear_active_page()
        self.assertEqual(ctx.pages, [page])
        ctx.new_page()  # a login window left open
        browser.close(ctx, page)
        self.assertEqual((ctx.pages, page.url, ctx.closed), ([page], 'about:blank', True))
        by_hand = _Ctx()  # the user closed the app's own tab
        browser.close(by_hand, type('_Gone', (), {'is_closed': lambda _self: True})())
        self.assertEqual((len(by_hand.pages), by_hand.closed), (3, True))
        stuck = _Ctx()
        with patch.object(browser, 'close_other_tabs', side_effect=RuntimeError('synthetic')):
            browser.close(stuck, None)
        self.assertTrue(stuck.closed)

    def test_wait_for_login_and_bring_browser_forward(self):
        class _Page:
            def __init__(self):
                self.fronted = 0
                self.context = self

            def bring_to_front(self):
                self.fronted += 1

        page = _Page()
        with patch.object(browser, 'set_window_bounds'):
            self.assertTrue(browser.bring_browser_forward(page))
        self.assertEqual(page.fronted, 1)

        with patch.object(browser, 'ask_for_login') as ask:
            self.assertEqual(browser.wait_for_login(page, 'chatgpt', 'ChatGPT', lambda: 'tok'), 'tok')
        ask.assert_not_called()

        attempts = iter([RuntimeError('not yet'), 'tok-2'])
        events: list[ProgressEvent] = []

        def probe():
            val = next(attempts)
            if isinstance(val, Exception):
                raise val
            return val

        with (patch.object(browser, 'login_timeout', return_value=30),
              patch.object(browser, 'set_window_bounds'),
              patch.object(browser.time, 'sleep'),
              patch('reclaim.core.browser.emit', side_effect=lambda _s, k, p='', message='':
                    events.append(ProgressEvent(k, p, message=message)))):
            self.assertEqual(browser.wait_for_login(page, 'kimi', 'Kimi', probe, interval=0), 'tok-2')
        self.assertEqual([e.kind for e in events], ['login_needed', 'logged_in'])

        with (patch.object(browser, 'login_timeout', return_value=-1),
              patch.object(browser, 'ask_for_login'),
              self.assertRaisesRegex(RuntimeError, 'Login timeout')):
            browser.wait_for_login(page, 'kimi', 'Kimi', lambda: None)

    def test_login_probe_believes_the_service_not_the_saved_login(self):
        def probe(*answers, login: str | bool | None = 'saved'):
            asked = iter(answers)

            def ask(_login):
                answer = next(asked)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return browser.LoginProbe(lambda: login, ask)

        self.assertIsNone(probe(login=None)())  # nothing saved: the service is not asked
        self.assertEqual(probe(200)(), 'saved')
        # Not an answer about the login: the listing reports what is wrong.
        for answer in (403, 429, 500, RuntimeError('Failed to fetch')):
            with self.subTest(answer=answer):
                unclear = probe(answer)
                self.assertEqual(unclear(), 'saved')
                self.assertFalse(unclear.refused)
        # Once refused, only a clear yes ends the wait.
        ended = probe(401, 500, RuntimeError('Execution context was destroyed'), 200, login=True)
        self.assertIsNone(ended())
        self.assertTrue(ended.refused)
        self.assertIsNone(ended())
        with self.assertRaisesRegex(RuntimeError, 'context was destroyed'):
            ended()
        self.assertTrue(ended())
        # A login the service refused is not sent again while the user logs in.
        logins, sent = iter(['old', 'old', 'old', 'new']), []
        polled = browser.LoginProbe(lambda: next(logins),
                                    lambda login: sent.append(login) or (401 if login == 'old' else 200))
        self.assertEqual([polled() for _ in range(4)], [None, None, None, 'new'])
        self.assertEqual(sent, ['old', 'new'])

    def test_login_polling_does_not_sleep_past_the_deadline(self):
        page = object()
        with (patch.object(browser, 'login_timeout', return_value=30),
              patch.object(browser, 'ask_for_login'),
              patch.object(browser, 'set_window_bounds') as bounds,
              patch.object(browser.time, 'monotonic', side_effect=[0, 29.5, 29.5, 30]),
              patch.object(browser, '_sleep_stopping', return_value=False) as sleep,
              self.assertRaisesRegex(RuntimeError, 'Login timeout for Kimi after 30 seconds')):
            browser.wait_for_login(page, 'kimi', 'Kimi', lambda: None)
        sleep.assert_called_once_with(0.5, page)
        bounds.assert_called_once_with(page, state='minimized')

    def test_google_login_timeout_reports_the_configured_wait(self):
        class _Page:
            url = 'https://accounts.google.com/signin'

        page = _Page()
        with (patch.object(browser, 'login_timeout', return_value=30),
              patch.object(browser, 'ask_for_login') as ask,
              patch.object(browser, 'set_window_bounds') as bounds,
              patch.object(browser.time, 'monotonic', side_effect=[0, 29.875, 30]),
              patch.object(browser, '_wait_url_slice', return_value=False) as wait,
              self.assertRaisesRegex(RuntimeError, 'Login timeout for Google after 30 seconds')):
            browser.interactive_login(page, 'accounts.google.com', 'https://example.test', 'Google')
        ask.assert_called_once_with(page, '', 'Google', 30)
        wait.assert_called_once_with(page, 'https://example.test', 125)
        bounds.assert_called_once_with(page, state='minimized')

    def test_cross_thread_bring_browser_forward_wait_for_login_and_clear(self):
        worker_tid = threading.get_ident()
        owner_calls: list[int] = []
        caller_results: list[bool] = []
        calls_before_sleep = [0]
        attempts = 0

        class _Page:
            context = None

            def bring_to_front(self):
                owner_calls.append(threading.get_ident())

        def probe():
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                t = threading.Thread(target=lambda: caller_results.append(
                    browser.bring_browser_forward()))
                t.start()
                t.join(timeout=2)
                calls_before_sleep[0] = len(owner_calls)
            return 'tok' if attempts >= 3 else None

        page = _Page()
        try:
            with (patch.object(browser, 'login_timeout', return_value=30),
                  patch.object(browser, 'set_window_bounds'),
                  patch.object(browser.time, 'sleep'),
                  patch('reclaim.core.browser.emit')):
                got = browser.wait_for_login(page, 'chatgpt', 'ChatGPT', probe, interval=0)
            self.assertEqual(got, 'tok')
            self.assertEqual(caller_results, [True])
            self.assertEqual(calls_before_sleep[0], 1)  # caller thread did not touch page
            self.assertEqual(owner_calls, [worker_tid, worker_tid])
            browser.clear_active_page()
            self.assertFalse(browser.bring_browser_forward())
        finally:
            browser.clear_active_page()

    def test_cross_thread_bring_browser_forward_interactive_login(self):
        worker_tid = threading.get_ident()
        owner_calls: list[int] = []
        caller_results: list[bool] = []
        ready = threading.Event()
        caller_done = threading.Event()
        slices = 0

        class _Page:
            url = 'https://accounts.google.com/signin'
            context = None

            def bring_to_front(self):
                owner_calls.append(threading.get_ident())

            def wait_for_url(self, ready_url, timeout=0):
                nonlocal slices
                slices += 1
                if slices == 1:
                    ready.set()
                    caller_done.wait(timeout=2)
                    raise TimeoutError('timeout')
                return True

        def caller():
            ready.wait(timeout=2)
            caller_results.append(browser.bring_browser_forward())
            caller_done.set()

        page = _Page()
        t = threading.Thread(target=caller)
        t.start()
        try:
            with (patch.object(browser, 'login_timeout', return_value=30),
                  patch.object(browser, 'set_window_bounds'),
                  patch.object(browser.time, 'sleep'),
                  patch('reclaim.core.browser.emit')):
                browser.interactive_login(page, 'accounts.google.com', lambda _: True, 'Google')
            t.join(timeout=2)
            self.assertEqual(caller_results, [True])
            self.assertEqual(owner_calls, [worker_tid, worker_tid])
        finally:
            caller_done.set()
            browser.clear_active_page()

    def test_login_wait_cancellation_and_controller_root_isolation(self):
        stop = threading.Event()
        events: list[ProgressEvent] = []

        class _Page:
            url = 'https://accounts.google.com/signin'
            context = None

            def bring_to_front(self):
                pass

            def wait_for_url(self, ready_url, timeout=0):
                stop.set()
                raise TimeoutError('timeout')

        page = _Page()
        with (patch.object(browser, 'set_window_bounds') as bounds,
              patch.object(browser, 'login_timeout', return_value=30),
              patch('reclaim.core.browser.emit'),
              engine.stoppable(stop)):
            with self.assertRaises(browser.LoginCancelledError):
                browser.interactive_login(page, 'accounts.google.com', lambda _: False, 'Google')
            with self.assertRaises(browser.LoginCancelledError):
                browser.wait_for_login(page, 'kimi', 'Kimi', lambda: None, interval=0)
        bounds.assert_called_with(page, state='minimized')

        class _ClosedPage:
            url = 'https://kimi.ai/'
            context = None

            def is_closed(self):
                return True

        with (patch.object(browser, 'login_timeout', return_value=30),
              patch('reclaim.core.browser.emit')):
            with self.assertRaises(browser.LoginCancelledError):
                browser.wait_for_login(_ClosedPage(), 'kimi', 'Kimi', lambda: None, interval=0)

        # ArchiveController(custom_root) binds config.use_root and passes root to browser.launch.
        with tempfile.TemporaryDirectory() as root_dir:
            root = Path(root_dir)
            config.save(root, providers=['kimi'], archive=None,
                        kimi_region='mainland', chrome_path='/custom/chrome', login_timeout=180)
            observed: dict = {}

            class _FakeCtx:
                def close(self):
                    pass

            class _FakePlaywright:
                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

            class _Mod(engine.Provider):
                def parse_args(self, argv=None):
                    return engine.parse_args(FakeProvider({}), argv)

                def run_session(self, page, args, sink=None):
                    observed['kimi'] = config.kimi_base_url()
                    observed['timeout'] = browser.login_timeout()
                    observed['chrome'] = browser.find_chrome()
                    raise browser.LoginCancelledError('stopped')

            ctrl = ArchiveController(root)

            def fake_launch(pw, headless=False, profile_dir=None, *, root=None):
                observed['launch_root'] = root
                return _FakeCtx(), object()

            with (patch('reclaim.core.service.provider', return_value=_Mod()),
                  patch('reclaim.core.service.browser.launch', side_effect=fake_launch),
                  patch('playwright.sync_api.sync_playwright', return_value=_FakePlaywright())):
                summary = ctrl.run(['kimi'], sink=events.append)
            self.assertEqual(summary.codes, (('kimi', 0),))
            self.assertEqual(observed['launch_root'], root)
            self.assertEqual(observed['kimi'], 'https://www.kimi.com')
            self.assertEqual(observed['timeout'], 180)
            self.assertEqual(observed['chrome'], '/custom/chrome')
            self.assertTrue(any(e.kind == 'stopped' and e.provider == 'kimi' for e in events))

    def test_browser_launch_args_and_two_step_cdp_bounds(self):
        self.assertIn('--window-position=100,100', browser.LAUNCH_ARGS)
        self.assertFalse(any('-3000' in arg for arg in browser.LAUNCH_ARGS))

        calls: list[tuple[str, dict | None]] = []
        detached = [0]

        class _CDP:
            def send(self, method, params=None):
                calls.append((method, params))
                if method == 'Browser.getWindowForTarget':
                    return {'windowId': 7}
                return {}

            def detach(self):
                detached[0] += 1

        class _Ctx:
            def new_cdp_session(self, page):
                return _CDP()

        page = type('_P', (), {'context': _Ctx()})()
        browser.set_window_bounds(page, state='normal', left=100, top=100)
        self.assertEqual(calls, [
            ('Browser.getWindowForTarget', None),
            ('Browser.setWindowBounds', {'windowId': 7, 'bounds': {'windowState': 'normal'}}),
            ('Browser.setWindowBounds', {'windowId': 7, 'bounds': {'left': 100, 'top': 100}}),
        ])
        self.assertEqual(detached[0], 1)

        calls.clear()
        browser.set_window_bounds(page, state='minimized', left=100, top=100)
        self.assertEqual(calls, [
            ('Browser.getWindowForTarget', None),
            ('Browser.setWindowBounds', {'windowId': 7, 'bounds': {'windowState': 'minimized'}}),
        ])
        self.assertEqual(detached[0], 2)

        order: list[str] = []

        class _FocusPage:
            def bring_to_front(self):
                order.append('front')

        with patch.object(browser, 'set_window_bounds', side_effect=lambda *a, **kw: order.append('bounds')):
            self.assertTrue(browser._focus_page(_FocusPage()))
        self.assertEqual(order, ['bounds', 'front'])

    def test_launch_minimizes_window_only_when_headed(self):
        fake_page = object()

        class _FakeCtx:
            pages = (fake_page,)

            def new_page(self):
                return fake_page

        class _FakeChromium:
            executable_path = '/missing/chrome'

            def launch_persistent_context(self, **kwargs):
                return _FakeCtx()

        fake_pw = type('_PW', (), {'chromium': _FakeChromium()})()
        with tempfile.TemporaryDirectory() as tmp:
            prof = Path(tmp) / 'profile'
            with (patch.object(browser, 'find_chrome', return_value='/usr/bin/chrome'),
                  patch.object(browser, 'configured_chrome', return_value=None),
                  patch.object(browser, 'set_window_bounds') as bounds,
                  patch('reclaim.core.browser.emit')):
                browser.launch(fake_pw, headless=False, profile_dir=prof)
                bounds.assert_called_once_with(fake_page, state='minimized')
                bounds.reset_mock()
                browser.launch(fake_pw, headless=True, profile_dir=prof)
                bounds.assert_not_called()
            browser.clear_active_page()


if __name__ == '__main__':
    unittest.main()
