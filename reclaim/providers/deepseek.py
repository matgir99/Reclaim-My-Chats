"""DeepSeek Chat provider — authenticated history API plus cached discovery.

List both pinned and unpinned server history; supplement it with IDs from
IndexedDB, which only contains chats previously loaded in this browser.
Fetch selected conversations from the history API. The service may limit
older list results; neither an empty cache nor a short API list proves the
account's entire history has been recovered (see docs/UPSTREAM_REVIEW.md).

Fragment handling: REQUEST (user) and RESPONSE (assistant) are kept; THINK
(model reasoning) is dropped; SEARCH fragments provide citation URLs mapped
from [citation:N] to [-N](url).
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from urllib.parse import urlencode

from ..core import browser, concurrency, engine, retry
from ..core.events import emit
from ..core.model import Attachment, Chat, Turn

BASE_URL = 'https://chat.deepseek.com/'
PROVIDER = 'deepseek'
_IMG_EXTS = re.compile(r'\.(png|jpe?g|gif|webp)$', re.IGNORECASE)


# ---------------------------------------------------------------------------
# Login + API reads (tokens stay inside the browser page)
# ---------------------------------------------------------------------------
_HAS_TOKEN_JS = """() => {
    try { return !!JSON.parse(localStorage.getItem('userToken') || '{}').value; }
    catch { return false; }
}"""

_GET_JS = """async (args) => {
    let token;
    try { token = JSON.parse(localStorage.getItem('userToken') || '{}').value; }
    catch { /* handled below */ }
    if (typeof token === 'string') {
        token = token.trim().replace(/^(?:bearer\\s+)+/i, '').trim();
    }
    if (typeof token !== 'string' || !token) throw new Error('DeepSeek login required');
    const response = await fetch(args.url, {
        credentials: 'include',
        headers: {'accept': 'application/json', 'authorization': 'Bearer ' + token},
        signal: AbortSignal.timeout(60000),
    });
    return {status: response.status, text: await response.text(),
            retryAfter: response.headers.get('retry-after')};
}"""


# DeepSeek answers a refused login with HTTP 200 and one of these envelope codes:
# no token, and a token that is invalid or has ended.
_LOGIN_REFUSED = (40002, 40003)


def _login_status(page) -> int:
    """200 when DeepSeek accepts the page's token, 401 when it refuses it."""
    url = BASE_URL + 'api/v0/chat_session/fetch_page?lte_cursor.pinned=true'
    response = page.evaluate(_GET_JS, {'url': url})
    if response['status'] != 200:
        return response['status']
    code = json.loads(response['text']).get('code')
    if code in _LOGIN_REFUSED:
        return 401
    return 200 if code == 0 else 500


def ensure_logged_in(page):
    """Open DeepSeek and, when the page holds no login token or one DeepSeek
    refuses, ask the user to log in in the browser window and wait for one."""
    browser.open_login_page(page, BASE_URL)
    probe = browser.LoginProbe(
        lambda: bool(page.evaluate(_HAS_TOKEN_JS)), lambda _: _login_status(page))
    if not browser.wait_until_ready(page, probe, grace_s=3.0):
        browser.wait_for_login(page, PROVIDER, 'DeepSeek', probe,
                               reopen=lambda: browser.open_login_page(page, BASE_URL))


# DeepSeek answers HTTP 200 for a chat that does not exist, with this error in
# the envelope instead of a 404 (seen live for well-formed ids, November 2026).
_NO_SUCH_CHAT = (0, 1, 'invalid chat session id')


class Rejected(RuntimeError):
    """The history API answered, but its envelope reports an error."""

    def __init__(self, code, biz_code=None, biz_msg=None):
        self.code, self.biz_code, self.biz_msg = code, biz_code, biz_msg
        if (code, biz_code, biz_msg) == _NO_SUCH_CHAT:
            message = 'DeepSeek says this chat does not exist (invalid chat session id)'
        else:
            message = (f'DeepSeek history API rejected the request (code {code}, '
                       f'biz_code {biz_code}); check your login and retry')
        super().__init__(message)


def _is_missing_chat(exc: BaseException) -> bool:
    return isinstance(exc, Rejected) and (exc.code, exc.biz_code, exc.biz_msg) == _NO_SUCH_CHAT


