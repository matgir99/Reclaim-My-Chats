"""ChatGPT provider (scrape mode) — native /backend-api/ replay.

Auth: session accessToken from /api/auth/session (in-page fetch with
cookies), then `Authorization: Bearer <token>` for /backend-api/ calls —
the same approach as pionxzh/chatgpt-exporter (MIT).

  GET /api/auth/session
  GET /backend-api/conversations?offset=0&limit=100&order=updated
  GET /backend-api/conversation/<id>
  GET /backend-api/files/<file_id>/download        (attachments/images)

Message trees are linearized with the same logic as the official-export
importer (root -> current_node). Asset pointers (file-service://file-…)
are downloaded with the session token — unlike the official export, this
path DOES recover images and files. Thoughts/hidden/system/tool messages
are excluded per project policy.
"""

from __future__ import annotations

import json
import re
import threading
from types import SimpleNamespace
from urllib.parse import urlencode, urljoin

from ..core import browser, concurrency, engine, retry
from ..core.events import emit
from ..core.model import Attachment, Chat, Turn
from .chatgpt_canvas import replay_canvases
from .chatgpt_import import _IMG_EXT, _clean_title, _content_parts, _linearize, _visible_message

BASE_URL = 'https://chatgpt.com'
PROVIDER = 'chatgpt'
PAGE_LIMIT = 100
_PROJECT_LOCK = threading.Lock()

_GET_JS = """async (args) => {
    const headers = {'authorization': 'Bearer ' + args.token,
                     'x-authorization': 'Bearer ' + args.token,
                     'accept': 'application/json'};
    const selected = document.cookie.split(';').map(s => s.trim())
        .find(s => s.startsWith('_account='));
    if (selected) {
        const workspace = decodeURIComponent(selected.slice('_account='.length));
        if (!window.__reclaimAccount || window.__reclaimAccount.workspace !== workspace) {
            if (!window.__reclaimAccountPromise
                || window.__reclaimAccountPromise.workspace !== workspace) {
                const promise = (async () => {
                    const check = await fetch('/backend-api/accounts/check/v4-2023-04-27', {
                        headers, credentials: 'include', signal: AbortSignal.timeout(60000),
                    });
                    if (!check.ok) {
                        return {error: {status: check.status,
                                        text: (await check.text()) || 'workspace lookup failed'}};
                    }
                    const accounts = (await check.json()).accounts || {};
                    // The cookie can be an accounts key, an account id, or "personal"
                    // while accounts are keyed by id and "default". Require one match.
                    const ids = new Set(Object.entries(accounts).filter(([key, entry]) =>
                        key === workspace || entry?.account?.account_id === workspace
                        || (workspace === 'personal' && entry?.account?.structure === 'personal'))
                        .map(([, entry]) => entry?.account?.account_id).filter(Boolean));
                    const accountId = ids.size === 1 ? [...ids][0] : null;
                    if (!accountId) {
                        throw new Error('Selected ChatGPT workspace could not be resolved; reload ChatGPT and retry');
                    }
                    window.__reclaimAccount = {workspace, accountId};
                    return {accountId};
                })();
                window.__reclaimAccountPromise = {workspace, promise};
                promise.finally(() => {
                    if (window.__reclaimAccountPromise?.promise === promise) {
                        delete window.__reclaimAccountPromise;
                    }
                });
            }
            const resolved = await window.__reclaimAccountPromise.promise;
            if (resolved.error) return resolved.error;
        }
        headers['Chatgpt-Account-Id'] = window.__reclaimAccount.accountId;
    }
    const resp = await fetch(args.url, {
        headers,
        credentials: 'include',
        signal: AbortSignal.timeout(60000),
    });
    const text = await resp.text();
    return {status: resp.status, text, retryAfter: resp.headers.get('retry-after')};
}"""

# Kept for tests and callers that read the rate-limit schedule here.
RATE_LIMIT_WAITS = retry.RATE_LIMIT_WAITS


def _get(page, token: str, url: str, retries: int = 3) -> dict:
    """Page-side GET with the shared retry policy (see core/retry.py)."""
    response = retry.send(lambda: page.evaluate(_GET_JS, {'url': url, 'token': token}),
                          what=f'ChatGPT GET {url[:80]}', retries=retries)
    return json.loads(response['text'])


