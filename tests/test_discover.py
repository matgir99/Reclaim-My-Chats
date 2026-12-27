"""Finding a database and login data folder already on this computer, for a
first start (core/discover.py). A fake home folder; nothing outside it is read."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim.core import config, database, discover
from reclaim.core.model import Chat, Turn
from reclaim.core.writer import write_chat


def fill(db: Path, chats: int) -> Path:
    database.init(db)
    records = {}
    for i in range(chats):
        stats = write_chat(Chat(id=f'c{i}', title=f'Chat {i}', source_url='', provider='chatgpt',
                                turns=[Turn('user', 'q')]), db / 'ChatGPT', updated_at='1')
        records[f'c{i}'] = {'updated_at': '1', 'md': stats['md'].name}
    if records:  # chats are counted from the sync records
        (db / 'ChatGPT' / '.last_sync_chatgpt.json').write_text(json.dumps(records))
    return db


class TestDiscover(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.installed = self.home / '.local' / 'share' / 'ReclaimMyChats'
        self.installed.mkdir(parents=True)
        installed = patch.object(config, 'installed_home', return_value=self.installed)
        installed.start()
        self.addCleanup(installed.stop)

    def find(self, **kwargs) -> list[discover.Found]:
        return discover.find(self.installed, search=self.home, **kwargs)

    def test_the_checkout_beside_an_installed_app_is_found_with_its_login_data(self):
        synced = fill(self.home / 'Sync' / 'Chats', 3)
        checkout = self.home / 'PROJECTS' / 'Reclaim-My-Chats'
        (checkout / '.playwright-profile').mkdir(parents=True)
        (checkout / '.reclaim.json').write_text(json.dumps(
            {'version': 2, 'providers': ['chatgpt'], 'archive': str(synced)}))
        fill(self.installed / 'chats', 0)  # the installed app's own, empty one: not offered
        self.assertEqual(self.find(), [discover.Found(
            synced, 3, checkout / '.playwright-profile', checkout)])

    def test_a_database_alone_is_found_and_the_largest_comes_first(self):
        small = fill(self.home / 'Documents' / 'old chats', 1)
        large = fill(self.home / 'Dropbox' / 'AI' / 'chats', 4)
        self.assertEqual([(f.database, f.chats, f.profile) for f in self.find()],
                         [(large, 4, None), (small, 1, None)])

    def test_hidden_tool_and_deep_folders_are_not_searched(self):
        fill(self.home / '.backup' / 'chats', 1)
        fill(self.home / 'code' / 'node_modules' / 'chats', 1)
        fill(self.home / 'a' / 'b' / 'c' / 'd' / 'chats', 1)  # five levels down
        inside = fill(self.home / 'Sync' / 'chats', 2)
        fill(inside / 'ChatGPT' / 'nested', 1)  # a database is not entered
        self.assertEqual([f.database for f in self.find()], [inside])

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'needs POSIX permissions, not root')
    def test_a_folder_that_cannot_be_read_is_passed_over(self):
        locked = self.home / 'locked'
        (locked / 'inside').mkdir(parents=True)
        reachable = fill(self.home / 'Sync' / 'chats', 1)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        self.assertEqual([f.database for f in self.find()], [reachable])

    @unittest.skipIf(os.name == 'nt', 'symbolic links need extra rights on Windows')
    def test_a_link_that_points_to_itself_is_passed_over(self):
        (self.home / 'loop').symlink_to(self.home / 'loop')
        reachable = fill(self.home / 'Sync' / 'chats', 1)
        self.assertEqual([f.database for f in self.find()], [reachable])

    def test_the_search_stops_at_its_time_limit(self):
        fill(self.home / 'Sync' / 'chats', 1)
        self.assertEqual(self.find(budget=0), [])

    def test_local_agents_chats_are_counted_in_nested_computer_folders(self):
        shared = fill(self.home / 'Sync' / 'chats', 1)
        for sub in ('Desktop', 'Computers/Laptop', 'Computers/Home/Linux',
                    'ChatGPT/Not a computer', '_Archived/Old'):
            codex = shared / sub / 'Codex'
            codex.mkdir(parents=True)
            (codex / '.last_sync_codex.json').write_text(json.dumps({sub: {}, f'{sub} 2': {}}))
        # Found by its marker alone, as on a new computer: no settings name the folders.
        self.assertEqual([(f.database, f.chats) for f in self.find()], [(shared, 7)])

    def test_a_computer_folder_the_settings_name_is_counted_however_deep(self):
        shared = fill(self.home / 'Sync' / 'chats', 0)
        sub = 'a/b/c/d/e/f'
        codex = shared / sub / 'Codex'
        codex.mkdir(parents=True)
        (codex / '.last_sync_codex.json').write_text(json.dumps({'t1': {}}))
        checkout = self.home / 'checkout'
        checkout.mkdir()
        (checkout / '.reclaim.json').write_text(json.dumps(
            {'version': 2, 'providers': ['codex'], 'archive': str(shared),
             'local_agents_subdir': sub}))
        self.assertEqual([(f.chats, f.local_agents_subdir) for f in self.find()], [(1, sub)])

    def test_settings_naming_a_missing_or_broken_database_offer_nothing(self):
        (self.installed / '.reclaim.json').write_text('{broken')
        elsewhere = self.home / 'Projects' / 'checkout'
        elsewhere.mkdir(parents=True)
        (elsewhere / '.reclaim.json').write_text(json.dumps(
            {'version': 2, 'providers': ['chatgpt'], 'archive': str(self.home / 'unplugged')}))
        self.assertEqual(discover.find(self.home / 'new', search=self.home), [])


if __name__ == '__main__':
    unittest.main()
