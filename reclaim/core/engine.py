"""The provider engine: everything the providers do the same way.

A provider knows only its service: how to log in, list its chats, turn a
chat URL into a reference and fetch one chat (see `Provider`). The engine
does the rest identically for all of them: command-line options, the title,
`--skip` and `--limit` filters, `--list` and `--dry-run`, skipping unchanged
chats, saving each chat (folder, raw.json, sync record), progress events
(never printed output: see events.py), the run manifest and the exit code. A
fix made here reaches every provider.
"""

from __future__ import annotations

import argparse
import contextlib
import re
import sys
import threading
import time
import traceback
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import config, database, retry
from .events import EventSink, emit, locked_sink, resolve, routed
from .manifest import (KEEP, SyncState, finish_run, report_dry_run, save_chat, stats_text,
                       this_computer)
from .model import Chat

if TYPE_CHECKING:  # lifecycle imports this module, so only the type is imported here
    from .lifecycle import PlannedMove

_stop = threading.local()

# Files a provider could not save in the chat being fetched (see `missed`).
_MISSED: ContextVar[list[str] | None] = ContextVar('missed_files', default=None)
MISSED_ATTEMPTS = 3  # updates that try again to save a chat's missing files
_ATTEMPT = re.compile(r' · \d+ files? not saved \((\d+) of \d+\)$')


def missed(provider: str, what: str) -> None:
    """One of the chat's files could not be downloaded or read this time;
    `what` names it, with the reason when known ('image chart.png (HTTP 503)').

    The provider saves the chat without it (as a link, or a note) and goes on.
    During an update the engine then warns once for the chat and records a
    version that the next update sees as changed, so it tries again, for at
    most MISSED_ATTEMPTS updates. Elsewhere (a capture, an offline parse)
    it is a warning."""
    found = _MISSED.get()
    if found is None:
        emit(None, 'warning', provider, message=f'could not save {what}')
    else:
        found.append(what)


def _missed_version(name: str, ref: ChatRef, version, sync: SyncState, missing: list[str],
                    title: str, sink: EventSink):
    """The version to record for a chat saved without some of its files: one
    the next update sees as changed, until MISSED_ATTEMPTS updates have tried."""
    shown = ', '.join(missing[:5]) + (f' and {len(missing) - 5} more' if len(missing) > 5 else '')
    them = 'it' if len(missing) == 1 else 'them'
    previous = (sync.known(ref.id) or {}).get('updated_at')
    found = (_ATTEMPT.search(previous) if isinstance(previous, str)
             and previous.startswith(f'{version} · ') else None)
    attempt = (int(found.group(1)) if found else 0) + 1
    if attempt > MISSED_ATTEMPTS:
        emit(sink, 'warning', name, title, message=(
            f'could not save {shown} in {MISSED_ATTEMPTS} updates; the chat is saved without '
            f'{them} (Re-download all chats tries again)'))
        return version
    emit(sink, 'warning', name, title, message=(
        f'could not save {shown} this time; the chat was saved without {them}, and the next '
        f'update tries again ({attempt} of {MISSED_ATTEMPTS})'))
    files = '1 file' if len(missing) == 1 else f'{len(missing)} files'
    return f'{version} · {files} not saved ({attempt} of {MISSED_ATTEMPTS})'


@contextmanager
def stoppable(event: threading.Event) -> Iterator[threading.Event]:
    """Allow `event.set()` from another thread to stop a run after the current chat."""
    previous = getattr(_stop, 'event', None)
    _stop.event = event
    try:
        yield event
    finally:
        _stop.event = previous


def should_stop(stop: threading.Event | None = None) -> bool:
    """True when the active run (or explicit stop event) has been asked to stop."""
    active = stop if stop is not None else getattr(_stop, 'event', None)
    return bool(active is not None and active.is_set())


@dataclass
class ChatRef:
    """One chat as the provider lists it."""
    id: str                # the id its sync record uses
    title: str = ''
    updated_at: Any = None  # the provider's own timestamp, if it has one
    data: Any = None       # the provider's listing entry, handed back to fetch()
    project: str | None = None
    state: str = 'active'
    listed: bool = True    # False for a chat taken from a URL: its project is not known

    def listed_project(self):
        """The project for comparing with the sync record: the listing's (None
        when the chat is in no project), or KEEP for a chat taken from a URL."""
        return self.project if self.listed else KEEP


