"""Canonical folder writer: the only place that writes chat folders.

Output contract (per chat):

    <out_dir>/[<project>/]<folder>/
    ├── <folder>.md        # conversation; images/attachments inline at the
    │                      # position they appear in the chat
    ├── chat.json          # canonical data plus metadata: format, provider
    │                      # timestamp, save time, state, Markdown file name
    ├── raw.json           # the provider's response, when saved (raw.json.gz,
    │                      # gzip-compressed, with the compress_raw setting)
    └── images and attachments

A folder belongs to exactly one chat: the id in its chat.json. Different
chats with the same title get "Title", "Title (2)", "Title (3)" and so on.
Names are valid on Windows, macOS and Linux. Every file is written
atomically, so an interruption never leaves a half-written file.

Markdown format:

    # <title>
    **Source:** <url>
    **Scraped:** <ts>
    ---
    ## User
    <text>
    **Attachment:** [name](name)
    ---
    ## Assistant
    <text>
    ![image_1.png](image_1.png)
    ---
    > notes (thoughts omitted / API errors), if any
"""

from __future__ import annotations

import contextlib
import errno
import gzip
import json
import os
import re
import time
import zlib
from collections.abc import Collection
from pathlib import Path
from urllib.parse import quote

from .fsutil import atomic_write_bytes, atomic_write_text, windows_retry_op
from .model import Chat

CHAT_FORMAT = 1  # chat.json format written by this version

_IMG_MAGIC = [(b'\x89PNG', '.png'), (b'\xff\xd8\xff', '.jpg'), (b'GIF8', '.gif')]

ROLE_LABEL = {'user': 'User', 'model': 'Assistant', 'assistant': 'Assistant'}

# Names Windows cannot store, and folder names the database keeps for itself.
_WINDOWS_RESERVED = {'CON', 'PRN', 'AUX', 'NUL',
                     *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}
_DATABASE_RESERVED = {'_ARCHIVED', '_DELETED'}
CHAT_JSON = 'chat.json'
RAW_JSON, RAW_GZ = 'raw.json', 'raw.json.gz'  # the provider's response, plain or compressed
RAW_NAMES = (RAW_JSON, RAW_GZ)
_GENERATED = (CHAT_JSON, *RAW_NAMES)
_RAW_PLACEHOLDER = '<omitted: media bytes saved as files in this folder>'


def img_ext(data: bytes) -> str:
    for magic, ext in _IMG_MAGIC:
        if data.startswith(magic):
            return ext
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    return '.bin'


def _portable(name: str, *, folder: bool) -> str:
    """One path component that Windows, macOS and Linux all accept."""
    name = name.rstrip(' .')
    stem = name.split('.', 1)[0].rstrip(' ').upper()
    if stem in _WINDOWS_RESERVED or (folder and name.upper() in _DATABASE_RESERVED):
        name = f'{name}_' if folder else f'_{name}'
    return name


def slugify(title: str) -> str:
    clean = re.sub(r'[\r\n\t]+', ' ', title)
    return _portable(re.sub(r'[^\w\s-]', '', clean)[:60].strip(), folder=True)


def sanitize_filename(name: str) -> str:
    return _portable(re.sub(r'[^\w\-. ]', '', name)[:80].strip(), folder=False)


class _NameDedup:
    """Unique file names within one chat folder, compared without case
    (Windows and macOS treat Image.png and image.png as the same file)."""

    def __init__(self, reserved=()):
        self._used: set[str] = {name.casefold() for name in reserved}

    def unique(self, name: str) -> str:
        if self._claim(name):
            return name
        stem, dot, ext = name.rpartition('.')
        if not dot:
            stem, ext = name, ''
        n = 1
        while True:
            cand = f'{stem}_{n}{("." + ext) if ext else ""}'
            if self._claim(cand):
                return cand
            n += 1

    def _claim(self, name: str) -> bool:
        key = name.casefold()
        if key in self._used:
            return False
        self._used.add(key)
        return True