def get_session_token(page) -> str:
    """The API access token of the logged-in browser session (from the page's
    own /api/auth/session). Raises when there is no logged-in session."""
    data = page.evaluate("""async () => {
        try {
            const r = await fetch('/api/auth/session',
                                  {credentials: 'include', signal: AbortSignal.timeout(60000)});
            return {status: r.status, text: await r.text()};
        } catch (e) { return {status: 0, text: String(e)}; }
    }""")
    if data['status'] != 200:
        raise RuntimeError(f'session fetch HTTP {data["status"]}')
    try:
        token = json.loads(data['text']).get('accessToken')
    except Exception as exc:
        raise RuntimeError(
            f'session not JSON (head: {data["text"][:80]!r}) — not logged in?') from exc
    if not token:
        raise RuntimeError('no accessToken in session — not logged in?')
    return token


def _token_status(page, token: str) -> int:
    """The HTTP status ChatGPT gives this token for the smallest chat listing."""
    url = f'{BASE_URL}/backend-api/conversations?offset=0&limit=1&order=updated'
    return page.evaluate(_GET_JS, {'url': url, 'token': token})['status']


def ensure_logged_in(page):
    """Return an access token, asking the user to log in in the browser
    window first when the session has none, or has one ChatGPT refuses: the
    page keeps handing out its token after ChatGPT has ended the login."""
    browser.open_login_page(page, BASE_URL)
    probe = browser.LoginProbe(
        lambda: get_session_token(page), lambda token: _token_status(page, token))
    ready = browser.wait_until_ready(page, probe, grace_s=4.0)
    if ready:
        return ready
    return browser.wait_for_login(
        page, PROVIDER, 'ChatGPT', probe,
        reopen=lambda: browser.open_login_page(page, BASE_URL))


def list_conversations(page, token: str, *, archived: bool = False) -> list[dict]:
    """Every conversation outside projects, most recently updated first,
    paged by offset until an empty page."""
    items, offset = [], 0
    seen = set()
    extra = '&is_archived=true' if archived else ''
    while True:
        data = _get(page, token,
                    f'{BASE_URL}/backend-api/conversations?offset={offset}'
                    f'&limit={PAGE_LIMIT}&order=updated{extra}')
        batch = data.get('items') if isinstance(data, dict) else None
        if not isinstance(batch, list):
            raise RuntimeError('unexpected ChatGPT conversation list shape')
        added = 0
        for item in batch:
            if not isinstance(item, dict) or not item.get('id'):
                raise RuntimeError('unexpected ChatGPT conversation row')
            if item['id'] not in seen:
                seen.add(item['id'])
                items.append(item)
                added += 1
        offset += len(batch)
        # The service can report a null or underestimated total. Only an
        # empty page proves this listing is exhausted, even after short pages.
        if not batch:
            return items
        if not added:
            raise RuntimeError('ChatGPT conversation pagination made no progress')


def list_archived_conversations(page, token: str) -> list[dict]:
    """Every archived conversation at ChatGPT, paged until an empty page."""
    return list_conversations(page, token, archived=True)


# ---------------------------------------------------------------------------
# Projects (OpenAI calls them "gizmos" internally; flow per MIT-licensed
# pionxzh/chatgpt-exporter). Chats inside Projects are INVISIBLE to the main
# /conversations listing - they must be enumerated per project.
# ---------------------------------------------------------------------------
def list_projects(page, token: str) -> list[dict]:
    """GET /backend-api/gizmos/snorlax/sidebar (cursor-paginated).
    Returns [{'id': 'g-p-...', 'name': '...'}]."""
    projects, cursor = [], None
    seen_cursors, seen_ids = set(), set()
    while True:
        url = (f'{BASE_URL}/backend-api/gizmos/snorlax/sidebar'
               f'?conversations_per_gizmo=0')
        if cursor is not None:
            url += '&' + urlencode({'cursor': cursor})
        data = _get(page, token, url)
        batch = data.get('items') if isinstance(data, dict) else None
        if not isinstance(batch, list):
            raise RuntimeError('unexpected ChatGPT project list shape')
        for it in batch:
            g = (it.get('gizmo') or {}).get('gizmo') or {}
            gid = g.get('id')
            if gid and gid not in seen_ids:
                seen_ids.add(gid)
                name = (g.get('display') or {}).get('name') or g.get('name') or ''
                projects.append({'id': gid, 'name': name})
        cursor = data.get('cursor')
        if cursor is None:
            return projects
        if cursor in seen_cursors:
            raise RuntimeError('ChatGPT returned a repeated project cursor')
        seen_cursors.add(cursor)


