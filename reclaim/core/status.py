"""`reclaim status` — offline database overview.

Reads only local files: each provider directory's latest run manifest
(.reclaim_manifest.json) and sync state (.last_sync_<provider>.json).
Never launches the browser and never touches the network.
"""

from __future__ import annotations

import argparse
import contextlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from . import config, database
from .config import archive_root, default_root
from .manifest import SyncState, read_checks

# (provider name, output dir name) in display order
PROVIDER_DIRS = list(database.PROVIDER_DIRS.items())


@dataclass
class ProviderStatus:
    provider: str
    dir: str
    present: bool = False          # the provider folder exists in the database
    chats: int = 0                 # distinct active chats (chat.json ids) in the database
    archived_chats: int = 0        # distinct chats under _Archived
    deleted_chats: int = 0         # distinct chats under _Deleted
    chat_folders: int = 0          # chat dirs with a chat.json on disk
    synced_chats: int = 0          # distinct chats in the sync record
    last_sync: str | None = None   # manifest 'started' timestamp
    last_checked: str | None = None  # latest successful check or download timestamp
    duration_s: float | None = None
    last_run: dict[str, int] = field(default_factory=dict)
    last_error: str | None = None
    archive_images: int = 0        # totals from the chat.json files on disk
    archive_docs: int = 0
    archive_chars: int = 0


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _bucket_state(payload: dict, rel_parts: tuple[str, ...]) -> str:
    if '_Archived' in rel_parts:
        return 'archived'
    if '_Deleted' in rel_parts:
        return 'deleted'
    state = payload.get('state')
    return state if state in ('archived', 'deleted') else 'active'


def _archive_totals(pdir: Path) -> dict[str, int]:
    """Database totals from the chat.json files themselves.

    The run manifest only describes the LAST run, so after an idle update
    (0 chats processed) its totals read zero — useless. The chat.json files
    are the source of truth for what the database holds. A chat saved in
    two folders (an older copy left by a rename) counts once.
    """
    images = docs = chars = folders = 0
    buckets: dict[str, set[str]] = {'active': set(), 'archived': set(), 'deleted': set()}
    for cj in pdir.rglob('chat.json'):
        if not cj.is_file():
            continue
        folders += 1
        payload = _read_json(cj)
        cid = str(payload.get('id') or cj.parent)
        buckets[_bucket_state(payload, cj.relative_to(pdir).parts)].add(cid)
        for turn in payload.get('turns') or []:
            if not isinstance(turn, dict):
                continue
            chars += len(turn.get('text') or '')
            images += len(turn.get('images') or [])
            for att in turn.get('attachments') or []:
                # mirrors write_chat stats: saved image-kind attachments
                # count as images, other saved attachments as docs
                if not isinstance(att, dict) or not att.get('saved'):
                    continue
                if att.get('kind') == 'image':
                    images += 1
                else:
                    docs += 1
    return {'images': images, 'docs': docs, 'chars': chars, 'folders': folders,
            'chats': len(buckets['active']),
            'archived': len(buckets['archived']), 'deleted': len(buckets['deleted'])}


