"""Offline tests for the CLI redesign: arg parsing, writer overwrite,
SyncState migration, dry-run planning, and `reclaim status` aggregation.

No browser required. Run: ./run_tests.sh
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reclaim.core import config, status
from reclaim.core.manifest import (SyncState, plan_fetch, report_dry_run)
from reclaim.core.model import Attachment, Chat, Turn
from reclaim.core.writer import sanitize_filename, slugify, write_chat
from reclaim.providers import (chatgpt, deepseek, googleaistudio, kimi)

ALL_PROVIDERS = [googleaistudio, deepseek, kimi, chatgpt]


class TestProviderArgparse(unittest.TestCase):
    def test_new_flags_parsed(self):
        for mod in ALL_PROVIDERS:
            ap = mod.SPEC.build_parser()
            args = ap.parse_args([
                'Some Title', '--rebuild', '--list', '--log',
                '--dry-run', '--skip', '3', '--limit', '5', '--no-raw',
                '-o', '/tmp/out'])
            self.assertEqual(args.title, 'Some Title', mod.__name__)
            self.assertTrue(args.rebuild, mod.__name__)
            self.assertTrue(args.list, mod.__name__)
            self.assertTrue(args.log, mod.__name__)
            self.assertTrue(args.dry_run, mod.__name__)
            self.assertTrue(args.no_raw, mod.__name__)
            self.assertEqual(args.skip, 3, mod.__name__)
            self.assertEqual(args.limit, 5, mod.__name__)
            self.assertEqual(args.output_dir, '/tmp/out', mod.__name__)

    def test_defaults(self):
        for mod in ALL_PROVIDERS:
            args = mod.SPEC.build_parser().parse_args([])
            self.assertIsNone(args.title, mod.__name__)
            self.assertEqual(args.skip, 0, mod.__name__)
            self.assertEqual(args.limit, 0, mod.__name__)
            self.assertFalse(args.rebuild, mod.__name__)
            self.assertFalse(args.list, mod.__name__)
            self.assertFalse(args.log, mod.__name__)
            self.assertFalse(args.dry_run, mod.__name__)

    def test_removed_flags_rejected(self):
        for mod in ALL_PROVIDERS:
            ap = mod.SPEC.build_parser()
            for flag in ('--resume', '--only', '--start', '--keep-raw',
                         '--retrieve', '--update', '--match',
                         '--incremental', '--fresh'):
                with self.assertRaises(SystemExit, msg=f'{mod.__name__} {flag}'):
                    ap.parse_args([flag])

    def test_title_url_conflict_exits_2(self):
        for mod in ALL_PROVIDERS:
            with self.assertRaises(SystemExit) as cm:
                mod.SPEC.main(['--url', 'https://example.com/chat/abc123', 'title'])
            self.assertEqual(cm.exception.code, 2, mod.__name__)

    def test_output_dir_defaults(self):
        for mod, expected in ((googleaistudio, 'Google AI Studio'),
                              (deepseek, 'Deepseek Chat'),
                              (kimi, 'Kimi Chat'),
                              (chatgpt, 'ChatGPT')):
            args = mod.SPEC.build_parser().parse_args([])
            self.assertTrue(args.output_dir.endswith(expected), mod.__name__)
            # every provider writes under the single archive root (chats/),
            # which is a symlink to the cloud folder in the owner's setup
            root = config.archive_root()
            self.assertTrue(
                Path(args.output_dir).is_relative_to(root), mod.__name__)


class TestWriterOverwrite(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_same_id_overwrites_no_underscore(self):
        write_chat(Chat(id='x1', title='Foo', source_url='https://x',
                        turns=[Turn('user', 'first version')], provider='test'),
                   self.tmp)
        # re-fetch of the same chat: retitled but slugify collision ("Foo!" -> "Foo")
        write_chat(Chat(id='x1', title='Foo!', source_url='https://x',
                                turns=[Turn('user', 'second version'),
                                       Turn('model', 'hidden-reasoning', thought=True),
                                       Turn('model', 'answer',
                                            images=[b'\x89PNGfake'])],
                                provider='test'),
                           self.tmp)
        d = self.tmp / 'Foo'
        self.assertEqual(sorted(p.name for p in d.glob('*.md')), ['Foo.md'])
        md = (d / 'Foo.md').read_text()
        self.assertIn('second version', md)
        self.assertNotIn('first version', md)
        self.assertNotIn('hidden-reasoning', md)
        self.assertTrue((d / 'image_1.png').exists())       # media additive
        payload = json.loads((d / 'chat.json').read_text())  # canonical overwritten
        self.assertEqual(payload['id'], 'x1')
        self.assertEqual(payload['title'], 'Foo!')

    def test_same_id_removes_stale_slug_md(self):
        # previous run left a Foo_1.md behind (old dedup bug); same id now
        d = self.tmp / 'Foo'
        d.mkdir(parents=True)
        (d / 'Foo.md').write_text('old')
        (d / 'Foo_1.md').write_text('# Foo\n\n**Source:** https://x\n\nstale copy of this chat')
        (d / 'chat.json').write_text(json.dumps({'id': 'x1', 'title': 'Foo'}))
        write_chat(Chat(id='x1', title='Foo', source_url='https://x',
                        turns=[Turn('user', 'fresh')], provider='test'),
                   self.tmp)
        self.assertEqual(sorted(p.name for p in d.glob('*.md')), ['Foo.md'])
        self.assertIn('fresh', (d / 'Foo.md').read_text())

    def test_different_chats_with_one_title_get_separate_folders(self):
        # Older versions put both chats in one folder (Foo.md and Foo_1.md),
        # and the second chat's chat.json replaced the first one's.
        for cid, text in (('x1', 'one'), ('x2', 'two'), ('x1', 'one again')):
            write_chat(Chat(id=cid, title='Foo', source_url=f'https://x/{cid}',
                            turns=[Turn('user', text)], provider='test'), self.tmp)
        first, second = self.tmp / 'Foo', self.tmp / 'Foo (2)'
        self.assertEqual(json.loads((first / 'chat.json').read_text())['id'], 'x1')
        self.assertEqual(json.loads((second / 'chat.json').read_text())['id'], 'x2')
        self.assertEqual(sorted(p.name for p in first.glob('*.md')), ['Foo.md'])
        self.assertIn('one again', (first / 'Foo.md').read_text())
        self.assertEqual(sorted(p.name for p in second.glob('*.md')), ['Foo (2).md'])

    def _folder_without_chat_json(self, files: dict[str, bytes]) -> dict[str, bytes]:
        folder = self.tmp / 'Foo'
        folder.mkdir()
        for name, data in files.items():
            (folder / name).write_bytes(data)
        return files

    def _write_foo(self, cid: str = 'x1') -> None:
        write_chat(Chat(id=cid, title='Foo', source_url=f'https://x/{cid}',
                        turns=[Turn('user', 'new chat', images=[b'\x89PNG new'])],
                        provider='test'), self.tmp)

    def _assert_untouched(self, files: dict[str, bytes]) -> None:
        folder = self.tmp / 'Foo'
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, files)
        self.assertEqual(json.loads((self.tmp / 'Foo (2)' / 'chat.json').read_text())['id'], 'x1')

    def test_a_folder_without_chat_json_holding_another_chat_is_left_alone(self):
        # Its chat.json was lost or damaged: nothing proves the folder is this chat's.
        files = self._folder_without_chat_json({
            'Foo.md': b'# Foo\n\n**Source:** https://x/other\n\nanother chat',
            'image_1.png': b'\x89PNG other',
        })
        self._write_foo()
        self._assert_untouched(files)

    def test_a_folder_of_the_owners_own_files_is_left_alone(self):
        files = self._folder_without_chat_json({'Foo.md': b'my notes', 'notes.txt': b'more'})
        self._write_foo()
        self._assert_untouched(files)

    def test_an_interrupted_first_save_of_the_same_chat_is_finished_in_place(self):
        # chat.json is written last: the Markdown, with this chat's Source line, is there.
        self._folder_without_chat_json({
            'Foo.md': b'# Foo\n\n**Source:** https://x/x1\n\npartial',
            'image_1.png': b'\x89PNG new',
        })
        self._write_foo()
        self.assertFalse((self.tmp / 'Foo (2)').exists())
        self.assertEqual(json.loads((self.tmp / 'Foo' / 'chat.json').read_text())['id'], 'x1')
        self.assertIn('new chat', (self.tmp / 'Foo' / 'Foo.md').read_text())

    def test_a_folder_holding_only_other_chats_folders_is_used(self):
        # A project named like the chat was saved first: its chats are subfolders.
        write_chat(Chat(id='x2', title='Bar', project='Foo', source_url='https://x/x2',
                        turns=[Turn('user', 'in the project')], provider='test'), self.tmp)
        self._write_foo()
        self.assertFalse((self.tmp / 'Foo (2)').exists())
        self.assertEqual(json.loads((self.tmp / 'Foo' / 'chat.json').read_text())['id'], 'x1')
        self.assertEqual(json.loads((self.tmp / 'Foo' / 'Bar' / 'chat.json').read_text())['id'], 'x2')

    def test_a_file_with_the_folder_name_takes_the_name(self):
        (self.tmp / 'Foo').write_bytes(b'the owner made this file')
        self._write_foo()
        self.assertEqual((self.tmp / 'Foo').read_bytes(), b'the owner made this file')
        self.assertEqual(json.loads((self.tmp / 'Foo (2)' / 'chat.json').read_text())['id'], 'x1')

    def test_a_project_path_that_is_a_file_stops_the_save_instead_of_looping(self):
        # Another name cannot help when the parent is not a folder: report it.
        (self.tmp / 'Work').write_bytes(b'a file where the project folder goes')
        with self.assertRaises(NotADirectoryError):
            write_chat(Chat(id='x1', title='Foo', project='Work', source_url='https://x/x1',
                            turns=[Turn('user', 'q')], provider='test'), self.tmp)

    def test_an_empty_folder_is_used(self):
        self._folder_without_chat_json({})
        self._write_foo()
        self.assertFalse((self.tmp / 'Foo (2)').exists())
        self.assertEqual(json.loads((self.tmp / 'Foo' / 'chat.json').read_text())['id'], 'x1')

    def test_uploaded_markdown_and_reserved_names_are_kept(self):
        chat = Chat(id='x1', title='Plan', source_url='https://x/1', provider='test', turns=[
            Turn('user', 'files', attachments=[
                Attachment('PLAN.md', data=b'# uploaded plan'),
                Attachment('chat.json', data=b'{"uploaded": true}'),
                Attachment('Plan.md', data=b'# same name as the chat'),
                Attachment('notes.txt.', data=b'trailing dot'),
                Attachment('CON.txt', data=b'reserved on Windows')])])
        write_chat(chat, self.tmp)
        d = self.tmp / 'Plan'
        names = sorted(p.name for p in d.iterdir())
        self.assertEqual(names, ['PLAN_1.md', 'Plan.md', 'Plan_2.md', '_CON.txt', 'chat.json',
                                 'chat_1.json', 'notes.txt'])
        self.assertEqual(json.loads((d / 'chat.json').read_text())['id'], 'x1')
        # A re-download whose attachment fails must not delete the saved copy.
        # Two failed re-downloads in a row: the saved copies stay.
        chat.turns[0].attachments = [Attachment('PLAN.md', data=None, source_url='https://x/f')]
        write_chat(chat, self.tmp)
        write_chat(chat, self.tmp)
        self.assertEqual((d / 'PLAN_1.md').read_bytes(), b'# uploaded plan')
        self.assertEqual((d / 'Plan_2.md').read_bytes(), b'# same name as the chat')
        self.assertTrue((d / 'notes.txt').exists())

    def test_failed_download_keeps_its_name_so_a_namesake_cannot_overwrite_it(self):
        chat = Chat(id='x1', title='Notes', source_url='https://x/1', provider='test', turns=[
            Turn('user', 'two uploads', attachments=[Attachment('notes.txt', data=b'first'),
                                                     Attachment('notes.txt', data=b'second')])])
        d = write_chat(chat, self.tmp)['dir']
        self.assertEqual(((d / 'notes.txt').read_bytes(), (d / 'notes_1.txt').read_bytes()),
                         (b'first', b'second'))
        chat.turns[0].attachments[0] = Attachment('notes.txt', data=None, source_url='https://x/f')
        write_chat(chat, self.tmp)
        self.assertEqual((d / 'notes.txt').read_bytes(), b'first')
        self.assertEqual((d / 'notes_1.txt').read_bytes(), b'second')

    def test_names_valid_on_every_system(self):
        self.assertEqual(slugify('CON'), 'CON_')
        self.assertEqual(slugify('_Archived'), '_Archived_')
        self.assertEqual(slugify('Plan v2. '), 'Plan v2')
        self.assertEqual(sanitize_filename('report.pdf. '), 'report.pdf')
        self.assertEqual(sanitize_filename('aux.log'), '_aux.log')

    def test_chat_json_records_provider_timestamp_and_format(self):
        stats = write_chat(Chat(id='x1', title='Foo', source_url='https://x/1', provider='test',
                                turns=[Turn('user', 'hi')]), self.tmp, updated_at='2026-11-09T10:00:00Z')
        payload = json.loads((stats['dir'] / 'chat.json').read_text())
        self.assertEqual(payload['format'], 1)
        self.assertEqual(payload['provider_updated_at'], '2026-11-09T10:00:00Z')
        self.assertEqual(payload['state'], 'active')
        self.assertEqual(payload['markdown'], 'Foo.md')
        self.assertRegex(payload['saved_at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')


class TestMovedChats(unittest.TestCase):
    """A renamed chat or project gets a new folder; the old one is retired."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.out = self.tmp / 'ChatGPT'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def save(self, sync, title, project=None, text='answer', images=()):
        chat = Chat(id='x1', title=title, source_url='https://x', provider='test',
                    turns=[Turn('user', text), Turn('model', 'reply', images=list(images))],
                    project=project)
        stats = write_chat(chat, self.out)
        sync.mark('x1', 1, str(stats['md']))
        return stats['dir']

    def test_moved_into_project_and_renamed(self):
        sync = SyncState(self.out, 'chatgpt')
        old = self.save(sync, 'Old title', text='first', images=[b'\x89PNG one'])
        (old / 'notes.pdf').write_bytes(b'%PDF only in old folder')
        new = self.save(sync, 'New title', project='Research', text='second',
                        images=[b'\x89PNG one'])
        self.assertFalse(old.exists())
        self.assertEqual(new, self.out / 'Research' / 'New title')
        self.assertEqual(sorted(p.name for p in new.iterdir()),
                         ['New title.md', 'chat.json', 'image_1.png', 'notes.pdf'])
        self.assertEqual(sync.known('x1'), {'updated_at': 1,
                                            'md': 'Research/New title/New title.md',
                                            'state': 'active'})
        # Renaming the project removes the emptied project folder as well.
        newest = self.save(sync, 'New title', project='Research 2026')
        self.assertFalse((self.out / 'Research').exists())
        self.assertTrue((newest / 'notes.pdf').exists())

    def test_conflicting_media_or_another_chat_keeps_old_folder(self):
        sync = SyncState(self.out, 'chatgpt')
        old = self.save(sync, 'Old title', images=[b'\x89PNG one'])
        self.save(sync, 'New title', images=[b'\x89PNG different'])
        self.assertTrue((old / 'image_1.png').exists())
        self.assertFalse((old / 'Old title.md').exists())

        sync = SyncState(self.out, 'chatgpt')
        shared = self.save(sync, 'Shared')
        (shared / 'Shared_1.md').write_text('another chat with the same title')
        self.save(sync, 'Moved')
        self.assertTrue((shared / 'Shared.md').exists())

    def test_absolute_record_from_moved_archive_is_rebased(self):
        sync = SyncState(self.out, 'chatgpt')
        old = self.save(sync, 'Old title')
        sync._state['x1']['md'] = '/elsewhere/before/move/ChatGPT/Old title/Old title.md'
        self.save(sync, 'New title')
        self.assertFalse(old.exists())

    def test_record_relative_to_an_old_working_directory_is_rebased(self):
        # Before November 2026 a relative -o stored paths such as
        # chats/ChatGPT/Old title/Old title.md, relative to the working directory.
        sync = SyncState(self.out, 'chatgpt')
        old = self.save(sync, 'Old title')
        sync._state['x1']['md'] = 'chats/ChatGPT/Old title/Old title.md'
        self.save(sync, 'New title')
        self.assertFalse(old.exists())

    def test_project_named_like_the_provider_folder(self):
        # A ChatGPT project called "ChatGPT" saves to ChatGPT/ChatGPT/<chat>.
        sync = SyncState(self.out, 'chatgpt')
        old = self.save(sync, 'Old title', project='ChatGPT')
        self.assertEqual(sync.known('x1'), {'updated_at': 1, 'md': 'ChatGPT/Old title/Old title.md',
                                            'state': 'active'})
        self.save(sync, 'New title', project='ChatGPT')
        self.assertFalse(old.exists())
        sync._state['x1']['md'] = '/old/place/ChatGPT/ChatGPT/New title/New title.md'
        newest = self.save(sync, 'Newest title', project='ChatGPT')
        self.assertEqual(sorted(p.name for p in (self.out / 'ChatGPT').iterdir()), ['Newest title'])
        self.assertTrue(newest.exists())

    def test_record_outside_archive_is_never_touched(self):
        outside = self.tmp / 'outside'
        outside.mkdir()
        (outside / 'chat.json').write_text(json.dumps({'id': 'x1'}))
        (outside / 'keep.md').write_text('not part of the archive')
        sync = SyncState(self.out, 'chatgpt')
        sync._state['x1'] = {'updated_at': 1, 'md': str(outside / 'keep.md')}
        self.save(sync, 'Title')
        self.assertTrue((outside / 'keep.md').exists())


