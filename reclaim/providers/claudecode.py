"""Claude Code provider: sessions read from this computer.

Claude Code (in the terminal, the IDE extensions and the desktop app) keeps
each session on the computer it ran on, as a JSON Lines file under
~/.claude/projects (CLAUDE_CONFIG_DIR moves ~/.claude; RECLAIM_CLAUDE_CODE_DIR
names another folder for this app):

  projects/<folder>/<session id>.jsonl          one session: a record per line
  projects/<folder>/<session id>/subagents/
      agent-<id>.jsonl                          a subagent the session started

A record of type `user` or `assistant` holds one message (Anthropic's message
format); `uuid` and `parentUuid` link them into a chain, and the session as
Claude Code shows it is the chain that ends at its last message (a rewound or
edited prompt leaves the old branch in the file). `ai-title` (or
`custom-title`) records name the session. Many other record types (API
copies, file history, costs) are bookkeeping and are skipped.

The files are only read. Claude Code deletes sessions after some time (30
days by default), so a session missing from the folder is not treated as
deleted: its saved copy stays where it is.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from ..core import engine
from ..core.filecache import FileCache
from ..core.model import Chat
from .agent_transcript import (Transcript, code, file_name, first_line_title,
                               project_name, short)

PROVIDER = 'claudecode'
ENV_DIR = 'RECLAIM_CLAUDE_CODE_DIR'
WHO = 'Claude Code'
_TEXT_LIMIT = 2000  # characters of a tool result kept in raw.json
# The fields of a record used here, besides its message, attachment and tool result.
_KEPT = ('type', 'uuid', 'parentUuid', 'logicalParentUuid', 'timestamp', 'cwd', 'version',
         'isSidechain', 'isMeta', 'isCompactSummary', 'isVisibleInTranscriptOnly',
         'isApiErrorMessage', 'customTitle', 'aiTitle')
# Context Claude Code adds to a user message: not what the user typed.
_DROPPED = re.compile(
    r'<(system-reminder|ide_selection|ide_opened_file|ide_diagnostics|local-command-caveat|'
    r'local-command-stdout|local-command-stderr|task-notification|command-message)\b[^>]*>'
    r'.*?</\1>', re.DOTALL)
_COMMAND = re.compile(r'<command-name>(.*?)</command-name>', re.DOTALL)
_ARGS = re.compile(r'<command-args>(.*?)</command-args>', re.DOTALL)
_PASTED = re.compile(r'</?pasted_content\b[^>]*>')
_ID = re.compile(r'(agent-[0-9a-f]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})')


def data_dir() -> Path:
    """Where the sessions are: RECLAIM_CLAUDE_CODE_DIR, else Claude Code's own
    folder (CLAUDE_CONFIG_DIR, else ~/.claude)."""
    override = os.environ.get(ENV_DIR, '').strip()
    if override:
        return Path(override).expanduser()
    config_dir = os.environ.get('CLAUDE_CONFIG_DIR', '').strip()
    return Path(config_dir).expanduser() if config_dir else Path.home() / '.claude'


def _slim_block(block: dict) -> dict:
    """A tool result reduced to what is saved of it: a session can hold
    hundreds of megabytes of screenshots and command output."""
    if block.get('type') != 'tool_result':
        return block
    text = '\n'.join(str(b.get('text') or '') for b in _blocks(block.get('content'))
                     if b.get('type') == 'text')
    return {'type': 'tool_result', 'tool_use_id': block.get('tool_use_id'),
            'is_error': bool(block.get('is_error')), 'content': text[:_TEXT_LIMIT]}


def _slim(record: dict) -> dict:
    """The parts of a record that this provider uses."""
    out = {k: record[k] for k in _KEPT if k in record}
    message = record.get('message')
    if isinstance(message, dict):
        content = message.get('content')
        out['message'] = {'role': message.get('role'), 'model': message.get('model'),
                          'content': ([_slim_block(b) for b in _blocks(content)]
                                      if isinstance(content, list) else content)}
    attachment = record.get('attachment')
    if isinstance(attachment, dict):
        out['attachment'] = {k: attachment[k] for k in ('type', 'commandMode', 'prompt')
                             if k in attachment}
    result = record.get('toolUseResult')
    if isinstance(result, dict) and result.get('agentId'):
        out['toolUseResult'] = {k: result.get(k) for k in ('agentId', 'commandName')}
    return out


def read_records(path: Path) -> list[dict]:
    """The file's records, reduced to the parts used here as each line is read
    (a session's file can be gigabytes). A line that is not JSON (one being
    written) is skipped."""
    records = []
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(_slim(record))
    return records


def _conversational(record: dict, subagent: bool = False) -> bool:
    """A message of the conversation. In a session's own file, a subagent's
    messages (older versions kept them there) are marked `isSidechain`; a
    subagent's file has only those."""
    return (record.get('type') in ('user', 'assistant')
            and (subagent or not record.get('isSidechain'))
            and isinstance(record.get('message'), dict))


