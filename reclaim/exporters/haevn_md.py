"""Exporter: ReclaimMyChats archive -> HAEVN Markdown import zip.

HAEVN (https://github.com/aiamblichus/haevn, MIT) imports markdown files
with YAML frontmatter and HTML-comment role markers:

    ---
    title: Example Chat
    source: Gemini
    conversation_id: optional-stable-id
    created_at: 2026-03-26T16:05:00.000Z
    models_used:
      - gemini-2.5-pro
    ---

    <!-- HAEVN: role="user" -->
    User message text

    <!-- HAEVN: role="assistant" -->
    Assistant message text

Source of truth per chat folder: ``chat.json`` (canonical dump, written by
core.writer). Folders without chat.json (older archives) fall back to
parsing the markdown's ``## User`` / ``## Assistant`` sections.

Zip layout: ``<provider>/<slug>.md`` plus media under ``<provider>/<slug>/``.
HAEVN's importer documents text/structure ingestion; media files are
included alongside with relative links (best effort).
"""

from __future__ import annotations

import argparse
import json
import re
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote

SOURCE_NAMES = {
    'aistudio': 'AI Studio',
    'googleaistudio': 'AI Studio',
    'deepseek': 'DeepSeek',
    'chatgpt': 'ChatGPT',
    'claude': 'Claude',
    'googlegemini': 'Gemini',
    'kimi': 'Kimi',
    'antigravity': 'Antigravity',
    'claudecode': 'Claude Code',
    'codex': 'Codex',
}
for _p in ('kimi', 'claude', 'gemini', 'grok', 'ollama'):
    SOURCE_NAMES[f'kept/{_p}'] = _p.capitalize()


def _yaml_escape(s: str) -> str:
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _md_target(filename: str, media_dir: str = '') -> str:
    """Percent-encode a local media path for CommonMark links."""
    target = quote(filename, safe='')
    return f'{quote(media_dir, safe="")}/{target}' if media_dir else target


def chat_to_haevn_md(payload: dict, *, media_dir: str = '') -> str:
    title = payload.get('title', '(untitled)')
    source = SOURCE_NAMES.get(payload.get('provider', ''),
                              payload.get('provider', 'unknown') or 'unknown')
    lines = [
        '---',
        f'title: {_yaml_escape(title)}',
        f'source: {_yaml_escape(source)}',
        f'conversation_id: {_yaml_escape(payload.get("id", ""))}',
        '---',
        '',
    ]
    for turn in payload.get('turns', []):
        role = 'user' if turn.get('role') == 'user' else 'assistant'
        lines.append(f'<!-- HAEVN: role="{role}" -->')
        body = (turn.get('text') or '').strip()
        for fname in turn.get('images', []):
            name = Path(fname).name
            body += f'\n\n![{name}]({_md_target(name, media_dir)})'
        for att in turn.get('attachments', []):
            if att.get('saved'):
                fname = Path(att['filename']).name
                target = _md_target(fname, media_dir)
                if att.get('kind') == 'image':
                    body += f'\n\n![{fname}]({target})'
                else:
                    body += f'\n\n**Attachment:** [{fname}]({target})'
            else:
                label = att.get('description') or att.get('filename')
                body += (f'\n\n**Attachment (not downloaded):** '
                         f'[{label}]({att.get("source_url", "")})')
        lines.append(body)
        lines.append('')
    return '\n'.join(lines)


_MD_SECTION_RE = re.compile(r'^## (User|Assistant)\s*$', re.MULTILINE)


_DIR_PROVIDER = {'Google AI Studio': 'googleaistudio', 'Deepseek Chat': 'deepseek',
                 'ChatGPT': 'chatgpt', 'Kimi Chat': 'kimi',
                 'Claude': 'claude', 'Google Gemini': 'googlegemini',
                 'Google Antigravity': 'antigravity', 'Claude Code': 'claudecode',
                 'Codex': 'codex',
                 'Gemini': 'kept/gemini', 'Grok': 'kept/grok'}


