"""Codex provider: threads read from this computer.

Codex (its IDE extension, command line and desktop app) keeps each thread on
the computer it ran on, under ~/.codex (CODEX_HOME moves it; RECLAIM_CODEX_DIR
names another folder for this app):

  sessions/YYYY/MM/DD/rollout-<time>-<thread>.jsonl[.zst]
                         a thread's events, one JSON record per line (zstd-
                         compressed by recent versions); a long thread goes on
                         in further files named `…-<thread>_<part>`
  archived_sessions/     the same, for threads archived in Codex
  state_5.sqlite         table `threads`: names, folders, archived, subagents
  session_index.jsonl    thread names

Each `event_msg` record of type `item_completed` holds one item as Codex
shows it: a user or agent message, a command it ran, a file change, a tool
call, a web search. Those make the saved conversation; the other records
(model input, token counts, settings) are skipped.

The files are only read. A thread missing from the folder is not treated as
deleted; an archived one moves to `_Archived/`.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from ..core import engine
from ..core.events import emit
from ..core.filecache import FileCache
from ..core.model import Chat
from . import sqlite_files
from .agent_transcript import (Transcript, code, file_name, first_line_title,
                               project_name, short)

if sys.version_info >= (3, 14):
    from compression import zstd
else:  # Python 3.12 and 3.13: the backport of the same module, installed only there
    from backports import zstd  # pyright: ignore[reportMissingImports]

PROVIDER = 'codex'
ENV_DIR = 'RECLAIM_CODEX_DIR'
WHO = 'Codex'
_TEXT_LIMIT = 2000  # characters of a command's output kept in raw.json
_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_STATE_DB = 'state_5.sqlite'
_LONG_FIELDS = ('aggregated_output', 'formatted_output', 'stdout', 'stderr', 'result')
TASK = 'TaskMessage'  # a message another agent sent a subagent (not a Codex item type)
ENCRYPTED = '*A message from another agent; Codex keeps its text encrypted.*'
_FERNET = 'gAAAAA'    # how an encrypted message starts
# The header Codex puts on a message between agents.
_HEADER = re.compile(r'\A(?:(?:Message Type|Task name|Sender|Recipient):[^\n]*\n)+(?:Payload:[ \t]*\n?)?')


def data_dir() -> Path:
    """Where the threads are: RECLAIM_CODEX_DIR, else Codex's own folder
    (CODEX_HOME, else ~/.codex)."""
    override = os.environ.get(ENV_DIR, '').strip() or os.environ.get('CODEX_HOME', '').strip()
    return Path(override).expanduser() if override else Path.home() / '.codex'


def iter_records(path: Path, state: dict) -> Iterator[dict]:
    """The file's records, read and decompressed one line at a time (a thread
    can be hundreds of megabytes). `state['complete']` becomes False when a
    line or the end of the file cannot be read: a file Codex is still writing
    may end in the middle of a record or a compressed frame."""
    try:
        with (zstd.open(path, 'rt', encoding='utf-8', errors='replace')
              if path.suffix == '.zst' else
              open(path, encoding='utf-8', errors='replace')) as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    state['complete'] = False
                    continue
                if isinstance(record, dict):
                    yield record
    except (EOFError, zstd.ZstdError):
        state['complete'] = False


def read_lines(path: Path) -> tuple[list[dict], bool]:
    """All of the file's records, and whether all of it could be read."""
    state = {'complete': True}
    records = list(iter_records(path, state))
    return records, state['complete']


@dataclass
class Thread:
    """One thread as the listing found it."""
    id: str
    files: list[Path]
    title: str
    project: str | None
    updated_at: str
    archived: bool = False
    cwd: str = ''
    parent: str = ''        # the thread that started a subagent
    parent_title: str = ''
    agent_path: str = ''    # a subagent's address, to which its tasks are sent


def _thread_files(root: Path) -> dict[str, list[Path]]:
    """Each thread's rollout files, in the order they were written."""
    found: dict[str, list[Path]] = defaultdict(list)
    for folder in ('sessions', 'archived_sessions'):
        for path in (root / folder).rglob('rollout-*.jsonl*'):
            ids = _UUID.findall(path.name)
            if ids and path.suffix in ('.jsonl', '.zst'):
                found[ids[0]].append(path)
    return {tid: sorted(paths, key=lambda p: p.name) for tid, paths in found.items()}