def is_listing_complete(provider: Provider, session) -> bool:
    """Whether `provider.listing(session)` covers every chat on the service."""
    return bool(getattr(session, 'listing_complete', getattr(provider, 'listing_complete', True)))


@dataclass
class Fetched:
    """One downloaded chat."""
    chat: Chat
    raw: Any = None        # saved as raw.json unless --no-raw
    detail: str = ''       # shown under the chat with --log, e.g. 'images: 2'
    extra: dict = field(default_factory=dict)  # added to the chat's manifest entry
    # Recorded instead of the listing's timestamp when set: a chat saved without
    # a part that could not be read records a version the next update sees as changed.
    version: Any = None


class Provider:
    """What a provider supplies. Subclasses set the attributes and implement
    `open`, `listing`, `from_url` and `fetch`."""

    name = ''              # command name and sync-record name: reclaim <name>
    folder = ''            # the provider's folder inside the database
    description = ''       # first line of `reclaim <name> --help`
    noun = 'chats'         # what the service calls its chats, in messages
    pace = 0.3             # minimum start-to-start spacing between downloads, in seconds
    max_concurrency = 1    # concurrent chat downloads inside this provider
    uses_browser = True    # False: reads files on this computer; `open` gets no page

    def open(self, page, /) -> Any:
        """Log in if needed; return the session handed to the other methods."""
        raise NotImplementedError

    def listing(self, session, /) -> list[ChatRef]:
        raise NotImplementedError

    def from_url(self, session, url: str, /) -> ChatRef:
        raise NotImplementedError

    def fetch(self, session, ref: ChatRef, /) -> Fetched:
        raise NotImplementedError

    def listing_text(self) -> str:
        return f'Listing {self.noun}...'

    def found_text(self, refs: list[ChatRef], /) -> str:
        return f'Found {len(refs)} {self.noun}'

    def checked_text(self, refs: list[ChatRef], /) -> str:
        """The result of a live check (Diagnostics)."""
        return f'logged in · {len(refs)} {self.noun} listed'

    def present(self) -> bool:
        """Whether this computer has what the provider reads. When the settings
        name no providers, only present ones run; a web service always is."""
        return True

    # The command and the run, the same for every provider: a provider module
    # needs only its `SPEC` (`python -m reclaim.providers.<name>` calls `SPEC.main()`).

    def build_parser(self) -> argparse.ArgumentParser:
        return build_parser(self)

    def parse_args(self, argv=None) -> argparse.Namespace:
        return parse_args(self, argv)

    def run_session(self, page, args, sink: EventSink | None = None) -> int:
        """This provider on an already opened page (None for one that reads
        files on this computer); see the module's `run_session`."""
        return run_session(self, page, args, sink)

    def main(self, argv=None) -> int:
        return main(self, argv)


def build_parser(provider: Provider) -> argparse.ArgumentParser:
    """The options every provider command accepts (`reclaim <provider> --help`)."""
    ap = argparse.ArgumentParser(prog=f'reclaim {provider.name}',
                                 description=provider.description)
    ap.add_argument('title', nargs='?',
                    help='fetch chats whose title contains this (case-insensitive)')
    ap.add_argument('--rebuild', action='store_true',
                    help='fetch everything, overwriting local copies')
    ap.add_argument('--url', help='fetch one exact chat URL')
    ap.add_argument('--list', action='store_true',
                    help='print chat titles, no download')
    ap.add_argument('--log', action='store_true',
                    help='full per-chat log + verbose progress and timings')
    ap.add_argument('--dry-run', action='store_true',
                    help='preview what would be fetched; nothing downloaded')
    ap.add_argument('--skip', type=int, default=0,
                    help='skip the first N chats in the listing')
    ap.add_argument('--limit', type=int, default=0,
                    help='fetch at most N chats')
    ap.add_argument('--no-raw', action='store_true',
                    help='do not save media-stripped raw.json per chat')
    ap.add_argument('--only-id', action='append', dest='only_ids',
                    help='fetch only this chat id (repeatable)')
    default_out = (database.provider_dir(config.archive_root(), provider.name,
                                         local_subdir=config.local_agents_subdir())
                   if provider.name in database.PROVIDER_DIRS
                   else config.archive_root() / provider.folder)
    ap.add_argument('-o', '--output-dir', default=str(default_out))
    return ap