def _api_get(page, path: str, params: dict | None = None) -> dict:
    """GET a history API path from the page and return its biz_data, raising
    `Rejected` when the envelope reports an error (code or biz_code other than 0)."""
    url = BASE_URL + 'api/v0/' + path
    if params:
        url += '?' + urlencode(params)
    response = retry.send(lambda: page.evaluate(_GET_JS, {'url': url}),
                          what='DeepSeek history API')
    try:
        envelope = json.loads(response['text'])
        if envelope.get('code') != 0:  # login failures come with "data": null
            raise Rejected(envelope.get('code'))
        data = envelope['data']
        if data.get('biz_code') != 0:
            raise Rejected(0, data.get('biz_code'), data.get('biz_msg'))
        result = data['biz_data']
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError('unexpected DeepSeek history API response') from exc
    if not isinstance(result, dict):
        raise RuntimeError('unexpected DeepSeek history API payload')
    return result


def list_chats(page) -> list[dict]:
    """One pass over the server listing, pinned chats first.

    The cursor is the last row's position, (pinned, updated_at), in a list
    sorted pinned-first. It must use that row's own pinned flag: asking for
    pinned=true before an unpinned row's time restarts the unpinned section,
    so a separate pinned pass repeats the first page forever. A page that
    adds no chat while more are reported is an error, not a complete list.
    """
    chats, seen, seen_cursors = [], set(), set()
    params: dict[str, str | int | float] = {'lte_cursor.pinned': 'true'}
    while True:
        data = _api_get(page, 'chat_session/fetch_page', params)
        batch = data.get('chat_sessions')
        if not isinstance(batch, list) or not isinstance(data.get('has_more'), bool):
            raise RuntimeError('unexpected DeepSeek conversation list shape')
        added = 0
        for item in batch:
            if not isinstance(item, dict) or not item.get('id'):
                raise RuntimeError('unexpected DeepSeek conversation row')
            if item['id'] not in seen:
                seen.add(item['id'])
                chats.append(item)
                added += 1
        if not data['has_more']:
            return chats
        last = batch[-1] if batch else {}
        cursor = (bool(last.get('pinned')), last.get('updated_at'))
        if (not added or not isinstance(cursor[1], (int, float))
                or isinstance(cursor[1], bool) or cursor in seen_cursors):
            raise RuntimeError('DeepSeek conversation pagination made no progress; the database may be incomplete')
        seen_cursors.add(cursor)
        params = {'lte_cursor.pinned': 'true' if cursor[0] else 'false',
                  'lte_cursor.updated_at': cursor[1]}


def fetch_record(page, chat_id: str) -> dict:
    data = _api_get(page, 'chat/history_messages',
                    {'chat_session_id': chat_id, 'cache_version': 0})
    if (not isinstance(data.get('chat_session'), dict)
            or data['chat_session'].get('id') != chat_id
            or not isinstance(data.get('chat_messages'), list)):
        raise RuntimeError('unexpected DeepSeek conversation shape')
    return {'data': data}


def read_summaries(page) -> list[dict]:
    """Optional discovery of previously cached chat IDs, without creating a DB."""
    return page.evaluate("""() => {
        return new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('Cache read timed out')), 10000);
            const done = (rows) => { clearTimeout(timer); resolve(rows); };
            const fail = () => { clearTimeout(timer); reject(new Error('Cache read failed')); };
            const req = indexedDB.open('deepseek-chat');
            req.onupgradeneeded = () => { req.transaction.abort(); done([]); };
            req.onblocked = fail;
            req.onerror = fail;
            req.onsuccess = (e) => {
                const db = e.target.result;
                if (!db.objectStoreNames.contains('history-message')) { db.close(); done([]); return; }
                let tx;
                try { tx = db.transaction('history-message', 'readonly'); }
                catch { db.close(); fail(); return; }
                tx.onabort = () => { db.close(); fail(); };
                const getAll = tx.objectStore('history-message').getAll();
                getAll.onsuccess = () => {
                    db.close();
                    done(getAll.result.map(rec => {
                        const s = rec.data?.chat_session || {};
                        return {id: s.id, title: s.title || '', updated_at: s.updated_at};
                    }).filter(s => s.id));
                };
                getAll.onerror = () => { db.close(); fail(); };
            };
        });
    }""")


