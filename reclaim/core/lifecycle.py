"""Provider chat lifecycle planner and safe folder moves (`_Archived`, `_Deleted`)."""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import database, writer
from .engine import ChatRef, Provider, is_listing_complete
from .fsutil import atomic_write_text, windows_retry_op
from .manifest import KEEP, SyncState

ARCHIVED_DIR = '_Archived'
DELETED_DIR = '_Deleted'
PERMANENTLY_DELETED = 'permanently_deleted'
EVENTS_LOG = '.reclaim_events.jsonl'
BRAKE_SHARE = 0.10
BRAKE_MAX = 20


@dataclass(frozen=True)
class PlannedMove:
    chat_id: str
    title: str
    from_state: str
    to_state: str
    reason: str
    md: str = ''


@dataclass
class LifecyclePlan:
    provider: str
    to_download: list[ChatRef] = field(default_factory=list)
    moves: list[PlannedMove] = field(default_factory=list)
    unconfirmed: list[str] = field(default_factory=list)
    complete: bool = True
    brake_triggered: bool = False
    brake_reason: str = ''
    held_ids: tuple[str, ...] = ()
    release_ids: tuple[str, ...] = ()


def _active_relative_dir(out_dir: Path, old_dir: Path) -> Path:
    rel = old_dir.resolve().relative_to(out_dir.resolve())
    parts = rel.parts
    if parts and parts[0] in (ARCHIVED_DIR, DELETED_DIR):
        rest = parts[1:]
        return Path(*rest) if rest else Path(old_dir.name)
    return rel


