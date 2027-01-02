"""Claude provider (scrape mode) — claude.ai API replay.

Cookie auth only (no bearer token): the `sessionKey` cookie is the
session, `lastActiveOrg` names the org whose id prefixes every API path.
Page-side fetch() attaches the cookies automatically.

  GET /api/organizations/{orgId}/chat_conversations?offset=N&limit=M
  GET /api/organizations/{orgId}/chat_conversations/{uuid}
      ?tree=true&rendering_mode=messages&render_all_tools=true

Endpoints + shapes verified against live traffic by claude-exporter
(glebmish, docs/claude-ai-api.md; Kept commit ddfbcc2 confirms offset
pagination). Every chat carries abandoned edit-branches in
`chat_messages`; the active lineage is recovered by walking
`parent_message_uuid` pointers from `current_leaf_message_uuid` to the
root (fallback: full array, never render nothing). Thinking blocks are
removed without hiding the accompanying answer; tool_use/tool_result blocks are
skipped in v1 (known gap — artifacts/research reports live there).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit

from ..core import browser, concurrency, engine, retry
from ..core.model import Attachment, Chat, Turn

BASE_URL = 'https://claude.ai'
PROVIDER = 'claude'
LIST_LIMIT = 50

_GET_JS = """async (args) => {
    const resp = await fetch(args.url, {
        headers: {'accept': 'application/json'},
        credentials: 'include',
        signal: AbortSignal.timeout(60000),
    });
    const text = await resp.text();
    return {status: resp.status, text, retryAfter: resp.headers.get('retry-after')};
}"""


def _get(page, url: str, retries: int = 3, *, record: bool = True) -> dict:
    """Page-side GET (cookies attach automatically) with the shared retry
    policy (see core/retry.py); returns parsed JSON."""
    response = retry.send(lambda: page.evaluate(_GET_JS, {'url': url}),
                          what=f'Claude GET {url[:80]}', retries=retries, give_back=(404,),
                          record=record)
    if response['status'] == 404:
        raise retry.RequestFailed('HTTP 404 — chat deleted?', 404)
    return json.loads(response['text'])


def _cookies(page) -> dict:
    return {c['name']: c['value'] for c in page.context.cookies()}


def _login_status(page) -> int:
    """The HTTP status Claude gives the saved login, 401 when it refuses it. Claude
    itself answers 403 then, as Cloudflare in front of it does for other reasons."""
    response = page.evaluate(_GET_JS, {'url': f'{BASE_URL}/api/organizations'})
    refused = response['status'] == 403 and 'account_session_invalid' in response['text']
    return 401 if refused else response['status']


def ensure_logged_in(page) -> str:
    """Bring the session up, return the org id (uuid).

    Org id from the `lastActiveOrg` cookie; fallback: GET
    /api/organizations and take the first org's uuid. Waits for a human
    login (window shown) if the sessionKey cookie is missing or refused.
    """
    # Page-side fetch() needs a claude.ai page even when the session cookie
    # already exists: from about:blank or another provider's page in
    # `reclaim all`, every request fails with "Failed to fetch".
    if urlsplit(page.url).hostname != urlsplit(BASE_URL).hostname:
        browser.open_login_page(page, BASE_URL)
    probe = browser.LoginProbe(
        lambda: _cookies(page).get('sessionKey'), lambda _: _login_status(page))
    if not browser.wait_until_ready(page, probe, grace_s=4.0):
        browser.wait_for_login(page, PROVIDER, 'Claude', probe,
                               reopen=lambda: browser.open_login_page(page, BASE_URL))
    org = _cookies(page).get('lastActiveOrg')
    if not org:
        data = _get(page, f'{BASE_URL}/api/organizations', record=False)
        orgs = data if isinstance(data, list) else data.get('organizations') or []
        if not orgs:
            raise RuntimeError('no organizations in /api/organizations — account issue?')
        org = orgs[0].get('uuid') or orgs[0].get('id')
        if not org:
            raise RuntimeError('unexpected organization shape: '
                               f'{json.dumps(orgs[0])[:200]}')
    return org


def _page_rows(data) -> list:
    """The conversations of one list page: the response itself (offset
    paging) or its conversations/items/data field (cursor paging)."""
    rows = data
    if isinstance(data, dict):
        rows = next((data[key] for key in ('conversations', 'items', 'data') if key in data), None)
    if not isinstance(rows, list):
        raise RuntimeError('unexpected Claude conversation list shape')
    return rows


def _next_cursor(data, seen: set[str]) -> str | None:
    """The cursor of the next page, None after the last one."""
    cursor = data.get('nextCursor') or data.get('cursor')
    if not cursor:
        return None
    if not isinstance(cursor, str) or cursor in seen:
        raise RuntimeError('Claude returned an invalid or repeated conversation cursor')
    seen.add(cursor)
    return cursor


def list_chats(page, org: str) -> list[dict]:
    """GET .../chat_conversations, offset- or cursor-paginated. Normalized
    items: {'id': uuid, 'title': name, 'updated_at': <ISO string>}.

    Stops with an error rather than looping when a page adds nothing new or
    a cursor repeats."""
    items: dict[str, dict] = {}  # by uuid, in listing order
    offset, cursor, seen_cursors = 0, None, set()
    while True:
        query: dict[str, str | int] = {'limit': LIST_LIMIT}
        query['cursor' if cursor is not None else 'offset'] = cursor if cursor is not None else offset
        data = _get(page, f'{BASE_URL}/api/organizations/{org}'
                          f'/chat_conversations?{urlencode(query)}')
        rows = _page_rows(data)
        before = len(items)
        for row in rows:
            if not isinstance(row, dict) or not row.get('uuid'):
                raise RuntimeError('unexpected Claude conversation row')
            proj = row.get('project')
            project = (proj.get('name') if isinstance(proj, dict) else row.get('project_name')) or None
            items.setdefault(row['uuid'], {'id': row['uuid'], 'title': row.get('name') or '',
                                           'updated_at': row.get('updated_at'), 'project': project})
        if rows and len(items) == before:
            raise RuntimeError('Claude conversation pagination made no progress')
        cursor_mode = isinstance(data, dict) and any(
            key in data for key in ('conversations', 'items', 'cursor', 'nextCursor'))
        if cursor_mode:
            cursor = _next_cursor(data, seen_cursors)
            if cursor is None:
                return list(items.values())
        elif not rows:
            return list(items.values())
        offset += len(rows)


# ---------------------------------------------------------------------------
# Conversation parsing (pure, fixture-tested)
# ---------------------------------------------------------------------------
def active_lineage(messages: list[dict], leaf_uuid) -> list[dict]:
    """The current message chain: leaf -> parent pointers -> root, reversed.

    Every Claude chat keeps abandoned edit-branches in `chat_messages`;
    only this lineage is what the user sees. Fallback: full array when
    the leaf is missing (never render nothing).
    """
    by_uuid = {m.get('uuid'): m for m in messages if m.get('uuid')}
    if leaf_uuid and leaf_uuid in by_uuid:
        chain: list[dict] = []
        cur = leaf_uuid
        seen = set()
        while cur and cur in by_uuid and cur not in seen:
            seen.add(cur)
            m = by_uuid[cur]
            chain.append(m)
            parent = m.get('parent_message_uuid')
            cur = parent
        chain.reverse()
        return chain
    return list(messages)


def _uploads(m: dict) -> list[Attachment]:
    """Pasted or uploaded files (their extracted text is kept) and uploaded
    images (downloaded later from their preview URL)."""
    attachments = []
    for a in m.get('attachments') or []:
        if isinstance(a, dict):
            name = a.get('file_name') or 'file'
            text = a.get('extracted_content') or ''
            attachments.append(Attachment(filename=name, kind='document',
                                          data=text.encode('utf-8') if text else None,
                                          description=name, source_url=a.get('file_url') or ''))
    for f in m.get('files') or []:
        if isinstance(f, dict):
            url = (f.get('preview_asset') or {}).get('url') or f.get('preview_url') or ''
            if url.startswith('/'):
                url = BASE_URL + url
            name = f.get('file_name') or 'image'
            attachments.append(Attachment(filename=name, kind='image', data=None,
                                          source_url=url, description=name))
    return attachments


def _block_turn(m: dict) -> tuple[str, bool, list[Attachment]]:
    """One message -> (text, had_thinking, attachments)."""
    if m.get('sender') not in ('human', 'assistant'):
        return '', False, []
    blocks = [b for b in m.get('content') or [] if isinstance(b, dict)]
    # tool_use / tool_result / image blocks: skipped in v1 (documented gap)
    texts: list[str] = [b['text'] for b in blocks if b.get('type') == 'text' and b.get('text')]
    thought = any(b.get('type') == 'thinking' for b in blocks)
    if not texts and isinstance(m.get('text'), str):
        texts.append(m['text'])  # older messages without content blocks
    return '\n\n'.join(texts).strip(), thought, _uploads(m)


def parse_chat(data: dict, chat_id: str, source_url: str,
               title: str = '') -> Chat:
    """Envelope JSON -> canonical Chat (pure; image bytes are None here)."""
    turns = []
    for m in active_lineage(data.get('chat_messages') or [],
                            data.get('current_leaf_message_uuid')):
        text, thought, atts = _block_turn(m)
        if not text and not atts and not thought:
            continue
        sender = m.get('sender')
        turns.append(Turn(role='user' if sender == 'human' else 'model',
                          text=text, thought=thought and not text and not atts,
                          had_thoughts=thought, attachments=atts))
    name = title or data.get('name') or '(untitled)'
    return Chat(id=chat_id, title=name, source_url=source_url,
                turns=turns, provider=PROVIDER)


def fetch_conversation(page, org: str, conv_id: str, title: str = '') -> tuple[Chat, dict]:
    data = _get(page, f'{BASE_URL}/api/organizations/{org}/chat_conversations/'
                      f'{conv_id}?tree=true&rendering_mode=messages'
                      f'&render_all_tools=true')
    chat = parse_chat(data, conv_id, f'{BASE_URL}/chat/{conv_id}', title)
    if not chat.visible_turns():
        raise RuntimeError('Claude returned no readable messages; response shape may have changed')
    # Materialize image uploads (signed preview URLs, page-side). One that
    # cannot be downloaded stays a link, and the next update tries again.
    pending = [att for turn in chat.turns for att in turn.attachments
               if att.kind == 'image' and att.data is None and att.source_url]
    problems = concurrency.run_bounded(
        pending, lambda att: _download_image(page, att),
        max_workers=4, thread_name_prefix='reclaim-claude-img')
    for att, problem in zip(pending, problems, strict=True):
        if problem:
            engine.missed(PROVIDER, f'image {att.filename} ({problem})')
    return chat, data


def _download_image(page, att: Attachment) -> str:
    """Fill `att.data` from its link; '' when done, else what went wrong."""
    try:
        resp = retry.fetch_binary(page, att.source_url, timeout=120000)
        body = resp.body() if resp.status == 200 else b''
    except Exception as exc:
        return str(exc) or type(exc).__name__
    if not body:
        return f'HTTP {resp.status}' if resp.status != 200 else 'empty'
    att.data = body
    return ''


class Claude(engine.Provider):
    """What only Claude does; the engine does the rest."""

    name = PROVIDER
    folder = 'Claude'
    description = 'Save Claude.ai conversations to the database (update by default).'
    noun = 'conversations'
    pace = 0.4
    max_concurrency = 2

    def open(self, page):
        return SimpleNamespace(page=page, org=ensure_logged_in(page), listing_complete=True)

    def listing(self, s) -> list[engine.ChatRef]:
        s.listing_complete = True
        return [engine.ChatRef(id=item.get('id', ''), title=item.get('title', ''),
                               updated_at=item.get('updated_at'), data=item,
                               project=item.get('project'))
                for item in list_chats(s.page, s.org)]

    def from_url(self, s, url: str) -> engine.ChatRef:
        return engine.ChatRef(id=url.rstrip('/').split('/')[-1].split('?')[0])

    def fetch(self, s, ref: engine.ChatRef) -> engine.Fetched:
        chat, raw = fetch_conversation(s.page, s.org, ref.id, ref.title)
        if ref.project:
            chat.project = ref.project
        return engine.Fetched(chat, raw=raw)

    def confirm_status(self, s, chat_id: str) -> str:
        try:
            data = _get(s.page, f'{BASE_URL}/api/organizations/{s.org}/chat_conversations/'
                                f'{chat_id}?tree=true&rendering_mode=messages', retries=1)
        except Exception as exc:
            return 'deleted' if retry.is_not_found(exc) else 'unconfirmed'
        if isinstance(data, dict) and ('chat_messages' in data or 'uuid' in data):
            return 'active'
        return 'unconfirmed'


SPEC = Claude()


if __name__ == '__main__':
    raise SystemExit(SPEC.main())
