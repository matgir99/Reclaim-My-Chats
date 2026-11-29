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
from reclaim.core.model import Chat, Turn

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
        os.utime(folder / 'raw.json.gz', ns=(1, 1))
        self.assertEqual(writer.read_raw(folder), {'version': 'new'})
        os.utime(folder / 'raw.json', ns=(1, 1))
        os.utime(folder / 'raw.json.gz', ns=(2, 2))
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

    def test_an_update_saves_it_compressed_when_the_setting_is_on(self):
        config.save(self.root, providers=['chatgpt'], archive=None, compress_raw=True)
        args = engine.parse_args(_Provider(), ['-o', str(self.out)])
        with config.use_root(self.root), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine.run_session(_Provider(), None, args), 0)
        folder = self.out / 'Saved'
        self.assertFalse((folder / 'raw.json').exists())
        self.assertEqual(writer.read_raw(folder), RESPONSE)
        self.assertLess((folder / 'raw.json.gz').stat().st_size,
                        len(json.dumps(RESPONSE)) // 5)

    def test_the_setting_is_off_until_chosen_and_must_be_true_or_false(self):
        self.assertFalse(config.compress_raw(self.root))
        config.save(self.root, providers=['chatgpt'], archive=None, compress_raw=True)
        self.assertTrue(config.compress_raw(self.root))
        config.save(self.root, providers=['chatgpt'], archive=None, compress_raw=False)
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


if __name__ == '__main__':
    unittest.main()