# ---------------------------------------------------------------------------
# Record processing (API response or cached record -> canonical Chat)
# ---------------------------------------------------------------------------
def build_citation_map(fragments: list[dict]) -> dict:
    citemap = {}
    for frag in fragments:
        if frag.get('type') == 'SEARCH':
            for result in frag.get('results', []):
                idx = result.get('cite_index')
                if idx:
                    citemap[idx] = {'url': result.get('url', ''),
                                    'title': result.get('title', '')}
    return citemap


def replace_citations(text: str, citemap: dict) -> str:
    def replacer(match):
        n = int(match.group(1))
        url = citemap.get(n, {}).get('url', '')
        return f'[-{n}]({url})' if url else f'[-{n}]'
    return re.sub(r'\[citation:(\d+)\]', replacer, text)


def _active_chain(messages: list[dict], leaf) -> list[dict]:
    """The branch the user sees: from the current message back to the root
    through parent ids, oldest first. All messages when the leaf is unknown."""
    by_id = {m['message_id']: m for m in messages if m.get('message_id') is not None}
    if leaf is None or leaf not in by_id:
        return messages
    chain, seen = [], set()
    while leaf is not None and leaf in by_id:
        if leaf in seen:
            raise RuntimeError('DeepSeek message tree contains a cycle')
        seen.add(leaf)
        chain.append(by_id[leaf])
        leaf = by_id[leaf].get('parent_id')
    return list(reversed(chain))


def _uploads(fragment: dict) -> list[Attachment]:
    """A FILE fragment's uploads, to download later from their signed path."""
    attachments = []
    for info in fragment.get('files', []) or []:
        name = info.get('file_name') or 'file'
        signed = info.get('signed_path', '')
        size = info.get('file_size')
        attachments.append(Attachment(
            filename=name,
            kind='image' if _IMG_EXTS.search(name) else 'document',
            data=None,
            source_url=((signed if signed.startswith('http')
                         else BASE_URL.rstrip('/') + signed) if signed else ''),
            description=name + (f' ({size:,} bytes)' if size else ''),
        ))
    return attachments


def _user_turn(msg: dict) -> Turn | None:
    text, attachments = '', []
    for fragment in msg.get('fragments') or []:
        if fragment.get('type') == 'REQUEST' and fragment.get('content'):
            text = fragment['content'].strip()
        elif fragment.get('type') == 'FILE':
            attachments += _uploads(fragment)
    if not text and isinstance(msg.get('content'), str):
        text = msg['content']  # legacy cached records
    return Turn(role='user', text=text, attachments=attachments) if text or attachments else None


def _assistant_turn(msg: dict, citemap: dict) -> Turn | None:
    fragments = msg.get('fragments') or []
    text = '\n\n'.join(fragment.get('content') or '' for fragment in fragments
                        if fragment.get('type') == 'RESPONSE').strip()
    if not text and isinstance(msg.get('content'), str):
        text = msg['content']
    thought = bool(msg.get('thinking_content')) or any(
        fragment.get('type') == 'THINK' for fragment in fragments)
    if not text and not thought:
        return None
    return Turn(role='model', text=replace_citations(text, citemap),
                thought=thought and not text, had_thoughts=thought)


def record_to_chat(record: dict) -> Chat:
    """Convert a history response or legacy cached record into a canonical Chat.

    FILE fragments (user uploads) become attachments whose ``source_url`` is
    the signed download path; bytes are fetched later by
    :func:`materialize_attachments` (needs the live page)."""
    data = record.get('data', record)
    data = data.get('biz_data', data)
    session = data.get('chat_session', {})
    messages = _active_chain(data.get('chat_messages', []), session.get('current_message_id'))
    # citations are numbered across the whole chat
    citemap = build_citation_map([fragment for msg in messages
                                  for fragment in msg.get('fragments') or []])
    turns = []
    for msg in messages:
        role = msg.get('role', '').upper()
        turn = (_user_turn(msg) if role == 'USER' else
                _assistant_turn(msg, citemap) if role == 'ASSISTANT' else None)
        if turn is not None:
            turns.append(turn)
    chat_id = session.get('id', '')
    return Chat(id=chat_id,
                title=session.get('title', ''),
                source_url=f'https://chat.deepseek.com/a/chat/s/{chat_id}',
                turns=turns, provider=PROVIDER)