def parse_args(provider: Provider, argv=None) -> argparse.Namespace:
    """Parse and check options (shared by every command and the window)."""
    ap = build_parser(provider)
    args = ap.parse_args(argv)
    if args.title and args.url:
        ap.error('pass a title or --url, not both')
    return args


def select(refs: list[ChatRef], args) -> list[ChatRef]:
    """Apply the title filter, then --skip and --limit."""
    if args.title:
        refs = [r for r in refs if args.title.lower() in (r.title or '').lower()]
    if args.skip:
        refs = refs[args.skip:]
    if args.limit:
        refs = refs[:args.limit]
    return refs


def run_session(provider: Provider, page, args, sink: EventSink | None = None) -> int:
    """One provider on an already opened browser page. Returns the exit code:
    0 all saved, 1 nothing matched, 2 some chats failed. Events go to `sink`,
    else to the run's route, else to the terminal (verbose with --log)."""
    sink = resolve(sink, verbose=args.log)
    with routed(sink):  # the provider's own events (login, warnings) too
        return _session(provider, page, args, sink)


def _confirm_callback(provider: Provider, session,
                      records: dict[str, dict]) -> Callable[[str], str] | None:
    """The provider's answer for a saved chat missing from its listing. A chat
    read from another computer's files is kept: this computer cannot know."""
    confirm_api = getattr(provider, 'confirm_status', None)
    if not callable(confirm_api):
        return None
    here = this_computer()

    def confirm(cid: str) -> str:
        saved_on = (records.get(cid) or {}).get('computer')
        if saved_on and saved_on != here:
            return 'unconfirmed'
        return str(confirm_api(session, cid))
    return confirm


def _nothing(provider: Provider, args, sink: EventSink) -> int:
    """No chat to save or list. A provider reading this computer's files may
    simply have none here (Claude Code removes old sessions itself): that is
    not an error. Otherwise nothing matched what was asked (exit 1); an empty
    listing from a web service may mean its answers changed."""
    if not provider.uses_browser and not (args.title or args.url or args.skip or args.limit):
        emit(sink, 'notice', provider.name, message=f'No {provider.noun} on this computer.')
        return 0
    emit(sink, 'nothing_matched', provider.name, message='No chats matched.')
    return 1


def _move_summary(moves) -> tuple[str, str]:
    counts: dict[str, int] = {}
    labels = {'permanently_deleted': 'delete permanently'}
    for move in moves:
        label = labels.get(move.to_state) or str(move.to_state)
        counts[label] = counts.get(label, 0) + 1
    parts = ', '.join(f'{n} {state}' for state, n in sorted(counts.items()))
    titles = '\n'.join(f'  - {m.title} ({labels.get(m.to_state) or m.to_state})' for m in moves)
    return f'would move: {len(moves)} ({parts})', titles


def _emit_and_apply_lifecycle(plan, out_dir: Path, sync: SyncState, args,
                              provider: Provider, sink: EventSink, *, dry_run: bool) -> None:
    from . import lifecycle
    only = getattr(args, 'only_ids', None)
    approved = set(only) if only else None
    if dry_run or (plan.brake_triggered and not approved):
        for idx, move in enumerate(plan.moves, 1):
            emit(sink, 'chat_planned', provider.name, move.title,
                 idx, len(plan.moves), f'move ({move.to_state})', detail=move.chat_id)
    if dry_run and plan.moves:
        msg, detail = _move_summary(plan.moves)
        emit(sink, 'plan', provider.name, total=len(plan.moves), message=msg, detail=detail)
    # Explicit --only-id (e.g. GUI Review confirmation) approves braked moves;
    # unfiltered updates still stop and warn.
    if plan.brake_triggered and (dry_run or not approved):
        emit(sink, 'warning', provider.name, message=plan.brake_reason)
    if not dry_run:
        applied: list[PlannedMove] = []
        lifecycle.apply_moves(out_dir, sync, plan, approved_ids=approved, stop=should_stop,
                              applied=applied)
        _report_moves(sink, provider.name, applied)