class TestSyncState(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_legacy_migration(self):
        legacy = self.tmp / '.last_sync_aistudio.json'
        legacy.write_text(json.dumps(
            {'chat1': {'updated_at': '1784827950', 'md': 'x'}}))
        s = SyncState(self.tmp, 'googleaistudio')
        self.assertFalse(legacy.exists())
        self.assertTrue((self.tmp / '.last_sync_googleaistudio.json').exists())
        self.assertEqual(s.known('chat1'),
                         {'updated_at': '1784827950', 'md': 'x'})

    def test_migrate_false_does_not_rename(self):
        legacy = self.tmp / '.last_sync_aistudio.json'
        legacy.write_text('{}')
        SyncState(self.tmp, 'googleaistudio', migrate=False)
        self.assertTrue(legacy.exists())

    def test_no_legacy_no_crash(self):
        s = SyncState(self.tmp, 'deepseek')
        self.assertIsNone(s.known('anything'))
        self.assertFalse((self.tmp / '.last_sync_deepseek.json').exists())

    def test_archive_root_override(self):
        # default: <root>/chats
        self.assertEqual(config.archive_root(self.tmp), self.tmp / 'chats')
        # relative path -> resolved against the root
        (self.tmp / '.reclaim.json').write_text(
            json.dumps({'archive': 'custom'}), encoding='utf-8')
        self.assertEqual(config.archive_root(self.tmp), self.tmp / 'custom')
        # "." or "" -> the root itself (pre-chats layout)
        (self.tmp / '.reclaim.json').write_text(
            json.dumps({'archive': '.'}), encoding='utf-8')
        self.assertEqual(config.archive_root(self.tmp), self.tmp)
        (self.tmp / '.reclaim.json').write_text(
            json.dumps({'archive': ''}), encoding='utf-8')
        self.assertEqual(config.archive_root(self.tmp), self.tmp)
        # absolute path -> used as-is (any symlink target works)
        abs_archive = Path(self.tmp.anchor) / 'abs' / 'archive'
        (self.tmp / '.reclaim.json').write_text(
            json.dumps({'archive': str(abs_archive)}), encoding='utf-8')
        self.assertEqual(config.archive_root(self.tmp), abs_archive)
        # a value that is not a path stops instead of silently using the default
        (self.tmp / '.reclaim.json').write_text(
            json.dumps({'archive': 42}), encoding='utf-8')
        with self.assertRaisesRegex(config.SettingsError, '"archive"'):
            config.archive_root(self.tmp)

    def test_classify_and_is_unchanged(self):
        s = SyncState(self.tmp, 'kimi')
        self.assertFalse(s.is_unchanged('a', None))     # unknown -> fetch
        s.mark('a', 100, 'md')
        self.assertEqual(s.classify('a', None), 'unchanged')  # presence-based
        self.assertEqual(s.classify('a', 100), 'unchanged')
        self.assertEqual(s.classify('a', 101), 'changed')
        self.assertEqual(s.classify('b', None), 'new')
        s.save()
        s2 = SyncState(self.tmp, 'kimi')
        self.assertTrue(s2.is_unchanged('a', None))
        self.assertFalse(s2.is_unchanged('a', 101))


class TestDryRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.chats = [
            {'id': 'a', 'title': 'Alpha', 'updated_at': 1},
            {'id': 'b', 'title': 'Beta', 'updated_at': 2},
            {'id': 'c', 'title': 'Gamma', 'updated_at': 3},
            {'id': 'd', 'title': 'Delta', 'updated_at': 4},
        ]
        self.updated_map = {c['id']: c['updated_at'] for c in self.chats}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_update_mode_counts(self):
        s = SyncState(self.tmp, 'kimi', migrate=False)
        s.mark('a', 1, 'md')   # unchanged
        s.mark('b', 1, 'md')   # changed
        plan = plan_fetch(self.chats, self.updated_map, s, skip_unchanged=True)
        self.assertEqual(plan['fetch'], 3)
        self.assertEqual(plan['skip'], 1)
        self.assertEqual(plan['new'], 2)
        self.assertEqual(plan['changed'], 1)
        self.assertEqual(plan['unchanged'], 1)
        self.assertEqual(plan['titles'], ['Beta', 'Gamma', 'Delta'])

    def test_fresh_mode_fetches_all(self):
        s = SyncState(self.tmp, 'kimi', migrate=False)
        s.mark('a', 1, 'md')
        s.mark('b', 1, 'md')
        s.mark('c', 3, 'md')
        plan = plan_fetch(self.chats, self.updated_map, s, skip_unchanged=False)
        self.assertEqual(plan['fetch'], 4)
        self.assertEqual(plan['skip'], 0)
        self.assertEqual(plan['titles'],
                         ['Alpha', 'Beta', 'Gamma', 'Delta'])

    def test_report_dry_run_default_counts_and_titles(self):
        s = SyncState(self.tmp, 'kimi', migrate=False)
        s.mark('a', 1, 'md')   # unchanged
        s.mark('b', 1, 'md')   # changed
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = report_dry_run(self.chats, self.updated_map, s,
                                 skip_unchanged=True)
        self.assertEqual(code, 0)
        out = buf.getvalue()
        # default = essential info: counts line + affected titles only
        self.assertNotIn('-> fetch', out)
        self.assertNotIn('-> skip', out)
        self.assertIn('would fetch: 3 (2 new, 1 changed) · '
                      'would skip: 1 unchanged', out)
        self.assertIn('  - Beta', out)
        self.assertIn('  - Gamma', out)
        self.assertIn('  - Delta', out)
        # nothing written to disk
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_report_dry_run_default_nothing_to_fetch(self):
        s = SyncState(self.tmp, 'kimi', migrate=False)
        for c in self.chats:
            s.mark(c['id'], c['updated_at'], 'md')
        buf = io.StringIO()
        with redirect_stdout(buf):
            report_dry_run(self.chats, self.updated_map, s,
                          skip_unchanged=True)
        self.assertIn('would fetch: 0 (0 new, 0 changed) · '
                      'would skip: 4 unchanged', buf.getvalue())
        self.assertIn('(nothing to fetch)', buf.getvalue())

    def test_report_dry_run_fresh(self):
        s = SyncState(self.tmp, 'kimi', migrate=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            report_dry_run(self.chats, self.updated_map, s,
                          skip_unchanged=False)
        out = buf.getvalue()
        self.assertIn('would fetch: 4 (fresh) · would skip: 0', out)
        self.assertIn('  - Alpha', out)

    def test_report_dry_run_log_full_lines(self):
        s = SyncState(self.tmp, 'kimi', migrate=False)
        s.mark('a', 1, 'md')   # unchanged
        s.mark('b', 1, 'md')   # changed
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = report_dry_run(self.chats, self.updated_map, s,
                                 skip_unchanged=True, log=True)
        self.assertEqual(code, 0)
        out = buf.getvalue()
        # --log = full per-chat lines, then the counts line
        self.assertIn('[1/4] Alpha -> skip (unchanged)', out)
        self.assertIn('[2/4] Beta -> fetch (changed)', out)
        self.assertIn('[3/4] Gamma -> fetch (new)', out)
        self.assertIn('[4/4] Delta -> fetch (new)', out)
        self.assertIn('would fetch: 3 (2 new, 1 changed) · '
                      'would skip: 1 unchanged', out)
        self.assertNotIn('  - Beta', out)   # titles list replaced by lines
        self.assertEqual(list(self.tmp.iterdir()), [])


class TestStatus(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _ga_dir(self):
        ga = self.root / 'Google AI Studio'
        ga.mkdir(parents=True)
        (ga / '.reclaim_manifest.json').write_text(json.dumps({
            'provider': 'googleaistudio',
            'started': '2026-08-04 20:03:01',
            'duration_s': 42.3,
            'totals': {'chats': 3, 'ok': 3, 'failed': 0,
                       'images': 5, 'docs': 1, 'chars': 12345},
        }))
        (ga / 'Chat One').mkdir()
        (ga / 'Chat One' / 'chat.json').write_text('{}')
        (ga / 'Chat Two').mkdir()
        (ga / 'Chat Two' / 'chat.json').write_text('{}')
        return ga

    def test_scan_aggregation(self):
        ga = self._ga_dir()
        (ga / '.last_sync_googleaistudio.json').write_text(
            json.dumps({'a': {}, 'b': {}, 'c': {}}))
        infos = status.scan(self.root)
        ga_info = next(i for i in infos if i.provider == 'googleaistudio')
        self.assertTrue(ga_info.present)
        self.assertEqual(ga_info.chat_folders, 2)
        self.assertEqual(ga_info.synced_chats, 3)
        self.assertEqual(ga_info.last_run['ok'], 3)
        self.assertEqual(ga_info.last_run['failed'], 0)
        self.assertEqual(ga_info.last_run['chars'], 12345)
        self.assertEqual(ga_info.last_sync, '2026-08-04 20:03:01')
        self.assertEqual(ga_info.duration_s, 42.3)
        ds = next(i for i in infos if i.provider == 'deepseek')
        self.assertFalse(ds.present)
        self.assertIn('no chats saved yet', status.format_status(ds))
        self.assertIn('chats in database: 2', status.format_status(ga_info))

    def test_chat_saved_in_two_folders_counts_once(self):
        ga = self._ga_dir()
        for name in ('Old title', 'New title'):
            (ga / name).mkdir()
            (ga / name / 'chat.json').write_text(json.dumps({'id': 'same-chat'}))
        info = next(i for i in status.scan(self.root) if i.provider == 'googleaistudio')
        self.assertEqual((info.chats, info.chat_folders), (3, 4))
        self.assertIn('older copies: 1 extra folder of chats saved elsewhere',
                      status.format_status(info))

    def test_failures_reported(self):
        ga = self._ga_dir()
        payload = json.loads((ga / '.reclaim_manifest.json').read_text())
        payload['totals']['ok'], payload['totals']['failed'] = 2, 1
        (ga / '.reclaim_manifest.json').write_text(json.dumps(payload))
        infos = status.scan(self.root)
        ga_info = next(i for i in infos if i.provider == 'googleaistudio')
        self.assertEqual(ga_info.last_run['failed'], 1)
        self.assertIn('2 ok, 1 failed', status.format_status(ga_info))

    def test_legacy_sync_name_fallback(self):
        ga = self._ga_dir()   # no .last_sync_googleaistudio.json yet
        (ga / '.last_sync_aistudio.json').write_text(
            json.dumps({'a': {}, 'b': {}, 'c': {}, 'd': {}}))
        infos = status.scan(self.root)
        ga_info = next(i for i in infos if i.provider == 'googleaistudio')
        self.assertEqual(ga_info.synced_chats, 4)
        # the fallback read must NOT rename (status is read-only)
        self.assertTrue((ga / '.last_sync_aistudio.json').exists())

    def test_archive_totals_from_chat_json(self):
        """Archive totals come from chat.json files, not the last-run manifest
        (an idle update run zeroes the manifest totals; the archive itself
        is the source of truth)."""
        ga = self._ga_dir()
        (ga / 'Chat One' / 'chat.json').write_text(json.dumps({
            'id': 'a', 'turns': [
                {'role': 'user', 'text': 'hello', 'images': [],
                 'attachments': []},
                {'role': 'assistant', 'text': 'world!',
                 'images': ['1.png', '2.png'],
                 'attachments': [
                     {'filename': 'f.pdf', 'kind': 'file', 'saved': True},
                     {'filename': 'p.png', 'kind': 'image', 'saved': True},
                     {'filename': 'q.png', 'kind': 'image', 'saved': False},
                 ]},
            ]}))
        (ga / 'Chat Two' / 'chat.json').write_text(json.dumps({
            'id': 'b', 'turns': [
                {'role': 'user', 'text': 'abc', 'images': ['x.png'],
                 'attachments': []},
            ]}))
        infos = status.scan(self.root)
        ga_info = next(i for i in infos if i.provider == 'googleaistudio')
        self.assertEqual(ga_info.archive_chars, len('hello') + len('world!') + 3)
        # 2+1 turn images + 1 saved image-kind attachment (unsaved ignored)
        self.assertEqual(ga_info.archive_images, 4)
        self.assertEqual(ga_info.archive_docs, 1)
        out = status.format_status(ga_info)
        self.assertIn('database totals: 4 images · 1 doc · 14 chars', out)
        # last-run manifest line still present alongside database totals
        self.assertIn('last run: 3 ok, 0 failed', out)


class TestConfig(unittest.TestCase):
    """core/config.py — .reclaim.json provider selection (offline)."""

    ALL: ClassVar[list[str]] = ['googleaistudio', 'deepseek', 'kimi', 'chatgpt']

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _write(self, text):
        (self.root / '.reclaim.json').write_text(text)

    def test_no_config_runs_everything(self):
        from reclaim.core import config
        chosen, skipped, unknown = config.selected_providers(self.root, self.ALL)
        self.assertEqual(chosen, self.ALL)
        self.assertEqual(skipped, [])
        self.assertEqual(unknown, [])

    def test_subset(self):
        from reclaim.core import config
        self._write('{"providers": ["chatgpt", "kimi"]}')
        chosen, skipped, unknown = config.selected_providers(self.root, self.ALL)
        self.assertEqual(chosen, ['kimi', 'chatgpt'])   # config order irrelevant;
        # `available` order wins
        self.assertEqual(skipped, ['googleaistudio', 'deepseek'])
        self.assertEqual(unknown, [])

    def test_unknown_name_reported(self):
        from reclaim.core import config
        self._write('{"providers": ["chatgpt", "gemini"]}')
        chosen, _skipped, unknown = config.selected_providers(self.root, self.ALL)
        self.assertEqual(chosen, ['chatgpt'])
        self.assertEqual(unknown, ['gemini'])

    def test_offered_providers_are_remembered_and_checked(self):
        config.save(self.root, providers=['chatgpt'], archive=None)
        here = {'chatgpt', 'claudecode', 'codex'}
        self.assertEqual(config.not_offered(self.root, ['chatgpt', 'kimi', 'claudecode', 'codex'],
                                            lambda p: p in here), ['claudecode', 'codex'])
        config.record_offer(self.root, ['claudecode'], enable=True)
        config.record_offer(self.root, ['codex'], enable=False)
        data = config.load(self.root)
        self.assertEqual(data['providers'], ['chatgpt', 'claudecode'])
        self.assertEqual(data['offered_providers'], ['claudecode', 'codex'])
        self.assertEqual(config.not_offered(self.root, ['chatgpt', 'claudecode', 'codex'],
                                            lambda p: True), [])
        (self.root / config.CONFIG_NAME).write_text('{"offered_providers": "codex"}')
        with self.assertRaisesRegex(config.SettingsError, 'offered_providers'):
            config.load(self.root)

    def test_invalid_json_stops_instead_of_running_everything(self):
        # Falling back to defaults would silently enable every provider and
        # use the default database instead of the configured one.
        from reclaim.core import config
        self._write('{not json')
        with self.assertRaisesRegex(config.SettingsError, 'not valid JSON .*line 1'):
            config.selected_providers(self.root, self.ALL)
        with self.assertRaises(config.SettingsError):
            config.archive_root(self.root)
        backup = config.reset(self.root)
        assert backup is not None
        self.assertEqual(backup.read_text(), '{not json')
        chosen, _, _ = config.selected_providers(self.root, self.ALL)
        self.assertEqual(chosen, self.ALL)

    def test_invalid_values_and_newer_settings_stop(self):
        from reclaim.core import config
        for text, reason in (('{"providers": "chatgpt"}', 'providers'),
                             ('{"profile": 7}', 'profile'),
                             ('{"chrome_path": 7}', 'chrome_path'),
                             ('{"kimi_region": "mars"}', 'kimi_region'),
                             ('{"login_timeout": 5}', 'login_timeout'),
                             ('{"retire_older_copies": "yes"}', 'retire_older_copies'),
                             ('["chatgpt"]', 'JSON object'),
                             ('{"version": 99}', 'newer version')):
            self._write(text)
            with self.assertRaisesRegex(config.SettingsError, reason):
                config.load(self.root)

    def test_replacing_older_copies_is_on_by_default_and_stored_only_when_off(self):
        from reclaim.core import config
        saved = self.root / '.reclaim.json'
        self.assertTrue(config.retire_older_copies(self.root))
        config.save(self.root, providers=['chatgpt'], archive=None, retire_older_copies=False)
        self.assertFalse(config.retire_older_copies(self.root))
        self.assertIs(json.loads(saved.read_text())['retire_older_copies'], False)
        # Saving other settings keeps the choice; turning it back on removes the key.
        config.save(self.root, providers=['chatgpt'], archive=None, kimi_region='mainland')
        self.assertFalse(config.retire_older_copies(self.root))
        config.save(self.root, providers=['chatgpt'], archive=None, retire_older_copies=True)
        self.assertTrue(config.retire_older_copies(self.root))
        self.assertNotIn('retire_older_copies', json.loads(saved.read_text()))

    def test_empty_list_runs_everything(self):
        from reclaim.core import config
        self._write('{"providers": []}')
        chosen, _, _ = config.selected_providers(self.root, self.ALL)
        self.assertEqual(chosen, self.ALL)

    def test_v1_migration_and_runtime_settings_with_env_overrides(self):
        from reclaim.core import browser, config
        from reclaim.providers import kimi
        self._write(json.dumps({
            'version': 1,
            'providers': ['kimi'],
            'kimi_url': 'https://www.kimi.com',
        }))
        loaded = config.load(self.root)
        self.assertEqual(loaded['version'], config.SETTINGS_VERSION)
        self.assertEqual(loaded['kimi_region'], 'mainland')
        self.assertNotIn('kimi_url', loaded)

        config.save(self.root, providers=['kimi'], archive=None,
                    kimi_region='mainland', chrome_path='/opt/chrome/chrome',
                    login_timeout=180)
        with patch.dict(os.environ, {'RECLAIM_HOME': str(self.root)}, clear=False):
            os.environ.pop('RECLAIM_KIMI_URL', None)
            os.environ.pop('RECLAIM_CHROME_PATH', None)
            os.environ.pop('RECLAIM_LOGIN_TIMEOUT', None)
            self.assertEqual(config.kimi_base_url(self.root), 'https://www.kimi.com')
            self.assertEqual(kimi.base_url(), 'https://www.kimi.com')
            self.assertEqual(browser.find_chrome(self.root), '/opt/chrome/chrome')
            self.assertEqual(browser.login_timeout(self.root), 180)
            with patch.dict(os.environ, {
                'RECLAIM_KIMI_URL': 'https://custom.kimi.example/',
                'RECLAIM_CHROME_PATH': '/env/chromium',
                'RECLAIM_LOGIN_TIMEOUT': '450',
            }):
                self.assertEqual(config.kimi_base_url(self.root), 'https://custom.kimi.example')
                self.assertEqual(kimi.base_url(), 'https://custom.kimi.example')
                self.assertEqual(browser.find_chrome(self.root), '/env/chromium')
                self.assertEqual(browser.login_timeout(self.root), 450)


class TestReleasesAndChecks(unittest.TestCase):
    def test_version_parsing_and_update_notice(self):
        from reclaim.core import releases
        self.assertEqual(releases.parse_version('v3.3.4'), (3, 3, 4))
        self.assertIsNone(releases.parse_version('dev'))
        self.assertTrue(releases.is_newer('v3.4.0', '3.3.4'))
        self.assertFalse(releases.is_newer('v3.3.4', '3.3.4'))
        info = releases.check_for_update(
            current='3.3.4',
            fetcher=lambda _url: {'tag_name': 'v3.4.0',
                                  'html_url': 'https://github.com/matgir99/Reclaim-My-Chats/releases/tag/v3.4.0'})
        assert info is not None
        self.assertEqual(info.version, '3.4.0')
        self.assertIsNone(releases.check_for_update(current='dev', fetcher=lambda _u: {}))
        self.assertIsNone(releases.check_for_update(
            current='3.3.4',
            fetcher=lambda _url: (_ for _ in ()).throw(OSError('offline'))))

    def test_status_reports_last_checked_separately_from_last_sync(self):
        from reclaim.core import manifest, status
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / 'chats'
            db.mkdir()
            manifest.record_check(root, 'chatgpt', started=1700000000.0)
            infos = status.scan(db, checks_root=root)
            chatgpt = next(i for i in infos if i.provider == 'chatgpt')
            self.assertIsNone(chatgpt.last_sync)
            self.assertIsNotNone(chatgpt.last_checked)
            self.assertIn('last checked:', status.format_status(chatgpt))


class TestDispatch(unittest.TestCase):
    """reclaim/__main__.py arg routing — offline, no browser."""

    def test_ai_studio_titles_accept_utf8_with_or_without_bom(self):
        import reclaim.__main__ as cli

        title = 'Møte ≈ 東京'
        prompt = {'chunkedPrompt': {'chunks': [{'role': 'user', 'text': 'Synthetic prompt'}]}}
        for encoding in ('utf-8', 'utf-8-sig'):
            with self.subTest(encoding=encoding), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                prompts = root / 'prompts'
                prompts.mkdir()
                (prompts / 'example.json').write_text(json.dumps(prompt), encoding='utf-8')
                titles = root / 'titles.json'
                titles.write_text(json.dumps({'example': title}, ensure_ascii=False),
                                  encoding=encoding)
                with (patch.dict(os.environ, {'RECLAIM_HOME': str(root)}),
                      redirect_stdout(io.StringIO())):
                    result = cli.main(['parse', 'googleaistudio', '--from-folder', str(prompts),
                                       '--titles', str(titles)])

                self.assertEqual(result, 0)
                saved, = (root / 'chats' / 'Google AI Studio').glob('*/chat.json')
                self.assertEqual(json.loads(saved.read_text(encoding='utf-8'))['title'], title)

    def test_help_and_empty(self):
        import reclaim.__main__ as cli
        self.assertEqual(cli.main([]), 0)
        self.assertEqual(cli.main(['--help']), 0)

    def test_all_help_short_circuits(self):
        import reclaim.__main__ as cli
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(['all', '--help'])
        self.assertEqual(code, 0)
        self.assertIn('reclaim all [options]', buf.getvalue())

    def test_unknown_command_returns_1(self):
        import reclaim.__main__ as cli
        self.assertEqual(cli.main(['bogus']), 1)

    def test_status_routing_passes_flags_through(self):
        import reclaim.__main__ as cli
        root = Path(tempfile.mkdtemp())
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli.main(['status', '-o', str(root)])
            self.assertEqual(code, 0)
            self.assertIn('no chats saved yet', buf.getvalue())
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_provider_flags_not_misrouted(self):
        # argv[1] after a provider is the provider's own arg, not a target:
        # `reclaim googleaistudio --url X` must not treat --url as target.
        import reclaim.__main__ as cli
        self.assertIn('googleaistudio', cli.PROVIDERS)
        self.assertEqual(
            cli.ALL_PROVIDERS,
            ['googleaistudio', 'deepseek', 'kimi', 'chatgpt',
             'claude', 'googlegemini', 'antigravity', 'claudecode', 'codex'])

    def test_configure_stdio_forces_utf8_on_wrapped_streams(self):
        import reclaim.__main__ as cli
        raw = io.BytesIO()
        wrapped = io.TextIOWrapper(raw, encoding='cp1252')
        with patch.object(sys, 'stdout', wrapped), patch.object(sys, 'stderr', io.StringIO()):
            cli._configure_stdio()
            wrapped.write('status — ok')
            wrapped.flush()
            self.assertEqual(wrapped.encoding, 'utf-8')
        self.assertEqual(raw.getvalue(), 'status — ok'.encode())
        wrapped.detach()


if __name__ == '__main__':
    unittest.main()
