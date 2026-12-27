"""Tidy the database (`reclaim tidy`): retire duplicate folders for the same
chat, and compress every chat's raw.json (`--compress-raw`)."""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass
from pathlib import Path

from . import config, database, lifecycle, writer
from .manifest import SyncState
from .service import offline_session


@dataclass(frozen=True)
class DuplicateCopy:
    provider: str
    chat_id: str
    title: str
    keep_dir: Path
    stale_dir: Path
    has_unique_turns: bool


def _collect_strings(obj, out: set[str]) -> None:
    if isinstance(obj, str):
        stripped = obj.strip()
        if stripped:
            out.add(stripped)
    elif isinstance(obj, list):
        for item in obj:
            _collect_strings(item, out)
    elif isinstance(obj, dict):
        for value in obj.values():
            _collect_strings(value, out)


def _known_texts(keep_dir: Path) -> tuple[set[str], list[str]]:
    payload = writer.read_chat_json(keep_dir) or {}
    turn_texts = {
        str(t.get('text') or '').strip()
        for t in payload.get('turns') or []
        if isinstance(t, dict) and str(t.get('text') or '').strip()
    }
    raw_strings: set[str] = set()
    with contextlib.suppress(OSError, ValueError):
        _collect_strings(writer.read_raw(keep_dir), raw_strings)
    return turn_texts, list(raw_strings)


def _has_unique_turns(stale_dir: Path, keep_turns: set[str], raw_strings: list[str]) -> bool:
    payload = writer.read_chat_json(stale_dir) or {}
    for turn in payload.get('turns') or []:
        if not isinstance(turn, dict):
            continue
        text = str(turn.get('text') or '').strip()
        if not text or text in keep_turns:
            continue
        if any(text in raw_str for raw_str in raw_strings):
            continue
        return True
    return False


def _pick_keep_dir(pdir: Path, provider: str, chat_id: str, dirs: list[Path],
                   sync: SyncState) -> Path:
    recorded = sync.known(chat_id)
    if recorded and isinstance(recorded.get('md'), str):
        rec_dir = writer.locate_recorded(pdir, recorded['md'], chat_id).parent
        for d in dirs:
            if d.resolve() == rec_dir.resolve():
                return d
    return max(dirs, key=lambda d: (d / writer.CHAT_JSON).stat().st_mtime)


def _provider_duplicates(pdir: Path, provider: str) -> list[DuplicateCopy]:
    if not pdir.is_dir():
        return []
    by_id: dict[str, list[Path]] = {}
    for cj in pdir.rglob(writer.CHAT_JSON):
        if not cj.is_file():
            continue
        rel = cj.relative_to(pdir).parts
        if rel and rel[0] in ('_Archived', '_Deleted'):
            continue
        payload = writer.read_chat_json(cj.parent)
        cid = payload.get('id') if payload else None
        if isinstance(cid, str) and cid:
            by_id.setdefault(cid, []).append(cj.parent)
    duplicates: list[DuplicateCopy] = []
    sync = SyncState(pdir, provider, migrate=False)
    for cid, dirs in sorted(by_id.items()):
        if len(dirs) < 2:
            continue
        keep_dir = _pick_keep_dir(pdir, provider, cid, dirs, sync)
        keep_turns, raw_strings = _known_texts(keep_dir)
        title = str((writer.read_chat_json(keep_dir) or {}).get('title') or keep_dir.name)
        for stale_dir in sorted(dirs):
            if stale_dir.resolve() == keep_dir.resolve():
                continue
            duplicates.append(DuplicateCopy(
                provider=provider, chat_id=cid, title=title,
                keep_dir=keep_dir, stale_dir=stale_dir,
                has_unique_turns=_has_unique_turns(stale_dir, keep_turns, raw_strings),
            ))
    return duplicates


def find_duplicates(db: Path, *, local_subdir: str | None = None) -> list[DuplicateCopy]:
    """Scan all provider folders in `db` for duplicate saved chat folders."""
    db = Path(db)
    found: list[DuplicateCopy] = []
    for provider, pdir in database.iter_provider_dirs(db, local_subdir=local_subdir):
        found.extend(_provider_duplicates(pdir, provider))
    return found


def _retire_one(pdir: Path, copy: DuplicateCopy) -> bool:
    """Remove one older copy through `writer.retire_previous`, and log it."""
    keep_payload = writer.read_chat_json(copy.keep_dir) or {}
    stale_payload = writer.read_chat_json(copy.stale_dir) or {}
    keep_md = copy.keep_dir / str(keep_payload.get('markdown') or f'{copy.keep_dir.name}.md')
    stale_md = copy.stale_dir / str(stale_payload.get('markdown') or f'{copy.stale_dir.name}.md')
    old_rel = copy.stale_dir.resolve().relative_to(pdir.resolve())
    new_rel = copy.keep_dir.resolve().relative_to(pdir.resolve())
    if not writer.retire_previous(pdir, copy.chat_id, stale_md, keep_md):
        return False
    lifecycle.log_replaced(pdir, copy.chat_id, old_rel, new_rel)
    return True