def list_project_conversations(page, token: str, gizmo_id: str) -> list[dict]:
    """GET /backend-api/gizmos/<id>/conversations (alphanumeric cursor)."""
    items, cursor = [], 0
    seen_cursors, seen_ids = set(), set()
    while True:
        data = _get(page, token,
                    f'{BASE_URL}/backend-api/gizmos/{gizmo_id}/conversations'
                    f'?{urlencode({"cursor": cursor, "limit": 50})}')
        batch = data.get('items') if isinstance(data, dict) else None
        if not isinstance(batch, list):
            raise RuntimeError('unexpected ChatGPT project conversation list shape')
        for item in batch:
            if not isinstance(item, dict) or not item.get('id'):
                raise RuntimeError('unexpected ChatGPT project conversation row')
            if item['id'] not in seen_ids:
                seen_ids.add(item['id'])
                items.append(item)
        cursor = data.get('cursor')
        if not batch or cursor is None:
            return items
        if cursor in seen_cursors:
            raise RuntimeError('ChatGPT returned a repeated project conversation cursor')
        seen_cursors.add(cursor)


def list_all_conversations(page, token: str) -> list[dict]:
    """Projects FIRST, then the main list; deduped by chat id.
    Each item gets a '_project' field (None for unfiled chats).

    Projects must be added first: the main /conversations list can include
    project chats in its items (its 'total' field is unreliable), so project
    tagging must happen before the main list dedups them away."""
    seen: set[str] = set()
    out: list[dict] = []

    def add(items, project):
        for it in items:
            cid = it.get('id')
            if cid and cid not in seen:
                seen.add(cid)
                it['_project'] = project
                out.append(it)

    projects = list_projects(page, token)

    def fetch_project(proj: dict) -> list[dict]:
        try:
            return list_project_conversations(page, token, proj['id'])
        except Exception as e:
            raise RuntimeError(
                f"Could not list ChatGPT project '{proj['name']}': {e}. "
                'The database may be incomplete; retry the update.'
            ) from e

    project_batches = concurrency.run_bounded(
        projects, fetch_project, max_workers=3, thread_name_prefix='reclaim-cg-proj')
    for proj, items in zip(projects, project_batches, strict=True):
        add(items, proj['name'])
    add(list_conversations(page, token), None)
    return out


# ---------------------------------------------------------------------------
# Conversation parsing (linearize + asset collection)
# ---------------------------------------------------------------------------
_ASSET_RE = re.compile(r'(?:file-service|sediment)://(file[-_][A-Za-z0-9-]+)')
_SANDBOX_LINK_RE = re.compile(
    r'(!?)\[[^\]\n]*\]\((sandbox:(/mnt/data/(?:[^()"\s]| (?!")|\([^()"\n]*\))+))'
    r'(?:\s+"[^"\n]*")?\)')
_FENCE_RE = re.compile(r'(?m)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$', re.DOTALL)
_PERMANENT_FILE_ERRORS = frozenset({
    'ace_pod_expired', 'file_not_found', 'not_found', 'sediment_pointer_not_found',
})


def _is_image_bytes(blob: bytes) -> bool:
    """True when `blob` starts with PNG, JPEG, GIF, or WebP magic bytes."""
    return (blob.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff', b'GIF87a', b'GIF89a'))
            or (len(blob) >= 12 and blob[:4] == b'RIFF' and blob[8:12] == b'WEBP'))


def _uploaded_ids(meta: dict) -> list[str]:
    """Files the user attached to the message (metadata.attachments)."""
    return [a['id'] for a in meta.get('attachments') or []
            if isinstance(a, dict) and isinstance(a.get('id'), str)
            and re.fullmatch(r'file[-_][A-Za-z0-9-]+', a['id'])]