def _update_chat_json_state(chat_dir: Path, to_state: str) -> None:
    path = chat_dir / writer.CHAT_JSON
    payload = writer.read_chat_json(chat_dir)
    if payload is None:
        return
    payload['state'] = to_state
    atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _append_event(out_dir: Path, chat_id: str, old_rel: Path, new_rel: Path,
                  to_state: str, reason: str) -> None:
    entry = {
        'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'chat_id': chat_id,
        'from': old_rel.as_posix(),
        'to': new_rel.as_posix(),
        'state': to_state,
        'reason': reason,
    }
    with open(out_dir / EVENTS_LOG, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _has_subfolders(folder: Path) -> bool:
    return any(entry.is_dir() for entry in folder.iterdir())


def _move_chat_files(old_dir: Path, target_dir: Path) -> None:
    """Move the files directly inside `old_dir` into `target_dir`; subfolders stay.

    Nothing is moved, and `FileExistsError` is raised, when a file of the same
    name is already in `target_dir`: an existing file is never overwritten.
    `chat.json` moves last, so an interrupted move can be repeated."""
    files = [entry for entry in old_dir.iterdir() if not entry.is_dir()]
    clashes = sorted(entry.name for entry in files if (target_dir / entry.name).exists())
    if clashes:
        raise FileExistsError(
            f'Cannot move the chat folder "{old_dir.name}" into "{target_dir.name}": '
            f'these files already exist there: {", ".join(clashes)}. '
            'Rename or move them, then try again.')
    target_dir.mkdir(parents=True, exist_ok=True)
    for entry in sorted(files, key=lambda path: path.name == writer.CHAT_JSON):
        windows_retry_op(lambda src=entry, dst=target_dir / entry.name: src.rename(dst))
    with contextlib.suppress(OSError):  # not empty: subfolders stay in the old place
        old_dir.rmdir()


def _relocate_chat_folder(old_dir: Path, target_dir: Path) -> None:
    """Move one chat's folder, and nothing that is not part of that chat.

    A folder with only the chat's own files is renamed as a whole. When it
    also holds subfolders, or the target already exists, only the chat's files
    move. Subfolders are other chats (a project named like a chat saves its
    chats inside that chat's folder) or folders the owner added; they stay."""
    if target_dir.exists() or _has_subfolders(old_dir):
        _move_chat_files(old_dir, target_dir)
    else:
        windows_retry_op(lambda: old_dir.rename(target_dir))


def _existing_target(old_dir: Path, target_dir: Path, chat_id: str) -> Path:
    """Where to move a chat whose target folder already exists.

    The target is used when it is this chat's: its chat.json says so, or it
    holds an interrupted move (only the chat's own files, or its Markdown
    with the chat's Source line). Otherwise the chat goes to the next free
    name, but only while its folder still holds every file its chat.json
    lists: a chat partly moved already is never split over two folders."""
    payload = writer.read_chat_json(old_dir) or {}
    chosen = writer._chat_folder(target_dir.parent, target_dir.name, chat_id,
                                 source_url=payload.get('source_url'),
                                 own_names=writer.own_file_names(payload))
    if chosen != target_dir:
        # The chat's own files but the generated ones; media an earlier version
        # saved as raw.json.gz is the chat's own.
        listed = ((writer.own_file_names(payload) - {writer.CHAT_JSON, *writer.RAW_NAMES})
                  | writer.media_names(payload))
        missing = sorted(name for name in listed if not (old_dir / name).exists())
        if missing:
            raise FileNotFoundError(
                f'Cannot move the chat folder "{old_dir.name}": it looks partly moved '
                f'already (an interrupted move). These files are missing from it: '
                f'{", ".join(missing)}. Look for them in "{target_dir}", move them back '
                f'into "{old_dir}", then try again.')
    return chosen


def move_chat_folder(out_dir: Path, sync: SyncState, chat_id: str, to_state: str,
                     *, reason: str = '') -> Path | None:
    """Move one saved chat folder between active, `_Archived`, and `_Deleted`."""
    if to_state not in ('active', 'archived', 'deleted'):
        raise ValueError(f'unknown target state: {to_state}')
    record = sync.known(chat_id)
    if record is None or not isinstance(record.get('md'), str):
        return None
    out_dir = Path(out_dir)
    old_md = writer.locate_recorded(out_dir, record['md'], chat_id)
    old_dir = old_md.parent
    if not old_dir.is_dir() or not writer._inside(old_dir, out_dir):
        return None
    old_rel = old_dir.resolve().relative_to(out_dir.resolve())
    active_rel = _active_relative_dir(out_dir, old_dir)
    prefix = {'active': (), 'archived': (ARCHIVED_DIR,), 'deleted': (DELETED_DIR,)}[to_state]
    target_dir = out_dir.joinpath(*prefix, active_rel)
    if old_dir.resolve() != target_dir.resolve():
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        if target_dir.exists():
            target_dir = _existing_target(old_dir, target_dir, chat_id)
        _relocate_chat_folder(old_dir, target_dir)
        writer.prune_empty_parents(out_dir, old_dir.parent)
    _update_chat_json_state(target_dir, to_state)
    new_md = target_dir / old_md.name
    sync.mark(chat_id, record.get('updated_at'), str(new_md),
              title=record.get('title'), project=record.get('project'), state=to_state)
    new_rel = target_dir.resolve().relative_to(out_dir.resolve())
    _append_event(out_dir, chat_id, old_rel, new_rel, to_state, reason)
    return target_dir


def remove_chat_folder(out_dir: Path, sync: SyncState, chat_id: str,
                       *, reason: str = '') -> Path | None:
    """Permanently delete one saved chat folder (active, `_Archived`, or `_Deleted`)."""
    record = sync.known(chat_id)
    if record is None or not isinstance(record.get('md'), str):
        return None
    out_dir = Path(out_dir)
    old_md = writer.locate_recorded(out_dir, record['md'], chat_id)
    old_dir = old_md.parent
    if not old_dir.is_dir() or not writer._inside(old_dir, out_dir):
        return None
    payload = writer.read_chat_json(old_dir)
    if payload is not None and payload.get('id') not in (None, chat_id):
        return None
    old_rel = old_dir.resolve().relative_to(out_dir.resolve())
    _remove_chat_files(old_dir)
    writer.prune_empty_parents(out_dir, old_dir.parent)
    sync.forget(chat_id)
    _append_event(out_dir, chat_id, old_rel, old_rel, PERMANENTLY_DELETED, reason)
    return old_dir


def _planned_target(verdict: str, prev_state: str, *,
                    archived_action: str, deleted_action: str) -> str | None:
    if verdict == 'archived':
        if archived_action == 'delete' and prev_state == 'active':
            return PERMANENTLY_DELETED
        if archived_action == 'move' and prev_state == 'active':
            return 'archived'
        return None
    if verdict == 'deleted':
        if deleted_action == 'delete':
            return PERMANENTLY_DELETED
        if deleted_action == 'move' and prev_state in ('active', 'archived'):
            return 'deleted'
        return None
    return None


def _ref_move(ref: ChatRef, prev: dict | None, to_state: str, reason: str) -> PlannedMove | None:
    if prev is None:
        return None
    prev_state = str(prev.get('state') or 'active')
    return PlannedMove(
        ref.id,
        ref.title or str(prev.get('title') or ref.id),
        prev_state,
        to_state,
        reason,
        str(prev.get('md') or ''),
    )


def _collect_ref_actions(refs: list[ChatRef], sync: SyncState,
                         known: dict[str, dict], *,
                         archived_action: str = 'move') -> tuple[list[ChatRef], list[PlannedMove], set[str]]:
    to_download: list[ChatRef] = []
    moves: list[PlannedMove] = []
    moved_ids: set[str] = set()
    for ref in refs:
        prev = known.get(ref.id)
        prev_state = str((prev or {}).get('state') or 'active')
        if ref.state == 'archived':
            target = _planned_target('archived', prev_state, archived_action=archived_action,
                                     deleted_action='move')
            if (target is not None and ref.id not in moved_ids
                    and (move := _ref_move(ref, prev, target, 'archived at provider'))):
                moves.append(move)
                moved_ids.add(ref.id)
            continue
        status = sync.classify(ref.id, ref.updated_at, title=ref.title or None,
                               project=ref.project, state='active')
        if (status == 'restored' and ref.id not in moved_ids
                and (move := _ref_move(ref, prev, 'active', 'restored at provider'))):
            moves.append(move)
            moved_ids.add(ref.id)
        if status != 'unchanged':
            to_download.append(ref)
    return to_download, moves, moved_ids


def _collect_archived_moves(archived_refs: list[ChatRef], known: dict[str, dict],
                            moved_ids: set[str], *,
                            archived_action: str = 'move') -> tuple[list[PlannedMove], set[str]]:
    moves: list[PlannedMove] = []
    seen_ids: set[str] = set()
    for ref in archived_refs:
        seen_ids.add(ref.id)
        prev = known.get(ref.id)
        prev_state = str((prev or {}).get('state') or 'active')
        target = _planned_target('archived', prev_state, archived_action=archived_action,
                                 deleted_action='move')
        if (target is not None and ref.id not in moved_ids
                and (move := _ref_move(ref, prev, target, 'archived at provider'))):
            moves.append(move)
            moved_ids.add(ref.id)
    return moves, seen_ids


def _stopped(stop: Callable[[], bool] | None) -> bool:
    return bool(stop is not None and stop())


def _absent_move(cid: str, prev: dict, state: str, verdict: str, *,
                 archived_action: str = 'move', deleted_action: str = 'move') -> PlannedMove | None:
    """The move a confirmed verdict calls for under the user's archived/deleted settings."""
    target = _planned_target(verdict, state, archived_action=archived_action,
                             deleted_action=deleted_action)
    if target is None:
        return None
    reason = ('confirmed missing at provider' if verdict == 'deleted'
              else 'confirmed archived at provider')
    return PlannedMove(cid, str(prev.get('title') or cid), state, target, reason,
                       str(prev.get('md') or ''))


def _collect_absent_actions(known: dict[str, dict], seen_ids: set[str], moved_ids: set[str],
                            confirm: Callable[[str], str] | None, *,
                            stop: Callable[[], bool] | None = None,
                            check_archived: bool = False,
                            archived_action: str = 'move',
                            deleted_action: str = 'move') -> tuple[list[PlannedMove], list[str]]:
    """Ask the provider about each saved chat missing from its listings.

    Archived chats are asked about only when `check_archived` is set (the
    provider lists its archived chats, so missing from both lists means
    something); otherwise every archived chat would be missing every time."""
    checked = ('active', 'archived') if check_archived else ('active',)
    moves: list[PlannedMove] = []
    unconfirmed: list[str] = []
    for cid, prev in known.items():
        state = prev.get('state') or 'active'
        if cid in seen_ids or cid in moved_ids or state not in checked:
            continue
        if _stopped(stop):
            break
        verdict = confirm(cid) if confirm is not None else 'unconfirmed'
        move = _absent_move(cid, prev, state, verdict, archived_action=archived_action,
                            deleted_action=deleted_action)
        if move is not None:
            moves.append(move)
        else:
            unconfirmed.append(cid)
    return moves, unconfirmed


def _brake_reason(moves: list[PlannedMove], downward: int, total_known: int) -> str:
    has_delete = any(m.to_state == PERMANENTLY_DELETED for m in moves)
    has_move = any(m.to_state in ('archived', 'deleted') for m in moves)
    if has_delete and has_move:
        verb = 'archive, move, or permanently delete'
    elif has_delete:
        verb = 'permanently delete'
    else:
        verb = 'move to archived/deleted'
    return f'Mass-change brake: {downward} of {total_known} chats would {verb}; review required.'


def _brake(moves: list[PlannedMove], known: dict[str, dict], seen_ids: set[str], *,
           has_account: bool) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Why these moves need a review first, ids to keep held, and ids to release.

    Many at once is one reason. Another is a service that lists none of the
    two or more chats saved from it: that is what signing in with another
    account looks like (a single missing chat is more likely just deleted).
    Chats held by that rule stay held on later updates until one of them
    appears in a listing again (the original account is back) or the user
    confirms them in the review."""
    held_known = {cid for cid, rec in known.items() if rec.get('held')}
    returned = bool(held_known & seen_ids)
    release_ids = tuple(sorted(held_known)) if returned else ()
    downward = [m for m in moves if m.to_state in ('archived', 'deleted', PERMANENTLY_DELETED)]
    if not downward:
        return '', (), release_ids
    saved = {cid for cid, prev in known.items() if (prev.get('state') or 'active') != 'deleted'}
    if has_account and len(saved) > 1 and not saved & seen_ids:
        return (f'Mass-change brake: this account lists none of the {len(saved)} saved chats, so it '
                'may not be the account they came from. They were left in place; review required.'), (
                    tuple(sorted(saved))), ()
    held = () if returned else tuple(sorted({m.chat_id for m in downward if m.chat_id in held_known}))
    if held:
        noun = 'chat was' if len(held) == 1 else 'chats were'
        return (f'Mass-change brake: {len(held)} saved {noun} held from an earlier run that '
                'listed none of them (possibly another account). They were left in place; '
                'review required.'), held, ()
    limit = min(BRAKE_MAX, max(1, int(len(known) * BRAKE_SHARE)))
    if len(known) >= 5 and len(downward) > limit:
        return _brake_reason(moves, len(downward), len(known)), (), release_ids
    return '', (), release_ids


def plan_lifecycle(out_dir: Path, provider: str, refs: list[ChatRef], sync: SyncState, *,
                   archived_refs: list[ChatRef] | None = None,
                   complete: bool | None = None,
                   confirm: Callable[[str], str] | None = None,
                   stop: Callable[[], bool] | None = None,
                   provider_obj: Provider | None = None,
                   session=None,
                   archived_action: str = 'move',
                   deleted_action: str = 'move') -> LifecyclePlan:
    """Build a lifecycle plan (downloads + safe moves) without modifying disk."""
    del out_dir  # kept for symmetric API with apply_moves
    known = sync.records()
    is_complete = (complete if complete is not None
                   else is_listing_complete(provider_obj, session)
                   if provider_obj is not None else True)
    to_download, moves, moved_ids = _collect_ref_actions(
        refs, sync, known, archived_action=archived_action)
    archived_moves, archived_seen = _collect_archived_moves(
        list(archived_refs or ()), known, moved_ids, archived_action=archived_action)
    moves.extend(archived_moves)
    seen_ids = {ref.id for ref in refs} | archived_seen
    unconfirmed: list[str] = []
    check_absent = not (deleted_action == 'keep'
                        and (archived_action == 'keep' or archived_refs is not None))
    if is_complete and check_absent and not _stopped(stop):
        absent_moves, unconfirmed = _collect_absent_actions(
            known, seen_ids, moved_ids, confirm, stop=stop,
            check_archived=archived_refs is not None,
            archived_action=archived_action, deleted_action=deleted_action)
        moves.extend(absent_moves)
    reason, hold_ids, release_ids = _brake(
        moves, known, seen_ids,
        has_account=provider_obj is None or provider_obj.uses_browser)
    return LifecyclePlan(
        provider=provider, to_download=to_download, moves=moves,
        unconfirmed=unconfirmed, complete=is_complete,
        brake_triggered=bool(reason), brake_reason=reason,
        held_ids=hold_ids, release_ids=release_ids,
    )


def apply_moves(out_dir: Path, sync: SyncState, plan: LifecyclePlan, *,
                approved_ids: set[str] | None = None, force: bool = False,
                stop: Callable[[], bool] | None = None,
                applied: list[PlannedMove] | None = None) -> list[Path]:
    """Execute approved moves in `plan`; honors the mass-change brake unless approved.

    Returns the affected folders. When `applied` is given, each move that was
    carried out is appended to it, so the caller can report what happened."""
    if _stopped(stop):
        return []
    if plan.release_ids:
        sync.release(plan.release_ids)
    if plan.brake_triggered and not force and approved_ids is None:
        if plan.held_ids:
            sync.hold(plan.held_ids)
        return []
    if plan.held_ids and not force and approved_ids is not None:
        sync.hold([cid for cid in plan.held_ids if cid not in approved_ids])
    moved: list[Path] = []
    for move in plan.moves:
        if _stopped(stop):
            break
        if approved_ids is not None and move.chat_id not in approved_ids:
            continue
        if move.to_state == PERMANENTLY_DELETED:
            target = remove_chat_folder(out_dir, sync, move.chat_id, reason=move.reason)
        else:
            target = move_chat_folder(out_dir, sync, move.chat_id, move.to_state, reason=move.reason)
        if target is not None:
            moved.append(target)
            if applied is not None:
                applied.append(move)
    return moved


def log_replaced(out_dir: Path, chat_id: str, old_rel: Path, new_rel: Path) -> None:
    """Record in the audit log that an older copy of a chat was replaced by the current one.

    `old_rel` and `new_rel` are folders relative to the provider folder `out_dir`."""
    _append_event(out_dir, chat_id, old_rel, new_rel, 'replaced',
                  'older copy replaced by the current copy')


@dataclass(frozen=True)
class StateChatEntry:
    provider: str
    chat_id: str
    title: str
    state: str
    folder: Path
    md: Path


def _provider_dir_for_entry(db: Path, entry: StateChatEntry,
                            local_subdir: str | None = None) -> Path:
    db = Path(db)
    expected = database.provider_dir(db, entry.provider, local_subdir=local_subdir)
    if local_subdir or writer._inside(entry.folder, expected):
        return expected
    dirname = database.PROVIDER_DIRS[entry.provider]
    for parent in entry.folder.resolve().parents:
        if parent == db.resolve():
            break
        if parent.name == dirname:
            return parent
    return expected


def list_state_chats(db: Path, *, local_subdir: str | None = None) -> list[StateChatEntry]:
    """List every saved chat under `_Archived` or `_Deleted` across providers."""
    db = Path(db)
    entries: list[StateChatEntry] = []
    for provider, pdir in database.iter_provider_dirs(db, local_subdir=local_subdir):
        if not pdir.is_dir():
            continue
        for state, subdir in (('archived', ARCHIVED_DIR), ('deleted', DELETED_DIR)):
            root = pdir / subdir
            if not root.is_dir():
                continue
            for cj in sorted(root.rglob(writer.CHAT_JSON)):
                if not cj.is_file():
                    continue
                payload = writer.read_chat_json(cj.parent) or {}
                cid = str(payload.get('id') or cj.parent.name)
                title = str(payload.get('title') or cj.parent.name)
                md_name = str(payload.get('markdown') or f'{cj.parent.name}.md')
                entries.append(StateChatEntry(
                    provider=provider, chat_id=cid, title=title, state=state,
                    folder=cj.parent, md=cj.parent / md_name,
                ))
    return entries


def _recorded_matches_folder(pdir: Path, record: dict | None, chat_id: str, folder: Path) -> bool:
    if record is None or not isinstance(record.get('md'), str):
        return False
    return writer.locate_recorded(pdir, record['md'], chat_id).parent.resolve() == folder.resolve()


def _relocate_untracked_state_chat(pdir: Path, entry: StateChatEntry) -> Path | None:
    """Restore a duplicate `_Archived`/`_Deleted` copy without touching the active sync record."""
    if not entry.folder.is_dir() or not writer._inside(entry.folder, pdir):
        return None
    old_rel = entry.folder.resolve().relative_to(pdir.resolve())
    target_dir = pdir / _active_relative_dir(pdir, entry.folder)
    if entry.folder.resolve() != target_dir.resolve():
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        if target_dir.exists():
            target_dir = _existing_target(entry.folder, target_dir, entry.chat_id)
        _relocate_chat_folder(entry.folder, target_dir)
        writer.prune_empty_parents(pdir, entry.folder.parent)
    _update_chat_json_state(target_dir, 'active')
    new_rel = target_dir.resolve().relative_to(pdir.resolve())
    _append_event(pdir, entry.chat_id, old_rel, new_rel, 'active', 'restored by user')
    return target_dir


def restore_state_chat(db: Path, entry: StateChatEntry, *,
                       local_subdir: str | None = None) -> Path | None:
    """Restore an `_Archived` or `_Deleted` chat back into active folders."""
    pdir = _provider_dir_for_entry(db, entry, local_subdir)
    sync = SyncState(pdir, entry.provider)
    rec = sync.known(entry.chat_id)
    if rec is None:
        payload = writer.read_chat_json(entry.folder) or {}
        sync.mark(entry.chat_id, payload.get('provider_updated_at'), str(entry.md),
                  title=entry.title, project=payload.get('project'), state=entry.state,
                  computer=payload.get('computer') or KEEP)
    elif not _recorded_matches_folder(pdir, rec, entry.chat_id, entry.folder):
        return _relocate_untracked_state_chat(pdir, entry)
    return move_chat_folder(pdir, sync, entry.chat_id, 'active', reason='restored by user')


def _remove_chat_files(folder: Path) -> None:
    """Delete the files directly inside a chat folder, then the folder if it is empty.

    These are the chat's Markdown, `chat.json`, `raw.json` and saved media.
    Subfolders are never removed: they hold other chats (a project named like
    a chat saves its chats inside that chat's folder) or folders the owner
    added, and neither was chosen for deletion."""
    for entry in folder.iterdir():
        if not entry.is_dir():
            entry.unlink()
    with contextlib.suppress(OSError):  # not empty: subfolders remain
        folder.rmdir()


def delete_state_chat_permanently(db: Path, entry: StateChatEntry, *,
                                  local_subdir: str | None = None) -> bool:
    """Permanently delete a confirmed `_Archived` or `_Deleted` chat.

    Removes the chat's own files and its folder. Chats and folders inside that
    folder are left untouched."""
    pdir = _provider_dir_for_entry(db, entry, local_subdir)
    if not entry.folder.is_dir() or not writer._inside(entry.folder, pdir):
        return False
    rel = entry.folder.resolve().relative_to(pdir.resolve())
    if not rel.parts or rel.parts[0] not in (ARCHIVED_DIR, DELETED_DIR):
        return False
    _remove_chat_files(entry.folder)
    writer.prune_empty_parents(pdir, entry.folder.parent)
    sync = SyncState(pdir, entry.provider)
    rec = sync.known(entry.chat_id)
    if rec is None or not isinstance(rec.get('md'), str) or _recorded_matches_folder(
            pdir, rec, entry.chat_id, entry.folder):
        sync.forget(entry.chat_id)
    _append_event(pdir, entry.chat_id, rel, rel, 'permanently_deleted',
                  'deleted permanently by user')
    return True
