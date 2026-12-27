"""raw.json saved compressed (raw.json.gz) with the compress_raw setting, and
`reclaim tidy --compress-raw` for the ones saved before. Offline."""

from __future__ import annotations

import contextlib
import gzip
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim import __main__ as cli
from reclaim.core import config, database, engine, lifecycle, tidy, writer
from reclaim.core.manifest import SyncState
from reclaim.core.model import Attachment, Chat, Turn

RESPONSE = {'id': 'c1', 'messages': [{'text': 'An answer worth keeping. ' * 200}]}


def chat(cid: str, title: str, text: str = 'an answer') -> Chat:
    return Chat(id=cid, title=title, source_url=f'https://chat.test/{cid}', provider='chatgpt',
                turns=[Turn('user', 'a question'), Turn('model', text)])


class _Provider(engine.Provider):
    name = 'chatgpt'
    folder = 'ChatGPT'
    pace = 0.0

    def open(self, page):
        return None

    def listing(self, session):
        return [engine.ChatRef(id='c1', title='Saved', updated_at='1')]

    def fetch(self, session, ref):
        return engine.Fetched(chat('c1', 'Saved'), raw=RESPONSE)


class TestCompressRaw(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / 'chats'
        database.init(self.db)
        self.out = self.db / 'ChatGPT'

    def test_one_form_is_kept_and_both_read_the_same(self):
        folder = self.root / 'chat'
        folder.mkdir()
        writer.write_raw(folder, RESPONSE)
        self.assertEqual(writer.read_raw(folder), RESPONSE)
        writer.write_raw(folder, RESPONSE, compress=True)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['raw.json.gz'])
        self.assertEqual(writer.read_raw(folder), RESPONSE)
        self.assertEqual(json.loads(gzip.decompress((folder / 'raw.json.gz').read_bytes())),
                         RESPONSE)  # any gzip tool opens it
        writer.write_raw(folder, RESPONSE)  # the setting turned off again
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['raw.json'])
        self.assertIsNone(writer.read_raw(self.root))

    def test_with_both_files_the_newer_one_is_read(self):
        folder = self.root / 'chat'
        folder.mkdir()
        writer.write_raw(folder, {'version': 'old'}, compress=True)
        (folder / 'raw.json').write_text('{"version": "new"}')  # an older app saved it again
        # Seconds apart: Windows keeps file times to 100 ns only.
        os.utime(folder / 'raw.json.gz', (1, 1))
        self.assertEqual(writer.read_raw(folder), {'version': 'new'})
        os.utime(folder / 'raw.json', (1, 1))
        os.utime(folder / 'raw.json.gz', (2, 2))
        self.assertEqual(writer.read_raw(folder), {'version': 'old'})

    def test_only_files_still_plain_are_counted(self):
        saved = [writer.write_chat(chat(f'c{i}', f'Chat {i}'), self.out, updated_at='1')
                 for i in range(2)]
        for stats in saved:
            writer.write_raw(stats['dir'], RESPONSE)
        listed = tidy.plain_raw_files(self.db)
        writer.write_raw(saved[0]['dir'], RESPONSE, compress=True)  # an update since the listing
        count, _ = tidy.compress_raw_files(self.db, listed)
        self.assertEqual(count, 1)

    def test_an_update_saves_it_compressed_by_default_and_plain_when_disabled(self):
        args = engine.parse_args(_Provider(), ['-o', str(self.out)])
        with config.use_root(self.root), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine.run_session(_Provider(), None, args), 0)
        folder = self.out / 'Saved'
        self.assertFalse((folder / 'raw.json').exists())
        self.assertTrue((folder / 'raw.json.gz').is_file())
        self.assertEqual(writer.read_raw(folder), RESPONSE)
        self.assertLess((folder / 'raw.json.gz').stat().st_size,
                        len(json.dumps(RESPONSE)) // 5)

        config.save(self.root, providers=['chatgpt'], archive=None, compress_raw=False)
        args2 = engine.parse_args(_Provider(), ['--rebuild', '-o', str(self.out)])
        with config.use_root(self.root), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine.run_session(_Provider(), None, args2), 0)
        self.assertTrue((folder / 'raw.json').is_file())
        self.assertFalse((folder / 'raw.json.gz').exists())

    def test_the_setting_is_on_by_default_and_must_be_true_or_false(self):
        self.assertTrue(config.compress_raw(self.root))
        config.save(self.root, providers=['chatgpt'], archive=None, compress_raw=False)
        self.assertFalse(config.compress_raw(self.root))
        self.assertIs(json.loads((self.root / '.reclaim.json').read_text())['compress_raw'], False)
        config.save(self.root, providers=['chatgpt'], archive=None, compress_raw=True)
        self.assertTrue(config.compress_raw(self.root))
        self.assertNotIn('compress_raw', json.loads((self.root / '.reclaim.json').read_text()))
        (self.root / '.reclaim.json').write_text('{"compress_raw": "yes"}')
        with self.assertRaisesRegex(config.SettingsError, 'compress_raw'):
            config.load(self.root)

    def test_tidy_compresses_the_ones_saved_before_without_changing_them(self):
        saved = [writer.write_chat(chat(f'c{i}', f'Chat {i}'), self.out, updated_at='1')
                 for i in range(3)]
        for stats in saved:
            writer.write_raw(stats['dir'], RESPONSE)
        stray = self.out / 'notes' / 'raw.json'  # not a chat's folder: left alone
        stray.parent.mkdir()
        stray.write_text('{}')
        self.assertEqual(len(tidy.plain_raw_files(self.db)), 3)

        out = io.StringIO()
        with (patch.dict(os.environ, {'RECLAIM_HOME': str(self.root)}),
              contextlib.redirect_stdout(out)):
            self.assertEqual(cli.main(['tidy', '--compress-raw']), 0)  # a preview
            self.assertEqual(len(tidy.plain_raw_files(self.db)), 3)
            self.assertEqual(cli.main(['tidy', '--compress-raw', '--apply']), 0)
            self.assertEqual(cli.main(['tidy', '--compress-raw']), 0)
        text = out.getvalue()
        self.assertIn('3 raw.json files take', text)
        self.assertIn('Compressed 3 raw.json files', text)
        self.assertIn('compressed already', text)
        for stats in saved:
            self.assertEqual(writer.read_raw(stats['dir']), RESPONSE)
            self.assertFalse((stats['dir'] / 'raw.json').exists())
        self.assertTrue(stray.exists())

    def test_a_compressed_copy_that_differs_keeps_the_original(self):
        folder = writer.write_chat(chat('c1', 'Kept'), self.out, updated_at='1')['dir']
        writer.write_raw(folder, RESPONSE)
        with (patch.object(writer.gzip, 'decompress', return_value=b'{}'),
              self.assertRaisesRegex(OSError, 'raw.json was kept')):
            writer.compress_raw(folder)
        self.assertTrue((folder / 'raw.json').exists())

    def test_duplicates_and_moves_know_the_compressed_file(self):
        old = writer.write_chat(chat('u1', 'Old', 'kept in the response'), self.out,
                                updated_at='1')
        new = writer.write_chat(chat('u1', 'New', 'the newer answer'), self.out, updated_at='2')
        writer.write_raw(new['dir'], {'text': 'kept in the response'}, compress=True)
        os.utime(old['dir'] / 'chat.json', (1, 1))
        sync = SyncState(self.out, 'chatgpt')
        sync.mark('u1', '2', str(new['md']), title='New')
        copies = tidy.find_duplicates(self.db)
        self.assertEqual([c.has_unique_turns for c in copies], [False])  # found in raw.json.gz

        moved = lifecycle.move_chat_folder(self.out, sync, 'u1', 'archived', reason='test')
        assert moved is not None
        self.assertTrue((moved / 'raw.json.gz').exists())  # moved with its chat

    def test_a_renamed_chat_leaves_no_folder_behind(self):
        old = writer.write_chat(chat('r1', 'First name'), self.out, updated_at='1')
        writer.write_raw(old['dir'], RESPONSE, compress=True)
        new = writer.write_chat(chat('r1', 'Second name'), self.out, updated_at='2')
        self.assertTrue(writer.retire_previous(self.out, 'r1', old['md'], new['md']))
        self.assertFalse(old['dir'].exists())  # raw.json.gz is the chat's own file