def _node_to_turn(node: dict) -> tuple[Turn | None, list[str]]:
    """Convert one mapping node. Returns (turn, [asset file ids])."""
    visible = _visible_message(node)
    if visible is None:
        return None, []
    msg, role = visible
    texts, asset_ids = [], []
    for part in _content_parts(msg):
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict):
            pointer = part.get('asset_pointer') or ''
            m = _ASSET_RE.search(pointer)
            if m:
                asset_ids.append(m.group(1))
            elif part.get('text'):
                texts.append(part['text'])

    asset_ids = list(dict.fromkeys(asset_ids + _uploaded_ids(msg.get('metadata') or {})))
    text = '\n\n'.join(t for t in texts if t and t.strip())
    if not text.strip() and not asset_ids:
        return None, []
    return Turn(role=role, text=text.strip()), asset_ids


def _download_error(exc: Exception) -> dict:
    if isinstance(exc, retry.RequestFailed) and exc.status is not None:
        reason = f'HTTP {exc.status}: {exc.detail}' if exc.detail else f'HTTP {exc.status}'
        return {'error': reason, 'error_status': exc.status}
    return {'error': str(exc) or type(exc).__name__}


def _download_signed(page, token: str, meta_url: str) -> tuple[bytes | None, dict]:
    """Two-step signed download: metadata JSON with `download_url`, then bytes."""
    try:
        meta = _get(page, token, meta_url)
    except Exception as exc:
        return None, _download_error(exc)
    if meta.get('status') != 'success' or not meta.get('download_url'):
        return None, meta
    try:
        # A file in the user's library has a link without a host.
        url = urljoin(BASE_URL, meta['download_url'])
        blob = retry.fetch_binary(page, url, timeout=120000)
        if blob.status == 200:
            body = blob.body()
            if body:
                return body, meta
            return None, {**meta, 'error': 'empty file response'}
        return None, {**meta, 'error': f'HTTP {blob.status}', 'error_status': blob.status}
    except Exception as exc:
        problem = str(exc) or type(exc).__name__
    return None, {**meta, 'error': problem}


def _download_asset(page, token: str, conv_id: str,
                    file_id: str) -> tuple[bytes | None, dict]:
    """Two-step file download (per pionxzh/chatgpt-exporter, MIT):
    1. GET /backend-api/files/download/<id> -> JSON {status, download_url,
       file_name, mime_type, file_size_bytes}
    2. GET the signed download_url -> bytes
    The first names the chat: without it ChatGPT refuses many uploads (HTTP 403).
    Returns (bytes, meta); (None, meta with the reason as 'error') when it fails."""
    query = urlencode({'conversation_id': conv_id, 'inline': 'false'})
    meta_url = f'{BASE_URL}/backend-api/files/download/{file_id}?{query}'
    return _download_signed(page, token, meta_url)


def _download_sandbox(page, token: str, conv_id: str, message_id: str,
                      sandbox_path: str) -> tuple[bytes | None, dict]:
    """Download a code-interpreter file via `/conversation/<id>/interpreter/download`."""
    query = urlencode({'message_id': message_id, 'sandbox_path': sandbox_path})
    meta_url = f'{BASE_URL}/backend-api/conversation/{conv_id}/interpreter/download?{query}'
    return _download_signed(page, token, meta_url)


def _why(meta: dict) -> str:
    """Why ChatGPT did not hand over a file, as ' (reason)', when it said."""
    reason = meta.get('error_code') or meta.get('error') or (
        meta.get('status') if meta.get('status') not in (None, 'success') else '')
    return f' ({reason})' if isinstance(reason, str) and reason else ''


def _is_image_download(blob: bytes, mime: str) -> bool:
    return mime.startswith('image/') or (mime in ('', 'application/octet-stream')
                                         and _is_image_bytes(blob))


def _warn_unavailable(title: str, unavailable: list[str]) -> None:
    shown = ', '.join(unavailable[:5]) + (
        f' and {len(unavailable) - 5} more' if len(unavailable) > 5 else '')
    them = 'it' if len(unavailable) == 1 else 'them'
    emit(None, 'warning', PROVIDER, title, message=(
        f'could not save {shown}; the service reported the file as not found, '
        f'so the chat was saved without {them}'))


def _record_missing_file(what: str, info: dict, unavailable: list[str] | None) -> None:
    code = str(info.get('error_code') or '').lower()
    permanent = info.get('error_status') == 404 or code in _PERMANENT_FILE_ERRORS
    if permanent and unavailable is not None:
        unavailable.append(what)
    else:
        engine.missed(PROVIDER, what)