def _plural(count: int, one: str, many: str) -> str:
    return f'{count} {one if count == 1 else many}'


def _report_moves(sink: EventSink, provider: str, applied: list[PlannedMove]) -> None:
    """Say what a run filed away, restored, or deleted; the moves themselves print nothing."""
    if not applied:
        return
    counts = Counter(move.to_state for move in applied)
    filed = counts['archived'] + counts['deleted']
    pieces = []
    if filed:
        parts = ', '.join(f'{counts[state]} as {state}' for state in ('archived', 'deleted')
                          if counts[state])
        pieces.append(f'filed {_plural(filed, "chat", "chats")} ({parts})')
    if counts['permanently_deleted']:
        pieces.append(
            f'deleted {_plural(counts["permanently_deleted"], "chat", "chats")} from database')
    if counts['active']:
        pieces.append(f'restored {_plural(counts["active"], "chat", "chats")}')
    verbs = {'archived': 'archived', 'deleted': 'deleted',
             'active': 'restored', 'permanently_deleted': 'deleted permanently'}
    titles = '\n'.join(f'  - {move.title} ({verbs[move.to_state]})' for move in applied)
    emit(sink, 'moved', provider, total=len(applied), message='; '.join(pieces), detail=titles)


def _replace_older_copies(provider: Provider, out_dir: Path, args, sink: EventSink) -> None:
    """After an update of every chat, replace older copies of a chat by the current one.

    Only when the setting is on, and only for a run that has seen the whole
    provider: a title, `--skip`, `--limit`, `--only-id` or URL run has not."""
    if (args.url or args.title or args.skip or args.limit or getattr(args, 'only_ids', None)
            or should_stop() or not config.retire_older_copies()):
        return
    from . import tidy
    try:
        replaced, kept = tidy.retire_older_copies(out_dir, provider.name)
    except OSError as exc:
        emit(sink, 'warning', provider.name,
             message=f'could not replace older copies of chats: {exc}')
        return
    if replaced:
        emit(sink, 'replaced', provider.name, total=len(replaced),
             message=(f'replaced {_plural(len(replaced), "older copy", "older copies")} of '
                      'chats that were saved in more than one folder'),
             detail='\n'.join(f'  - {copy.title}' for copy in replaced))
    if kept:
        emit(sink, 'warning', provider.name,
             message=(f'kept {_plural(len(kept), "older copy", "older copies")} of chats saved '
                      'in more than one folder: each holds something the current copy lacks '
                      '(review them under Duplicate copies in Database)'))


def _archived_refs(provider: Provider, session) -> list[ChatRef] | None:
    archived_api = getattr(provider, 'archived_listing', None)
    if not callable(archived_api):
        return None
    refs = archived_api(session)
    return [r for r in refs if isinstance(r, ChatRef)] if isinstance(refs, list) else None


def _apply_archived_ref_policy(refs: list[ChatRef], sync: SyncState | None,
                               archived_action: str, *, rebuild: bool = False,
                               braked_ids: set[str] | None = None) -> list[ChatRef]:
    out: list[ChatRef] = []
    for ref in refs:
        if ref.state != 'archived':
            out.append(ref)
            continue
        prev = sync.known(ref.id) if sync is not None else None
        if braked_ids and ref.id in braked_ids:
            # Keep braked archived chats in their previous saved state instead of
            # letting download() move them into _Archived behind the safety brake.
            out.append(replace(ref, state=str((prev or {}).get('state') or 'active')))
            continue
        if archived_action == 'delete':
            continue
        if not rebuild and sync is not None and _archived_and_saved(ref, sync):
            continue
        if archived_action == 'keep':
            out.append(replace(ref, state=str((prev or {}).get('state') or 'active')))
        else:
            out.append(ref)
    return out