def _last_message(record: dict, subagent: bool) -> bool:
    """A record the session can end with: a message, or one the user sent
    while the agent was busy (a session stopped right after it ends there)."""
    if _conversational(record, subagent):
        return True
    return (record.get('type') == 'attachment' and (subagent or not record.get('isSidechain'))
            and bool(_queued(record)))


def chain(records: list[dict], subagent: bool = False) -> list[dict]:
    """The records of the session as shown: from its last message back to the
    start along `parentUuid` (across a compaction, `logicalParentUuid`)."""
    by_id = {r['uuid']: r for r in records if isinstance(r.get('uuid'), str)}
    leaf = next((r for r in reversed(records) if _last_message(r, subagent)), None)
    path, seen = [], set()
    while leaf is not None and id(leaf) not in seen:
        seen.add(id(leaf))
        path.append(leaf)
        parent = leaf.get('parentUuid') or leaf.get('logicalParentUuid')
        leaf = by_id.get(parent) if isinstance(parent, str) else None
    return path[::-1]


def user_text(text: str) -> str:
    """What the user typed: the context Claude Code wrapped around it removed,
    a slash command as `/name arguments`."""
    command = _COMMAND.search(text)
    if command:
        args = _ARGS.search(text)
        return ' '.join(x.strip() for x in (command.group(1), args.group(1) if args else '')
                        if x.strip())
    return _PASTED.sub('', _DROPPED.sub('', text)).strip()


def _image(block: dict) -> bytes:
    source = block.get('source') or {}
    if source.get('type') != 'base64':
        return b''
    try:
        return base64.b64decode(source.get('data') or '', validate=True)
    except (ValueError, binascii.Error):
        return b''


def _blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    return [b for b in content or [] if isinstance(b, dict)]


def _input_path(args: dict) -> str:
    return code(file_name(args.get('file_path') or args.get('notebook_path') or args.get('path')
                          or ''))


_PATH_VERBS = {'Read': 'Read', 'Edit': 'Edited', 'MultiEdit': 'Edited', 'NotebookEdit': 'Edited',
               'Write': 'Wrote', 'NotebookRead': 'Read'}
_TASK_TOOLS = {'TodoWrite', 'TaskCreate', 'TaskUpdate', 'TaskList', 'TaskGet'}


def action_line(name: str, args: dict) -> str:
    """One line for a tool call, close to how Claude Code lists it."""
    if name in _PATH_VERBS:
        return f'{_PATH_VERBS[name]} {_input_path(args)}'
    simple = {'Bash': lambda: f'Ran {code(short(args.get("command", "")))}',
              'Grep': lambda: f'Searched for “{short(args.get("pattern", ""))}”',
              'Glob': lambda: f'Listed files matching {code(short(args.get("pattern", "")))}',
              'WebFetch': lambda: f'Fetched {short(args.get("url", ""))}',
              'WebSearch': lambda: f'Searched the web for “{short(args.get("query", ""))}”',
              'Skill': lambda: f'Used the skill {short(args.get("skill", ""))}'}
    if name in simple:
        return simple[name]()
    if name in ('Agent', 'Task'):
        return f'Started a subagent: {short(args.get("description") or args.get("prompt", ""))}'
    if name in _TASK_TOOLS:
        return 'Updated the task list'
    if name.startswith('mcp__'):
        parts = name.split('__')
        return f'Used {" ".join(parts[1:3])}'
    return f'Used {name}'


def _queued(record: dict) -> str:
    """A message the user sent while Claude Code was busy, or ''."""
    attachment = record.get('attachment') or {}
    if attachment.get('type') != 'queued_command' or attachment.get('commandMode') != 'prompt':
        return ''
    prompt = attachment.get('prompt')
    parts = [b.get('text', '') for b in _blocks(prompt) if b.get('type') == 'text']
    return user_text('\n\n'.join(parts))