def describe(provider: str, dirname: str, root: Path, *,
             checks: dict[str, str] | None = None,
             local_subdir: str | None = None) -> ProviderStatus:
    """One provider's status from local files only."""
    pdir = (database.provider_dir(Path(root), provider, local_subdir=local_subdir)
            if provider in database.PROVIDER_DIRS else Path(root) / dirname)
    recorded_checks = checks if checks is not None else {
        **read_checks(Path(root).parent),
        **read_checks(Path(root)),
    }
    recorded_check = recorded_checks.get(provider)
    info = ProviderStatus(provider=provider, dir=str(pdir),
                          present=pdir.is_dir(), last_checked=recorded_check)
    if not info.present:
        return info
    manifest = _read_json(pdir / '.reclaim_manifest.json')
    attempt = _read_json(pdir / '.reclaim_last_attempt.json')
    # A later successful single-provider CLI run supersedes an older GUI failure.
    if (attempt.get('exit_code')
            and str(attempt.get('started', '')) >= str(manifest.get('started', ''))):
        info.last_error = attempt.get('error') or f'Provider returned exit {attempt["exit_code"]}'
    if manifest:
        info.last_sync = manifest.get('started')
        info.duration_s = manifest.get('duration_s')
        totals = manifest.get('totals') or {}
        info.last_run = {
            'chats': totals.get('chats', 0),
            'ok': totals.get('ok', 0),
            'failed': totals.get('failed', 0),
            'images': totals.get('images', 0),
            'docs': totals.get('docs', 0),
            'chars': totals.get('chars', 0),
        }
    attempt_ok = (attempt.get('started')
                  if attempt.get('exit_code') == 0 and isinstance(attempt.get('started'), str)
                  else None)
    info.last_checked = max((ts for ts in (info.last_sync, attempt_ok, recorded_check) if ts),
                            default=None)
    sync_path = pdir / f'.last_sync_{provider}.json'
    if not sync_path.exists():
        legacy = SyncState.LEGACY.get(provider)
        if legacy:
            alt = pdir / f'.last_sync_{legacy}.json'
            if alt.exists():
                sync_path = alt  # pre-rename sync record; migration happens on run
    sync = _read_json(sync_path)
    info.synced_chats = len(sync)
    totals = _archive_totals(pdir)
    info.chat_folders = totals['folders']
    info.archive_images = totals['images']
    info.archive_docs = totals['docs']
    info.archive_chars = totals['chars']
    info.chats = totals['chats']
    info.archived_chats = totals['archived']
    info.deleted_chats = totals['deleted']
    return info


def scan(root: Path, *, checks_root: Path | None = None,
         local_subdir: str | None = None) -> list[ProviderStatus]:
    """Status for every provider, in fixed display order."""
    checks = {**read_checks(Path(root).parent), **read_checks(Path(root))}
    if checks_root is not None:
        checks.update(read_checks(checks_root))
        if local_subdir is None:
            with contextlib.suppress(config.SettingsError, ValueError):
                local_subdir = config.local_agents_subdir(checks_root)
    return [describe(prov, d, root, checks=checks, local_subdir=local_subdir)
            for prov, d in PROVIDER_DIRS]


def format_status(info: ProviderStatus) -> str:
    """Human-readable block for one provider."""
    if not info.present:
        base = f'{info.dir} — no chats saved yet'
        return f'{base} (last checked: {info.last_checked})' if info.last_checked else base
    lines = [info.dir]
    lines.append(f'  chats in database: {info.chats} '
                 f'(sync records: {info.synced_chats})')
    total_chats = info.chats + info.archived_chats + info.deleted_chats
    if info.chat_folders > total_chats:
        extra = info.chat_folders - total_chats
        lines.append(f'  older copies: {extra} extra folder{"s" if extra != 1 else ""} '
                     'of chats saved elsewhere')
    if info.archived_chats or info.deleted_chats:
        lines.append(f'  states: {info.chats} active · {info.archived_chats} archived · '
                     f'{info.deleted_chats} deleted')
    img = (f'{info.archive_images} image' if info.archive_images == 1
           else f'{info.archive_images} images')
    doc = (f'{info.archive_docs} doc' if info.archive_docs == 1
           else f'{info.archive_docs} docs')
    lines.append(f'  database totals: {img} · {doc} · {info.archive_chars:,} chars')
    if info.last_run:
        r = info.last_run
        lines.append(f'  last run: {r["ok"]} ok, {r["failed"]} failed '
                     f'({r["chats"]} processed)')
        lines.append(f'  last sync: {info.last_sync} · {info.duration_s}s')
    else:
        lines.append('  last run: (no manifest yet)')
    if info.last_checked:
        lines.append(f'  last checked: {info.last_checked}')
    if info.last_error:
        lines.append(f'  last attempt failed: {info.last_error}')
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='reclaim status')
    ap.add_argument('-o', '--output-dir', default=None,
                    help='database folder (default: the configured one)')
    args = ap.parse_args(argv)
    root = Path(args.output_dir).expanduser() if args.output_dir else archive_root()
    state = database.inspect(root)
    if state.kind in ('missing', 'file', 'foreign'):
        print(f'error: {state.message()}')
        return 2
    checks_root = (default_root()
                   if (not args.output_dir or config.is_configured_archive(root)) else None)
    print(f'ReclaimMyChats database status — scan root: {root}\n')
    for info in scan(root, checks_root=checks_root):
        print(format_status(info))
        print()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
