"""Git-level tests for scripts/ci_changes.py: which CI work a change needs."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'ci_changes.py'


class TestCiChanges(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.count = 0
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        self.change('README.md')

    def git(self, *args: str) -> str:
        return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()

    def change(self, *paths: str) -> str:
        self.count += 1
        for path in paths:
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(f'change {self.count}\n')
        self.git('add', '-A')
        self.git('commit', '-qm', f'change {self.count}')
        return self.git('rev-parse', 'HEAD')

    def run_script(self, *args: str) -> str:
        result = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.root,
                                text=True, capture_output=True, check=True)
        return result.stdout.strip()

    def test_window_change_needs_the_device_test(self):
        base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-qc', 'feature')
        docs = self.change('docs/GUI.md', 'reclaim/core/engine.py')
        self.assertEqual(self.run_script('window', base, docs), 'window=false')
        for path in ('reclaim/gui.py', 'reclaim/gui/settings.py', 'uv.lock',
                     'reclaim/core/service.py', 'reclaim/core/config.py',
                     'flet_integration/tests/test_app.py'):
            with self.subTest(path=path):
                head = self.change(path)
                self.assertEqual(self.run_script('window', base, head), 'window=true')

    def test_window_compares_with_the_merge_base(self):
        base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-qc', 'feature')
        head = self.change('docs/GUI.md')
        self.git('switch', '-q', 'main')
        moved = self.change('reclaim/gui.py')  # on the base branch, not in the PR
        self.assertNotEqual(base, moved)
        self.assertEqual(self.run_script('window', moved, head), 'window=false')

    def test_release_only_when_the_package_changed(self):
        self.git('tag', 'v3.3.0')
        self.change('docs/ROADMAP.md', 'README.md', '.github/workflows/ci.yml')
        self.assertEqual(self.run_script('package', 'HEAD'), 'release=false')
        self.change('reclaim/providers/codex.py')
        self.assertEqual(self.run_script('package', 'HEAD'), 'release=true')

    def test_a_rerun_of_a_tagged_release_still_releases(self):
        self.git('tag', 'v3.3.0')
        self.change('pyproject.toml')
        self.git('tag', 'v3.3.1')  # the tag the first attempt made
        self.assertEqual(self.run_script('package', 'HEAD'), 'release=true')

    def test_no_earlier_release_releases(self):
        self.assertEqual(self.run_script('package', 'HEAD'), 'release=true')

    def test_the_highest_earlier_tag_is_the_comparison(self):
        self.git('tag', 'v3.3.0')
        self.change('reclaim/core/engine.py')
        self.git('tag', 'v3.3.1')
        self.git('tag', 'not-a-release')
        self.change('docs/OUTPUT.md')
        self.assertEqual(self.run_script('package', 'HEAD'), 'release=false')


if __name__ == '__main__':
    unittest.main()