def _index(root: Path) -> dict[str, dict]:
    """What Codex's own index says about each thread ({} when it cannot be read)."""
    rows: dict[str, dict] = {}
    db = root / _STATE_DB
    if db.is_file():
        try:
            with sqlite_files.reading(db, WHO) as con:
                for row in con.execute('SELECT * FROM threads'):
                    rows[row['id']] = dict(row)
        except RuntimeError as exc:
            emit(None, 'warning', PROVIDER, message=f'{exc}; names and folders are read from '
                                                    'the threads themselves')
    names = root / 'session_index.jsonl'
    if names.is_file():
        for line in names.read_text(encoding='utf-8', errors='replace').splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get('id') and entry.get('thread_name'):
                rows.setdefault(entry['id'], {}).setdefault('index_name', entry['thread_name'])
    return rows


def _subagent(row: dict, meta: dict) -> dict:
    """The subagent spawn a thread came from ({} for a thread the user started)."""
    source = row.get('source', meta.get('source'))
    if isinstance(source, str) and source.startswith('{'):
        try:
            source = json.loads(source)
        except ValueError:
            return {}
    spawn = ((source or {}).get('subagent') or {}) if isinstance(source, dict) else {}
    return spawn.get('thread_spawn') or {} if isinstance(spawn, dict) else {}


def _first_meta(path: Path) -> dict:
    records = iter_records(path, {'complete': True})
    return next((r.get('payload') or {} for r in records if r.get('type') == 'session_meta'), {})


def _title(row: dict, spawn: dict) -> str:
    if spawn:
        task = file_name(str(spawn.get('agent_path') or '')).replace('_', ' ')
        who = spawn.get('agent_nickname') or 'subagent'
        return f'{who}: {task} (subagent)' if task else f'{who} (subagent)'
    for key in ('name', 'index_name', 'title', 'first_user_message'):
        if isinstance(row.get(key), str) and row[key].strip():
            return first_line_title(row[key])
    return ''


def _version(files: list[Path], row: dict) -> str:
    sizes = sum(p.stat().st_size for p in files)
    updated = row.get('updated_at_ms') or row.get('updated_at') or ''
    return f'{updated} · {len(files)} file(s) · {sizes} bytes'


def _has_turns(files: list[Path], agent_path: str) -> bool:
    """True if any completed item produces a visible turn, or reading was incomplete."""
    transcript = ThreadTranscript()
    state = {'complete': True}
    for path in files:
        for record in iter_records(path, state):
            item = _item(record, agent_path)
            if item is not None:
                transcript.add(item)
                if any(not t.thought for t in transcript.turns()):
                    return True
    return not state['complete']


def _thread_has_turns(files: list[Path], agent_path: str,
                      cache: FileCache | None) -> bool:
    if cache is None:
        try:
            return _has_turns(files, agent_path)
        except OSError:
            return True
    for path in files:
        try:
            kept = cache.get(path, lambda p=path: {
                'agent_path': agent_path, 'turns': _has_turns([p], agent_path),
            })
            if isinstance(kept, dict) and kept.get('agent_path') == agent_path:
                has_turns = bool(kept.get('turns'))
            else:
                has_turns = _has_turns([path], agent_path)
        except OSError:
            return True
        if has_turns:
            return True
    return False


def list_threads(root: Path, cache: FileCache | None = None) -> list[Thread]:
    """Every thread in Codex's folders, newest first."""
    index = _index(root)
    threads: list[Thread] = []
    for tid, files in _thread_files(root).items():
        row = index.get(tid, {})
        meta = {} if row.get('cwd') else _first_meta(files[0])
        spawn = _subagent(row, meta)
        agent_path = str(spawn.get('agent_path') or '')
        if not _thread_has_turns(files, agent_path, cache):
            continue
        cwd = str(row.get('cwd') or meta.get('cwd') or '')
        archived = bool(row.get('archived')) or any(p.parent.name == 'archived_sessions'
                                                    for p in files)
        threads.append(Thread(id=tid, files=files, title=_title(row, spawn), cwd=cwd,
                              project=project_name(cwd), updated_at=_version(files, row),
                              archived=archived, parent=str(spawn.get('parent_thread_id') or ''),
                              agent_path=agent_path))
    if cache is not None:
        cache.save()
    titles = {t.id: t.title for t in threads}
    for thread in threads:
        thread.parent_title = titles.get(thread.parent, '')
    return sorted(threads, key=lambda t: t.updated_at, reverse=True)