class SessionTranscript(Transcript):
    """The turns of a Claude Code session, from its chain of records. In a
    subagent's, the instructions it was started with open it, saying so."""

    def __init__(self, parent_title: str | None = None) -> None:
        super().__init__()
        self.parent_label = (f'*From the session “{parent_title}”:*' if parent_title
                             else None)

    def add(self, record: dict) -> None:
        kind = record.get('type')
        if kind == 'attachment':
            self.user(_queued(record))
        elif kind == 'user' and record.get('isMeta') and self.parent_label:
            text = user_text(SessionTranscript._text(record))
            self.user(f'{self.parent_label}\n\n{text}' if text else '')
            self.parent_label = None  # only its first message is the task
        elif kind == 'user' and not (record.get('isMeta') or record.get('isCompactSummary')
                                     or record.get('isVisibleInTranscriptOnly')):
            self._user(record['message'].get('content'))
        elif kind == 'assistant':
            if record.get('isApiErrorMessage'):
                self.error(self._text(record), WHO)
            else:
                self._assistant(record['message'].get('content'))

    @staticmethod
    def _text(record: dict) -> str:
        return '\n\n'.join(b.get('text', '') for b in _blocks(record['message'].get('content'))
                           if b.get('type') == 'text')

    def _user(self, content) -> None:
        texts, images = [], []
        for block in _blocks(content):
            kind = block.get('type')
            if kind == 'text':
                texts.append(user_text(block.get('text', '')))
            elif kind == 'image':
                images.append(_image(block))
            elif kind == 'tool_result' and block.get('is_error'):
                self.failed(str(block.get('tool_use_id', '')))
        self.user('\n\n'.join(t for t in texts if t), [i for i in images if i])

    def _assistant(self, content) -> None:
        for block in _blocks(content):
            kind = block.get('type')
            if kind == 'text':
                self.say(block.get('text', ''))
            elif kind in ('thinking', 'redacted_thinking'):
                self.thought()
            elif kind == 'tool_use':
                self.action(action_line(str(block.get('name', '')), block.get('input') or {}),
                            str(block.get('id', '')))


