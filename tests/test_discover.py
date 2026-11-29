"""Finding a database and login data folder already on this computer, for a
first start (core/discover.py). A fake home folder; nothing outside it is read."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reclaim.core import config, database, discover
from reclaim.core.model import Chat, Turn
from reclaim.core.writer import write_chat


def fill(db: Path, chats: int) -> Path:
    database.init(db)
    for i in range(chats):
        write_chat(Chat(id=f'c{i}', title=f'Chat {i}', source_url='', provider='chatgpt',
                        turns=[Turn('user', 'q')]), db / 'ChatGPT', updated_at='1')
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

    def test_the_search_stops_at_its_time_limit(self):
        fill(self.home / 'Sync' / 'chats', 1)
        self.assertEqual(self.find(budget=0), [])

    def test_settings_naming_a_missing_or_broken_database_offer_nothing(self):
        (self.installed / '.reclaim.json').write_text('{broken')
        elsewhere = self.home / 'Projects' / 'checkout'
        elsewhere.mkdir(parents=True)
        (elsewhere / '.reclaim.json').write_text(json.dumps(
            {'version': 2, 'providers': ['chatgpt'], 'archive': str(self.home / 'unplugged')}))
        self.assertEqual(discover.find(self.home / 'new', search=self.home), [])


if __name__ == '__main__':
    unittest.main()