def _image(url: str) -> bytes:
    if not url.startswith('data:') or ';base64,' not in url:
        return b''
    try:
        return base64.b64decode(url.split(';base64,', 1)[1], validate=True)
    except (ValueError, binascii.Error):
        return b''


def _diff_counts(diff: str) -> str:
    lines = diff.splitlines()
    added = sum(1 for x in lines if x.startswith('+') and not x.startswith('+++'))
    removed = sum(1 for x in lines if x.startswith('-') and not x.startswith('---'))
    return f'(+{added} −{removed})'


def change_lines(changes: dict) -> list[str]:
    """A line per file a change touched."""
    lines = []
    for path, entry in (changes or {}).items():
        change = entry if isinstance(entry, dict) else {}
        kind, name = change.get('type'), code(file_name(path))
        if kind == 'add':
            lines.append(f'Created {name}')
        elif kind == 'delete':
            lines.append(f'Deleted {name}')
        elif change.get('move_path'):
            lines.append(f'Moved {name} to {code(file_name(change["move_path"]))}')
        else:
            lines.append(f'Edited {name} {_diff_counts(str(change.get("unified_diff") or ""))}')
    return lines


def _command(item: dict) -> str:
    argv = item.get('command') or []
    script = argv[-1] if isinstance(argv, list) and argv else str(argv)
    line = f'Ran {code(short(script))}'
    if item.get('status') == 'failed':
        line += f' (failed, exit {item.get("exit_code")})'
    return line


def _search(item: dict) -> str:
    query = item.get('query') or ' · '.join((item.get('action') or {}).get('queries') or [])
    return f'Searched the web for “{short(str(query))}”'


def action_lines(item: dict) -> list[str]:
    """The lines for one action item; [] for items Codex shows no line for."""
    kind = item.get('type')
    if kind == 'CommandExecution':
        return [_command(item)]
    if kind == 'FileChange':
        return change_lines(item.get('changes') or {})
    if kind == 'McpToolCall':
        failed = ' (failed)' if item.get('status') == 'failed' else ''
        return [f'Used {item.get("server")} {item.get("tool")}{failed}']
    if kind == 'WebSearch' or (kind == 'Extension' and item.get('kind') == 'web.search'):
        return [_search(item)]
    if kind == 'ImageView':
        return [f'Viewed {code(file_name(str(item.get("path") or "")))}']
    if kind == 'SubAgentActivity' and item.get('kind') in ('started', 'completed'):
        task = file_name(str(item.get('agent_path') or '')).replace('_', ' ')
        return [f'Started a subagent: {task}' if item['kind'] == 'started'
                else f'Subagent finished: {task}']
    return []


class ThreadTranscript(Transcript):
    """The turns of a Codex thread, from its completed items. In a subagent's
    thread, the messages the thread that started it sent (its task, and any
    later ones) are user turns that say where they came from."""

    def __init__(self, parent_title: str | None = None) -> None:
        super().__init__()
        self.parent_label = (f'*From the thread “{parent_title}”:*' if parent_title
                             else '*From the thread that started this one:*')

    def add(self, item: dict) -> None:
        kind = item.get('type')
        if kind == TASK:
            text = _HEADER.sub('', str(item.get('text') or '')).strip()
            self.user(f'{self.parent_label}\n\n{text or ENCRYPTED}')
        elif kind == 'UserMessage':
            self._user(item.get('content') or [])
        elif kind == 'AgentMessage':
            self.say('\n\n'.join(str(c.get('text') or '') for c in item.get('content') or []
                                 if isinstance(c, dict)))
        elif kind == 'Reasoning':
            self.thought()
        else:
            for line in action_lines(item):
                self.action(line)

    def _user(self, content: list) -> None:
        parts = [c for c in content if isinstance(c, dict)]
        text = '\n\n'.join(str(c.get('text') or '') for c in parts if c.get('type') == 'text')
        images = [_image(str(c.get('image_url') or '')) for c in parts if c.get('type') == 'image']
        self.user(text, [i for i in images if i])


