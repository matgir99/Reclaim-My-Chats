"""Reading another program's SQLite files without changing anything beside them.

Shared by the providers that read an agent's files on this computer
(Antigravity, Codex).
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path


def source_file(path: Path, stack: ExitStack) -> tuple[Path, str]:
    """Which file to open, and how, without creating anything in the folder.

    The agents' databases use a write-ahead log. Opened read-only, SQLite
    creates the log's `-wal` and `-shm` files when they are missing. Without
    both, nothing has the database open and no log is pending, so it is read
    as unchanging (`immutable`); with both (the program has it open), it is
    read like any reader does: SQLite reads the log as well and takes a read
    lock by marking the `-shm` file, which holds only that shared index and
    whose time therefore changes; with only one, a temporary copy is read."""
    wal, shm = (path.with_name(f'{path.name}-{end}') for end in ('wal', 'shm'))
    if wal.exists() and shm.exists():
        return path, 'mode=ro'
    if not wal.exists() and not shm.exists():
        return path, 'mode=ro&immutable=1'
    copy = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='reclaim-sqlite-')))
    for part in (path, wal):
        if part.exists():
            shutil.copy2(part, copy / part.name)
    return copy / path.name, 'mode=ro'


@contextmanager
def reading(path: Path, program: str) -> Iterator[sqlite3.Connection]:
    """A read-only connection that writes nothing; SQLite errors name the file."""
    with ExitStack() as stack:
        try:
            target, options = source_file(path, stack)
            con = sqlite3.connect(f'{target.resolve().as_uri()}?{options}', uri=True, timeout=10)
        except (OSError, sqlite3.Error) as exc:
            raise RuntimeError(f'could not open {program} file {path.name}: {exc}') from exc
        stack.callback(con.close)
        con.row_factory = sqlite3.Row
        try:
            yield con
        except sqlite3.Error as exc:
            raise RuntimeError(f'could not read {program} file {path.name}: {exc}') from exc