def _add_files(page, token: str, conv_id: str, turn: Turn, node: dict,
               asset_ids: list[str], *, unavailable: list[str] | None = None) -> None:
    """Download the turn's files: images into turn.images, others as
    attachments. A file that cannot be downloaded leaves a note in the text,
    and the engine has the next update try again (`engine.missed`) unless
    the service reported HTTP 404 (collected into `unavailable` once)."""
    meta = (node.get('message') or {}).get('metadata') or {}
    uploads = {a['id']: a for a in meta.get('attachments') or []
               if isinstance(a, dict) and a.get('id')}
    downloaded = concurrency.run_bounded(
        asset_ids, lambda fid: _download_asset(page, token, conv_id, fid),
        max_workers=4, thread_name_prefix='reclaim-cg-file')
    for fid, (blob, info) in zip(asset_ids, downloaded, strict=True):
        if blob is None:
            turn.text += '\n\n*[attachment could not be downloaded]*'
            name = info.get('file_name') or uploads.get(fid, {}).get('name') or fid
            _record_missing_file(f'attachment {name}{_why(info)}', info, unavailable)
            continue
        mime = (info.get('mime_type') or '').split(';', 1)[0].strip().lower()
        if _is_image_download(blob, mime):
            turn.images.append(blob)
            continue
        # the download's name, else the name the user uploaded it with
        name = info.get('file_name') or uploads.get(fid, {}).get('name') or f'file_{fid[:12]}'
        if '.' not in name:
            name += {'application/pdf': '.pdf'}.get(mime, '')
        turn.attachments.append(Attachment(
            filename=name, kind='image' if _IMG_EXT.search(name) else 'document',
            data=blob, description=name))


def _fenced_spans(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in _FENCE_RE.finditer(text)]


def _in_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= pos < end for start, end in spans)