def _fallback_payload_from_md(chat_dir: Path) -> dict | None:
    mds = sorted(chat_dir.glob('*.md'))
    if not mds:
        return None
    text = mds[0].read_text(encoding='utf-8')
    title_m = re.match(r'^# (.+)$', text, re.MULTILINE)
    src_m = re.search(r'^\*\*Source:\*\* (\S+)', text, re.MULTILINE)
    provider = _DIR_PROVIDER.get(chat_dir.parent.name, '')
    turns = []
    matches = list(_MD_SECTION_RE.finditer(text))
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end]
        body = re.sub(r'\n---\s*$', '', body.strip())
        body = re.sub(r'\n> (Note:|Model reasoning).*$', '', body,
                      flags=re.DOTALL)
        if body.strip():
            turns.append({'role': 'user' if m.group(1) == 'User' else 'model',
                          'text': body.strip(), 'images': [], 'attachments': []})
    if not turns:
        return None
    return {'id': chat_dir.name, 'title': title_m.group(1) if title_m else chat_dir.name,
            'source_url': src_m.group(1) if src_m else '',
            'provider': provider, 'turns': turns}


_LIFECYCLE_DIRS = frozenset(('_Archived', '_Deleted'))
_LOCAL_DIR_NAMES = frozenset(('Google Antigravity', 'Claude Code', 'Codex'))


def _is_lifecycle_rel(provider_dir: Path, rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if parts[0] in _LIFECYCLE_DIRS:
        return True
    if provider_dir.name not in _DIR_PROVIDER:
        return any(
            parts[i] in _LOCAL_DIR_NAMES and parts[i + 1] in _LIFECYCLE_DIRS
            for i in range(len(parts) - 1)
        )
    return False


def _iter_export_dirs(provider_dir: Path) -> list[tuple[Path, str]]:
    """Return `(chat_dir, zip_slug)` for chats under `provider_dir`, including projects."""
    found: list[tuple[Path, str]] = []
    seen_dirs: set[Path] = set()
    for cj in sorted(provider_dir.rglob('chat.json')):
        if not cj.is_file():
            continue
        rel = cj.parent.relative_to(provider_dir)
        if _is_lifecycle_rel(provider_dir, rel):
            continue
        found.append((cj.parent, rel.as_posix()))
        seen_dirs.add(cj.parent.resolve())
    for chat_dir in sorted(provider_dir.iterdir()):
        if (not chat_dir.is_dir() or chat_dir.name in _LIFECYCLE_DIRS
                or chat_dir.resolve() in seen_dirs):
            continue
        if provider_dir.name not in _DIR_PROVIDER and not any(chat_dir.glob('*.md')):
            continue
        found.append((chat_dir, chat_dir.name))
    return found


def export_zip(archive_root: Path, out_zip: Path) -> dict:
    archive_root = Path(archive_root)
    stats = {'chats': 0, 'media': 0, 'skipped': 0}
    media_ext = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.pdf', '.txt',
                 '.csv', '.doc', '.docx', '.xls', '.xlsx', '.bin', '.svg'}
    with zipfile.ZipFile(out_zip, 'w', zipfile.ZIP_DEFLATED) as z:
        for provider_dir in sorted(archive_root.iterdir()):
            if not provider_dir.is_dir() or provider_dir.name.startswith(('.', '__')):
                continue
            for chat_dir, slug in _iter_export_dirs(provider_dir):
                payload = None
                cj = chat_dir / 'chat.json'
                if cj.exists():
                    try:
                        payload = json.loads(cj.read_text(encoding='utf-8'))
                    except Exception:
                        payload = None
                if payload is None:
                    payload = _fallback_payload_from_md(chat_dir)
                if payload is None:
                    stats['skipped'] += 1
                    continue
                md = chat_to_haevn_md(payload, media_dir=PurePosixPath(slug).name)
                z.writestr(f'{provider_dir.name}/{slug}.md', md)
                stats['chats'] += 1
                for f in chat_dir.iterdir():
                    if f.is_file() and f.suffix.lower() in media_ext:
                        z.write(f, f'{provider_dir.name}/{slug}/{f.name}')
                        stats['media'] += 1
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(prog='reclaim export haevn-md')
    ap.add_argument('archive_root', help='Archive root (contains provider folders)')
    ap.add_argument('out_zip', help='Output zip path')
    args = ap.parse_args(argv)
    stats = export_zip(Path(args.archive_root), Path(args.out_zip))
    print(f"Exported {stats['chats']} chats ({stats['media']} media files) "
          f"-> {args.out_zip}  (skipped: {stats['skipped']})")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