def _run_lifecycle(provider: Provider, session, refs: list[ChatRef], out_dir: Path,
                   args, sink: EventSink, *, dry_run: bool) -> tuple[list[ChatRef], bool]:
    """Plan and preview/apply provider lifecycle moves during unfiltered runs."""
    on_archived = config.archived_action()
    on_deleted = config.deleted_action()
    if args.url:
        return refs, False
    if not out_dir.exists():
        return _apply_archived_ref_policy(refs, None, on_archived, rebuild=args.rebuild), False
    if args.rebuild:
        sync = SyncState(out_dir, provider.name, migrate=False)
        return _apply_archived_ref_policy(refs, sync, on_archived, rebuild=True), False
    if args.title or args.skip or args.limit:
        sync = SyncState(out_dir, provider.name, migrate=False)
        # Lifecycle reconciliation is skipped for filtered runs, so keep
        # archived refs whose state transitioned for download() to handle.
        return _apply_archived_ref_policy(refs, sync, on_archived, rebuild=True), False
    from . import lifecycle
    sync = SyncState(out_dir, provider.name, migrate=not dry_run)
    if not sync.records():
        return _apply_archived_ref_policy(refs, None, on_archived), False
    archived = _archived_refs(provider, session)
    if should_stop():
        return refs, False
    lplan = lifecycle.plan_lifecycle(
        out_dir, provider.name, refs, sync,
        archived_refs=archived,
        confirm=_confirm_callback(provider, session, sync.records()),
        stop=should_stop,
        provider_obj=provider, session=session,
        archived_action=on_archived,
        deleted_action=on_deleted,
    )
    if should_stop():
        return refs, False
    _emit_and_apply_lifecycle(lplan, out_dir, sync, args, provider, sink, dry_run=dry_run)
    only = getattr(args, 'only_ids', None)
    approved = set(only) if only else None
    braked_ids = ({m.chat_id for m in lplan.moves}
                  if (lplan.brake_triggered and not approved) else set())
    filtered = _apply_archived_ref_policy(refs, sync, on_archived, braked_ids=braked_ids)
    return filtered, bool(lplan.moves or lplan.brake_triggered)


def _archived_and_saved(ref: ChatRef, sync: SyncState) -> bool:
    """An archived chat whose saved copy is current: the lifecycle move covers
    it. One that changed before it was archived (or was saved only in part)
    is still downloaded."""
    prev = sync.known(ref.id) if ref.state == 'archived' else None
    if prev is None:
        return False
    return sync.is_unchanged(ref.id, ref.updated_at, title=ref.title or None,
                             project=ref.listed_project(), state=prev.get('state') or 'active')


def _dry_run_session(provider: Provider, session, refs: list[ChatRef], out_dir: Path,
                     args, sink: EventSink, *, skip_unchanged: bool) -> int:
    if should_stop():
        emit(sink, 'stopped', provider.name, current=0, total=len(refs),
             message=f'Stopped before reporting plan (0 of {len(refs)} {provider.noun})')
        return 0
    refs, had_lifecycle = _run_lifecycle(provider, session, refs, out_dir, args, sink, dry_run=True)
    if should_stop():
        emit(sink, 'stopped', provider.name, current=0, total=len(refs),
             message=f'Stopped before reporting plan (0 of {len(refs)} {provider.noun})')
        return 0
    if not refs and not had_lifecycle:
        return _nothing(provider, args, sink)
    sync = SyncState(out_dir, provider.name, migrate=False)
    chats = [{'id': r.id, 'title': r.title, 'project': r.listed_project(), 'state': r.state}
             for r in refs]
    return report_dry_run(chats, {r.id: r.updated_at for r in refs}, sync,
                          skip_unchanged, sink=sink, provider=provider.name)