def _strip_sandbox_image_links(text: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        before, after = text[:start], text[end:]
        if not before.strip():
            text = after.lstrip('\n')
        elif not after.strip():
            text = before.rstrip('\n')
        else:
            trail = len(before) - len(before.rstrip('\n'))
            lead = len(after) - len(after.lstrip('\n'))
            if trail + lead >= 3:
                text = before.rstrip('\n') + '\n\n' + after.lstrip('\n')
            else:
                text = before + after
    return text


def _add_sandbox_files(page, token: str, conv_id: str, turn: Turn, node: dict,
                       *, unavailable: list[str] | None = None) -> None:
    """Download images and files code interpreter wrote to `sandbox:/mnt/data/...`."""
    spans = _fenced_spans(turn.text)
    matches = [m for m in _SANDBOX_LINK_RE.finditer(turn.text) if not _in_spans(m.start(), spans)]
    if not matches:
        return
    msg_id = (node.get('message') or {}).get('id') or node.get('id') or ''
    if not msg_id:
        return
    by_path: dict[str, list[re.Match]] = {}
    for match in matches:
        by_path.setdefault(match.group(3), []).append(match)
    to_strip: list[tuple[int, int]] = []
    paths = list(by_path.items())
    downloaded = concurrency.run_bounded(
        paths, lambda item: _download_sandbox(page, token, conv_id, msg_id, item[0]),
        max_workers=4, thread_name_prefix='reclaim-cg-sbx')
    for (sandbox_path, group), (blob, info) in zip(paths, downloaded, strict=True):
        fallback = sandbox_path.rsplit('/', 1)[-1] or 'generated_file'
        if blob is None:
            _record_missing_file(f'generated file {fallback}{_why(info)}', info, unavailable)
            continue
        mime = (info.get('mime_type') or '').split(';', 1)[0].strip().lower()
        img_spans = [m.span() for m in group if m.group(1)]
        if img_spans:
            turn.images.append(blob)
            to_strip.extend(img_spans)
            continue
        name = info.get('file_name') or fallback
        kind = 'image' if (_is_image_download(blob, mime) or _IMG_EXT.search(name)) else 'document'
        turn.attachments.append(Attachment(
            filename=name, kind=kind, data=blob, description=name))
    if to_strip:
        turn.text = _strip_sandbox_image_links(turn.text, to_strip)


def fetch_conversation(page, token: str, conv_id: str, title: str = '') -> tuple[Chat, dict]:
    data = _get(page, token, f'{BASE_URL}/backend-api/conversation/{conv_id}')
    mapping = data.get('mapping') or {}
    turns = []
    unavailable: list[str] = []
    for node in replay_canvases(_linearize(mapping, data.get('current_node')), mapping):
        turn, asset_ids = _node_to_turn(node)
        if turn is not None:
            _add_files(page, token, conv_id, turn, node, asset_ids, unavailable=unavailable)
            _add_sandbox_files(page, token, conv_id, turn, node, unavailable=unavailable)
            turns.append(turn)
    resolved_title = _clean_title(title) or _clean_title(data.get('title')) or '(untitled)'
    chat = Chat(id=conv_id, title=resolved_title,
                source_url=f'{BASE_URL}/c/{conv_id}', turns=turns, provider=PROVIDER)
    if not chat.visible_turns():
        raise RuntimeError('ChatGPT returned no readable messages; response shape may have changed')
    if unavailable:
        _warn_unavailable(chat.title, unavailable)
    return chat, data


def _project_name(item: dict, data: dict, project_names: dict[str, str] | None) -> str | None:
    """The listing's project, else the project named by the conversation itself.

    A chat fetched by URL has no listing entry; without this it would be
    saved outside its project folder."""
    if '_project' in item or not project_names:
        return item.get('_project')
    if data.get('gizmo_type') != 'snorlax':
        return None
    return project_names.get(data.get('gizmo_id') or '')


class ChatGPT(engine.Provider):
    """What only ChatGPT does; the engine does the rest."""

    name = PROVIDER
    folder = 'ChatGPT'
    description = ('Save ChatGPT conversations incl. Projects to the database '
                   '(update by default).')
    noun = 'conversations'
    pace = 0.4
    max_concurrency = 3

    def open(self, page):
        return SimpleNamespace(page=page, token=ensure_logged_in(page),
                               project_names=None, project_lock=threading.Lock(),
                               listing_complete=True)

    def listing_text(self) -> str:
        return 'Listing conversations (main list + projects)...'

    def found_text(self, refs) -> str:
        in_projects = sum(1 for r in refs if (r.data or {}).get('_project'))
        return f'Found {len(refs)} conversations ({in_projects} in projects)'

    def listing(self, s) -> list[engine.ChatRef]:
        s.listing_complete = True
        return [engine.ChatRef(id=item.get('id', ''), title=_clean_title(item.get('title')),
                               updated_at=item.get('update_time'), data=item,
                               project=item.get('_project'),
                               state='archived' if item.get('is_archived') else 'active')
                for item in list_all_conversations(s.page, s.token)]

    def archived_listing(self, s) -> list[engine.ChatRef]:
        return [engine.ChatRef(id=item.get('id', ''), title=_clean_title(item.get('title')),
                               updated_at=item.get('update_time'), data=item,
                               state='archived')
                for item in list_archived_conversations(s.page, s.token)]

    def confirm_status(self, s, chat_id: str) -> str:
        try:
            data = _get(s.page, s.token,
                        f'{BASE_URL}/backend-api/conversation/{chat_id}', retries=1)
        except Exception as exc:
            return 'deleted' if retry.is_not_found(exc) else 'unconfirmed'
        if isinstance(data, dict):
            if data.get('is_archived'):
                return 'archived'
            if data.get('mapping'):
                return 'active'
        return 'unconfirmed'

    def from_url(self, s, url: str) -> engine.ChatRef:
        return engine.ChatRef(id=url.rstrip('/').split('/')[-1].split('?')[0], data={})

    def fetch(self, s, ref: engine.ChatRef) -> engine.Fetched:
        item = ref.data or {}
        chat, raw = fetch_conversation(s.page, s.token, ref.id,
                                       _clean_title(item.get('title')) or _clean_title(ref.title))
        project_names = s.project_names
        if '_project' not in item and project_names is None:
            # Fetched by URL: find its project from the conversation itself.
            with getattr(s, 'project_lock', _PROJECT_LOCK):
                if s.project_names is None:
                    s.project_names = {p['id']: p['name'] for p in list_projects(s.page, s.token)}
                project_names = s.project_names
        chat.project = _project_name(item, raw, project_names)
        return engine.Fetched(chat, raw=raw)


SPEC = ChatGPT()


if __name__ == '__main__':
    raise SystemExit(SPEC.main())