def materialize_attachments(page, chat: Chat, timeout_ms: int = 60000) -> int:
    """Download attachment bytes via the browser context (cookies + signed
    URLs). Validates responses: DeepSeek signed paths expire, and the server
    then returns the SPA HTML page instead of the file — such responses are
    rejected (attachment stays link-only). One not downloaded stays a link,
    and the next update tries again (`engine.missed`). Returns files downloaded."""
    pending = [att for turn in chat.turns for att in turn.attachments
               if att.data is None and att.source_url]
    problems = concurrency.run_bounded(
        pending, lambda att: _download_attachment(page, att, timeout_ms),
        max_workers=4, thread_name_prefix='reclaim-ds-file')
    ok = 0
    for att, problem in zip(pending, problems, strict=True):
        if problem:
            engine.missed(PROVIDER, f'attachment {att.filename} ({problem})')
        else:
            ok += 1
    return ok


def _download_attachment(page, att: Attachment, timeout_ms: int) -> str:
    """Fill `att.data` from its signed link; '' when done, else what went wrong."""
    try:
        resp = retry.fetch_binary(page, att.source_url, timeout=timeout_ms)
        if resp.status != 200:
            return f'HTTP {resp.status}'
        body = resp.body()
        ctype = (resp.headers.get('content-type') or '').lower()
    except Exception as exc:
        return str(exc) or type(exc).__name__
    if not body:
        return 'empty'
    if 'text/html' in ctype or body.lstrip()[:15].lower().startswith((b'<!doctype', b'<html')):
        return 'the link has expired'  # DeepSeek answers with its web page instead
    att.data = body
    return ''


# ---------------------------------------------------------------------------
# Main (scrape mode)
# ---------------------------------------------------------------------------
class DeepSeek(engine.Provider):
    """What only DeepSeek does; the engine does the rest."""

    name = PROVIDER
    folder = 'Deepseek Chat'
    description = 'Save DeepSeek chats to the database (update by default).'
    pace = 0.0
    max_concurrency = 3

    def open(self, page):
        ensure_logged_in(page)
        return SimpleNamespace(page=page, listing_complete=True)

    def listing_text(self) -> str:
        return 'Listing DeepSeek server history (older history may be limited by the service)...'

    def found_text(self, refs) -> str:
        return f'Found {len(refs)} chats. Full messages are fetched only when selected.'

    def listing(self, s) -> list[engine.ChatRef]:
        s.listing_complete = True
        summaries = list_chats(s.page)
        seen = {item['id'] for item in summaries}
        try:  # chats this browser cached locally that the server listing omits
            for cached in read_summaries(s.page):
                if cached['id'] not in seen:
                    summaries.append(cached)
                    seen.add(cached['id'])
        except Exception:
            s.listing_complete = False
            emit(None, 'warning', PROVIDER, message='the browser cache could not be read; '
                                                     'only server-listed chats are available.')
        return [engine.ChatRef(id=item['id'], title=item.get('title') or '',
                               updated_at=item.get('updated_at'), data=item) for item in summaries]

    def confirm_status(self, s, chat_id: str) -> str:
        try:
            fetch_record(s.page, chat_id)
            return 'active'
        except Exception as exc:
            gone = retry.is_not_found(exc) or _is_missing_chat(exc)
            return 'deleted' if gone else 'unconfirmed'

    def from_url(self, s, url: str) -> engine.ChatRef:
        return engine.ChatRef(id=url.rsplit('/a/chat/s/', maxsplit=1)[-1].split('?', maxsplit=1)[0][:40])

    def fetch(self, s, ref: engine.ChatRef) -> engine.Fetched:
        record = fetch_record(s.page, ref.id)
        chat = record_to_chat(record)
        if not chat.visible_turns():
            raise RuntimeError('DeepSeek returned no readable messages; refusing to save an empty chat')
        files = materialize_attachments(s.page, chat)
        return engine.Fetched(chat, raw=record, detail=f'files: {files}')


SPEC = DeepSeek()


if __name__ == '__main__':
    raise SystemExit(SPEC.main())