def _session(provider: Provider, page, args, sink: EventSink) -> int:
    """Log in, list or take the URL, filter, then list, preview or download."""
    name = provider.name
    out_dir = Path(args.output_dir)
    started = time.time()
    session = provider.open(page)
    if args.url:
        refs = [replace(provider.from_url(session, args.url), listed=False)]
    else:
        emit(sink, 'listing', name, message=provider.listing_text())
        refs = provider.listing(session)
        emit(sink, 'listed', name, total=len(refs), message=provider.found_text(refs))
    refs = select(refs, args)
    if args.list:
        if not refs:
            return _nothing(provider, args, sink)
        for n, ref in enumerate(refs, 1):
            emit(sink, 'chat_listed', name, ref.title or ref.id, n, len(refs))
        emit(sink, 'notice', name, message=f'-- {len(refs)} chat(s)')
        return 0
    skip_unchanged = not args.rebuild and not args.title
    if args.dry_run:
        return _dry_run_session(provider, session, refs, out_dir, args, sink,
                                skip_unchanged=skip_unchanged)
    if should_stop():
        emit(sink, 'stopped', name, current=0, total=len(refs),
             message=f'Stopped before downloading (0 of {len(refs)} {provider.noun})')
        return 0
    refs, had_lifecycle = _run_lifecycle(provider, session, refs, out_dir, args, sink, dry_run=False)
    if should_stop():
        emit(sink, 'stopped', name, current=0, total=len(refs),
             message=f'Stopped before downloading (0 of {len(refs)} {provider.noun})')
        return 0
    if not refs and not had_lifecycle:
        return _nothing(provider, args, sink)
    out_dir.mkdir(parents=True, exist_ok=True)
    emit(sink, 'downloading', name, total=len(refs), message=f'{len(refs)} {provider.noun}')
    only = getattr(args, 'only_ids', None)
    results = download(provider, session, refs, out_dir, skip_unchanged=skip_unchanged,
                       save_raw=not args.no_raw, sink=sink,
                       only_ids=set(only) if only else None)
    _replace_older_copies(provider, out_dir, args, sink)
    return finish_run(out_dir, name, results, started, sink)


def check(provider: Provider, page, sink: EventSink | None = None) -> int:
    """Live check for diagnostics: log in and list the chats, saving nothing."""
    sink = resolve(sink)
    with routed(sink):
        session = provider.open(page)
        refs = provider.listing(session)
    emit(sink, 'checked', provider.name, message=provider.checked_text(refs))
    return 0


def capture(provider: Provider, page, url: str, destination: Path,
            sink: EventSink | None = None) -> int:
    """Record one chat's responses with its text replaced (see capture.py)."""
    from . import capture as capture_mod, retry
    sink = resolve(sink)
    error: BaseException | None = None
    got: Fetched | None = None
    with routed(sink), retry.recording() as responses:
        try:
            session = provider.open(page)
            ref = provider.from_url(session, url)
            got = provider.fetch(session, ref)
        except Exception as exc:
            error = exc
    saved = capture_mod.save(destination, provider.name, responses, error)
    if error is not None:
        emit(sink, 'warning', provider.name,
             message=f'fetch failed ({error}); the capture was still saved')
    elif got is not None and got.extra.get('path') in ('intercept', 'dom'):
        emit(sink, 'warning', provider.name,
             message=f'used {got.extra["path"]} fallback; only the direct RPC attempt was recorded')
    count = len(responses)
    noun = 'response' if count == 1 else 'responses'
    state = ', fetch failed' if error is not None else ''
    emit(sink, 'captured', provider.name,
         message=f'{count} {noun} recorded{state}', detail=str(saved))
    return 0


def _save_chat_item(provider: Provider, ref: ChatRef, index: int, total: int,
                    label: str, got: Fetched, missing: list[str], t0: float,
                    out_dir: Path, sync: SyncState, *, save_raw: bool,
                    sink: EventSink, compress_raw: bool) -> dict:
    """Save one fetched chat on the provider's single background writer thread."""
    name = provider.name
    try:
        version = ref.updated_at if got.version is None else got.version
        if missing:
            version = _missed_version(name, ref, version, sync, missing,
                                      got.chat.title or label, sink)
        stats = save_chat(got.chat, out_dir, sync, ref.id, version,
                          got.raw if save_raw else None, sink=sink, provider=name,
                          state=ref.state, compress_raw=compress_raw,
                          computer=KEEP if provider.uses_browser else this_computer())
        detail = got.detail or f'assets: {stats["images"] + stats["docs"]}'
        elapsed = time.time() - t0
        emit(sink, 'chat_completed', name, got.chat.title or label, index, total,
             stats_text(stats), f'{detail} · {elapsed:.1f}s')
        return {'id': ref.id, 'title': got.chat.title, 'ok': True, **got.extra,
                'duration_s': round(elapsed, 1),
                **{k: stats[k] for k in ('turns', 'chars', 'images', 'docs')}}
    except Exception as exc:
        emit(sink, 'error', name, label, index, total, str(exc), traceback.format_exc())
        return {'id': ref.id, 'title': label, 'ok': False, 'error': str(exc)}