def read_chat_json(chat_dir: Path) -> dict | None:
    """The folder's chat.json, or None when absent or unreadable."""
    try:
        payload = json.loads((Path(chat_dir) / CHAT_JSON).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _same_chat(chat_dir: Path, chat_id: str) -> bool:
    """True when this folder's chat.json belongs to `chat_id`."""
    payload = read_chat_json(chat_dir)
    return payload is not None and payload.get('id') == chat_id


def media_names(payload: dict) -> set[str]:
    """Files a chat.json lists as its own images and saved attachments."""
    names: set[str] = set()
    for turn in payload.get('turns') or []:
        if not isinstance(turn, dict):
            continue
        names.update(n for n in turn.get('images') or [] if isinstance(n, str))
        for att in turn.get('attachments') or []:
            if isinstance(att, dict) and att.get('saved') and isinstance(att.get('filename'), str):
                names.add(att['filename'])
    return names


def locate_recorded(out_dir: Path, md: str, chat_id: str | None = None) -> Path:
    """A Markdown path from a sync record, inside this provider folder.

    Records written since November 2026 are relative to the provider folder.
    Older records are absolute, or relative to the working directory of the
    run that wrote them (a relative `-o`); both contain the provider folder's
    name and are rebased at it. The name can also recur below the folder (a
    ChatGPT project named "ChatGPT") or above it in an old location, so
    every reading is tried: the one whose chat.json belongs to `chat_id`
    wins, then one that exists."""
    out_dir = Path(out_dir)
    path = Path(md)
    parts = path.parts
    candidates = [] if path.is_absolute() else [out_dir / path]
    candidates += [out_dir.joinpath(*parts[i + 1:])
                   for i, part in enumerate(parts[:-1]) if part == out_dir.name]
    if not candidates:
        return path
    if chat_id:
        for candidate in candidates:
            if _same_chat(candidate.parent, chat_id):
                return candidate
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[-1] if path.is_absolute() else candidates[0]


def raw_gz_is_attachment(payload: dict | None) -> bool:
    """Whether a chat lists an attachment named raw.json.gz (compared without
    case; saved or not, as a failed download keeps the earlier copy). Earlier
    versions did not keep that name for the compressed response, so a file
    uploaded as raw.json.gz was saved under it; that chat keeps the name, and
    its response stays plain raw.json."""
    if not payload:
        return False
    names = media_names(payload)
    for turn in payload.get('turns') or []:
        if isinstance(turn, dict):
            names.update(att['filename'] for att in turn.get('attachments') or []
                         if isinstance(att, dict) and isinstance(att.get('filename'), str))
    return RAW_GZ in {name.casefold() for name in names}


def generated_names(payload: dict | None) -> set[str]:
    """The files the program writes for a chat, as opposed to its Markdown
    and media: chat.json, raw.json and, unless it is the chat's attachment,
    raw.json.gz."""
    if raw_gz_is_attachment(payload):
        return {CHAT_JSON, RAW_JSON}
    return set(_GENERATED)


def own_file_names(payload: dict | None) -> set[str]:
    """Files a chat.json names as its chat's own: Markdown, media, chat.json, raw.json."""
    if not payload:
        return set()
    names = media_names(payload) | set(_GENERATED)
    if isinstance(payload.get('markdown'), str):
        names.add(payload['markdown'])
    return names


def _check_parent_dirs(folder: Path) -> None:
    for ancestor in folder.parents:
        if ancestor.exists():
            if not ancestor.is_dir():
                raise NotADirectoryError(
                    errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(ancestor),
                )
            return


def _may_take(folder: Path, source_url: str | None, own_names: Collection[str]) -> bool:
    """Whether a folder without a readable chat.json can hold this chat.

    chat.json is written (and moved) last, so an interrupted save or move
    leaves a folder without it. Such a folder is used only when it holds no
    files, nothing but files named as this chat's own, or Markdown written for
    this chat (its Source line). Other files may belong to another chat or to
    the owner, so the folder is left alone. Subfolders do not count: they are
    other chats (a project named like a chat) or the owner's folders, and
    saving or moving a chat never touches them.

    A file of that name occupies the name. Any other error (an unreadable
    folder, or a parent that is not a folder) is raised: another name
    would fail the same way."""
    if folder.is_file():
        return False
    try:
        files = [entry for entry in folder.iterdir() if not entry.is_dir()]
    except FileNotFoundError:
        _check_parent_dirs(folder)
        return True
    if all(entry.name in own_names for entry in files):
        return True
    md = folder / f'{folder.name}.md'
    return md.is_file() and _written_for(md, source_url)


def _chat_folder(parent: Path, slug: str, chat_id: str, *, source_url: str | None = None,
                 own_names: Collection[str] = ()) -> Path:
    """The folder for this chat: its existing one, or the first free name.

    A folder whose chat.json names another chat is never reused, and neither
    is one without a readable chat.json unless `_may_take` shows it is free
    or this chat's own."""
    n = 1
    while True:
        candidate = parent / (slug if n == 1 else f'{slug} ({n})')
        payload = read_chat_json(candidate)
        if payload is None:
            if _may_take(candidate, source_url, own_names):
                return candidate
        elif payload.get('id') == chat_id:
            return candidate
        n += 1


def _written_for(md: Path, source_url: str | None) -> bool:
    """True when `md` is Markdown this app wrote for the chat at `source_url` (its Source line)."""
    if not source_url:
        return False
    try:
        with open(md, encoding='utf-8', errors='replace') as stream:
            head = stream.read(2048)
    except OSError:
        return False
    return f'\n**Source:** {source_url}\n' in head


def _remove_stale_markdown(chat_dir: Path, md: Path, chat: Chat, previous: dict | None) -> None:
    """Delete Markdown this chat left under an older name.

    Only the Markdown recorded in chat.json, or a `<name>_<n>.md` copy that
    older versions wrote for this same chat (identified by its Source line),
    is removed. Attachments, including uploaded Markdown whose download
    failed later, and Markdown of another chat are never touched."""
    previous = previous or {}
    keep = media_names(previous)
    recorded = previous.get('markdown')
    legacy = re.compile(re.escape(md.stem) + r'_\d+\.md')
    for path in chat_dir.glob('*.md'):
        if path == md or path.name in keep:
            continue
        if path.name == recorded or (legacy.fullmatch(path.name)
                                     and _written_for(path, chat.source_url)):
            path.unlink()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return path.resolve() != root.resolve()


def _only_this_chat(entries: list[Path], markdown: str, own: set[str]) -> bool:
    """No subfolders and no Markdown except this chat's own files."""
    return not any(e.is_dir() or (e.suffix == '.md' and e.name != markdown and e.name not in own)
                   for e in entries)


def _hand_over(entries: list[Path], new_dir: Path, *, generated: set[str]) -> None:
    """Delete generated files; move media the new folder lacks; drop identical copies."""
    for entry in entries:
        target = new_dir / entry.name
        if entry.name in generated:
            entry.unlink()
        elif not target.exists():
            windows_retry_op(lambda src=entry, dst=target: src.rename(dst))
        elif target.is_file() and target.read_bytes() == entry.read_bytes():
            entry.unlink()


def prune_empty_parents(out_dir: Path, parent: Path) -> None:
    """Remove empty project or state parent folders strictly inside `out_dir`."""
    while _inside(parent, out_dir) and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent


def retire_previous(out_dir: Path, chat_id: str, previous_md: Path, current_md: Path) -> bool:
    """Remove the folder a chat was saved in before it moved.

    A renamed chat, a chat moved into a project, or a renamed project gets a
    new folder; the old one would otherwise remain as a stale duplicate.
    Only a folder whose chat.json has the same id, and whose Markdown files
    are `previous_md` and the chat's own attachments, is touched. Its
    Markdown, chat.json and raw.json are deleted; media absent from the
    current folder is moved there, and identical copies are deleted. A
    conflicting file keeps the old folder. Returns True when the old folder
    was removed.
    """
    out_dir, old_dir, new_dir = Path(out_dir), Path(previous_md).parent, Path(current_md).parent
    if (not old_dir.is_dir() or not _inside(old_dir, out_dir) or not _inside(new_dir, out_dir)
            or old_dir.resolve() == new_dir.resolve()):
        return False
    previous = read_chat_json(old_dir)
    if previous is None or previous.get('id') != chat_id:
        return False
    if raw_gz_is_attachment(previous):
        # The new folder names that attachment raw.json_1.gz; moving the old
        # file in would leave a raw.json.gz there that its chat.json does not list.
        return False
    entries = list(old_dir.iterdir())
    if not _only_this_chat(entries, Path(previous_md).name, media_names(previous)):
        return False
    _hand_over(entries, new_dir, generated={Path(previous_md).name, *_GENERATED})
    if any(old_dir.iterdir()):
        return False
    old_dir.rmdir()
    prune_empty_parents(out_dir, old_dir.parent)
    return True


def write_raw(chat_dir: Path, obj, max_str: int = 200_000, *, compress: bool = False) -> Path:
    """Write raw.json: the provider's original response, with oversized
    (media/base64) string payloads replaced by a placeholder — images are
    already saved as files, so duplicating them here is waste. With
    `compress`, raw.json.gz instead (gzip; about a sixth of the size). The
    chat's response saved the other way before is removed: one is kept. A
    chat whose attachment is named raw.json.gz (raw_gz_is_attachment) keeps
    its response plain, and that file is never touched.
    """
    def strip(o):
        if isinstance(o, str):
            return _RAW_PLACEHOLDER if len(o) > max_str else o
        if isinstance(o, list):
            return [strip(v) for v in o]
        if isinstance(o, dict):
            return {k: strip(v) for k, v in o.items()}
        return o

    data = json.dumps(strip(obj), ensure_ascii=False, default=str).encode('utf-8')
    folder = Path(chat_dir)
    if ((compress or (folder / RAW_GZ).exists())
            and raw_gz_is_attachment(read_chat_json(folder))):
        atomic_write_bytes(folder / RAW_JSON, data)
        return folder / RAW_JSON
    path, other = ((folder / RAW_GZ, folder / RAW_JSON) if compress
                   else (folder / RAW_JSON, folder / RAW_GZ))
    atomic_write_bytes(path, gzip.compress(data, 6, mtime=0) if compress else data)
    with contextlib.suppress(FileNotFoundError):
        other.unlink()
    return path


def read_raw(chat_dir: Path):
    """The chat's saved response, from raw.json.gz or raw.json; None without one.
    With both (an older version, which knows only raw.json, saved the chat
    again in a shared database), the newer one. Raises OSError or ValueError
    for a file that cannot be read, a damaged compressed one included."""
    folder = Path(chat_dir)
    present = [folder / name for name in RAW_NAMES if (folder / name).is_file()]
    if folder / RAW_GZ in present and raw_gz_is_attachment(read_chat_json(folder)):
        present.remove(folder / RAW_GZ)
    if not present:
        return None
    path = max(present, key=lambda p: p.stat().st_mtime_ns)
    data = path.read_bytes()
    if path.name == RAW_GZ:
        try:
            data = gzip.decompress(data)
        except (EOFError, zlib.error) as exc:  # truncated or corrupt; BadGzipFile is an OSError
            raise ValueError(f'{path} is damaged: {exc}') from exc
    return json.loads(data)


def compress_raw(chat_dir: Path) -> int | None:
    """Replace the chat's raw.json by raw.json.gz holding exactly the same bytes,
    checked before raw.json is removed. Returns the bytes saved; None when
    there is no raw.json (any more), or when raw.json.gz is the name of one
    of the chat's attachments (raw_gz_is_attachment)."""
    folder = Path(chat_dir)
    plain, packed_path = folder / RAW_JSON, folder / RAW_GZ
    if not plain.is_file() or raw_gz_is_attachment(read_chat_json(folder)):
        return None
    data = plain.read_bytes()
    packed = gzip.compress(data, 6, mtime=0)
    atomic_write_bytes(packed_path, packed)
    try:
        same = gzip.decompress(packed_path.read_bytes()) == data
    except (EOFError, zlib.error):
        same = False
    if not same:
        raise OSError(f'{packed_path} does not hold the same response; {plain} was kept')
    plain.unlink()
    return len(data) - len(packed)


def _dump_chat_json(chat: Chat, chat_dir: Path, saved: list[dict], md_name: str,
                    updated_at, *, state: str = 'active', computer: str | None = None) -> None:
    """Write chat.json last: its presence marks a complete, owned folder."""
    payload: dict = {
        'format': CHAT_FORMAT,
        'id': chat.id,
        'title': chat.title,
        'source_url': chat.source_url,
        'provider': chat.provider,
        'project': chat.project,
        'provider_updated_at': updated_at,
        'saved_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'state': state,
        'markdown': md_name,
        'had_thoughts': chat.had_thoughts,
        'errors': chat.errors,
        'turns': saved,
    }
    if computer:  # read from this computer's files: kept for rebuilding the sync record
        payload['computer'] = computer
    atomic_write_text(chat_dir / CHAT_JSON,
                      json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _md_target(filename: str) -> str:
    """Percent-encode a local filename so CommonMark links open in viewers."""
    return quote(filename, safe='')


class _Media:
    """Writes one chat's images and attachments and their Markdown lines."""

    def __init__(self, chat_dir: Path, md_name: str, previous: dict | None = None):
        self.dir = chat_dir
        # An attachment an earlier version saved as raw.json.gz keeps that name.
        self.dedup = _NameDedup(reserved=(md_name, *generated_names(previous)))
        self.images = self.docs = self.links = 0
        self._inline = 0  # names image_1, image_2 … count inline images only

    def image(self, raw: bytes, rec: dict, out: list[str]) -> None:
        self.images += 1
        self._inline += 1
        fname = self.dedup.unique(f'image_{self._inline}{img_ext(raw)}')
        atomic_write_bytes(self.dir / fname, raw)
        rec['images'].append(fname)
        out.append(f'![{fname}]({_md_target(fname)})\n\n')

    def attachment(self, att, rec: dict, out: list[str]) -> None:
        # Reserve the name even when the download failed: the copy saved by an
        # earlier run keeps it, so a namesake cannot overwrite that copy.
        fname = self.dedup.unique(sanitize_filename(att.filename) or 'file')
        if att.data is None:
            self.links += 1
            label = att.description or att.filename
            out.append(f'**Attachment (not downloaded):** [{label}]({att.source_url})\n\n')
            rec['attachments'].append({
                'filename': att.filename, 'kind': att.kind, 'saved': False,
                'source_url': att.source_url, 'description': att.description})
            return
        atomic_write_bytes(self.dir / fname, att.data)
        target = _md_target(fname)
        if att.kind == 'image':
            self.images += 1
            out.append(f'![{fname}]({target})\n\n')
        else:
            self.docs += 1
            out.append(f'**Attachment:** [{fname}]({target})\n\n')
        rec['attachments'].append({'filename': fname, 'kind': att.kind, 'saved': True})


def _header(chat: Chat) -> list[str]:
    heading = re.sub(r'[\r\n\t]+', ' ', chat.title or '').strip() or '(untitled)'
    out = [f'# {heading}\n\n']
    if chat.project:
        project = re.sub(r'[\r\n\t]+', ' ', chat.project).strip()
        out.append(f'**Project:** {project}\n\n')
    if chat.source_url:
        out.append(f'**Source:** {chat.source_url}\n\n')
    out.append(f'**Scraped:** {time.strftime("%Y-%m-%d %H:%M:%S")}\n\n---\n\n')
    return out


def _footer(chat: Chat) -> list[str]:
    out = []
    if chat.errors:
        out.append(f"\n> Note: {len(chat.errors)} turn(s) ended with an API-side "
                   f"error (e.g. {chat.errors[0]!r}); the affected response may "
                   f"be incomplete.\n")
    if chat.had_thoughts:
        out.append('\n> Model reasoning (thinking) turns were omitted.\n')
    return out


_STATE_DIRS = {'archived': '_Archived', 'deleted': '_Deleted'}


def _target_parent(out_dir: Path, state: str, project: str | None) -> Path:
    parent = Path(out_dir)
    if state_dir := _STATE_DIRS.get(state):
        parent = parent / state_dir
    if project:
        parent = parent / (slugify(project) or 'Project')
    return parent


def write_chat(chat: Chat, out_dir: Path, *, updated_at=None, state: str = 'active',
               computer: str | None = None) -> dict:
    """Write one chat folder. Returns stats dict.

    `updated_at` is the provider's own timestamp for this version of the
    chat; it is stored in chat.json so sync records can be rebuilt."""
    slug = slugify(chat.title) or slugify(chat.id)[:20] or 'chat'
    parent = _target_parent(out_dir, state, chat.project)
    chat_dir = _chat_folder(parent, slug, chat.id, source_url=chat.source_url)
    chat_dir.mkdir(parents=True, exist_ok=True)
    md = chat_dir / f'{chat_dir.name}.md'
    previous = read_chat_json(chat_dir)
    _remove_stale_markdown(chat_dir, md, chat, previous)

    media = _Media(chat_dir, md.name, previous)
    saved: list[dict] = []   # per-turn saved media, for chat.json
    out = _header(chat)
    cur_role = None
    visible = chat.visible_turns()
    for t in visible:
        if t.role != cur_role:
            out.append('\n---\n\n' if cur_role is not None else '')
            out.append(f'## {ROLE_LABEL.get(t.role, t.role)}\n\n')
            cur_role = t.role
        rec: dict = {'role': t.role, 'text': t.text, 'images': [], 'attachments': []}
        saved.append(rec)
        if t.text.strip():
            out.append(t.text.strip() + '\n\n')
        for raw in t.images:
            media.image(raw, rec, out)
        for att in t.attachments:
            media.attachment(att, rec, out)
    if cur_role is not None:
        out.append('\n---\n')
    out.extend(_footer(chat))

    atomic_write_text(md, ''.join(out))
    # Canonical data dump for exporters / offline re-processing.
    _dump_chat_json(chat, chat_dir, saved, md.name, updated_at, state=state, computer=computer)

    return {'md': md, 'dir': chat_dir, 'images': media.images, 'docs': media.docs,
            'links': media.links, 'turns': len(visible),
            'chars': sum(len(t.text) for t in visible)}
