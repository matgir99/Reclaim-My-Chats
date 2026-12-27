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

import json
import os
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from . import config, database

DEPTH = 4         # folder levels below the home folder that are searched
BUDGET = 2.0      # seconds the search may take
# Large folders of tools and systems that never hold a database.
_SKIP = frozenset({'node_modules', '__pycache__', 'site-packages', 'venv', 'env', 'snap',
                   'Library', 'AppData', 'Applications', 'Pictures', 'Music', 'Videos',
                   'Movies', 'go', 'miniconda3', 'anaconda3', 'opt'})


# Folders in a database that are never a computer's `local_agents_subdir`.
_NOT_SUBDIRS = frozenset({*database.PROVIDER_DIRS.values(), '_Archived', '_Deleted'})


@dataclass(frozen=True)
class Found:
    """A database on this computer, with the login data folder used with it."""
    database: Path
    chats: int
    profile: Path | None = None              # a login data folder that exists
    home: Path | None = None                 # the Reclaim My Chats folder whose settings use them
    local_agents_subdir: str | None = None   # per-computer subfolder for local coding agents


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def _is_file(path: Path) -> bool:
    """Whether `path` is a file; False also when it cannot be looked at (a
    folder the user may not read: pathlib raises then before Python 3.14)."""
    return os.path.isfile(path)


def _folders(start: Path, depth: int, deadline: float):
    """`start` and the folders below it, nearest first, to `depth` levels,
    skipping hidden and tool folders and not entering a database."""
    queue = deque([(start, 0)])
    while queue and time.monotonic() < deadline:
        folder, level = queue.popleft()
        yield folder
        if level >= depth or _is_file(folder / database.MARKER):
            continue
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            try:
                if (entry.name.startswith('.') or entry.name in _SKIP
                        or not entry.is_dir(follow_symlinks=True)):
                    continue
            except OSError:
                continue
            queue.append((Path(entry.path), level + 1))


def _from_home(home: Path) -> tuple[Path, Path | None, str | None] | None:
    """The database, login data folder, and local subfolder a home's settings name."""
    try:
        db, profile = config.archive_root(home), config.profile_root(home)
        local_sub = config.local_agents_subdir(home)
    except (config.SettingsError, OSError):
        return None
    return db, profile if os.path.isdir(profile) else None, local_sub


def _usable(db: Path) -> bool:
    try:
        return database.inspect(db).usable
    except OSError:
        return False


def _sync_record_count(path: Path) -> int:
    try:
        records = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 0
    return len(records) if isinstance(records, dict) else 0


def _subdirs(db: Path, depth: int):
    """The folders in `db`, to `depth` levels, that can be a computer's
    `local_agents_subdir`, such as `Computers/Laptop`. Provider folders are not entered."""
    queue = deque([(db, 0)])
    while queue:
        folder, level = queue.popleft()
        if level:
            yield folder
        if level >= depth:
            continue
        try:
            queue.extend((entry, level + 1) for entry in sorted(folder.iterdir())
                         if entry.name not in _NOT_SUBDIRS and not entry.name.startswith('.')
                         and os.path.isdir(entry))
        except OSError:
            continue


def _chats(db: Path, local_subdir: str | None = None) -> int:
    """The chats a database holds, from its sync records (one small file per
    provider; the chat folders are not read). Local agents' chats are counted
    for every computer that shares the database: in folders to `DEPTH` levels,
    or as deep as `local_subdir`, the one named by the settings found with it."""
    count = 0
    for provider, folder in database.PROVIDER_DIRS.items():
        count += _sync_record_count(db / folder / f'.last_sync_{provider}.json')
    depth = max(DEPTH, len(Path(local_subdir or '').parts))
    for subdir in _subdirs(db, depth):
        for provider in database.LOCAL_PROVIDERS:
            folder = database.PROVIDER_DIRS[provider]
            count += _sync_record_count(subdir / folder / f'.last_sync_{provider}.json')
    return count


def find(root: Path, *, search: Path | None = None, depth: int = DEPTH,
         budget: float = BUDGET) -> list[Found]:
    """Databases on this computer other than `root`'s own, the largest first.
    `search` is the folder searched (the user's home folder by default)."""
    root = Path(root)
    deadline = time.monotonic() + budget
    homes, databases = [config.installed_home()], []
    for folder in _folders(search or Path.home(), depth, deadline):
        if _is_file(folder / config.CONFIG_NAME):
            homes.append(folder)
        if _is_file(folder / database.MARKER):
            databases.append(folder)
    profiles: dict[Path, tuple[Path | None, Path, str | None]] = {}
    for home in homes:
        named = None if _same(home, root) else _from_home(home)
        if named and _usable(named[0]):
            profiles.setdefault(named[0].resolve(), (named[1], home, named[2]))
            databases.append(named[0])
    try:
        own = config.archive_root(root)
    except (config.SettingsError, OSError):
        own = config.default_archive(root)
    found: dict[Path, Found] = {}
    for db in databases:
        key = db.resolve()
        if key in found or _same(db, own) or not _usable(db):
            continue
        profile, home, local_sub = profiles.get(key, (None, None, None))
        found[key] = Found(db, _chats(db, local_sub), profile, home, local_sub)
    return sorted(found.values(), key=lambda f: (-f.chats, str(f.database)))