def _download_one(provider: Provider, session, ref: ChatRef, index: int, total: int,
                  out_dir: Path, sync: SyncState, *, save_raw: bool,
                  sink: EventSink, compress_raw: bool = False) -> dict:
    """Fetch and save one chat; a failing chat keeps its sync record untouched."""
    name = provider.name
    label = ref.title or ref.id
    t0 = time.time()
    try:
        collected = _MISSED.set([])
        try:
            got = provider.fetch(session, ref)
            missing = list(_MISSED.get() or [])
        finally:
            _MISSED.reset(collected)
    except Exception as exc:
        emit(sink, 'error', name, label, index, total, str(exc), traceback.format_exc())
        return {'id': ref.id, 'title': label, 'ok': False, 'error': str(exc)}
    return _save_chat_item(provider, ref, index, total, label, got, missing, t0,
                           out_dir, sync, save_raw=save_raw, sink=sink,
                           compress_raw=compress_raw)


def _fetch_chat_item(provider: Provider, session, ref: ChatRef, index: int, total: int,
                     label: str, limiter: Any, sink: EventSink
                     ) -> tuple[Fetched | None, list[str], float, dict | None]:
    """Fetch one chat while holding a limiter slot, releasing it before disk I/O."""
    t0 = time.time()
    try:
        collected = _MISSED.set([])
        try:
            got = provider.fetch(session, ref)
            missing = list(_MISSED.get() or [])
        finally:
            _MISSED.reset(collected)
        return got, missing, t0, None
    except Exception as exc:
        emit(sink, 'error', provider.name, label, index, total, str(exc), traceback.format_exc())
        return None, [], t0, {'id': ref.id, 'title': label, 'ok': False, 'error': str(exc)}
    finally:
        limiter.release()


def _drain_futures(futures: list[Future[Any]]) -> None:
    for fut in futures:
        fut.result()


def _enqueue_save(save_pool: ThreadPoolExecutor, save_sem: threading.Semaphore,
                  save_futures: list[Future[Any]], save_lock: threading.Lock,
                  record: Callable[[int, dict], None],
                  snapshot: Any, provider: Provider, ref: ChatRef, index: int,
                  total: int, label: str, got: Fetched, missing: list[str], t0: float,
                  out_dir: Path, sync: SyncState, *, save_raw: bool,
                  sink: EventSink, compress_raw: bool) -> None:
    save_sem.acquire()

    def task() -> None:
        try:
            res = _save_chat_item(provider, ref, index, total, label, got, missing, t0,
                                  out_dir, sync, save_raw=save_raw, sink=sink,
                                  compress_raw=compress_raw)
            record(index, res)
        finally:
            save_sem.release()

    with save_lock:
        save_futures.append(save_pool.submit(snapshot.run, task))