def _raw_block(block: dict) -> dict:
    """A content block for raw.json: images and long tool results shortened."""
    kind = block.get('type')
    if kind == 'image':
        data = (block.get('source') or {}).get('data') or ''
        return {'type': 'image', 'bytes': len(data) * 3 // 4}
    if kind == 'tool_result':
        out = _slim_block(block)
        out['text'] = out.pop('content')
        return out
    return block


def raw_record(record: dict) -> dict:
    out = {k: record.get(k) for k in ('type', 'uuid', 'parentUuid', 'timestamp')
           if record.get(k) is not None}
    if record.get('type') == 'attachment':
        out['attachment'] = {k: v for k, v in (record.get('attachment') or {}).items()
                             if k in ('type', 'commandMode', 'prompt')}
        return out
    message = record.get('message') or {}
    out['message'] = {'role': message.get('role'), 'model': message.get('model'),
                      'content': [_raw_block(b) for b in _blocks(message.get('content'))]}
    return out


@dataclass
class Session:
    """One session file as the listing found it."""
    id: str
    path: Path
    title: str
    project: str | None
    updated_at: str
    cwd: str = ''
    parent: str = ''                     # the session that started a subagent
    parent_title: str = ''
    labels: dict[str, str] = field(default_factory=dict)  # its subagents' tasks


def _title(records: list[dict], subagent: bool = False) -> str:
    """The title Claude Code shows: the last one set, else the first prompt."""
    for record in reversed(records):
        title = record.get('customTitle') or record.get('aiTitle')
        if record.get('type') in ('custom-title', 'ai-title') and isinstance(title, str) and title:
            return title
    for record in chain(records, subagent):
        if record.get('type') == 'user' and not record.get('isMeta'):
            text = ' '.join(b.get('text', '') for b in _blocks(record['message'].get('content'))
                            if b.get('type') == 'text')
            if user_text(text):
                return first_line_title(user_text(text))
    return ''


def _labels(records: list[dict]) -> dict[str, str]:
    """What the session asked each subagent to do, by the subagent's id."""
    tasks: dict[str, str] = {}
    for record in records:
        for block in _blocks((record.get('message') or {}).get('content')):
            if block.get('type') == 'tool_use' and block.get('name') in ('Agent', 'Task'):
                tasks[str(block.get('id'))] = str((block.get('input') or {}).get('description', ''))
    labels: dict[str, str] = {}
    for record in records:
        result = record.get('toolUseResult')
        if not (isinstance(result, dict) and result.get('agentId')):
            continue
        used = next((b.get('tool_use_id') for b in _blocks(record['message'].get('content'))
                     if b.get('type') == 'tool_result'), '')
        label = tasks.get(str(used)) or str(result.get('commandName') or '')
        labels[f'agent-{result["agentId"]}'] = label
    return labels


def _version(path: Path, records: list[dict]) -> str:
    last = next((r['timestamp'] for r in reversed(records) if isinstance(r.get('timestamp'), str)),
                '')
    return f'{last} · {path.stat().st_size} bytes'


def _summary(path: Path, subagent: bool) -> dict | None:
    """What the listing needs from a session file (JSON, kept in the listing's
    cache); None for a file without a conversation."""
    records = read_records(path)
    if not any(_conversational(r, subagent) for r in records):
        return None
    return {'cwd': next((r['cwd'] for r in records if isinstance(r.get('cwd'), str)), ''),
            'title': _title(records, subagent),
            'version': _version(path, records),
            'labels': {} if subagent else _labels(records)}


def _session(path: Path, summary: dict | None, parent: Session | None = None) -> Session | None:
    if summary is None:
        return None
    cwd, title = summary['cwd'], summary['title']
    if parent is not None:
        label = parent.labels.get(path.stem) or title or 'subagent'
        title = f'{label} (subagent)'
    return Session(id=path.stem, path=path, title=title or '(untitled)',
                   project=project_name(cwd) if parent is None else parent.project,
                   updated_at=summary['version'], cwd=cwd,
                   parent=parent.id if parent is not None else '',
                   parent_title=parent.title if parent is not None else '',
                   labels=dict(summary['labels']))


def list_sessions(root: Path, cache: FileCache | None = None) -> list[Session]:
    """Every session (and subagent) in the projects folder, newest first. With
    a cache, a file that has not changed since the last listing is not read."""
    def summary(path: Path, subagent: bool) -> dict | None:
        if cache is None:
            return _summary(path, subagent)
        return cache.get(path, lambda: _summary(path, subagent))

    sessions: list[Session] = []
    for path in sorted((root / 'projects').glob('*/*.jsonl')):
        session = _session(path, summary(path, False))
        if session is None:
            continue
        sessions.append(session)
        for child in sorted((path.parent / path.stem / 'subagents').glob('agent-*.jsonl')):
            sub = _session(child, summary(child, True), session)
            if sub is not None:
                sessions.append(sub)
    if cache is not None:
        cache.save()
    return sorted(sessions, key=lambda s: s.updated_at, reverse=True)


def read_chat(session: Session) -> tuple[Chat, dict]:
    records = read_records(session.path)
    path = chain(records, bool(session.parent))
    transcript = SessionTranscript(session.parent_title if session.parent else None)
    for record in path:
        transcript.add(record)
    source = (f'{WHO}, subagent {session.id} of session {session.parent}' if session.parent
              else f'{WHO}, session {session.id}')
    chat = Chat(id=session.id, title=session.title, source_url=source,
                turns=transcript.turns(), provider=PROVIDER, project=session.project)
    if not chat.visible_turns():
        raise RuntimeError('the session has no messages to save')
    meta = {'id': session.id, 'cwd': session.cwd, 'parent': session.parent or None,
            'file': session.path.name,
            'version': next((r.get('version') for r in records if r.get('version')), None)}
    return chat, {'session': meta, 'records': [raw_record(r) for r in path
                                               if r.get('type') != 'system']}


class ClaudeCode(engine.Provider):
    name = PROVIDER
    folder = 'Claude Code'
    description = 'Save Claude Code sessions from this computer (no browser).'
    noun = 'sessions'
    pace = 0.0
    uses_browser = False
    listing_complete = False  # Claude Code deletes old sessions itself

    def present(self) -> bool:
        return (data_dir() / 'projects').is_dir()

    def open(self, page):
        root = data_dir()
        if not (root / 'projects').is_dir():
            raise RuntimeError(
                f'Claude Code sessions were not found in {root / "projects"}. Claude Code '
                'creates that folder with the first session; if it keeps them elsewhere, set '
                f'{ENV_DIR} (or Claude Code\'s CLAUDE_CONFIG_DIR) to its folder.')
        return SimpleNamespace(root=root, sessions=None)

    def _sessions(self, s) -> list[Session]:
        if s.sessions is None:
            s.sessions = list_sessions(s.root, FileCache('claudecode-sessions'))
        return s.sessions

    def listing_text(self) -> str:
        return 'Reading Claude Code sessions on this computer...'

    def checked_text(self, refs: list[engine.ChatRef]) -> str:
        return f'{len(refs)} {self.noun} found on this computer'

    def listing(self, s) -> list[engine.ChatRef]:
        return [engine.ChatRef(id=x.id, title=x.title, updated_at=x.updated_at, data=x,
                               project=x.project)
                for x in self._sessions(s)]

    def from_url(self, s, url: str) -> engine.ChatRef:
        # In a subagent's path the session's id comes first: the file's own is last.
        found = _ID.findall(url.lower())
        if not found:
            raise ValueError('give a Claude Code session id (or the path of its .jsonl file)')
        wanted = found[-1]
        for x in self._sessions(s):
            if x.id == wanted:
                return engine.ChatRef(id=x.id, title=x.title, updated_at=x.updated_at, data=x,
                                      project=x.project)
        raise RuntimeError(f'Claude Code has no session {wanted} on this computer')

    def fetch(self, s, ref: engine.ChatRef) -> engine.Fetched:
        session = ref.data if isinstance(ref.data, Session) else self.from_url(s, ref.id).data
        chat, raw = read_chat(session)
        return engine.Fetched(chat, raw=raw, detail=f'records: {len(raw["records"])}')


SPEC = ClaudeCode()


if __name__ == '__main__':
    raise SystemExit(SPEC.main())
