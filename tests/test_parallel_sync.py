"""Tests for the parallel sync engine: concurrency primitives, login gate,
parallel multi-provider runner, bounded media downloads, thread-safety, and
GUI/CLI parallel progress reporting. Offline and synthetic."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from reclaim.core import (
    browser, config, database, engine, events, logs, manifest, render, retry, service,
)
from reclaim.core.concurrency import AdaptiveLimiter, ContextSnapshot, run_bounded
from reclaim.core.events import ProgressEvent
from reclaim.core.manifest import SyncState, read_checks, record_check
from reclaim.core.model import Attachment, Chat, Turn
from reclaim.core.service import ArchiveController
from reclaim.gui import window as gui
from reclaim.providers import chatgpt, claude, deepseek, googleaistudio, googlegemini, kimi


class TestConcurrencyPrimitives(unittest.TestCase):
    def test_context_snapshot_propagates_all_locals_and_isolates_missed(self):
        stop = threading.Event()
        seen: dict = {}
        seen_lock = threading.Lock()
        limiter = AdaptiveLimiter(max_workers=2, pace=0.0)
        root = Path('/tmp/synthetic-reclaim-root')
        emitted: list[ProgressEvent] = []

        with (config.use_root(root),
              events.routed(emitted.append),
              engine.stoppable(stop),
              browser.no_login_wait(),
              browser.quiet_login(),
              retry.recording() as rec,
              retry.rate_limited(limiter)):
            parent_missed: list[str] = []
            tok = engine._MISSED.set(parent_missed)
            try:
                logs._local.active = True
                try:
                    def work(label: str) -> str:
                        engine.missed('fake', f'miss-{label}')
                        retry._record(f'req-{label}', {'status': 200, 'text': label})
                        events.emit(None, 'notice', 'fake', message=f'ev-{label}')
                        with seen_lock:
                            seen[label] = (
                                config.default_root(),
                                engine.should_stop(),
                                browser.login_wait_disabled(),
                                bool(getattr(browser._no_wait, 'quiet', False)),
                                getattr(retry._limiter, 'active', None),
                                bool(getattr(logs._local, 'active', False)),
                            )
                        return label

                    stop.set()
                    out = run_bounded(['a', 'b', 'c'], work, max_workers=3)
                finally:
                    logs._local.active = False
            finally:
                engine._MISSED.reset(tok)

        self.assertEqual(out, ['a', 'b', 'c'])
        self.assertEqual(parent_missed, ['miss-a', 'miss-b', 'miss-c'])
        self.assertEqual(sorted(r['text'] for r in rec), ['a', 'b', 'c'])
        self.assertEqual(sorted(e.message for e in emitted), ['ev-a', 'ev-b', 'ev-c'])
        for label in ('a', 'b', 'c'):
            self.assertEqual(seen[label], (root, True, True, True, limiter, True))

        # Worker threads do not retain snapshot state after run_bounded returns.
        snap = ContextSnapshot.capture()
        holder: list = []
        with config.use_root(root):
            snap2 = ContextSnapshot.capture()
        t = threading.Thread(target=lambda: holder.append(snap2.run(config.default_root)))
        t.start()
        t.join(timeout=2)
        self.assertEqual(holder, [root])
        self.assertIsNotNone(snap)

    def test_adaptive_limiter_collapses_on_429_and_avoids_compounded_waits(self):
        limiter = AdaptiveLimiter(max_workers=3, pace=0.2)
        self.assertEqual((limiter.limit, limiter.pace), (3, 0.2))
        rem = limiter.on_rate_limit(0.15)
        self.assertEqual(limiter.limit, 1)
        self.assertEqual(limiter.pace, 0.4)
        self.assertGreater(rem, 0.05)
        # Second 429 does not double pace again.
        limiter.on_rate_limit(0.15)
        self.assertEqual(limiter.pace, 0.4)

        # Verify retry.send honors limiter without stacking sleeps.
        waits: list[float] = []
        calls = 0

        def fake_call():
            nonlocal calls
            calls += 1
            if calls == 1:
                return {'status': 429, 'text': 'slow down', 'retryAfter': '10'}
            return {'status': 200, 'text': '{}'}

        lim2 = AdaptiveLimiter(max_workers=3, pace=0.1)
        with (retry.rate_limited(lim2),
              patch.object(retry, '_wait', side_effect=lambda s: waits.append(s) or False),
              patch.object(lim2, 'on_rate_limit', return_value=0.25) as notify):
            res = retry.send(fake_call, what='test-429')
        self.assertEqual(res['status'], 200)
        notify.assert_called_once_with(10.0)
        self.assertEqual(waits, [0.25])

        # Stop-aware acquire cancels immediately during cooldown.
        stop = threading.Event()
        lim3 = AdaptiveLimiter(max_workers=2, pace=0.0)
        lim3.on_rate_limit(30.0)
        stop.set()
        self.assertFalse(lim3.acquire(stop.is_set))
        self.assertTrue(lim3.wait_cooldown(stop.is_set))


class TestSerializedLoginGate(unittest.TestCase):
    def test_queued_provider_reopens_and_skips_prompt_after_sibling_login(self):
        first_entered = threading.Event()
        release_first = threading.Event()
        shared_auth = {'ok': False}
        asked: list[str] = []
        reopened: list[str] = []
        bounds_calls: list[tuple[str, str]] = []

        class _Page:
            def __init__(self, name):
                self.name = name
                self.url = 'https://service.test/'
                self.context = None

            def bring_to_front(self):
                pass

        def fake_ask(page, provider, _service, _seconds, **_):
            asked.append(provider)
            if provider == 'first':
                first_entered.set()
                release_first.wait(timeout=3)

        def fake_bounds(page, state='normal', **_):
            bounds_calls.append((page.name, state))

        def run_first():
            def probe():
                return 'tok' if shared_auth['ok'] else None
            browser.wait_for_login(_Page('p1'), 'first', 'First', probe, interval=0.01)

        def run_second():
            first_entered.wait(timeout=3)
            def reopen():
                reopened.append('second')
            def probe():
                return 'tok' if shared_auth['ok'] else None
            return browser.wait_for_login(_Page('p2'), 'second', 'Second', probe,
                                          interval=0.01, reopen=reopen)

        with (patch.object(browser, 'login_timeout', return_value=30),
              patch.object(browser, 'ask_for_login', side_effect=fake_ask),
              patch.object(browser, 'set_window_bounds', side_effect=fake_bounds),
              patch.object(browser.time, 'sleep'),
              events.routed(lambda _: None)):
            t1 = threading.Thread(target=run_first)
            t2 = threading.Thread(target=run_second)
            t1.start()
            t2.start()
            self.assertTrue(first_entered.wait(timeout=3))
            time.sleep(0.05)  # ensure t2 is queued behind _login_gate
            # While first login is active, background tab creation waits.
            idle_done = threading.Event()
            t_wait = threading.Thread(target=lambda: (browser.wait_for_login_idle(), idle_done.set()))
            t_wait.start()
            self.assertFalse(idle_done.wait(timeout=0.08))
            shared_auth['ok'] = True
            release_first.set()
            t1.join(timeout=3)
            t2.join(timeout=3)
            self.assertTrue(idle_done.wait(timeout=3))
            t_wait.join(timeout=2)

        self.assertEqual(asked, ['first'])
        self.assertEqual(reopened, ['second'])
        # First skipped minimizing while second waited; second minimized after re-probe succeeded.
        self.assertEqual(bounds_calls, [('p2', 'minimized')])


class _FakeHub:
    def __init__(self, released: list[str], **_):
        self._n = 0
        self._lock = threading.Lock()
        self._released = released

    def acquire_tab(self):
        with self._lock:
            self._n += 1
            return f'tab-{self._n}'

    def release_tab(self, page):
        self._released.append(page)

    def closed(self):
        return False

    def close(self):
        pass


class _StubProvider(engine.Provider):
    def __init__(self, name: str, uses_browser: bool):
        self.name = name
        self.folder = name.capitalize()
        self.uses_browser = uses_browser


class TestParallelControllerAndEngine(unittest.TestCase):
    def test_controller_runs_local_and_cloud_concurrently_with_ordered_summary(self):
        barrier = threading.Barrier(2, timeout=3)
        tabs_released: list[str] = []
        login_calls = 0
        provs = {
            'chatgpt': _StubProvider('chatgpt', True),
            'claude': _StubProvider('claude', True),
            'deepseek': _StubProvider('deepseek', True),
            'codex': _StubProvider('codex', False),
        }

        def run_with_login(self_p, _page, _args, sink=None):
            nonlocal login_calls
            if self_p.name in ('codex', 'chatgpt'):
                barrier.wait()
            if self_p.name == 'claude':
                if browser.login_wait_disabled():
                    raise browser.LoginRequiredError('Claude login required')
                login_calls += 1
            if self_p.name == 'deepseek':
                raise RuntimeError('synthetic boom')
            return 0

        with (tempfile.TemporaryDirectory() as tmp,
              patch('reclaim.core.service.provider', side_effect=provs.__getitem__),
              patch('reclaim.core.service.AsyncBrowserHub',
                    lambda **kw: _FakeHub(tabs_released, **kw)),
              patch.object(_StubProvider, 'run_session', run_with_login)):
            summary = ArchiveController(Path(tmp)).run(
                ['chatgpt', 'claude', 'deepseek', 'codex'], 'dry-run', lambda _e: None)

        self.assertEqual(summary.codes, (('chatgpt', 0), ('claude', 0), ('deepseek', 2), ('codex', 0)))
        self.assertEqual(login_calls, 1)
        self.assertEqual(len(tabs_released), 4)  # 3 Pass 1 cloud tabs + 1 Pass 2 login tab

    def test_controller_serializes_providers_sharing_output_dir(self):
        tabs_released: list[str] = []
        provs = {
            'chatgpt': _StubProvider('chatgpt', True),
            'claude': _StubProvider('claude', True),
        }
        in_flight = 0
        max_in_flight = 0
        state_lock = threading.Lock()

        def run_serial(_self_p, _page, _args, sink=None):
            nonlocal in_flight, max_in_flight
            with state_lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            try:
                time.sleep(0.04)
                return 0
            finally:
                with state_lock:
                    in_flight -= 1

        barrier = threading.Barrier(2, timeout=3)

        def run_parallel_ro(_self_p, _page, _args, sink=None):
            barrier.wait()
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            shared = root / 'chats' / 'Shared'
            shared.mkdir()
            with (patch('reclaim.core.service.provider', side_effect=provs.__getitem__),
                  patch('reclaim.core.service.AsyncBrowserHub',
                        lambda **kw: _FakeHub(tabs_released, **kw)),
                  patch.object(_StubProvider, 'run_session', run_serial)):
                summary = ArchiveController(root).run_cli(
                    ['chatgpt', 'claude'], ['-o', str(shared)])
            self.assertEqual(summary.codes, (('chatgpt', 0), ('claude', 0)))
            self.assertEqual(max_in_flight, 1)
            self.assertEqual(len(tabs_released), 2)

            tabs_released.clear()
            with (patch('reclaim.core.service.provider', side_effect=provs.__getitem__),
                  patch('reclaim.core.service.AsyncBrowserHub',
                        lambda **kw: _FakeHub(tabs_released, **kw)),
                  patch.object(_StubProvider, 'run_session', run_parallel_ro)):
                summary_ro = ArchiveController(root).run_cli(
                    ['chatgpt', 'claude'], ['--dry-run', '-o', str(shared)])
            self.assertEqual(summary_ro.codes, (('chatgpt', 0), ('claude', 0)))
            self.assertEqual(len(tabs_released), 2)

            nested = {'chatgpt': SimpleNamespace(output_dir=str(shared)),
                      'claude': SimpleNamespace(output_dir=str(shared / 'sub'))}
            sibling = {'chatgpt': SimpleNamespace(output_dir=str(root / 'chats' / 'ChatGPT')),
                       'claude': SimpleNamespace(output_dir=str(root / 'chats' / 'Claude'))}
            self.assertTrue(service._outputs_overlap(root, ['chatgpt', 'claude'], nested, 'cli'))
            self.assertFalse(service._outputs_overlap(root, ['chatgpt', 'claude'], sibling, 'cli'))

    def test_engine_pipelined_saves_are_ordered_and_collision_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'Fake'
            max_seen = 0
            in_flight = 0
            lock = threading.Lock()

            class _ParallelFake(engine.Provider):
                name = 'fake'
                folder = 'Fake'
                pace = 0.0
                max_concurrency = 3

                def fetch(self, session, ref):
                    nonlocal max_seen, in_flight
                    with lock:
                        in_flight += 1
                        max_seen = max(max_seen, in_flight)
                    try:
                        time.sleep(0.05 if ref.id == 'a' else 0.02)
                        chat = Chat(id=ref.id, title='Same Title',
                                    source_url=f'https://fake.test/{ref.id}',
                                    provider='fake',
                                    turns=[Turn('user', f'q-{ref.id}'), Turn('model', f'a-{ref.id}')])
                        return engine.Fetched(chat, raw={'id': ref.id})
                    finally:
                        with lock:
                            in_flight -= 1

            refs = [engine.ChatRef(id=cid, title='Same Title', updated_at='1')
                    for cid in ('a', 'b', 'c', 'd', 'e', 'f')]
            results = engine.download(_ParallelFake(), None, refs, out, sink=lambda _e: None)
            self.assertEqual([r['id'] for r in results], ['a', 'b', 'c', 'd', 'e', 'f'])
            self.assertGreaterEqual(max_seen, 2)
            sync = SyncState(out, 'fake')
            folders = {sync.known(cid)['md'] for cid in ('a', 'b', 'c', 'd', 'e', 'f')}  # type: ignore[index]
            self.assertEqual(len(folders), 6)  # no duplicate-title overwrite

    def test_concurrent_record_check_and_sync_state_rlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = [f'prov-{i}' for i in range(12)]
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda n: record_check(root, n), names))
            self.assertEqual(set(read_checks(root).keys()), set(names))

            sync = SyncState(root / 'db', 'fake')
            def mark_one(i: int) -> None:
                sync.mark(f'c-{i}', str(i), f'Chat {i}/Chat {i}.md', title=f'Chat {i}')
                _ = sync.records()
                _ = sync.known(f'c-{i}')
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(mark_one, range(20)))
            self.assertEqual(len(sync.records()), 20)
            self.assertEqual(len(manifest.SyncState(root / 'db', 'fake', migrate=False).records()), 20)

    def test_browser_acquire_tab_instantiates_hub_once_under_concurrency(self):
        from reclaim.core.service import _Browser

        created = 0
        lock = threading.Lock()
        released: list[str] = []

        def make_hub(**kw):
            nonlocal created
            time.sleep(0.03)
            with lock:
                created += 1
            return _FakeHub(released, **kw)

        with (tempfile.TemporaryDirectory() as tmp,
              patch('reclaim.core.service.AsyncBrowserHub', side_effect=make_hub)):
            root = Path(tmp)
            b = _Browser(root, root / 'profile')
            with ThreadPoolExecutor(max_workers=4) as pool:
                tabs = list(pool.map(lambda _: b.acquire_tab(), range(4)))
            self.assertEqual(created, 1)
            self.assertEqual(len(set(tabs)), 4)

    def test_engine_download_propagates_stop_event_to_fetch_workers(self):
        stop = threading.Event()
        seen: list[bool] = []
        cancelled: list[str] = []
        attempts = 0
        lock = threading.Lock()

        class _StopCheckProvider(engine.Provider):
            name = 'fake'
            folder = 'Fake'
            pace = 0.0
            max_concurrency = 2

            def fetch(self, session, ref):
                def flaky_call():
                    nonlocal attempts
                    with lock:
                        attempts += 1
                    stop.set()
                    return {'status': 503, 'text': 'unavailable'}
                try:
                    retry.send(flaky_call, what='check', retries=3)
                except retry.RequestFailed as exc:
                    with lock:
                        cancelled.append(str(exc))
                with lock:
                    seen.append(engine.should_stop())
                return engine.Fetched(Chat(
                    id=ref.id, title=ref.id, source_url=f'https://fake.test/{ref.id}',
                    provider='fake', turns=[Turn('user', 'hi')]))

        with tempfile.TemporaryDirectory() as tmp:
            refs = [engine.ChatRef(id='a', title='A', updated_at='1'),
                    engine.ChatRef(id='b', title='B', updated_at='1')]
            with patch.object(retry.time, 'sleep'):
                engine.download(_StopCheckProvider(), None, refs, Path(tmp) / 'Fake',
                                stop=stop, sink=lambda _e: None)
        self.assertTrue(seen and all(seen))
        self.assertTrue(cancelled and all('stopped by user' in msg for msg in cancelled))
        self.assertLessEqual(attempts, 2)  # stopped immediately without retrying


class TestProviderThreadSafety(unittest.TestCase):
    def test_chatgpt_parallel_projects_and_media_preserve_order(self):
        with (patch.object(chatgpt, 'list_projects', return_value=[
                {'id': 'p1', 'name': 'One'}, {'id': 'p2', 'name': 'Two'}]),
              patch.object(chatgpt, 'list_project_conversations', side_effect=lambda _p, _t, gid: [
                  {'id': f'{gid}-chat', 'title': gid}]),
              patch.object(chatgpt, 'list_conversations', return_value=[
                  {'id': 'p1-chat', 'title': 'dup'}, {'id': 'main', 'title': 'Main'}])):
            items = chatgpt.list_all_conversations(None, 'tok')
        self.assertEqual([(c['id'], c['_project']) for c in items],
                         [('p1-chat', 'One'), ('p2-chat', 'Two'), ('main', None)])

        turn = Turn('user', 'hello')
        def fake_dl(_page, _tok, _conv_id, fid):
            time.sleep(0.03 if fid == 'f1' else 0.0)
            return f'data-{fid}'.encode(), {'file_name': f'{fid}.txt', 'mime_type': 'text/plain'}
        with patch.object(chatgpt, '_download_asset', side_effect=fake_dl):
            chatgpt._add_files(None, 'tok', 'c1', turn, {}, ['f1', 'f2', 'f3'])
        self.assertEqual([a.filename for a in turn.attachments], ['f1.txt', 'f2.txt', 'f3.txt'])

        # s.project_names initialization runs once under lock.
        calls = 0
        lock = threading.Lock()
        def list_p(_page, _tok):
            nonlocal calls
            time.sleep(0.04)
            with lock:
                calls += 1
            return [{'id': 'g1', 'name': 'Proj'}]
        sess = SimpleNamespace(page=None, token='tok', project_names=None,
                               project_lock=threading.Lock())
        fake_chat = Chat(id='c1', title='T', source_url='', provider='chatgpt', turns=[])
        with (patch.object(chatgpt, 'fetch_conversation',
                           return_value=(fake_chat, {'gizmo_type': 'snorlax', 'gizmo_id': 'g1'})),
              patch.object(chatgpt, 'list_projects', side_effect=list_p)):
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda i: chatgpt.SPEC.fetch(sess, engine.ChatRef(id=f'c{i}', data={})),
                              range(4)))
        self.assertEqual(calls, 1)

    def test_aistudio_drive_token_lock_and_secondary_tab_fallback(self):
        calls = 0
        lock = threading.Lock()
        def fake_rpc(_page, name, _payload, **_):
            nonlocal calls
            if name == 'GenerateAccessToken':
                time.sleep(0.04)
                with lock:
                    calls += 1
                return 200, json.dumps(['ya29.' + 'a' * 80])
            return 500, ''
        client = googleaistudio.DriveClient(object())
        with patch.object(googleaistudio, 'rpc_call', side_effect=fake_rpc):
            with ThreadPoolExecutor(max_workers=4) as pool:
                tokens = list(pool.map(lambda _: client.token(), range(4)))
        self.assertEqual(calls, 1)
        self.assertEqual(len(set(tokens)), 1)

        # Fallback uses a temporary tab and closes it, leaving primary intact.
        closed = []
        temp_tab = SimpleNamespace(
            goto=lambda *a, **kw: None,
            close=lambda: closed.append(True),
        )
        primary = SimpleNamespace(
            context=SimpleNamespace(new_page=lambda: temp_tab),
            goto=lambda *a, **kw: (_ for _ in ()).throw(AssertionError('primary tab navigated')),
        )
        with (patch.object(googleaistudio, 'intercept_rpc', return_value=None) as ic,
              patch.object(googleaistudio, 'extract_dom_fallback',
                           return_value={'title': 't', 'entries': []}) as dom):
            googleaistudio._fallback_extract(primary, 'https://aistudio.google.com/prompts/1')
        ic.assert_called_once_with(temp_tab, 'https://aistudio.google.com/prompts/1')
        dom.assert_called_once_with(temp_tab)
        self.assertEqual(closed, [True])

    def test_gemini_reqid_is_unique_across_threads(self):
        seen: list[int] = []
        lock = threading.Lock()
        def fake_fetch(_page, _tokens, cid, reqid, _title=''):
            with lock:
                seen.append(reqid)
            return Chat(id=cid, title='T', source_url='', provider='googlegemini', turns=[]), [], reqid + 1
        with (patch.object(googlegemini, 'ensure_logged_in', return_value={}),
              patch.object(googlegemini, '_prepare_rpc', return_value={}),
              patch.object(googlegemini, 'fetch_chat', side_effect=fake_fetch)):
            sess = googlegemini.SPEC.open(object())
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda i: googlegemini.SPEC.fetch(sess, engine.ChatRef(id=f'c{i}')),
                              range(12)))
        self.assertEqual(len(seen), 12)
        self.assertEqual(len(set(seen)), 12)

    def test_kimi_claude_deepseek_media_order_and_kimi_base_snapshot(self):
        t_claude = Chat(id='c1', title='T', source_url='', provider='claude',
                        turns=[Turn('user', 'hi', attachments=[
                            Attachment(filename='a.png', kind='image', source_url='https://x/a'),
                            Attachment(filename='b.png', kind='image', source_url='https://x/b'),
                        ])])
        missed: list[str] = []
        tok = engine._MISSED.set(missed)
        try:
            with (patch.object(claude, '_get', return_value={}),
                  patch.object(claude, 'parse_chat', return_value=t_claude),
                  patch.object(claude, 'Chat', return_value=t_claude),
                  patch.object(claude, '_download_image',
                               side_effect=lambda _p, att: '' if att.filename == 'a.png' else 'HTTP 503')):
                claude.fetch_conversation(None, 'org', 'c1')
        finally:
            engine._MISSED.reset(tok)
        self.assertEqual(missed, ['image b.png (HTTP 503)'])

        t_ds = Chat(id='d1', title='T', source_url='', provider='deepseek',
                    turns=[Turn('user', 'hi', attachments=[
                        Attachment(filename='1.pdf', kind='document', source_url='https://x/1'),
                        Attachment(filename='2.pdf', kind='document', source_url='https://x/2'),
                    ])])
        with patch.object(deepseek, '_download_attachment',
                          side_effect=lambda _p, att, _t: '' if att.filename == '1.pdf' else 'expired'):
            self.assertEqual(deepseek.materialize_attachments(None, t_ds), 1)

        t_kimi = Turn('model', 'img')
        chat_kimi = Chat(id='k1', title='T', source_url='', provider='kimi', turns=[t_kimi])
        with patch.object(kimi, '_download_image',
                          side_effect=lambda _p, url: (b'img1', '') if '1' in url else (b'img2', '')):
            self.assertEqual(kimi._materialize_images(
                None, chat_kimi, {id(t_kimi): ['https://k/1.png', 'https://k/2.png']}), 2)
        self.assertEqual(t_kimi.images, [b'img1', b'img2'])

        with patch.object(kimi, 'base_url', return_value='https://www.kimi.com'):
            with patch.object(kimi, 'ensure_logged_in', return_value='tok'):
                sess = kimi.SPEC.open(object())
        self.assertEqual(sess.base_url, 'https://www.kimi.com')
        with patch.object(kimi, '_api', return_value={'messages': []}) as api_mock:
            kimi.list_messages(None, 'tok', 'c1', base=sess.base_url)
        self.assertEqual(api_mock.call_args.kwargs['base'], 'https://www.kimi.com')


@unittest.skipUnless(gui.ft is not None, 'Flet GUI extra is not installed')
class TestParallelGuiAndCli(unittest.IsolatedAsyncioTestCase):
    async def test_monotonic_progress_scoped_login_banner_and_throttling(self):
        updates = [0]

        class _Page:
            title = ''
            theme_mode = None
            padding = 0
            window = SimpleNamespace(min_width=0, min_height=0, width=0, height=0,
                                     prevent_close=False, on_event=None, destroy=None)
            def add(self, *_):
                pass
            def update(self):
                updates[0] += 1
            def run_task(self, *_):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database.init(root / 'chats')
            win = gui.ReclaimWindow(_Page(), root, ArchiveController(root))
            win.runs.event(ProgressEvent('run_started', total=2, message='update'))
            win.runs.event(ProgressEvent('provider_started', 'chatgpt', current=1, total=2))
            win.runs.event(ProgressEvent('provider_started', 'codex', current=2, total=2))
            win.runs.event(ProgressEvent('chat_completed', 'codex', 'C1', 1, 2, '1t'))
            p1 = float(win.progress.value or 0)
            self.assertAlmostEqual(p1, 0.25)
            # Out-of-order completion for chatgpt advances smoothly and never regresses.
            win.runs.event(ProgressEvent('chat_completed', 'chatgpt', 'G2', 2, 2, '1t'))
            p2 = float(win.progress.value or 0)
            self.assertGreaterEqual(p2, p1)
            self.assertAlmostEqual(p2, 0.5)

            # Login banner stays visible when unrelated provider finishes.
            win.runs.event(ProgressEvent('login_needed', 'chatgpt', message='Log in to ChatGPT.'))
            self.assertTrue(win.login_banner.visible)
            win.runs.event(ProgressEvent('provider_completed', 'codex', current=2, total=2,
                                         message='exit 0'))
            self.assertTrue(win.login_banner.visible)
            win.runs.event(ProgressEvent('logged_in', 'chatgpt', message='Logged in.'))
            self.assertFalse(win.login_banner.visible)

            # Rapid chat_completed events are throttled below 1:1 page.update() calls.
            updates[0] = 0
            for i in range(1, 21):
                win.runs.event(ProgressEvent('chat_completed', 'chatgpt', f'T{i}', i, 20, '1t'))
            self.assertLess(updates[0], 20)

    def test_terminal_renderer_prefixes_concurrent_multi_provider_output(self):
        out = io.StringIO()
        renderer = render.TerminalRenderer(stream=out, verbose=True, headers=True)
        renderer(ProgressEvent('run_started', total=2, message='cli'))
        with ThreadPoolExecutor(max_workers=2) as pool:
            def emit_seq(prov: str):
                renderer(ProgressEvent('provider_started', prov, current=1, total=2))
                renderer(ProgressEvent('downloading', prov, total=1, message='1 chats'))
                renderer(ProgressEvent('chat_completed', prov, f'{prov}-chat', 1, 1, '2t'))
                renderer(ProgressEvent('downloaded', prov, message='Done: 1 ok, 0 failed'))
            list(pool.map(emit_seq, ('chatgpt', 'codex')))
        text = out.getvalue()
        self.assertIn('[chatgpt] starting...', text)
        self.assertIn('[codex] starting...', text)
        self.assertIn('[chatgpt] [1/1] chatgpt-chat -> 2t', text)
        self.assertIn('[codex] Done: 1 ok, 0 failed', text)
        self.assertNotIn('==========', text)


if __name__ == '__main__':
    unittest.main()
