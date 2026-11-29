"""Find a database and login data folder already on this computer.

A second install (the desktop app beside a source checkout, or a new copy
after a move) starts with an empty home of its own, while the owner's chats
and logins are elsewhere. `find` looks for them so Setup can offer them: in
the installed app's data folder, then in the user's home folder a few levels
deep (skipping hidden and tool folders, within a time limit) for a database
marker or a Reclaim My Chats settings file, whose settings name the database
and the login data folder. It only reads; nothing is changed.
"""

from __future__ import annotations

import os
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from . import config, database, status

DEPTH = 4         # folder levels below the home folder that are searched
BUDGET = 2.0      # seconds the search may take
# Large folders of tools and systems that never hold a database.
_SKIP = frozenset({'node_modules', '__pycache__', 'site-packages', 'venv', 'env', 'snap',
                   'Library', 'AppData', 'Applications', 'Pictures', 'Music', 'Videos',
                   'Movies', 'go', 'miniconda3', 'anaconda3', 'opt'})


@dataclass(frozen=True)
class Found:
    """A database on this computer, with the login data folder used with it."""
    database: Path
    chats: int
    profile: Path | None = None   # a login data folder that exists
    home: Path | None = None      # the Reclaim My Chats folder whose settings use them


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def _folders(start: Path, depth: int, deadline: float):
    """`start` and the folders below it, nearest first, to `depth` levels,
    skipping hidden and tool folders and not entering a database."""
    queue = deque([(start, 0)])
    while queue and time.monotonic() < deadline:
        folder, level = queue.popleft()
        yield folder
        if level >= depth or (folder / database.MARKER).is_file():
            continue
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if (entry.name.startswith('.') or entry.name in _SKIP
                    or not entry.is_dir(follow_symlinks=True)):
                continue
            queue.append((Path(entry.path), level + 1))


def _from_home(home: Path) -> tuple[Path, Path | None] | None:
    """The database and login data folder a Reclaim My Chats folder's settings name."""
    try:
        db, profile = config.archive_root(home), config.profile_root(home)
    except config.SettingsError:
        return None
    return db, profile if profile.is_dir() else None


def _chats(db: Path) -> int:
    try:
        return sum(i.chats + i.archived_chats + i.deleted_chats for i in status.scan(db))
    except OSError:
        return 0


def find(root: Path, *, search: Path | None = None, depth: int = DEPTH,
         budget: float = BUDGET) -> list[Found]:
    """Databases on this computer other than `root`'s own, the largest first.
    `search` is the folder searched (the user's home folder by default)."""
    root = Path(root)
    deadline = time.monotonic() + budget
    homes, databases = [config.installed_home()], []
    for folder in _folders(search or Path.home(), depth, deadline):
        if (folder / config.CONFIG_NAME).is_file():
            homes.append(folder)
        if (folder / database.MARKER).is_file():
            databases.append(folder)
    profiles: dict[Path, tuple[Path | None, Path]] = {}
    for home in homes:
        named = None if _same(home, root) else _from_home(home)
        if named and database.inspect(named[0]).usable:
            profiles.setdefault(named[0].resolve(), (named[1], home))
            databases.append(named[0])
    try:
        own = config.archive_root(root)
    except config.SettingsError:
        own = config.default_archive(root)
    found: dict[Path, Found] = {}
    for db in databases:
        key = db.resolve()
        if key in found or _same(db, own) or not database.inspect(db).usable:
            continue
        profile, home = profiles.get(key, (None, None))
        found[key] = Found(db, _chats(db), profile, home)
    return sorted(found.values(), key=lambda f: (-f.chats, str(f.database)))
