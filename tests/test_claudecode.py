"""The Claude Code provider, on synthetic sessions written the way Claude Code writes them."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim.core import engine, filecache, writer
from reclaim.core.events import ProgressEvent
from reclaim.core.manifest import SyncState
from reclaim.core.service import ArchiveController
from reclaim.providers import claudecode

SESSION = '11111111-2222-4333-8444-555555555555'
OTHER = '66666666-7777-4888-8999-000000000000'
PNG = b'\x89PNG\r\n\x1a\nsynthetic'


class Writer:
    """A session file, one record per call; each message continues the last one."""

    def __init__(self, path: Path, cwd: str, sidechain: bool = False):
        self.path, self.cwd, self.sidechain = path, cwd, sidechain
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.last: str | None = None
        self.n = 0

    def raw(self, record: dict) -> None:
        with open(self.path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(record) + '\n')

    def message(self, kind: str, content, parent: str | None = '', **extra) -> str:
        self.n += 1
        uid = f'u{self.n}-{self.path.stem}'
        self.raw({'type': kind, 'uuid': uid,
                  'parentUuid': self.last if parent == '' else parent,
                  'sessionId': self.path.stem, 'cwd': self.cwd, 'isSidechain': self.sidechain,
                  'timestamp': f'2026-11-29T10:00:{self.n:02d}Z',
                  'message': {'role': 'user' if kind == 'user' else 'assistant',
                              'content': content}, **extra})
        self.last = uid
        return uid


def fill(root: Path) -> Path:
    projects = root / 'projects' / '-home-u-Home-Server'
    w = Writer(projects / f'{SESSION}.jsonl', '/home/u/Home Server')
    w.raw({'type': 'file-history-snapshot', 'snapshot': {}})
    w.message('user', 'Caveat: generated while running local commands', isMeta=True)
    first = w.message('user', 'fix the printer\n<system-reminder>context</system-reminder>')
    w.message('assistant', [{'type': 'thinking', 'thinking': 'hmm'},
                            {'type': 'text', 'text': 'Checking.'},
                            {'type': 'tool_use', 'id': 't1', 'name': 'Bash',
                             'input': {'command': 'lpstat -p\nmore'}}])
    w.message('user', [{'type': 'tool_result', 'tool_use_id': 't1', 'is_error': True,
                        'content': 'not found'}])
    w.message('assistant', [{'type': 'tool_use', 'id': 't2', 'name': 'Edit',
                             'input': {'file_path': '/home/u/Home Server/main.py'}},
                            {'type': 'tool_use', 'id': 't3', 'name': 'Agent',
                             'input': {'description': 'Inspect logs', 'prompt': 'Look.'}},
                            {'type': 'tool_use', 'id': 't4', 'name': 'mcp__github__get_pr',
                             'input': {}}])
    w.message('user', [{'type': 'tool_result', 'tool_use_id': 't2', 'content': 'ok'}])
    w.message('user', [{'type': 'tool_result', 'tool_use_id': 't3', 'content': 'logs fine'}],
              toolUseResult={'agentId': 'a1b2', 'status': 'completed'})
    w.message('assistant', [{'type': 'text', 'text': 'Done.'}])
    # The user sent a message while the agent worked, then used a slash command.
    w.raw({'type': 'attachment', 'uuid': 'q1', 'parentUuid': w.last,
           'attachment': {'type': 'queued_command', 'commandMode': 'prompt',
                          'prompt': 'also check the scanner'}})
    w.last = 'q1'
    w.message('user', '<command-name>/compact</command-name><command-args></command-args>')
    w.message('user', '<local-command-stdout>Compacted</local-command-stdout>')
    w.message('user', 'This session is being continued...', isCompactSummary=True)
    # A prompt that was rewound: it stays in the file but not in the session.
    w.message('user', 'wrong prompt', parent=first)
    w.message('assistant', [{'type': 'text', 'text': 'Wrong answer.'}])
    w.last = None
    w.message('user', [{'type': 'text', 'text': 'here is a photo'},
                       {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png',
                                                    'data': base64.b64encode(PNG).decode()}}],
              parent='u11-' + SESSION)  # goes on from before the rewound prompt
    w.message('assistant', [{'type': 'text', 'text': 'Nice printer.'}])
    w.raw({'type': 'ai-title', 'aiTitle': 'Printer Fix', 'sessionId': SESSION})
    sub = Writer(projects / SESSION / 'subagents' / 'agent-a1b2.jsonl', '/home/u/Home Server',
                 sidechain=True)
    sub.message('user', 'Look at the printer logs.', isMeta=True)
    sub.message('assistant', [{'type': 'text', 'text': 'Logs are fine.'}])
    (projects / SESSION / 'subagents' / 'agent-a1b2.meta.json').write_text('{}')
    # A session with only bookkeeping (opened and closed) is not listed.
    Writer(projects / f'{OTHER}.jsonl', '/home/u').raw({'type': 'mode', 'mode': 'x'})
    return projects


class TestClaudeCode(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / 'claude'
        env = patch.dict(os.environ, {claudecode.ENV_DIR: str(self.root),
                                      filecache.ENV_DIR: str(self.home / 'cache')})
        env.start()
        self.addCleanup(env.stop)
        self.projects = fill(self.root)
        self.app = self.home / 'app'
        self.app.mkdir()

    def update(self, *argv: str) -> tuple[int, list[ProgressEvent]]:
        events: list[ProgressEvent] = []
        with patch('reclaim.core.service.browser.launch',
                   side_effect=AssertionError('no browser for Claude Code')):
            summary = ArchiveController(self.app).run(['claudecode'], argv[0] if argv else
                                                      'update', events.append)
        return summary.exit_code, events

    def test_listing_titles_projects_and_subagents(self):
        refs = claudecode.SPEC.listing(claudecode.SPEC.open(None))
        self.assertEqual([(r.id, r.title, r.project) for r in refs], [
            (SESSION, 'Printer Fix', 'Home Server'),
            ('agent-a1b2', 'Inspect logs (subagent)', 'Home Server')])  # newest first

    def test_an_unchanged_session_file_is_not_read_again(self):
        def listing() -> tuple[list[claudecode.Session], int]:
            cache = filecache.FileCache('claudecode-sessions')
            return claudecode.list_sessions(self.root, cache), cache.read

        first, read = listing()
        self.assertEqual(read, 3)  # the session, its subagent, and one without messages
        again, read = listing()
        self.assertEqual((again, read), (first, 0))
        cached = self.home / 'cache' / 'claudecode-sessions.json'
        self.assertNotIn('fix the printer', cached.read_text(encoding='utf-8'))  # no chat text
        if os.name != 'nt':
            self.assertEqual(cached.stat().st_mode & 0o777, 0o600)

        Writer(self.projects / f'{SESSION}.jsonl', '/home/u/Home Server').raw(
            {'type': 'custom-title', 'customTitle': 'Printer fixed', 'sessionId': SESSION})
        changed, read = listing()
        self.assertEqual(read, 1)  # only the file that grew
        self.assertEqual([(s.title, s.parent_title) for s in changed],
                         [('Printer fixed', ''), ('Inspect logs (subagent)', 'Printer fixed')])
        self.assertNotEqual(changed[0].updated_at, first[0].updated_at)

        cached.write_text('{damaged', encoding='utf-8')
        self.assertEqual(listing(), (changed, 3))  # worked out again, and kept again
        self.assertEqual(listing()[1], 0)

    def test_the_session_as_claude_code_shows_it(self):
        self.assertEqual(self.update()[0], 0)
        base = self.app / 'chats' / 'Claude Code' / 'Home Server'
        md = (base / 'Printer Fix' / 'Printer Fix.md').read_text(encoding='utf-8')
        self.assertIn(f'**Source:** Claude Code, session {SESSION}', md)
        self.assertIn('fix the printer', md)
        self.assertNotIn('context', md)  # the system reminder
        self.assertIn('- *Ran `lpstat -p…` (failed)*', md)
        self.assertIn('- *Edited `main.py`*\n- *Started a subagent: Inspect logs*\n'
                      '- *Used github get_pr*', md)
        self.assertIn('also check the scanner', md)
        self.assertIn('/compact', md)
        for hidden in ('Caveat', 'Compacted', 'being continued', 'wrong prompt', 'Wrong answer',
                       'hmm'):
            self.assertNotIn(hidden, md)
        self.assertEqual(md.index('fix the printer') < md.index('Done.') < md.index('Nice printer.'),
                         True)
        self.assertEqual(len(list((base / 'Printer Fix').glob('*.png'))), 1)
        sub = (base / 'Inspect logs subagent' / 'Inspect logs subagent.md').read_text(
            encoding='utf-8')
        self.assertIn('*From the session “Printer Fix”:*\n\nLook at the printer logs.', sub)
        raw = writer.read_raw(base / 'Printer Fix')
        assert raw is not None
        self.assertTrue((base / 'Printer Fix' / 'raw.json.gz').is_file())
        self.assertEqual(raw['session']['cwd'], '/home/u/Home Server')
        self.assertNotIn(base64.b64encode(PNG).decode(), json.dumps(raw))
        # Nothing changed: the next update saves nothing.
        code, events = self.update()
        self.assertEqual(code, 0)
        self.assertFalse([e for e in events if e.kind == 'chat_completed'])

    def test_a_session_claude_code_removed_is_kept_where_it_is(self):
        """Claude Code deletes old sessions itself: that is not the user deleting them."""
        self.assertEqual(self.update()[0], 0)
        (self.projects / f'{SESSION}.jsonl').unlink()
        code, events = self.update('dry-run')
        self.assertEqual(code, 0)
        self.assertFalse([e for e in events if 'would move' in e.message])
        self.assertEqual(self.update()[0], 0)
        base = self.app / 'chats' / 'Claude Code'
        self.assertFalse((base / '_Deleted').exists())
        self.assertTrue((base / 'Home Server' / 'Printer Fix').is_dir())

    def test_records_name_this_computer(self):
        with patch.object(engine, 'this_computer', return_value='laptop'):
            self.assertEqual(self.update()[0], 0)
        records = SyncState(self.app / 'chats' / 'Claude Code', 'claudecode').records()
        self.assertEqual({r.get('computer') for r in records.values()}, {'laptop'})

    def test_a_line_being_written_is_skipped(self):
        with open(self.projects / f'{SESSION}.jsonl', 'a', encoding='utf-8') as fh:
            fh.write('{"type": "user", "mess')
        session = next(s for s in claudecode.list_sessions(self.root) if s.id == SESSION)
        chat, _ = claudecode.read_chat(session)
        self.assertEqual(chat.turns[-1].text, 'Nice printer.')

    def test_only_the_parts_that_are_saved_stay_in_memory(self):
        # Screenshots a tool returned and Claude Code's own copies can make a
        # session's file gigabytes; the chat needs none of them.
        path = self.projects / f'{OTHER}.jsonl'
        bulk = 'A' * 200_000
        w = Writer(path, '/home/u/Home Server')
        w.message('user', [{'type': 'text', 'text': 'look at the page'},
                           {'type': 'image', 'source': {
                               'type': 'base64', 'data': base64.b64encode(PNG).decode()}}])
        w.message('assistant', [{'type': 'tool_use', 'id': 'big', 'name': 'Bash',
                                 'input': {'command': 'shot'}}])
        w.message('user', [{'type': 'tool_result', 'tool_use_id': 'big', 'content': [
            {'type': 'image', 'source': {'type': 'base64', 'data': bulk}},
            {'type': 'text', 'text': 'x' * 5000}]}],
            toolUseResult={'type': 'image', 'file': {'base64': bulk}})
        w.raw({'type': 'api-request-blob', 'body': bulk})
        w.message('assistant', [{'type': 'text', 'text': 'It is fine.'}])

        self.assertLess(len(json.dumps(claudecode.read_records(path))), 10_000)
        session = next(s for s in claudecode.list_sessions(self.root) if s.id == OTHER)
        chat, raw = claudecode.read_chat(session)
        self.assertEqual(chat.turns[0].images, [PNG])
        self.assertEqual(chat.turns[-1].text.splitlines()[-1], 'It is fine.')
        result = raw['records'][2]['message']['content'][0]
        self.assertEqual(result, {'type': 'tool_result', 'tool_use_id': 'big',
                                  'is_error': False, 'text': 'x' * 2000})

    def test_a_subagent_path_gives_the_subagent_not_its_session(self):
        session = claudecode.SPEC.open(None)
        path = self.projects / SESSION / 'subagents' / 'agent-a1b2.jsonl'
        self.assertEqual(claudecode.SPEC.from_url(session, str(path)).id, 'agent-a1b2')
        self.assertEqual(claudecode.SPEC.from_url(session, SESSION).id, SESSION)
        self.assertEqual(claudecode.SPEC.from_url(
            session, str(self.projects / f'{SESSION}.jsonl')).id, SESSION)

    def test_a_session_stopped_after_a_queued_message_keeps_it(self):
        path = self.projects / f'{SESSION}.jsonl'
        records = claudecode.read_records(path)
        last = claudecode.chain(records)[-1]['uuid']
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps({'type': 'attachment', 'uuid': 'q2', 'parentUuid': last,
                                 'attachment': {'type': 'queued_command',
                                                'commandMode': 'prompt',
                                                'prompt': 'and the fax too'}}) + '\n')
            fh.write(json.dumps({'type': 'attachment', 'uuid': 'n1', 'parentUuid': 'q2',
                                 'attachment': {'type': 'queued_command',
                                                'commandMode': 'task-notification',
                                                'prompt': 'a background task finished'}}) + '\n')
        session = next(s for s in claudecode.list_sessions(self.root) if s.id == SESSION)
        chat, _ = claudecode.read_chat(session)
        self.assertEqual(chat.turns[-1].role, 'user')
        self.assertEqual(chat.turns[-1].text, 'and the fax too')

    def test_claude_codes_own_folder_setting_is_followed(self):
        with patch.dict(os.environ, {claudecode.ENV_DIR: '', 'CLAUDE_CONFIG_DIR': '/x/cc'}):
            self.assertEqual(claudecode.data_dir(), Path('/x/cc'))
        with patch.dict(os.environ, {claudecode.ENV_DIR: '', 'CLAUDE_CONFIG_DIR': ''}):
            self.assertEqual(claudecode.data_dir(), Path.home() / '.claude')

    def test_missing_folder_fails_with_advice(self):
        with patch.dict(os.environ, {claudecode.ENV_DIR: str(self.home / 'nowhere')}):
            self.assertFalse(claudecode.SPEC.present())
            with self.assertRaisesRegex(RuntimeError, 'RECLAIM_CLAUDE_CODE_DIR'):
                claudecode.SPEC.open(None)

    def test_thought_only_session_raises_in_read_chat(self):
        path = self.root / 'projects' / 'p1' / 'thought-only.jsonl'
        w = Writer(path, '/home/u/Proj')
        w.message('assistant', [{'type': 'thinking', 'thinking': 'silent'}])
        session = claudecode.Session(id='thought-only', path=path, title='Thoughts',
                                     project='Proj', updated_at='1', cwd='/home/u/Proj')
        with self.assertRaisesRegex(RuntimeError, 'has no messages to save'):
            claudecode.read_chat(session)


class TestUserText(unittest.TestCase):
    def test_wrappers_are_removed_and_commands_kept(self):
        self.assertEqual(claudecode.user_text(
            '<ide_selection>x</ide_selection>hello<system-reminder>y</system-reminder>'), 'hello')
        self.assertEqual(claudecode.user_text(
            '<command-name>/review</command-name><command-args>61</command-args>'), '/review 61')
        self.assertEqual(claudecode.user_text('<pasted_content id="1">log</pasted_content>'), 'log')
        self.assertEqual(claudecode.user_text('<task-notification>done</task-notification>'), '')

    def test_action_lines(self):
        line = claudecode.action_line
        self.assertEqual(line('Read', {'file_path': '/a/b/c.py'}), 'Read `c.py`')
        self.assertEqual(line('Write', {'file_path': 'C:\\x\\y.txt'}), 'Wrote `y.txt`')
        self.assertEqual(line('Grep', {'pattern': 'def x'}), 'Searched for “def x”')
        self.assertEqual(line('Bash', {'command': 'echo `date`'}), 'Ran `` echo `date` ``')
        self.assertEqual(line('TodoWrite', {}), 'Updated the task list')
        self.assertEqual(line('Mystery', {}), 'Used Mystery')


if __name__ == '__main__':
    unittest.main()