def retire_older_copies(pdir: Path, provider: str, *, include_unique: bool = False
                        ) -> tuple[list[DuplicateCopy], list[DuplicateCopy]]:
    """Replace each older copy of a chat in `pdir` by the copy the program keeps.

    The copy kept is the one the sync record names, that is, the one saved from
    the provider's latest version of the chat. An older copy is removed only
    when `has_unique_turns` is false (everything it says is in the kept copy)
    and `writer.retire_previous` agrees it holds nothing but that chat's own
    files; its media the kept copy lacks is moved over, never dropped. Copies
    in `_Archived` and `_Deleted` are never touched.

    Returns (replaced, kept): `kept` are older copies left in place because
    they hold something the kept copy lacks."""
    pdir = Path(pdir)
    replaced: list[DuplicateCopy] = []
    kept: list[DuplicateCopy] = []
    for copy in _provider_duplicates(pdir, provider):
        if (include_unique or not copy.has_unique_turns) and _retire_one(pdir, copy):
            replaced.append(copy)
        else:
            kept.append(copy)
    return replaced, kept


def retire_duplicates(db: Path, *, include_unique: bool = False,
                      local_subdir: str | None = None) -> list[DuplicateCopy]:
    """Retire stale duplicate folders; keeps copies with unique turns unless requested."""
    db = Path(db)
    retired: list[DuplicateCopy] = []
    for provider, pdir in database.iter_provider_dirs(db, local_subdir=local_subdir):
        replaced, _kept = retire_older_copies(pdir, provider, include_unique=include_unique)
        retired.extend(replaced)
    return retired


def plain_raw_files(db: Path, *, local_subdir: str | None = None) -> list[Path]:
    """Every chat's raw.json in the database that is not compressed yet (and
    can be: not when raw.json.gz is one of the chat's attachments)."""
    found: list[Path] = []
    for _provider, pdir in database.iter_provider_dirs(Path(db), local_subdir=local_subdir):
        if pdir.is_dir():
            found.extend(path for path in pdir.rglob(writer.RAW_JSON)
                         if (path.parent / writer.CHAT_JSON).is_file()
                         and not _gz_is_attachment(path.parent))
    return sorted(found)


def _gz_is_attachment(chat_dir: Path) -> bool:
    return writer.raw_gz_is_attachment(writer.read_chat_json(chat_dir))


def compress_raw_files(db: Path, files: list[Path] | None = None) -> tuple[int, int]:
    """Replace each chat's raw.json by raw.json.gz with the same content
    (writer.compress_raw). Returns the files compressed and the bytes saved."""
    count = saved = 0
    for path in plain_raw_files(db) if files is None else files:
        result = writer.compress_raw(path.parent)
        if result is not None:  # an update may have saved it compressed since the listing
            saved += result
            count += 1
    return count, saved


def _compress_command(db: Path, apply: bool, *, local_subdir: str | None = None) -> int:
    files = plain_raw_files(db, local_subdir=local_subdir)
    if not files:
        print('Every raw.json in the database is compressed already.')
        return 0
    size = sum(path.stat().st_size for path in files) / 1e6
    if not apply:
        print(f'{len(files)} raw.json files take {size:,.0f} MB; compressed (raw.json.gz, the '
              'same content) they take about a sixth of that. Re-run with --apply to '
              'compress them.')
        return 0
    with offline_session(db, 'tidy'):
        count, saved = compress_raw_files(db, files)
    print(f'Compressed {count} raw.json files; the database is {saved / 1e6:,.0f} MB smaller.')
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog='reclaim tidy',
        description='Find duplicate folders for the same chat; pass --apply to retire stale '
                    'copies. With --compress-raw, compress every raw.json instead.')
    ap.add_argument('--apply', action='store_true',
                    help='retire duplicate folders that have no unique turns '
                         '(with --compress-raw: compress)')
    ap.add_argument('--compress-raw', action='store_true',
                    help="compress every chat's plain raw.json to raw.json.gz "
                         '(new syncs compress by default)')
    ap.add_argument('-o', '--output-dir', default=None,
                    help='database folder (default: the configured one)')
    args = ap.parse_args(argv)
    db = Path(args.output_dir).expanduser().resolve() if args.output_dir else config.archive_root()
    local_sub = (config.local_agents_subdir()
                 if (not args.output_dir or config.is_configured_archive(db)) else None)
    state = database.inspect(db)
    if not state.usable:
        print(f'error: {state.message()}')
        return 2
    if args.compress_raw:
        return _compress_command(db, args.apply, local_subdir=local_sub)
    copies = find_duplicates(db, local_subdir=local_sub)
    if not copies:
        print('No duplicate chat folders found.')
        return 0
    for copy in copies:
        note = ' (has unique turns; kept unless resolved manually)' if copy.has_unique_turns else ''
        print(f'  [{copy.provider}] {copy.title}: stale={copy.stale_dir} -> keep={copy.keep_dir}{note}')
    if not args.apply:
        print(f'Found {len(copies)} duplicate folder(s). Re-run with --apply to retire safe duplicates.')
        return 0
    with offline_session(db, 'tidy'):
        retired = retire_duplicates(db, local_subdir=local_sub)
    print(f'Retired {len(retired)} stale duplicate folder(s).')
    return 0
