"""What a listing worked out from a file, kept on this computer while the file
keeps its size and modification time, so the next listing need not read it.

Claude Code's listing reads every session file to find its title, folder and
last message; the files only grow, and most do not change between two
updates. A `FileCache` holds one JSON value per file, in the user's cache
folder (`RECLAIM_CACHE_DIR` overrides it), readable by the user only: the
values hold titles and folder names, never chat text. A missing, damaged or
older cache is simply worked out again, and one that cannot be written only
makes the next listing slower.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .fsutil import atomic_write_text

ENV_DIR = 'RECLAIM_CACHE_DIR'


def cache_dir() -> Path:
    """This user's cache folder for Reclaim My Chats."""
    override = os.environ.get(ENV_DIR, '').strip()
    if override:
        return Path(override).expanduser()
    if os.name == 'nt':
        local = os.environ.get('LOCALAPPDATA', '').strip()
        return (Path(local) if local else Path.home() / 'AppData' / 'Local') / 'ReclaimMyChats' / 'Cache'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Caches' / 'ReclaimMyChats'
    xdg = os.environ.get('XDG_CACHE_HOME', '').strip()
    return (Path(xdg) if xdg else Path.home() / '.cache') / 'ReclaimMyChats'


class FileCache:
    """Values worked out from files, by path. `version` names the shape of the
    values: a cache written with another one is ignored."""

    def __init__(self, name: str, version: int = 1):
        self.path = cache_dir() / f'{name}.json'
        self.version = version
        self._old = self._load()
        self._new: dict[str, dict] = {}
        self.read = 0  # files worked out again in this listing

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get('version') != self.version:
            return {}
        files = data.get('files')
        return files if isinstance(files, dict) else {}

    def get(self, file: Path, work: Callable[[], Any]) -> Any:
        """The value for `file`: the kept one while the file has not changed,
        else `work()` (whose result must be JSON)."""
        stat = file.stat()
        key, stamp = str(file), [stat.st_size, stat.st_mtime_ns]
        kept = self._old.get(key)
        if isinstance(kept, dict) and kept.get('stamp') == stamp and 'value' in kept:
            value = kept['value']
        else:
            value = work()
            self.read += 1
        self._new[key] = {'stamp': stamp, 'value': value}
        return value

    def save(self) -> None:
        """Keep the values of this listing's files (a file gone is dropped)."""
        if self._new == self._old:
            return
        text = json.dumps({'version': self.version, 'files': self._new}, ensure_ascii=False)
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_write_text(self.path, text, mode=0o600)
        self._old = dict(self._new)
