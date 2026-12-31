"""A file a web provider cannot download is reported, so the engine warns and
the next update tries again (engine.missed). Offline: a fake page answers."""

from __future__ import annotations

import unittest
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from reclaim.core import engine, retry
from reclaim.core.events import ProgressEvent, routed
from reclaim.core.model import Attachment, Chat, Turn
from reclaim.providers import chatgpt, claude, deepseek, googleaistudio, kimi

PNG = b'\x89PNG synthetic'


class _Response:
    def __init__(self, status: int = 200, body: bytes = b'', content_type: str = 'image/png'):
        self.status = status
        self._body = body
        self.headers = {'content-type': content_type}

    def body(self) -> bytes:
        return self._body


class _Page:
    """`page.request.get(url)` answers from `answers` (an exception is raised)."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.request = self

    def get(self, url: str, **_kwargs):
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


def warnings_of[T](work: Callable[[], T]) -> tuple[T, list[str]]:
    events: list[ProgressEvent] = []
    with routed(events.append):
        result = work()
    return result, [e.message for e in events if e.kind == 'warning']


class TestMissedFiles(unittest.TestCase):
    def test_chatgpt_notes_the_file_and_says_why(self):
        node = {'id': 'one', 'message': {
            'author': {'role': 'user'}, 'content': {'content_type': 'text', 'parts': ['See file']},
            'metadata': {'attachments': [{'id': 'file-a', 'name': 'notes.pdf'}]}}}
        conversation = {'mapping': {'one': node}, 'current_node': 'one'}
        gone = (None, {'status': 'error', 'error_code': 'file_not_found'})
        with (patch.object(chatgpt, '_get', return_value=conversation),
              patch.object(chatgpt, '_download_asset', return_value=gone)):
            (chat, _), warned = warnings_of(
                lambda: chatgpt.fetch_conversation(None, 'token', 'synthetic'))
        self.assertIn('[attachment could not be downloaded]', chat.turns[0].text)
        self.assertEqual(warned, [(
            'could not save attachment notes.pdf (file_not_found); '
            'the service reported the file as not found, so the chat was saved without it'
        )])

    def test_chatgpt_download_keeps_the_reason(self):
        meta = {'status': 'success', 'download_url': 'https://files.test/a'}
        page = _Page({'https://files.test/a': _Response(503)})
        with patch.object(chatgpt, '_get', return_value=meta):
            blob, info = chatgpt._download_asset(page, 'token', 'chat-1', 'file-a')
        self.assertIsNone(blob)
        self.assertEqual(info['error'], 'HTTP 503')
        with patch.object(chatgpt, '_get', side_effect=TimeoutError('timed out')):
            self.assertEqual(chatgpt._download_asset(page, 'token', 'chat-1', 'file-a')[1],
                             {'error': 'timed out'})

    def test_chatgpt_asks_for_a_file_as_part_of_its_chat(self):
        # Without the chat's id ChatGPT answers HTTP 403 for a library file, and
        # with it the link has no host.
        node = {'id': 'one', 'message': {
            'author': {'role': 'user'}, 'content': {'content_type': 'text', 'parts': ['See file']},
            'metadata': {'attachments': [{'id': 'file_a', 'name': 'notes.pdf'}]}}}
        conversation = {'mapping': {'one': node}, 'current_node': 'one'}

        def fake_get(_page, _token, url):
            if '/files/download/' not in url:
                return conversation
            if parse_qs(urlsplit(url).query).get('conversation_id') != ['chat-1']:
                raise retry.AuthError('ChatGPT GET: HTTP 403', 403, detail='Forbidden')
            return {'status': 'success', 'file_name': 'notes.pdf', 'mime_type': 'application/pdf',
                    'download_url': '/api/library/files/libfile_a/content?sig=1'}

        page = _Page({'https://chatgpt.com/api/library/files/libfile_a/content?sig=1':
                      _Response(200, b'%PDF synthetic', 'application/pdf')})
        with patch.object(chatgpt, '_get', side_effect=fake_get):
            (chat, _), warned = warnings_of(
                lambda: chatgpt.fetch_conversation(page, 'token', 'chat-1'))
        self.assertEqual(warned, [])
        self.assertEqual([(a.filename, a.data) for a in chat.turns[0].attachments],
                         [('notes.pdf', b'%PDF synthetic')])
        self.assertNotIn('could not be downloaded', chat.turns[0].text)

    def test_claude_keeps_the_image_link(self):
        data = {'chat_messages': [{
            'uuid': 'm1', 'sender': 'human', 'text': 'Look', 'content': [],
            'files': [{'file_name': 'chart.png', 'preview_url': 'https://claude.test/p/1'},
                      {'file_name': 'ok.png', 'preview_url': 'https://claude.test/p/2'}]}],
            'current_leaf_message_uuid': 'm1'}
        page = _Page({'https://claude.test/p/1': _Response(403),
                      'https://claude.test/p/2': _Response(200, PNG)})
        with patch.object(claude, '_get', return_value=data):
            (chat, _), warned = warnings_of(
                lambda: claude.fetch_conversation(page, 'org', 'c1'))
        failed, ok = chat.turns[0].attachments
        self.assertEqual((failed.data, failed.source_url), (None, 'https://claude.test/p/1'))
        self.assertEqual(ok.data, PNG)
        self.assertEqual(warned, ['could not save image chart.png (HTTP 403)'])

    def test_kimi_keeps_a_link_instead_of_dropping_the_image(self):
        turn = Turn('model', 'Here it is')
        chat = Chat(id='k1', title='Kimi', source_url='', turns=[turn], provider='kimi')
        page = _Page({'https://kimi.test/img/plot.png?sig=1': ConnectionError('reset'),
                      'https://kimi.test/img/ok.png': _Response(200, PNG)})
        urls = ['https://kimi.test/img/plot.png?sig=1', 'https://kimi.test/img/ok.png']
        saved, warned = warnings_of(
            lambda: kimi._materialize_images(page, chat, {id(turn): urls}))
        self.assertEqual(saved, 1)
        self.assertEqual(turn.images, [PNG])
        self.assertEqual([(a.filename, a.kind, a.source_url) for a in turn.attachments],
                         [('plot.png', 'image', 'https://kimi.test/img/plot.png?sig=1')])
        self.assertEqual(warned, ['could not save image plot.png (reset)'])

    def test_deepseek_names_an_expired_link(self):
        expired = Attachment('paper.pdf', source_url='https://deepseek.test/f/1')
        missing = Attachment('data.csv', source_url='https://deepseek.test/f/2')
        chat = Chat(id='d1', title='DeepSeek', source_url='', provider='deepseek',
                    turns=[Turn('user', 'Files', attachments=[expired, missing])])
        page = _Page({'https://deepseek.test/f/1': _Response(200, b'<!DOCTYPE html><html>',
                                                             'text/html'),
                      'https://deepseek.test/f/2': _Response(404)})
        saved, warned = warnings_of(lambda: deepseek.materialize_attachments(page, chat))
        self.assertEqual(saved, 0)
        self.assertIsNone(expired.data)
        self.assertEqual(warned, ['could not save attachment paper.pdf (the link has expired)',
                                  'could not save attachment data.csv (HTTP 404)'])

    def test_ai_studio_reports_a_drive_file_it_could_not_download(self):
        drive = googleaistudio.DriveClient(_Page({}))
        with patch.object(drive, '_get', return_value=_Response(404)):
            data, warned = warnings_of(lambda: drive.fetch('1AbCdEf'))
        self.assertIsNone(data)
        self.assertEqual(warned, ['could not save Drive file 1AbCdEf (HTTP 404)'])

    def test_chatgpt_http_403_keeps_server_detail_without_login_refused_text(self):
        err = retry.AuthError(
            'ChatGPT GET: HTTP 403, the login was refused. Log in again and retry. '
            '(Asset access denied)', 403, detail='Asset access denied')
        with patch.object(chatgpt, '_get', side_effect=err):
            blob, info = chatgpt._download_asset(_Page({}), 'token', 'chat-1', 'file-a')
        self.assertIsNone(blob)
        self.assertEqual(info, {'error': 'HTTP 403: Asset access denied', 'error_status': 403})
        self.assertNotIn('login was refused', info['error'].lower())

    def test_chatgpt_http_404_warns_once_and_is_not_retried_next_update(self):
        node = {'id': 'one', 'message': {
            'author': {'role': 'user'}, 'content': {'content_type': 'text', 'parts': ['See file']},
            'metadata': {'attachments': [{'id': 'file-missing', 'name': 'notes.pdf'}]}}}
        conversation = {'title': 'Doc Chat', 'mapping': {'one': node}, 'current_node': 'one'}

        def fake_get(_page, _token, url):
            if '/backend-api/files/download/' in url:
                raise retry.RequestFailed('ChatGPT GET failed: HTTP 404', 404,
                                           detail='File not found')
            return conversation

        events: list[ProgressEvent] = []
        session = SimpleNamespace(page=object(), token='tok', project_names={})
        refs = [engine.ChatRef(id='c1', title='Doc Chat', updated_at='2026-01-01')]
        with (TemporaryDirectory() as tmp,
              patch.object(chatgpt, '_get', side_effect=fake_get),
              patch.object(engine.time, 'sleep'),
              routed(events.append)):
            out_dir = Path(tmp)
            engine.download(chatgpt.SPEC, session, refs, out_dir,
                            skip_unchanged=True, save_raw=False)
            first_warnings = [e.message for e in events if e.kind == 'warning']
            self.assertEqual(len(first_warnings), 1)
            self.assertIn('HTTP 404: File not found', first_warnings[0])
            self.assertIn('not found', first_warnings[0])
            self.assertNotIn('1 of 3', first_warnings[0])
            md_files = list(out_dir.rglob('*.md'))
            self.assertEqual(len(md_files), 1)
            self.assertIn('[attachment could not be downloaded]',
                          md_files[0].read_text(encoding='utf-8'))

            events.clear()
            engine.download(chatgpt.SPEC, session, refs, out_dir,
                            skip_unchanged=True, save_raw=False)
            self.assertEqual([e.kind for e in events], ['chat_started', 'chat_skipped'])

    def test_chatgpt_sandbox_http_404_warns_once_and_is_not_retried_next_update(self):
        node = {'id': 'one', 'message': {
            'id': 'msg-1',
            'author': {'role': 'assistant'},
            'content': {'content_type': 'text',
                        'parts': ['[Download CSV](sandbox:/mnt/data/report.csv)']}}}
        conversation = {'title': 'Report Chat', 'mapping': {'one': node}, 'current_node': 'one'}

        def fake_get(_page, _token, url):
            if '/interpreter/download' in url:
                raise retry.RequestFailed('ChatGPT GET failed: HTTP 404', 404,
                                           detail='File not found')
            return conversation

        events: list[ProgressEvent] = []
        session = SimpleNamespace(page=object(), token='tok', project_names={})
        refs = [engine.ChatRef(id='c2', title='Report Chat', updated_at='2026-01-01')]
        with (TemporaryDirectory() as tmp,
              patch.object(chatgpt, '_get', side_effect=fake_get),
              patch.object(engine.time, 'sleep'),
              routed(events.append)):
            out_dir = Path(tmp)
            engine.download(chatgpt.SPEC, session, refs, out_dir,
                            skip_unchanged=True, save_raw=False)
            first_warnings = [e.message for e in events if e.kind == 'warning']
            self.assertEqual(len(first_warnings), 1)
            self.assertIn('generated file report.csv', first_warnings[0])
            self.assertIn('HTTP 404: File not found', first_warnings[0])
            self.assertNotIn('1 of 3', first_warnings[0])

            events.clear()
            engine.download(chatgpt.SPEC, session, refs, out_dir,
                            skip_unchanged=True, save_raw=False)
            self.assertEqual([e.kind for e in events], ['chat_started', 'chat_skipped'])

    def test_chatgpt_http_403_attachment_warning_during_download_omits_login_refused(self):
        node = {'id': 'one', 'message': {
            'author': {'role': 'user'}, 'content': {'content_type': 'text', 'parts': ['See file']},
            'metadata': {'attachments': [{'id': 'file-denied', 'name': 'notes.pdf'}]}}}
        conversation = {'title': 'Denied Chat', 'mapping': {'one': node}, 'current_node': 'one'}

        def fake_get(_page, _token, url):
            if '/backend-api/files/download/' in url:
                raise retry.AuthError(
                    'ChatGPT GET: HTTP 403, the login was refused. Log in again and retry.',
                    403, detail='Asset access denied')
            return conversation

        events: list[ProgressEvent] = []
        session = SimpleNamespace(page=object(), token='tok', project_names={})
        refs = [engine.ChatRef(id='c3', title='Denied Chat', updated_at='2026-01-01')]
        with (TemporaryDirectory() as tmp,
              patch.object(chatgpt, '_get', side_effect=fake_get),
              patch.object(engine.time, 'sleep'),
              routed(events.append)):
            engine.download(chatgpt.SPEC, session, refs, Path(tmp),
                            skip_unchanged=True, save_raw=False)
            warnings = [e.message for e in events if e.kind == 'warning']
            self.assertEqual(len(warnings), 1)
            self.assertIn('HTTP 403: Asset access denied', warnings[0])
            self.assertNotIn('login was refused', warnings[0].lower())

    def test_chatgpt_ace_pod_expired_warns_once_without_retry(self):
        node = {'id': 'one', 'message': {
            'id': 'msg-1', 'author': {'role': 'assistant'},
            'content': {'content_type': 'text',
                        'parts': ['[Download](sandbox:/mnt/data/out.csv)']}}}
        conversation = {'title': 'Expired Pod', 'mapping': {'one': node}, 'current_node': 'one'}

        def fake_get(_page, _token, url):
            if '/interpreter/download' in url:
                return {'status': 'error', 'error_code': 'ace_pod_expired'}
            return conversation

        events: list[ProgressEvent] = []
        session = SimpleNamespace(page=object(), token='tok', project_names={})
        refs = [engine.ChatRef(id='c4', title='Expired Pod', updated_at='2026-01-01')]
        with (TemporaryDirectory() as tmp,
              patch.object(chatgpt, '_get', side_effect=fake_get),
              patch.object(engine.time, 'sleep'),
              routed(events.append)):
            out_dir = Path(tmp)
            engine.download(chatgpt.SPEC, session, refs, out_dir,
                            skip_unchanged=True, save_raw=False)
            warnings = [e.message for e in events if e.kind == 'warning']
            self.assertEqual(len(warnings), 1)
            self.assertIn('ace_pod_expired', warnings[0])
            self.assertNotIn('1 of 3', warnings[0])
            events.clear()
            engine.download(chatgpt.SPEC, session, refs, out_dir,
                            skip_unchanged=True, save_raw=False)
            self.assertEqual([e.kind for e in events], ['chat_started', 'chat_skipped'])

    def test_chatgpt_sandbox_links_preserve_names_strip_dups_and_ignore_fences(self):
        text = (
            'Here is a chart:\n\n'
            '![plot](sandbox:/mnt/data/plot.png)\n\n'
            '![plot](sandbox:/mnt/data/plot.png)\n\n'
            '[chart.png](sandbox:/mnt/data/chart.png)\n\n'
            '```markdown\n![example](sandbox:/mnt/data/code.png)\n```'
        )
        node = {'id': 'one', 'message': {
            'id': 'msg-2', 'author': {'role': 'assistant'},
            'content': {'content_type': 'text', 'parts': [text]}}}
        conversation = {'title': 'Sandbox Links', 'mapping': {'one': node}, 'current_node': 'one'}
        called_paths: list[str] = []

        def fake_dl(_page, _token, _cid, _mid, path):
            called_paths.append(path)
            return PNG, {'status': 'success', 'mime_type': 'image/png',
                         'file_name': path.rsplit('/', 1)[-1]}

        with (patch.object(chatgpt, '_get', return_value=conversation),
              patch.object(chatgpt, '_download_sandbox', side_effect=fake_dl)):
            chat, _ = chatgpt.fetch_conversation(None, 'tok', 'c5')
        self.assertEqual(called_paths, ['/mnt/data/plot.png', '/mnt/data/chart.png'])
        self.assertEqual(len(chat.turns[0].images), 1)
        self.assertEqual([(a.filename, a.kind) for a in chat.turns[0].attachments],
                         [('chart.png', 'image')])
        self.assertNotIn('sandbox:/mnt/data/plot.png', chat.turns[0].text)
        self.assertIn('![example](sandbox:/mnt/data/code.png)', chat.turns[0].text)

    def test_chatgpt_sandbox_strip_preserves_identical_link_and_spacing_in_fence(self):
        fenced = '```markdown\nline1\n\n\n![chart](sandbox:/mnt/data/a.png)\n```'
        text = f'Before:\n\n![chart](sandbox:/mnt/data/a.png)\n\n{fenced}'
        node = {'id': 'one', 'message': {
            'id': 'msg-3', 'author': {'role': 'assistant'},
            'content': {'content_type': 'text', 'parts': [text]}}}
        conversation = {'title': 'Fence Exact', 'mapping': {'one': node}, 'current_node': 'one'}

        def fake_dl(_page, _token, _cid, _mid, path):
            return PNG, {'status': 'success', 'mime_type': 'image/png',
                         'file_name': path.rsplit('/', 1)[-1]}

        with (patch.object(chatgpt, '_get', return_value=conversation),
              patch.object(chatgpt, '_download_sandbox', side_effect=fake_dl)):
            chat, _ = chatgpt.fetch_conversation(None, 'tok', 'c6')
        self.assertEqual(len(chat.turns[0].images), 1)
        self.assertIn(fenced, chat.turns[0].text)
        self.assertEqual(chat.turns[0].text.count('![chart](sandbox:/mnt/data/a.png)'), 1)
        self.assertTrue(chat.turns[0].text.startswith('Before:\n\n```markdown'))

    def test_claude_resolves_relative_preview_url(self):
        data = {'chat_messages': [{
            'uuid': 'm1', 'sender': 'human', 'text': 'Look', 'content': [],
            'files': [{'file_name': 'rel.png', 'preview_url': '/api/files/rel.png'}]}],
            'current_leaf_message_uuid': 'm1'}
        page = _Page({'https://claude.ai/api/files/rel.png': _Response(200, PNG)})
        with patch.object(claude, '_get', return_value=data):
            chat, _ = claude.fetch_conversation(page, 'org', 'c1')
        self.assertEqual(chat.turns[0].attachments[0].data, PNG)

    def test_sandbox_link_regex_rejects_truncated_link_in_linear_time(self):
        import time

        bad = '[Download](sandbox:/mnt/data/' + 'a' * 5000
        start = time.monotonic()
        matches = chatgpt._SANDBOX_LINK_RE.findall(bad)
        self.assertEqual(matches, [])
        self.assertLess(time.monotonic() - start, 0.5)


if __name__ == '__main__':
    unittest.main()