def _item(record: dict, agent_path: str) -> dict | None:
    """The item a record completes; for a subagent, also a message sent to it."""
    payload = record.get('payload') or {}
    kind = (record.get('type'), payload.get('type'))
    if kind == ('event_msg', 'item_completed'):
        item = payload.get('item')
        return item if isinstance(item, dict) else None
    if kind == ('response_item', 'agent_message') and agent_path \
            and payload.get('recipient') == agent_path:
        text = '\n\n'.join(str(c.get('text') or '') for c in payload.get('content') or []
                            if isinstance(c, dict) and c.get('type') == 'input_text')
        return {'type': TASK, 'id': payload.get('id'), 'author': payload.get('author'),
                'text': text}
    return None


def _trimmed(item: dict) -> dict:
    """The item with a command's or tool's long output cut to what raw.json keeps."""
    return {key: value[:_TEXT_LIMIT] if key in _LONG_FIELDS and isinstance(value, str) else value
            for key, value in item.items()}


def items(records: Iterable[dict], agent_path: str = '') -> list[dict]:
    """The completed items, in order, each once (a long thread's next file
    may repeat the records where the last one ended), output shortened."""
    seen: set[str] = set()
    out = []
    for record in records:
        item = _item(record, agent_path)
        if item is None:
            continue
        key = str(item.get('id') or f'#{len(out)}')
        if key not in seen:
            seen.add(key)
            out.append(_trimmed(item))
    return out


def raw_item(item: dict) -> dict:
    """An item for raw.json: long output and images shortened."""
    out = {}
    for key, value in _trimmed(item).items():
        if key == 'content' and isinstance(value, list):
            out[key] = [{'type': 'image', 'bytes': len(_image(str(c.get('image_url') or '')))}
                        if isinstance(c, dict) and c.get('type') == 'image' else c for c in value]
        else:
            out[key] = value
    return out


def _records(thread: Thread, state: dict) -> Iterator[dict]:
    """The records of all the thread's files, in order, read as they are used."""
    for path in thread.files:
        yield from iter_records(path, state)


_TO_SUBAGENT = ('spawn_agent', 'followup_task', 'send_message')


def _agent_name(path: str) -> str:
    return path.rstrip('/').rsplit('/', 1)[-1]


def told(parent: Thread) -> dict[str, list[str]]:
    """What `parent` told each of its subagents, by name, in order ('' for a
    message whose text is encrypted, as recent versions keep it: the
    subagent's own file then has only its header). One pass over the parent
    serves all its subagents."""
    messages: dict[str, list[str]] = defaultdict(list)
    seen: set[str] = set()
    for record in _records(parent, {'complete': True}):
        payload = record.get('payload') or {}
        if record.get('type') != 'response_item' or payload.get('name') not in _TO_SUBAGENT:
            continue
        call = str(payload.get('call_id') or payload.get('id') or '')
        if call and call in seen:  # a later file repeats where the last one ended
            continue
        seen.add(call)
        try:
            args = json.loads(payload.get('arguments') or '{}')
        except ValueError:
            continue
        if not isinstance(args, dict):
            continue
        target = str(args.get('task_name') or args.get('target') or '')
        message = str(args.get('message') or '')
        messages[_agent_name(target)].append('' if message.startswith(_FERNET) else message)
    return dict(messages)


def _fill_tasks(found: list[dict], parent: Thread | None, agent_path: str,
                messages: dict[str, list[str]] | None) -> None:
    """Gives each message the parent sent this subagent its text."""
    if parent is None:
        return
    if messages is None:
        messages = told(parent)
    texts = iter(messages.get(_agent_name(agent_path), []))
    from_parent = parent.agent_path or '/root'
    for item in found:
        if item['type'] == TASK and item.get('author') == from_parent:
            item['text'] = next(texts, '') or item['text']


