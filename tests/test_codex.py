"""The Codex provider, on synthetic threads written the way Codex writes them."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim.core import database, writer
from reclaim.core.events import ProgressEvent
from reclaim.core.service import ArchiveController
from reclaim.providers import codex
from reclaim.core.filecache import ENV_DIR as CACHE_ENV_DIR

A = '01a10000-0000-7000-8000-00000000000a'      # the user's thread, in two files
SEG = '01a10000-0000-7000-8000-0000000000a2'
B = '01a10000-0000-7000-8000-00000000000b'      # archived
C = '01a10000-0000-7000-8000-00000000000c'      # a subagent of A
D = '01a10000-0000-7000-8000-00000000000d'      # not in Codex's database
PNG = b'\x89PNG\r\n\x1a\nsynthetic'


def item(item_type: str, n: int, /, **fields) -> dict:
    return {'type': 'event_msg', 'timestamp': f'2026-11-01T10:00:{n:02d}Z', 'ordinal': n,
            'payload': {'type': 'item_completed',
                        'item': {'type': item_type, 'id': f'i{n}', **fields}}}


def meta(tid: str, cwd: str, source: str | dict = 'vscode') -> dict:
    return {'type': 'session_meta', 'ordinal': 0,
            'payload': {'id': tid, 'cwd': cwd, 'source': source, 'cli_version': '1.0',
                        'originator': 'codex_vscode'}}


def user_message(n: int, text: str, image: bytes = b'') -> dict:
    content: list[dict] = [{'type': 'text', 'text': text, 'text_elements': []}]
    if image:
        content.append({'type': 'image',
                        'image_url': 'data:image/png;base64,' + base64.b64encode(image).decode()})
    return item('UserMessage', n, content=content)


def agent(n: int, text: str, phase='final_answer') -> dict:
    return item('AgentMessage', n, content=[{'type': 'Text', 'text': text}], phase=phase)


def write(path: Path, records: list[dict], compress: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = ''.join(json.dumps(r) + '\n' for r in records).encode()
    path.write_bytes(codex.zstd.compress(data) if compress else data)


def spawn(message: str) -> dict:
    return {'type': 'response_item', 'payload': {
        'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'c1', 'id': 'fc1',
        'arguments': json.dumps({'task_name': 'check_logs', 'message': message})}}


def fill(root: Path, task: str = 'Check the logs.') -> None:
    day = root / 'sessions' / '2026' / '11' / '01'
    diff = '--- a/main.py\n+++ b/main.py\n@@\n-old\n+new\n+more\n'
    write(day / f'rollout-2026-11-01T10-00-00-{A}.jsonl.zst', [
        meta(A, '/home/u/Home Build'),
        user_message(1, 'build the shelf', PNG),
        item('Reasoning', 2, summary_text=[], raw_content=[]),
        agent(3, 'Measuring first.', 'commentary'),
        item('CommandExecution', 4, command=['/bin/bash', '-lc', 'ls -la\nwc -l *'],
             status='failed', exit_code=2, aggregated_output='x' * 5000),
        item('FileChange', 5, status='completed', changes={
            '/home/u/Home Build/plan.md': {'type': 'add', 'content': 'hi'},
            '/home/u/Home Build/main.py': {'type': 'update', 'unified_diff': diff,
                                           'move_path': None},
            '/home/u/Home Build/old.txt': {'type': 'delete', 'content': 'x'},
            '/home/u/Home Build/a.txt': {'type': 'update', 'unified_diff': '',
                                         'move_path': '/home/u/Home Build/b.txt'}}),
        item('McpToolCall', 6, server='github', tool='get_pr', status='completed'),
        item('WebSearch', 7, query='shelf brackets', action={}, results=[]),
        item('ImageView', 8, path='/home/u/Home Build/photo.png'),
        spawn(task),
        item('SubAgentActivity', 9, kind='started', agent_thread_id=C,
             agent_path='/root/check_logs'),
        item('SubAgentActivity', 10, kind='interacted', agent_thread_id=C,
             agent_path='/root/check_logs'),
        agent(11, 'The shelf is planned.'),
    ], compress=True)
    write(day / f'rollout-2026-11-01T11-00-00-{A}_{SEG}.jsonl', [
        meta(A, '/home/u/Home Build'),
        agent(11, 'The shelf is planned.'),   # where the last file ended, again
        user_message(12, 'thanks'),
        agent(13, 'Welcome.'),
    ], compress=False)
    write(root / 'archived_sessions' / f'rollout-2026-10-01T09-00-00-{B}.jsonl.zst', [
        meta(B, '/home/u/Old'), user_message(1, 'old question'), agent(2, 'Old answer.'),
    ], compress=True)
    source = {'subagent': {'thread_spawn': {'parent_thread_id': A, 'depth': 1,
                                            'agent_path': '/root/check_logs',
                                            'agent_nickname': 'Einstein'}}}
    write(day / f'rollout-2026-11-01T10-30-00-{C}.jsonl.zst', [
        meta(C, '/home/u/Home Build', source),
        {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': [
            {'type': 'input_text', 'text': 'copied from the parent'}]}},
        {'type': 'response_item', 'payload': {
            'type': 'agent_message', 'id': 'm1', 'author': '/root',
            'recipient': '/root/check_logs',
            'content': [{'type': 'input_text', 'text': 'Message Type: NEW_TASK\nTask name: '
                         '/root/check_logs\nSender: /root\nPayload:\n'},
                        {'type': 'encrypted_content', 'encrypted_content': 'gAAAAAxyz'}]}},
        agent(1, 'Logs are fine.'),
    ], compress=True)
    write(day / f'rollout-2026-11-01T12-00-00-{D}.jsonl.zst', [
        meta(D, '/home/u/Elsewhere'), user_message(1, 'a question'), agent(2, 'An answer.'),
    ], compress=True)
    (root / 'session_index.jsonl').write_text(json.dumps(
        {'id': D, 'thread_name': 'Indexed name', 'updated_at': 'x'}) + '\n')
    con = sqlite3.connect(root / 'state_5.sqlite')
    con.execute('CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, cwd TEXT, '
                'title TEXT, name TEXT, first_user_message TEXT, archived INTEGER, '
                'source TEXT, updated_at_ms INTEGER)')
    con.executemany('INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', [
        (A, '', '/home/u/Home Build', 'build the shelf', 'Shelf', 'build the shelf', 0,
         'vscode', 300),
        (B, '', '/home/u/Old', '', '', 'old question', 1, 'vscode', 100),
        (C, '', '/home/u/Home Build', '', '', '', 0, json.dumps(source), 200)])
    con.commit()
    con.close()


class TestCodex(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / 'codex'
        env = patch.dict(os.environ, {codex.ENV_DIR: str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        cache_env = patch.dict(os.environ, {CACHE_ENV_DIR: str(self.home / 'cache')})
        cache_env.start()
        self.addCleanup(cache_env.stop)
        fill(self.root)
        self.app = self.home / 'app'
        self.app.mkdir()
        self.base = self.app / 'chats' / 'Codex'

    def update(self, *argv: str) -> tuple[int, list[ProgressEvent]]:
        events: list[ProgressEvent] = []
        with patch('reclaim.core.service.browser.launch',
                   side_effect=AssertionError('no browser for Codex')):
            summary = ArchiveController(self.app).run(['codex'], argv[0] if argv else 'update',
                                                      events.append)
        return summary.exit_code, events

    def md(self, *parts: str) -> str:
        folder = self.base.joinpath(*parts)
        return next(folder.glob('*.md')).read_text(encoding='utf-8')

    def test_listing_names_projects_states_and_subagents(self):
        refs = codex.SPEC.listing(codex.SPEC.open(None))
        self.assertEqual(sorted((r.id, r.title, r.project, r.state) for r in refs), [
            (A, 'Shelf', 'Home Build', 'active'),
            (B, 'old question', 'Old', 'archived'),
            (C, 'Einstein: check logs (subagent)', 'Home Build', 'active'),
            (D, 'Indexed name', 'Elsewhere', 'active')])

    def test_the_thread_as_codex_shows_it(self):
        self.assertEqual(self.update()[0], 0)
        md = self.md('Home Build', 'Shelf')
        self.assertIn(f'**Source:** Codex, thread {A}', md)
        self.assertIn('build the shelf', md)
        self.assertIn('Measuring first.', md)
        self.assertIn('- *Ran `ls -la…` (failed, exit 2)*\n- *Created `plan.md`*\n'
                      '- *Edited `main.py` (+2 −1)*\n- *Deleted `old.txt`*\n'
                      '- *Moved `a.txt` to `b.txt`*\n- *Used github get_pr*\n'
                      '- *Searched the web for “shelf brackets”*\n- *Viewed `photo.png`*\n'
                      '- *Started a subagent: check logs*', md)
        self.assertEqual(md.count('The shelf is planned.'), 1)  # not twice from both files
        self.assertLess(md.index('The shelf is planned.'), md.index('thanks'))
        self.assertIn('Welcome.', md)
        self.assertEqual(len(list((self.base / 'Home Build' / 'Shelf').glob('*.png'))), 1)
        raw = writer.read_raw(self.base / 'Home Build' / 'Shelf')
        assert raw is not None
        self.assertTrue((self.base / 'Home Build' / 'Shelf' / 'raw.json.gz').is_file())
        self.assertEqual(len(raw['thread']['files']), 2)
        ran = next(i for i in raw['items'] if i['type'] == 'CommandExecution')
        self.assertEqual(len(ran['aggregated_output']), 2000)
        self.assertNotIn(base64.b64encode(PNG).decode(), json.dumps(raw))
        # A subagent opens with the task the thread gave it.
        sub = self.md('Home Build', 'Einstein check logs subagent')
        self.assertIn('*From the thread “Shelf”:*\n\nCheck the logs.', sub)
        self.assertNotIn('copied from the parent', sub)
        # The archived thread is saved as archived; nothing changes on the next update.
        self.assertIn('Old answer.', self.md('_Archived', 'Old', 'old question'))
        code, events = self.update()
        self.assertEqual(code, 0)
        self.assertFalse([e for e in events if e.kind == 'chat_completed'])

    def test_an_encrypted_task_is_said_to_be_encrypted(self):
        shutil.rmtree(self.root)
        fill(self.root, task='gAAAAAencrypted')
        self.assertEqual(self.update()[0], 0)
        self.assertIn(f'*From the thread “Shelf”:*\n\n{codex.ENCRYPTED}',
                      self.md('Home Build', 'Einstein check logs subagent'))

    def test_a_thread_archived_later_moves_and_a_missing_one_stays(self):
        self.assertEqual(self.update()[0], 0)
        day = self.root / 'sessions' / '2026' / '11' / '01'
        shutil.move(day / f'rollout-2026-11-01T12-00-00-{D}.jsonl.zst',
                    self.root / 'archived_sessions')
        (day / f'rollout-2026-11-01T10-30-00-{C}.jsonl.zst').unlink()
        self.assertEqual(self.update()[0], 0)
        self.assertTrue((self.base / '_Archived' / 'Elsewhere' / 'Indexed name').is_dir())
        self.assertFalse((self.base / '_Deleted').exists())
        self.assertTrue((self.base / 'Home Build' / 'Einstein check logs subagent').is_dir())

    def test_a_file_still_being_written_is_read_as_far_as_it_goes(self):
        day = self.root / 'sessions' / '2026' / '11' / '01'
        path = day / f'rollout-2026-11-01T12-00-00-{D}.jsonl.zst'
        whole = codex.zstd.compress(b''.join(
            json.dumps(r).encode() + b'\n' for r in
            (meta(D, '/home/u/Elsewhere'), user_message(1, 'a question'), agent(2, 'An answer.'))))
        path.write_bytes(whole + codex.zstd.compress(b'{"type": "event_msg", "pay')[:-3])
        records, complete = codex.read_lines(path)
        self.assertFalse(complete)
        self.assertEqual(len(records), 3)
        code, events = self.update()
        self.assertEqual(code, 0)
        warnings = [e.message for e in events if e.kind == 'warning']
        self.assertTrue(any('still being written' in w for w in warnings))
        self.assertIn('An answer.', self.md('Elsewhere', 'Indexed name'))

    def test_an_archived_thread_asked_for_by_id_is_saved_as_archived(self):
        ref = codex.SPEC.from_url(codex.SPEC.open(None), B)
        self.assertEqual(ref.state, 'archived')
        database.init(self.app / 'chats')
        with contextlib.redirect_stdout(io.StringIO()):  # reclaim codex --url B
            summary = ArchiveController(self.app).run_cli(
                ['codex'], ['--url', B, '-o', str(self.base)], headers=False)
        self.assertEqual(summary.exit_code, 0)
        self.assertIn('Old answer.', self.md('_Archived', 'Old', 'old question'))
        self.assertFalse((self.base / 'Old').exists())

    def test_a_thread_that_changed_and_was_then_archived_is_saved_again(self):
        self.assertEqual(self.update()[0], 0)
        day = self.root / 'sessions' / '2026' / '11' / '01'
        write(day / f'rollout-2026-11-01T12-00-00-{D}.jsonl.zst', [
            meta(D, '/home/u/Elsewhere'), user_message(1, 'a question'), agent(2, 'An answer.'),
            user_message(3, 'one more'), agent(4, 'A later answer.')], compress=True)
        shutil.move(day / f'rollout-2026-11-01T12-00-00-{D}.jsonl.zst',
                    self.root / 'archived_sessions')
        self.assertEqual(self.update()[0], 0)
        self.assertIn('A later answer.', self.md('_Archived', 'Elsewhere', 'Indexed name'))
        self.assertFalse((self.base / 'Elsewhere' / 'Indexed name').exists())
        code, events = self.update()  # and then it is current: nothing to do
        self.assertEqual(code, 0)
        self.assertFalse([e for e in events if e.kind == 'chat_completed'])

    def test_a_repeated_parent_call_does_not_shift_the_subagents_tasks(self):
        day = self.root / 'sessions' / '2026' / '11' / '01'
        spawn_call = spawn('Check the logs.')  # the same call as in the first file
        follow_up = {'type': 'response_item', 'payload': {
            'type': 'function_call', 'name': 'followup_task', 'call_id': 'c2',
            'arguments': json.dumps({'target': '/root/check_logs', 'message': 'Now the disk.'})}}
        write(day / f'rollout-2026-11-01T11-00-00-{A}_{SEG}.jsonl', [
            meta(A, '/home/u/Home Build'), spawn_call,  # repeated where the first file ended
            follow_up, user_message(12, 'thanks')], compress=False)
        task = {'type': 'response_item', 'payload': {
            'type': 'agent_message', 'author': '/root', 'recipient': '/root/check_logs',
            'content': [{'type': 'input_text', 'text': 'Message Type: NEW_TASK\nPayload:\n'}]}}
        write(day / f'rollout-2026-11-01T10-30-00-{C}.jsonl.zst', [
            meta(C, '/home/u/Home Build'), {**task, 'payload': {**task['payload'], 'id': 'm1'}},
            agent(1, 'Logs are fine.'), {**task, 'payload': {**task['payload'], 'id': 'm2'}},
            agent(2, 'Disk is fine.')], compress=True)
        threads = {t.id: t for t in codex.list_threads(self.root)}
        texts = [t.text for t in codex.read_chat(threads[C], threads[A])[0].turns if t.role == 'user']
        self.assertEqual(texts, ['*From the thread “Shelf”:*\n\nCheck the logs.',
                                 '*From the thread “Shelf”:*\n\nNow the disk.'])

    def test_a_parent_thread_is_read_once_for_all_its_subagents(self):
        day = self.root / 'sessions' / '2026' / '11' / '01'
        second = '01a10000-0000-7000-8000-0000000000c2'
        shutil.copy(day / f'rollout-2026-11-01T10-30-00-{C}.jsonl.zst',
                    day / f'rollout-2026-11-01T10-31-00-{second}.jsonl.zst')
        con = sqlite3.connect(self.root / 'state_5.sqlite')
        source = con.execute('SELECT source FROM threads WHERE id = ?', (C,)).fetchone()[0]
        con.execute('INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (second, '', '/home/u/Home Build', '', '', '', 0, source, 150))
        con.commit()
        con.close()
        with patch.object(codex, 'told', wraps=codex.told) as reads:
            self.assertEqual(self.update()[0], 0)
        self.assertEqual(reads.call_count, 1)

    def test_without_codexs_database_names_come_from_the_threads(self):
        (self.root / 'state_5.sqlite').unlink()
        titles = {t.id: t.title for t in codex.list_threads(self.root)}
        self.assertEqual(titles[D], 'Indexed name')
        self.assertEqual(titles[B], '')  # named from its first message when saved
        chat, _, _ = codex.read_chat(next(t for t in codex.list_threads(self.root) if t.id == B))
        self.assertEqual(chat.title, 'old question')

    def test_an_empty_folder_is_nothing_to_save(self):
        shutil.rmtree(self.root / 'sessions')
        shutil.rmtree(self.root / 'archived_sessions')
        (self.root / 'sessions').mkdir()
        code, events = self.update()
        self.assertEqual(code, 0)
        self.assertIn('No threads on this computer.', [e.message for e in events])

    def test_codexs_own_folder_setting_is_followed(self):
        with patch.dict(os.environ, {codex.ENV_DIR: '', 'CODEX_HOME': '/x/codex'}):
            self.assertEqual(codex.data_dir(), Path('/x/codex'))
        with patch.dict(os.environ, {codex.ENV_DIR: '', 'CODEX_HOME': ''}):
            self.assertEqual(codex.data_dir(), Path.home() / '.codex')

    def test_a_thread_with_only_bookkeeping_is_skipped_until_messages_arrive(self):
        empty_id = '01a10000-0000-7000-8000-00000000000e'
        day = self.root / 'sessions' / '2026' / '11' / '02'
        rollout = day / f'rollout-2026-11-02T09-00-00-{empty_id}.jsonl.zst'
        guardian_source = {'subagent': {'other': 'guardian'}}
        write(rollout, [
            meta(empty_id, '/home/u/Home Build', guardian_source),
            {'type': 'response_item', 'payload': {'type': 'compaction'}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied'}},
        ], compress=True)
        con = sqlite3.connect(self.root / 'state_5.sqlite')
        con.execute('INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (empty_id, '', '/home/u/Home Build', 'Guardian review', 'Guardian review',
                     '', 0, json.dumps(guardian_source), 400))
        con.commit()
        con.close()

        session = codex.SPEC.open(None)
        refs = codex.SPEC.listing(session)
        self.assertNotIn(empty_id, [r.id for r in refs])
        code, events = self.update()
        self.assertEqual(code, 0)
        self.assertFalse([e for e in events if e.kind == 'error'])
        with self.assertRaisesRegex(RuntimeError, 'has no messages to save'):
            codex.SPEC.from_url(session, empty_id)

        # Once messages arrive, FileCache invalidates and the thread is saved.
        write(rollout, [
            meta(empty_id, '/home/u/Home Build', guardian_source),
            user_message(1, 'review diff'),
            agent(2, 'Looks safe.'),
        ], compress=True)
        code, events = self.update()
        self.assertEqual(code, 0)
        self.assertIn(empty_id, [r.id for r in codex.SPEC.listing(codex.SPEC.open(None))])
        self.assertIn('Looks safe.', self.md('Home Build', 'Guardian review'))

    def test_a_thought_only_thread_is_skipped_and_rejected_by_read_chat(self):
        thought_id = '01a10000-0000-7000-8000-00000000000f'
        day = self.root / 'sessions' / '2026' / '11' / '03'
        rollout = day / f'rollout-2026-11-03T09-00-00-{thought_id}.jsonl.zst'
        write(rollout, [
            meta(thought_id, '/home/u/Home Build'),
            item('Reasoning', 1, summary_text=[], raw_content=[]),
        ], compress=True)
        refs = codex.SPEC.listing(codex.SPEC.open(None))
        self.assertNotIn(thought_id, [r.id for r in refs])
        thread = codex.Thread(id=thought_id, files=[rollout], title='Thoughts',
                              project='Home Build', updated_at='1')
        with self.assertRaisesRegex(RuntimeError, 'has no messages to save'):
            codex.read_chat(thread)

    def test_unreadable_rollout_is_isolated_during_listing(self):
        real_has_turns = codex._has_turns

        def flaky(files, agent_path):
            if any(B in f.name for f in files):
                raise PermissionError('denied')
            return real_has_turns(files, agent_path)

        cache = codex.FileCache('test-codex-unreadable', version=2)
        with patch.object(cache, 'save'), patch.object(codex, '_has_turns', side_effect=flaky):
            ids = {t.id for t in codex.list_threads(self.root, cache=cache)}
        self.assertIn(B, ids)
        self.assertIn(A, ids)
        self.assertFalse(any(B in k for k in cache._new))

    def test_incomplete_or_malformed_rollout_is_not_filtered_as_empty(self):
        bad_json_id = '01a10000-0000-7000-8000-000000000010'
        trunc_zst_id = '01a10000-0000-7000-8000-000000000011'
        empty_ok_id = '01a10000-0000-7000-8000-000000000012'
        day = self.root / 'sessions' / '2026' / '11' / '04'
        day.mkdir(parents=True, exist_ok=True)
        bad_json = day / f'rollout-2026-11-04T09-00-00-{bad_json_id}.jsonl'
        bad_json.write_text('{not valid json\n', encoding='utf-8')
        trunc_zst = day / f'rollout-2026-11-04T09-01-00-{trunc_zst_id}.jsonl.zst'
        trunc_zst.write_bytes(b'\x28\xb5\x2f\xfd\x00')  # truncated zstd frame
        empty_ok = day / f'rollout-2026-11-04T09-02-00-{empty_ok_id}.jsonl'
        write(empty_ok, [meta(empty_ok_id, '/home/u/Home Build')], compress=False)

        cache = codex.FileCache('test-codex-incomplete', version=3)
        with patch.object(cache, 'save'):
            ids = {t.id for t in codex.list_threads(self.root, cache=cache)}
        self.assertIn(bad_json_id, ids)
        self.assertIn(trunc_zst_id, ids)
        self.assertNotIn(empty_ok_id, ids)


if __name__ == '__main__':
    unittest.main()
