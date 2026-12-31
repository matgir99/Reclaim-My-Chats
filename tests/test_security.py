"""Regression checks for request origin validation."""

import io
import json
import logging
import traceback
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from reclaim.core import events, logs, manifest
from reclaim.providers import googleaistudio


class TestCallLog(unittest.TestCase):
    """A failed request's error lists its headers: they must not be reported."""

    ERROR = ('APIRequestContext.get: Timeout 700ms exceeded.\nCall log:\n'
             '  - \u2192 GET https://service.test/file?sig=SECRET\n'
             '    - user-agent: Test\n    - Authorization: Bearer SECRET\n'
             '\x1b[2m    - cookie: SID=SECRET\x1b[22m\n')

    def test_messages_and_tracebacks_leave_it_out(self):
        seen: list[events.ProgressEvent] = []
        try:
            try:
                raise RuntimeError(self.ERROR)
            except RuntimeError as exc:
                raise ValueError('the chat failed') from exc
        except ValueError:
            events.emit(seen.append, 'error', message=f'a file ({self.ERROR})',
                        detail=traceback.format_exc())
        self.assertNotIn('SECRET', repr(seen))
        self.assertIn('Timeout 700ms exceeded.', seen[0].message)
        self.assertIn('ValueError: the chat failed', seen[0].detail)

    def test_other_text_is_unchanged(self):
        for text in ('', 'HTTP 503', 'A chat\n  - about: lists\n', 'My call log: a list'):
            self.assertEqual(events.without_call_log(text), text)

    def test_run_records_leave_it_out(self):
        with TemporaryDirectory() as tmp:
            results = [{'id': 'a', 'ok': False, 'error': self.ERROR}, {'id': 'b', 'ok': True}]
            manifest.write_manifest(Path(tmp), 'chatgpt', results, 0)
            manifest.write_attempt(Path(tmp), 0, 2, self.ERROR)
            written = [path.read_text(encoding='utf-8') for path in Path(tmp).iterdir()]
        self.assertEqual(len(written), 2)
        self.assertNotIn('SECRET', ''.join(written))
        self.assertIn('Timeout 700ms exceeded.', json.loads(max(written, key=len))['chats'][0]['error'])

    def test_printed_errors_do_not_reach_the_log(self):
        out = io.StringIO()
        log = logging.Logger('synthetic')
        log.addHandler(logging.StreamHandler(out))
        tee = logs._Tee(None, log, logging.INFO)
        tee.write(self.ERROR + '  - title: kept\n')
        self.assertNotIn('SECRET', out.getvalue())
        self.assertIn('Timeout 700ms exceeded.', out.getvalue())
        self.assertIn('title: kept', out.getvalue())


class TestApiKeyCapture(unittest.TestCase):
    def test_only_the_exact_https_rpc_host_is_accepted(self):
        host = 'alkalimakersuite-pa.clients6.google.com'
        for url, accepted in [
            (f'https://{host}/$rpc/example', True),
            (f'https://{host}.example.org/rpc', False),
            (f'https://example.org/{host}', False),
            (f'https://example.org/?next=https://{host}', False),
            (f'https://{host}@example.org/rpc', False),
            (f'http://{host}/rpc', False),
        ]:
            with self.subTest(url=url):
                page = MagicMock()
                callbacks = []
                page.on.side_effect = lambda _, callback, seen=callbacks: seen.append(callback)
                request = SimpleNamespace(url=url, headers={'x-goog-api-key': 'synthetic'})
                page.goto.side_effect = (lambda *a, seen=callbacks, req=request, **kw:
                                         seen[0](req))
                with patch.object(googleaistudio.time, 'sleep'):
                    googleaistudio.init_replay(page)
                captures = [c for c in page.evaluate.call_args_list if len(c.args) == 2]
                self.assertEqual(len(captures), int(accepted))