def read_chat(thread: Thread, parent: Thread | None = None,
              messages: dict[str, list[str]] | None = None) -> tuple[Chat, dict, bool]:
    """The thread's chat, its raw.json, and whether every file could be read.
    `messages`: what the parent told its subagents (`told`), when known."""
    state = {'complete': True}
    meta: dict = {}

    def records() -> Iterator[dict]:
        for record in _records(thread, state):
            if not meta and record.get('type') == 'session_meta':
                meta.update(record.get('payload') or {})
            yield record

    found = items(records(), thread.agent_path)
    complete = state['complete']
    _fill_tasks(found, parent, thread.agent_path, messages)
    transcript = ThreadTranscript(thread.parent_title if thread.parent else None)
    for item in found:
        transcript.add(item)
    title = thread.title or first_line_title(next(
        (str(c.get('text') or '') for i in found if i.get('type') == 'UserMessage'
         for c in i.get('content') or [] if isinstance(c, dict) and c.get('text')), ''))
    source = (f'{WHO}, subagent thread {thread.id} of thread {thread.parent}' if thread.parent
              else f'{WHO}, thread {thread.id}')
    chat = Chat(id=thread.id, title=title or '(untitled)', source_url=source,
                turns=transcript.turns(), provider=PROVIDER, project=thread.project)
    if not chat.visible_turns():
        raise RuntimeError('the thread has no messages to save')
    raw = {'thread': {'id': thread.id, 'cwd': thread.cwd, 'archived': thread.archived,
                      'parent': thread.parent or None,
                      'files': [p.name for p in thread.files],
                      'cli_version': meta.get('cli_version'), 'originator': meta.get('originator')},
           'items': [raw_item(i) for i in found]}
    return chat, raw, complete


class Codex(engine.Provider):
    name = PROVIDER
    folder = 'Codex'
    description = 'Save Codex threads from this computer (no browser).'
    noun = 'threads'
    pace = 0.0
    uses_browser = False
    listing_complete = False  # a thread missing here is not known to be deleted

    def present(self) -> bool:
        return (data_dir() / 'sessions').is_dir()

    def open(self, page):
        root = data_dir()
        if not (root / 'sessions').is_dir():
            raise RuntimeError(
                f'Codex threads were not found in {root / "sessions"}. Codex creates that '
                'folder with the first thread; if it keeps them elsewhere, set '
                f'{ENV_DIR} (or Codex\'s CODEX_HOME) to its folder.')
        return SimpleNamespace(root=root, threads=None)

    def _threads(self, s) -> list[Thread]:
        if s.threads is None:
            s.threads = list_threads(s.root, FileCache('codex-threads', version=3))
        return s.threads

    def listing_text(self) -> str:
        return 'Reading Codex threads on this computer...'

    def checked_text(self, refs: list[engine.ChatRef]) -> str:
        return f'{len(refs)} {self.noun} found on this computer'

    def _ref(self, thread: Thread) -> engine.ChatRef:
        return engine.ChatRef(id=thread.id, title=thread.title, updated_at=thread.updated_at,
                              data=thread, project=thread.project,
                              state='archived' if thread.archived else 'active')

    def listing(self, s) -> list[engine.ChatRef]:
        return [self._ref(t) for t in self._threads(s)]

    def archived_listing(self, s) -> list[engine.ChatRef]:
        return [self._ref(t) for t in self._threads(s) if t.archived]

    def from_url(self, s, url: str) -> engine.ChatRef:
        match = _UUID.search(url.lower())
        if not match:
            raise ValueError('give a Codex thread id (or the path of its rollout file)')
        wanted = match.group(0)
        for thread in self._threads(s):
            if thread.id == wanted:
                return self._ref(thread)  # an archived thread stays archived
        if wanted in _thread_files(s.root):
            raise RuntimeError(f'Codex thread {wanted} has no messages to save')
        raise RuntimeError(f'Codex has no thread {wanted} on this computer')

    def fetch(self, s, ref: engine.ChatRef) -> engine.Fetched:
        thread = ref.data if isinstance(ref.data, Thread) else self.from_url(s, ref.id).data
        parent = next((t for t in self._threads(s) if t.id == thread.parent), None)
        messages = None
        if parent is not None:  # read each parent once, however many subagents it has
            cache = s.__dict__.setdefault('told', {})
            if parent.id not in cache:
                cache[parent.id] = told(parent)
            messages = cache[parent.id]
        chat, raw, complete = read_chat(thread, parent, messages)
        version = None
        if not complete:  # a version of its own makes the next update read it again
            emit(None, 'warning', PROVIDER, chat.title, message=(
                'the end of the thread is still being written; what is complete was saved, '
                'and the next update reads it again'))
            version = f'{ref.updated_at} · partly read'
        return engine.Fetched(chat, raw=raw, version=version,
                              detail=f'items: {len(raw["items"])}')


SPEC = Codex()


if __name__ == '__main__':
    raise SystemExit(SPEC.main())