UPLOAD = gzip.compress(b'{"the user": "uploaded this file"}')


def with_upload(cid: str, title: str, data: bytes | None = UPLOAD) -> Chat:
    """A chat whose user uploaded a file named raw.json.gz."""
    return Chat(id=cid, title=title, source_url=f'https://chat.test/{cid}', provider='chatgpt',
                turns=[Turn('user', 'look at this', attachments=[Attachment(
                    'raw.json.gz', data=data, source_url='https://chat.test/file')]),
                       Turn('model', 'an answer')])


class TestAnAttachmentNamedLikeTheResponse(unittest.TestCase):
    """Versions before compression saved an upload named raw.json.gz under that
    name; it is the chat's file, never taken for its response."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'chats'
        database.init(self.db)
        self.out = self.db / 'ChatGPT'
        # Saved the way an earlier version did: raw.json.gz was not reserved.
        with patch.object(writer, '_GENERATED', (writer.CHAT_JSON, writer.RAW_JSON)):
            self.old = writer.write_chat(with_upload('a1', 'Upload'), self.out, updated_at='1')
        writer.write_raw(self.old['dir'], RESPONSE)
        self.folder = self.old['dir']
        self.upload = self.folder / 'raw.json.gz'

    def test_it_was_saved_under_its_own_name(self):
        self.assertEqual(self.upload.read_bytes(), UPLOAD)
        self.assertEqual(writer.read_raw(self.folder), RESPONSE)

    def test_saving_the_chat_again_keeps_it_and_the_response_plain(self):
        for compress in (False, True):
            with self.subTest(compress=compress):
                stats = writer.write_chat(with_upload('a1', 'Upload'), self.out, updated_at='2')
                writer.write_raw(stats['dir'], RESPONSE, compress=compress)
                self.assertEqual(self.upload.read_bytes(), UPLOAD)
                self.assertNotIn('raw.json_1.gz', os.listdir(self.folder))
                self.assertEqual(writer.read_raw(self.folder), RESPONSE)

    def test_a_failed_download_keeps_the_earlier_copy(self):
        stats = writer.write_chat(with_upload('a1', 'Upload', data=None), self.out,
                                  updated_at='2')
        writer.write_raw(stats['dir'], RESPONSE)
        self.assertEqual(self.upload.read_bytes(), UPLOAD)

    def test_tidy_does_not_compress_over_it(self):
        self.assertIsNone(writer.compress_raw(self.folder))
        self.assertEqual(tidy.plain_raw_files(self.db), [])
        self.assertEqual(self.upload.read_bytes(), UPLOAD)
        self.assertTrue((self.folder / 'raw.json').exists())

    def test_a_renamed_chat_keeps_its_old_folder(self):
        new = writer.write_chat(with_upload('a1', 'Renamed'), self.out, updated_at='2')
        self.assertFalse(writer.retire_previous(self.out, 'a1', self.old['md'], new['md']))
        self.assertEqual(self.upload.read_bytes(), UPLOAD)

    def test_a_chat_whose_upload_failed_moves_to_a_taken_name(self):
        stats = writer.write_chat(with_upload('m1', 'Moved', data=None), self.out,
                                  updated_at='1')
        writer.write_raw(stats['dir'], RESPONSE, compress=True)
        self.assertTrue((stats['dir'] / 'raw.json').exists())  # kept plain: the name is taken
        sync = SyncState(self.out, 'chatgpt')
        sync.mark('m1', '1', str(stats['md']), title='Moved')
        taken = self.out / '_Archived' / stats['dir'].name
        writer.write_chat(chat('other', 'Moved'), self.out, updated_at='1', state='archived')
        self.assertTrue(taken.is_dir())
        moved = lifecycle.move_chat_folder(self.out, sync, 'm1', 'archived', reason='test')
        assert moved is not None
        self.assertNotEqual(moved, taken)
        self.assertEqual(writer.read_raw(moved), RESPONSE)

    def test_a_new_chat_names_such_an_upload_differently(self):
        stats = writer.write_chat(with_upload('n1', 'New'), self.out, updated_at='1')
        writer.write_raw(stats['dir'], RESPONSE, compress=True)
        self.assertEqual((stats['dir'] / 'raw.json_1.gz').read_bytes(), UPLOAD)
        self.assertEqual(writer.read_raw(stats['dir']), RESPONSE)


class TestADamagedCompressedResponse(unittest.TestCase):
    def test_it_reads_as_unreadable_and_tidy_goes_on(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / 'chats'
            database.init(db)
            out = db / 'ChatGPT'
            old = writer.write_chat(chat('d1', 'Old'), out, updated_at='1')
            new = writer.write_chat(chat('d1', 'New'), out, updated_at='2')
            for stats in (old, new):
                writer.write_raw(stats['dir'], RESPONSE, compress=True)
            packed = old['dir'] / 'raw.json.gz'
            packed.write_bytes(packed.read_bytes()[:40])  # truncated
            with self.assertRaisesRegex(ValueError, 'damaged'):
                writer.read_raw(old['dir'])
            (new['dir'] / 'raw.json.gz').write_bytes(b'\x1f\x8b' + b'\0' * 30)  # corrupt
            with self.assertRaises((OSError, ValueError)):
                writer.read_raw(new['dir'])
            os.utime(old['dir'] / 'chat.json', (1, 1))
            SyncState(out, 'chatgpt').mark('d1', '2', str(new['md']), title='New')
            self.assertEqual(len(tidy.find_duplicates(db)), 1)


class TestLocalSubdirExplicitOutput(unittest.TestCase):
    def test_tidy_and_status_preserve_local_subdir_for_configured_database(self):
        from reclaim.core import status

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = root / 'chats'
            other_db = root / 'other-chats'
            database.init(db)
            database.init(other_db)
            config.save(root, providers=['codex'], archive=str(db),
                        local_agents_subdir='Work computer')

            codex_dir = db / 'Work computer' / 'Codex'
            saved = writer.write_chat(chat('cx1', 'Nested'), codex_dir, updated_at='1')
            writer.write_raw(saved['dir'], RESPONSE)

            other_codex = other_db / 'Work computer' / 'Codex'
            other_saved = writer.write_chat(chat('cx2', 'Other'), other_codex, updated_at='1')
            writer.write_raw(other_saved['dir'], RESPONSE)

            with config.use_root(root), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tidy.main(['--compress-raw', '--apply', '-o', str(db)]), 0)
            self.assertFalse((saved['dir'] / 'raw.json').exists())
            self.assertTrue((saved['dir'] / 'raw.json.gz').is_file())

            buf = io.StringIO()
            with patch.dict(os.environ, {'RECLAIM_HOME': str(root)}), contextlib.redirect_stdout(buf):
                self.assertEqual(status.main(['-o', str(db)]), 0)
            self.assertIn('Work computer', buf.getvalue())
            self.assertIn('chats in database: 1', buf.getvalue())

            # An unrelated database passed via -o must NOT inherit local_agents_subdir.
            other_buf = io.StringIO()
            with patch.dict(os.environ, {'RECLAIM_HOME': str(root)}), contextlib.redirect_stdout(other_buf):
                self.assertEqual(tidy.main(['--compress-raw', '--apply', '-o', str(other_db)]), 0)
                self.assertEqual(status.main(['-o', str(other_db)]), 0)
            self.assertTrue((other_saved['dir'] / 'raw.json').is_file())
            self.assertFalse((other_saved['dir'] / 'raw.json.gz').exists())
            self.assertNotIn('Work computer', other_buf.getvalue())


if __name__ == '__main__':
    unittest.main()
