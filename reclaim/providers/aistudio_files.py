"""Google AI Studio provider (parse mode) — offline Drive/Takeout files.

AI Studio stores every prompt as a JSON file (MIME type
``application/vnd.google-makersuite.prompt``) in a visible "Google AI Studio"
Google Drive folder; Google Takeout exports the same files. Those files are
self-describing (named fields), unlike the positional RPC response:

  chunkedPrompt.chunks[]: {text, role, tokenCount, createTime,
                           isThought (bool), parts[], finishReason, grounding}
  attachments, one per chunk, next to its role:
                          {driveImage / driveDocument: {id}}, linked
                          {inlineImage / inlineFile: {mimeType, data(base64)}}
                          {youtubeVideo: {id}}
  other files have them in parts[]:
                          {inlineData: {mimeType, data(base64)}}
                          {fileData: {fileId/fileUri, ...}}

This module parses such files offline into the canonical Chat. Titles are not
stored in the file (they live in Drive metadata) — pass a titles map
(drive_id -> title) when available, else the file stem is used.
"""

from __future__ import annotations

import argparse
import base64
import json
import time
import traceback
import zipfile
from pathlib import Path

from ..core import config
from ..core.events import emit
from ..core.service import offline_session
from ..core.manifest import finish_run, stats_text
from ..core.model import Attachment, Chat, Turn
from ..core.writer import write_chat
from .googleaistudio import document_name, youtube_link

PROVIDER = 'aistudio'
_IMG_MIMES = ('image/png', 'image/jpeg', 'image/gif', 'image/webp')


def _inline_bytes(part: dict) -> bytes | None:
    """The bytes of a file embedded in the prompt as base64 (inlineData)."""
    inline = part.get('inlineData') or part.get('inline_data') or {}
    if isinstance(inline, dict) and inline.get('data'):
        try:
            return base64.b64decode(inline['data'])
        except Exception:
            return None
    return None


def _drive_file(part: dict) -> Attachment | None:
    """A Drive file attached to the prompt (fileData), linked, not downloaded."""
    fdata = part.get('fileData') or part.get('file_data') or {}
    if not isinstance(fdata, dict):
        return None
    fid = fdata.get('fileId') or fdata.get('file_id') or ''
    uri = fdata.get('fileUri') or fdata.get('file_uri') or ''
    if not fid and not uri:
        return None
    name = fdata.get('displayName') or fdata.get('name') or f'drive_file_{fid[:12]}'
    return Attachment(filename=name, kind='document', data=None,
                      source_url=uri or f'https://drive.google.com/file/d/{fid}/view',
                      description=name)


def _chunk_files(chunk: dict) -> tuple[list[bytes], list[Attachment]]:
    """Images and other attachments a chunk names next to its role. Drive files
    are linked, not downloaded; a file inside the prompt is saved."""
    images, attachments = [], []
    for key, value in chunk.items():
        if not isinstance(value, dict):
            continue
        file_id = str(value.get('id') or '')
        if key.startswith('drive') and file_id:
            attachments.append(Attachment(
                filename=f'drive_file_{file_id[:12]}',
                kind='image' if key == 'driveImage' else 'document',
                source_url=f'https://drive.google.com/file/d/{file_id}/view'))
        elif key == 'youtubeVideo' and file_id:
            attachments.append(youtube_link(file_id))
        elif key == 'inlineImage' and (data := _inline_bytes({'inlineData': value})):
            images.append(data)
        elif key == 'inlineFile' and (data := _inline_bytes({'inlineData': value})):
            attachments.append(Attachment(
                filename=document_name(str(value.get('mimeType') or '')), data=data))
    return images, attachments


def _chunk_turn(chunk) -> Turn | None:
    """One prompt chunk as a turn; None for other roles and empty chunks."""
    if not isinstance(chunk, dict) or chunk.get('role', '') not in ('user', 'model'):
        return None
    parts = [p for p in chunk.get('parts', []) or [] if isinstance(p, dict)]
    images = [image for image in map(_inline_bytes, parts) if image is not None]
    attachments = [file for file in map(_drive_file, parts) if file is not None]
    chunk_images, chunk_attachments = _chunk_files(chunk)
    images += chunk_images
    attachments += chunk_attachments
    text = chunk.get('text', '') or ''
    if not text.strip() and not images and not attachments:
        return None
    return Turn(role=chunk['role'], text=text, thought=bool(chunk.get('isThought')),
                images=images, attachments=attachments)


def parse_prompt_file(data: dict, chat_id: str = '', title: str = '') -> Chat | None:
    """Parse one makersuite.prompt JSON into a canonical Chat."""
    if not isinstance(data, dict) or 'chunkedPrompt' not in data:
        return None
    chunks = data.get('chunkedPrompt', {}).get('chunks', [])
    turns = [turn for turn in map(_chunk_turn, chunks) if turn is not None]
    if not turns:
        return None
    return Chat(id=chat_id, title=title or chat_id, source_url='', turns=turns,
                provider=PROVIDER)


def _iter_prompt_files(folder: Path):
    """Yield (name, json-dict) for every makersuite.prompt file in folder
    (or a Takeout/Drive .zip)."""
    folder = Path(folder)
    if folder.is_file() and folder.suffix.lower() == '.zip':
        with zipfile.ZipFile(folder) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                try:
                    data = json.loads(z.read(info.filename))
                except Exception:
                    continue
                yield Path(info.filename).stem, data
        return
    for p in sorted(folder.rglob('*')):
        if not p.is_file() or p.suffix.lower() in ('.md', '.txt', '.csv', '.html'):
            continue
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
        except Exception:
            continue
        yield p.stem, data


def run(folder: Path, out_dir: Path, titles: dict | None = None,
        source_url_tpl: str = 'https://aistudio.google.com/prompts/{id}') -> list[dict]:
    titles = titles or {}
    results = []
    for stem, data in _iter_prompt_files(folder):
        chat = parse_prompt_file(data, chat_id=stem, title=titles.get(stem, stem))
        if chat is None:
            continue
        chat.source_url = source_url_tpl.format(id=stem) if stem else ''
        try:
            stats = write_chat(chat, out_dir)
            results.append({'id': stem, 'title': chat.title, 'ok': True,
                            **{k: stats[k] for k in ('turns', 'chars', 'images', 'docs')}})
            emit(None, 'chat_completed', PROVIDER, chat.title, message=stats_text(stats))
        except Exception as e:
            results.append({'id': stem, 'title': chat.title, 'ok': False, 'error': str(e)})
            emit(None, 'error', PROVIDER, chat.title, message=str(e),
                 detail=traceback.format_exc())
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(prog='reclaim parse googleaistudio')
    ap.add_argument('--from-folder', required=True,
                    help='Folder of Drive-exported prompt JSONs (or a Takeout .zip)')
    ap.add_argument('--titles', help='Optional JSON map: drive_id -> title')
    ap.add_argument('-o', '--output-dir',
                    default=str(config.archive_root() / 'Google AI Studio'))
    args = ap.parse_args(argv)
    out_dir = Path(args.output_dir)
    titles = json.loads(Path(args.titles).read_text(encoding='utf-8-sig')) if args.titles else {}

    started = time.time()
    with offline_session(out_dir.parent, 'parse googleaistudio'):
        out_dir.mkdir(parents=True, exist_ok=True)
        results = run(Path(args.from_folder), out_dir, titles=titles)
        return finish_run(out_dir, PROVIDER + '-offline', results, started)


if __name__ == '__main__':
    raise SystemExit(main())