def _dispatch_download(provider: Provider, session, refs: list[ChatRef], out_dir: Path,
                       sync: SyncState, *, skip_unchanged: bool, save_raw: bool,
                       compress: bool, sink: EventSink, stop: threading.Event | None,
                       max_workers: int, limiter: Any, snapshot: Any,
                       save_pool: ThreadPoolExecutor,
                       fetch_pool: ThreadPoolExecutor | None) -> list[dict]:
    name = provider.name
    total = len(refs)
    results_lock = threading.Lock()
    results_by_index: dict[int, dict] = {}
    save_lock = threading.Lock()
    save_futures: list[Future[Any]] = []
    fetch_futures: list[Future[Any]] = []
    save_sem = threading.Semaphore(max(4, max_workers * 2))

    def record(index: int, item: dict) -> None:
        with results_lock:
            results_by_index[index] = item

    def run_fetch(i: int, ref: ChatRef, label: str) -> None:
        got, missing, t0, err = _fetch_chat_item(
            provider, session, ref, i, total, label, limiter, sink)
        if err is not None:
            record(i, err)
            return
        assert got is not None
        _enqueue_save(save_pool, save_sem, save_futures, save_lock, record,
                      snapshot, provider, ref, i, total, label, got, missing, t0,
                      out_dir, sync, save_raw=save_raw, sink=sink, compress_raw=compress)

    try:
        for i, ref in enumerate(refs, 1):
            if should_stop(stop):
                emit(sink, 'stopped', name, current=i - 1, total=total,
                     message=f'Stopped after {i - 1} of {total} {provider.noun}')
                break
            label = ref.title or ref.id
            if skip_unchanged and sync.is_unchanged(
                    ref.id, ref.updated_at, title=ref.title or None,
                    project=ref.listed_project(), state=ref.state):
                emit(sink, 'chat_started', name, label, i, total)
                emit(sink, 'chat_skipped', name, label, i, total, 'skip (unchanged)')
                continue
            if not limiter.acquire(lambda: should_stop(stop)):
                emit(sink, 'stopped', name, current=i - 1, total=total,
                     message=f'Stopped after {i - 1} of {total} {provider.noun}')
                break
            emit(sink, 'chat_started', name, label, i, total)
            if fetch_pool is not None:
                fetch_futures.append(fetch_pool.submit(snapshot.run, run_fetch, i, ref, label))
            else:
                run_fetch(i, ref, label)
    finally:
        _drain_futures(fetch_futures)
        _drain_futures(save_futures)
    return [results_by_index[i] for i in sorted(results_by_index)]


def download(provider: Provider, session, refs: list[ChatRef], out_dir: Path, *,
             skip_unchanged: bool = False, save_raw: bool = True, log: bool = False,
             sink: EventSink | None = None,
             stop: threading.Event | None = None,
             only_ids: set[str] | None = None) -> list[dict]:
    """Fetch and save `refs` with bounded fetch concurrency and pipelined disk writes.

    Reports a chat_started and then a chat_skipped, chat_completed or error
    event per chat (`log`: a verbose terminal when no sink or route is set).
    One failing chat never stops the others, and it keeps its previous sync
    record, so the next update retries it. When `stop` (or `stoppable()`) is
    set, stops cleanly before starting the next chat and drains queued saves.
    `only_ids` restricts downloads to a chosen subset of chat IDs."""
    from .concurrency import AdaptiveLimiter, ContextSnapshot

    sink = locked_sink(resolve(sink, verbose=log))
    name = provider.name
    out_dir = Path(out_dir)
    sync = SyncState(out_dir, name)
    compress = save_raw and config.compress_raw()  # read once: the run's settings
    if only_ids is not None:
        refs = [r for r in refs if r.id in only_ids]
    max_workers = max(1, int(getattr(provider, 'max_concurrency', 1)))
    limiter = AdaptiveLimiter(max_workers=max_workers, pace=provider.pace)
    with (stoppable(stop) if stop is not None else contextlib.nullcontext()), \
            routed(sink), retry.rate_limited(limiter):
        snapshot = ContextSnapshot.capture()
        save_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f'reclaim-save-{name}')
        fetch_pool = (ThreadPoolExecutor(max_workers=max_workers,
                                         thread_name_prefix=f'reclaim-fetch-{name}')
                      if max_workers > 1 else None)
        try:
            results = _dispatch_download(
                provider, session, refs, out_dir, sync,
                skip_unchanged=skip_unchanged, save_raw=save_raw, compress=compress,
                sink=sink, stop=stop, max_workers=max_workers, limiter=limiter,
                snapshot=snapshot, save_pool=save_pool, fetch_pool=fetch_pool,
            )
        finally:
            if fetch_pool is not None:
                fetch_pool.shutdown(wait=True)
            save_pool.shutdown(wait=True)
    sync.save()
    return results


def main(provider: Provider, argv=None) -> int:
    """`python -m reclaim.providers.<name>`: the same path as `reclaim <name>`.
    Without `argv`, the process arguments (an explicit [] means none)."""
    from .service import ArchiveController
    args = sys.argv[1:] if argv is None else list(argv)
    summary = ArchiveController(config.default_root()).run_cli([provider.name], args,
                                                               headers=False)
    return summary.codes[0][1] if summary.codes else 2
