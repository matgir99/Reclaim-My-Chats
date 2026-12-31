"""Google AI Studio provider (scrape mode) — RPC-replay architecture.

Replays the app's own ResolveDriveResource RPC from page context
(SAPISIDHASH auth). Response interception and DOM scraping are fallbacks;
see docs/UPSTREAM_REVIEW.md.

Turn field map (validated against raw dumps, and against the same chats' prompt
files in Drive, which name their fields):
  turn[0]  text · turn[8]  role · turn[18] token count · turn[19] thought flag
  turn[1]  driveImage ids · turn[3]  driveDocument ids
  turn[12] inlineImage [mime, base64] · turn[23] inlineFile [mime, base64]
  turn[13] youtubeVideo id · turn[28] API-side error marker
"""

from __future__ import annotations

import contextlib
import base64
import json
import mimetypes
import re
import threading
import time
from html.parser import HTMLParser
from pathlib import PurePath
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from ..core import browser, concurrency, engine, retry
from ..core.events import emit
from ..core.model import Attachment, Chat, Turn

LIBRARY_URL = 'https://aistudio.google.com/library'
PROVIDER = 'googleaistudio'
DRIVE_API = 'https://www.googleapis.com/drive/v3/files'
_GOOGLE_DOCUMENT = 'application/vnd.google-apps.'  # Docs, Sheets, Slides, Drawings

# ---------------------------------------------------------------------------
# In-page RPC replay helper (SAPISIDHASH auth, like the app itself)
# ---------------------------------------------------------------------------
RPC_JS = r"""
window.__msApiKey = window.__msApiKey || null;
window.__msRpc = async function(rpcName, payload) {
    const getCookie = (n) => {
        const m = document.cookie.match(new RegExp('(?:^|; )' + n + '=([^;]*)'));
        return m ? decodeURIComponent(m[1]) : null;
    };
    const sapisid = getCookie('SAPISID') || getCookie('__Secure-3PAPISID');
    if (!sapisid) throw new Error('no SAPISID cookie');
    const origin = 'https://aistudio.google.com';
    const ts = Math.floor(Date.now() / 1000);
    const digest = await crypto.subtle.digest('SHA-1',
        new TextEncoder().encode(`${ts} ${sapisid} ${origin}`));
    const hex = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
    const headers = {
        'content-type': 'application/json+protobuf',
        'authorization': `SAPISIDHASH ${ts}_${hex}`,
        'x-user-agent': 'grpc-web-javascript/0.1',
        'referer': origin + '/',
    };
    if (window.__msApiKey) headers['x-goog-api-key'] = window.__msApiKey;
    const url = 'https://alkalimakersuite-pa.clients6.google.com/$rpc/' +
        'google.internal.alkali.applications.makersuite.v1.MakerSuiteService/' + rpcName;
    const resp = await fetch(url, {
        method: 'POST', credentials: 'include',
        headers, body: JSON.stringify(payload),
        signal: AbortSignal.timeout(60000),
    });
    const text = await resp.text();
    return {status: resp.status, len: text.length, text,
            retryAfter: resp.headers.get('retry-after')};
};
'ready'
"""


def init_replay(page):
    """Inject the RPC helper and capture the app's public API key (memory only)."""
    def grab_key(req):
        url = urlsplit(req.url)
        if url.scheme == 'https' and url.hostname == 'alkalimakersuite-pa.clients6.google.com':
            k = req.headers.get('x-goog-api-key')
            if k:
                with contextlib.suppress(Exception):
                    page.evaluate("(k) => { window.__msApiKey = k; }", k)
    page.on('request', grab_key)
    try:
        page.goto(LIBRARY_URL, wait_until='domcontentloaded', timeout=60000)
        page.evaluate(RPC_JS)
        browser.wait_until_ready(page, lambda: page.evaluate('() => !!window.__msApiKey'),
                                 grace_s=4.0)
    finally:
        page.remove_listener('request', grab_key)


def rpc_call(page, name: str, payload: list, retries: int = 3, *,
             record: bool = True) -> tuple[int, str]:
    # The page captures its API key from the app's own first requests, so a
    # 401/403 right after loading is retried once after a short pause.
    response = retry.send(lambda: page.evaluate("(a) => window.__msRpc(a.n, a.p)",
                                                {'n': name, 'p': payload}),
                          what=f'AI Studio RPC {name}', retries=retries,
                          return_errors=True, auth_retries=1, record=record)
    return response['status'], response['text']


# ---------------------------------------------------------------------------
# Drive attachment downloads (Bearer token from replayed GenerateAccessToken)
# ---------------------------------------------------------------------------
class DriveClient:
    def __init__(self, page):
        self.page = page
        self._token: str | None = None
        self._token_ts = 0.0
        self._token_lock = threading.Lock()

    def token(self) -> str:
        with self._token_lock:
            if self._token and (time.time() - self._token_ts) < 1800:
                return self._token
            status, text = rpc_call(self.page, 'GenerateAccessToken', ['users/me'], record=False)
            if status != 200:
                raise RuntimeError(f'GenerateAccessToken HTTP {status}')
            token = self._find_token(json.loads(text))
            if not token:
                raise RuntimeError('no access token in GenerateAccessToken response')
            self._token = token
            self._token_ts = time.time()
            return token

    def _invalidate_token(self, failed: str) -> None:
        with self._token_lock:
            if self._token == failed:
                self._token = None
                self._token_ts = 0.0

    @staticmethod
    def _find_token(o):
        """The first OAuth access token (ya29.…) anywhere in a JSON value."""
        if isinstance(o, str) and o.startswith('ya29.') and 50 < len(o) < 600:
            return o
        if isinstance(o, list):
            for v in o:
                t = DriveClient._find_token(v)
                if t:
                    return t
        if isinstance(o, dict):
            for v in o.values():
                t = DriveClient._find_token(v)
                if t:
                    return t
        return None

    def _get(self, url: str, timeout: int = 120000):
        for attempt in range(2):
            tok = self.token()
            resp = self.page.request.get(
                url, headers={'Authorization': f'Bearer {tok}'},
                timeout=timeout)
            if resp.status == 401 and attempt == 0:
                self._invalidate_token(tok)
                continue
            return resp
        raise RuntimeError('unreachable')

    def metadata(self, fid: str) -> dict:
        try:
            resp = self._get(f'{DRIVE_API}/{fid}?fields=id,name,mimeType,size')
            if resp.status == 200:
                return resp.json()
        except Exception as e:
            emit(None, 'warning', PROVIDER, message=f'Drive file {fid}: no details ({e})')
        return {}

    def fetch(self, fid: str, *, export: bool = False) -> bytes | None:
        """A file's bytes. A Google document has none of its own: `export` asks
        for it as a PDF."""
        what = '/export?mimeType=application/pdf' if export else '?alt=media'
        try:
            resp = self._get(f'{DRIVE_API}/{fid}{what}')
            if resp.status == 200:
                return resp.body()
            problem = f'HTTP {resp.status}'
        except Exception as e:
            problem = str(e) or type(e).__name__
        # Kept as a link to the file in Drive; the next update tries again.
        engine.missed(PROVIDER, f'Drive file {fid} ({problem})')
        return None


# ---------------------------------------------------------------------------
# RPC parsing (raw JSON -> entries; also used by offline mode and tests)
# ---------------------------------------------------------------------------
UNREADABLE = '*[this message has an attachment of a kind that could not be read]*'
# The built-in types only: the computer's own settings can name other extensions.
_TYPES = mimetypes.MimeTypes()
_AUDIO = {'audio/wav': '.wav', 'audio/x-wav': '.wav', 'audio/mp3': '.mp3',
          'audio/m4a': '.m4a', 'audio/x-m4a': '.m4a', 'audio/flac': '.flac'}


def _strings(turn: list, index: int) -> list[str]:
    """The strings in the list at `index` of a turn; none when it is absent."""
    value = turn[index] if len(turn) > index else None
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _drive_ids(turn: list) -> list[str]:
    """Drive files attached to a turn: images at [1], documents at [3]."""
    return [v for index in (1, 3) for v in _strings(turn, index) if len(v) > 20]


def _inline_file(turn: list, index: int) -> tuple[str, bytes | None] | None:
    """(MIME type, bytes) of the file a turn holds as [mime, base64] at `index`;
    None without one, and None for the bytes when they cannot be decoded."""
    inline = turn[index] if len(turn) > index else None
    if not (isinstance(inline, list) and len(inline) > 1 and isinstance(inline[1], str)
            and inline[1]):
        return None
    mime = inline[0] if isinstance(inline[0], str) else ''
    try:
        return mime, base64.b64decode(inline[1], validate=True)
    except ValueError:
        return mime, None


def document_name(mime: str) -> str:
    """A name for a file that AI Studio keeps without one."""
    mime = mime.split(';', 1)[0].strip().lower()
    return f'document{_AUDIO.get(mime) or _TYPES.guess_extension(mime) or ".bin"}'


def _drive_name(name: str, *, suffix: str = '') -> str:
    """A Drive file's name in at most 80 characters, its extension kept."""
    name = re.sub(r'[^\w\-_. ]', '', name).strip()
    if not name:
        return ''
    ending = suffix or PurePath(name).suffix
    if len(ending) > 12:  # a sentence after a dot, not an extension
        ending = ''
    stem = name if suffix else name.removesuffix(ending)
    return (stem[:80 - len(ending)].rstrip() + ending).strip()


def youtube_link(video_id: str) -> Attachment:
    """A YouTube video attached to a message: always a link."""
    return Attachment(filename=f'YouTube video {video_id}', kind='document',
                      source_url=f'https://www.youtube.com/watch?v={video_id}')


def _rpc_entry(turn: list) -> dict | None:
    """One turn of a ResolveDriveResource response; None for other roles and
    empty turns. The module's docstring has the positions. An attachment that
    cannot be read leaves a note: a file inside the chat that cannot be decoded,
    or a turn that counts tokens but holds nothing known here."""
    role = turn[8] if isinstance(turn[8], str) else 'unknown'
    if role not in ('user', 'model'):
        return None
    text = turn[0] if isinstance(turn[0], str) else ''
    inline = {index: file for index in (12, 23) if (file := _inline_file(turn, index))}
    entry = {'role': role, 'text': text, 'thought': bool(turn[19]),
             'images': [data for index, (_, data) in inline.items() if index == 12 and data],
             'attachments': _drive_ids(turn),
             'documents': [(mime, data) for index, (mime, data) in inline.items()
                           if index == 23 and data],
             'videos': _strings(turn, 13),
             'error': (turn[28] if len(turn) > 28 and isinstance(turn[28], str) else '') or None}
    known = bool(text.strip()) or any(
        entry[key] for key in ('images', 'attachments', 'documents', 'videos'))
    undecoded = any(data is None for _, data in inline.values())
    if undecoded or (not known and turn[18] and not entry['error']):
        return {**entry, 'text': f'{text}\n\n{UNREADABLE}'.strip()}
    return entry if known else None


def parse_rpc(data) -> dict:
    """Parse ResolveDriveResource JSON into title + raw entries."""
    try:
        inner = data[0]
        title = inner[4][0] if len(inner) > 4 and inner[4] and inner[4][0] else ''
        turns = [turn for group in (inner[13] if len(inner) > 13 else [])
                 if isinstance(group, list)
                 for turn in group if isinstance(turn, list) and len(turn) >= 20]
        entries = [entry for entry in map(_rpc_entry, turns) if entry is not None]
        return {'title': title, 'entries': entries}
    except Exception as e:
        return {'title': '', 'entries': [], 'error': str(e)}


def _is_readable(parsed: dict | None) -> bool:
    """Whether a chat was read as expected. Notes in place of content and no
    text anywhere mean that the text's position in the response has changed."""
    texts = {entry['text'] for entry in (parsed or {}).get('entries', [])}
    return bool(texts) and (UNREADABLE not in texts or bool(texts - {'', UNREADABLE}))


def _fetch_drive_attachment(drive: DriveClient, fid: str) -> tuple[str, bytes | None]:
    name = f'drive_file_{fid[:12]}'
    meta = drive.metadata(fid)
    export = str(meta.get('mimeType', '')).startswith(_GOOGLE_DOCUMENT)
    suffix = '.pdf' if export else ''
    name = _drive_name(meta.get('name') or '', suffix=suffix) or f'{name}{suffix}'
    return name, drive.fetch(fid, export=export)


def entries_to_chat(parsed: dict, chat_id: str, source_url: str,
                    drive: DriveClient | None = None) -> Chat:
    """Materialize parsed entries into a canonical Chat (downloads attachments)."""
    entries = parsed.get('entries', [])
    fids = [fid for e in entries for fid in e['attachments']]
    fetched = (concurrency.run_bounded(
        fids, lambda fid: _fetch_drive_attachment(drive, fid),
        max_workers=4, thread_name_prefix='reclaim-ais-drv')
               if drive and fids else [])
    results = iter(fetched)
    turns = []
    for e in entries:
        atts = []
        for fid in e['attachments']:
            name, data = next(results) if drive else (f'drive_file_{fid[:12]}', None)
            atts.append(Attachment(
                filename=name,
                kind='image' if re.search(r'\.(png|jpe?g|gif|webp)$', name, re.IGNORECASE) else 'document',
                data=data,
                source_url=f'https://drive.google.com/file/d/{fid}/view',
            ))
        atts += [Attachment(filename=document_name(mime), data=data)
                 for mime, data in e.get('documents', [])]
        atts += [youtube_link(video) for video in e.get('videos', [])]
        turns.append(Turn(role=e['role'], text=e['text'], thought=e['thought'],
                          images=e['images'], attachments=atts, error=e['error']))
    return Chat(id=chat_id, title=parsed.get('title', ''), source_url=source_url,
                turns=turns, provider=PROVIDER)


# ---------------------------------------------------------------------------
# Library listing + login
# ---------------------------------------------------------------------------
def _login_probe_ready(page) -> bool:
    if 'accounts.google.com' in page.url:
        return True
    ctx = getattr(page, 'context', None)
    if ctx is None:
        return False
    return any(c.get('name') in ('SAPISID', '__Secure-3PAPISID') for c in ctx.cookies())


def _reopen_library(page) -> None:
    browser.open_login_page(page, LIBRARY_URL)
    browser.wait_until_ready(page, lambda: _login_probe_ready(page), grace_s=3.0)


def ensure_logged_in(page):
    _reopen_library(page)
    browser.interactive_login(page, 'accounts.google.com',
                              browser.on_host('aistudio.google.com'), 'Google',
                              provider=PROVIDER,
                              reopen=lambda: _reopen_library(page))


def get_chat_list(page) -> list[dict]:
    """Fallback listing: scroll the library page to load every row, then
    read the chat links from it."""
    emit(None, 'listing', PROVIDER, message='Scanning the library page...')
    for _ in range(35):
        page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
        time.sleep(1.2)
    links = page.evaluate("""() => {
        const R = [], S = new Set();
        document.querySelectorAll('a[href*="/prompts/"]').forEach(a => {
            const p = a.href.split('/prompts/');
            if (p.length < 2) return;
            const id = p[1].split('?')[0].split('#')[0];
            if (id && !S.has(id) && id !== 'new_chat') {
                S.add(id);
                R.push({id, url: a.href.split('?')[0].split('#')[0],
                        title: (a.innerText||'').trim().substring(0,200)||'(no title)'});
            }
        });
        return R;
    }""")
    seen = set()
    return [link for link in links if not (link['url'] in seen or seen.add(link['url']))]


def list_prompts(page) -> list[dict]:
    """Fast library listing via ListPrompts replay: id, title, updated_at
    (epoch seconds). Falls back to DOM scraping if the RPC shape changes."""
    status, text = rpc_call(page, 'ListPrompts', [])
    if status != 200:
        raise RuntimeError(f'ListPrompts HTTP {status}')
    data = json.loads(text)
    out = []
    for entry in data[0] if data and isinstance(data[0], list) else []:
        try:
            pid = entry[0]
            if not isinstance(pid, str) or not pid.startswith('prompts/'):
                continue
            meta = entry[4] or []
            title = meta[0] if meta and isinstance(meta[0], str) else ''
            updated = None
            ts = meta[4] if len(meta) > 4 else None
            if isinstance(ts, list) and ts and isinstance(ts[0], list) and ts[0]:
                updated = ts[0][0]
            cid = pid.split('/', 1)[1]
            out.append({'id': cid,
                        'url': f'https://aistudio.google.com/prompts/{cid}',
                        'title': title, 'updated_at': updated})
        except Exception:
            continue
    if not out:
        raise RuntimeError('ListPrompts returned no prompts (shape changed?)')
    return out


# ---------------------------------------------------------------------------
# Fallbacks: response interception, then DOM scrape
# ---------------------------------------------------------------------------
def intercept_rpc(page, chat_url: str):
    """Open the chat and capture the ResolveDriveResource response the page
    itself requests; its parsed entries, or None."""
    rinfo = {}

    def _on_response(response):
        if 'ResolveDriveResource' in response.url:
            try:
                body = response.body()
                if body:
                    text = body.decode('utf-8')
                    start = min((i for i, ch in enumerate(text) if ch in '[{'), default=0)
                    rinfo['data'] = json.loads(text[start:])
            except Exception:
                pass

    page.on('response', _on_response)
    try:
        with page.expect_response(lambda r: 'ResolveDriveResource' in r.url,
                                  timeout=90000) as resp_info:
            page.goto(chat_url, wait_until='domcontentloaded', timeout=60000)
        if 'data' in rinfo:
            return parse_rpc(rinfo['data'])
        try:
            return parse_rpc(resp_info.value.json())
        except Exception:
            return None
    except Exception:
        return None
    finally:
        page.remove_listener('response', _on_response)


# Markdown written for tags that only open or close with fixed text.
_HEADINGS = {f'h{n}': '\n\n' + '#' * n + ' ' for n in range(1, 7)}
_EMPHASIS = {'b': '**', 'strong': '**', 'i': '*', 'em': '*', 's': '~~', 'del': '~~',
             'strike': '~~'}
_OPEN_TEXT = {'p': '\n\n', 'br': '\n', 'blockquote': '\n\n> ', 'hr': '\n\n---\n\n',
              **_HEADINGS, **_EMPHASIS}
_CLOSE_TEXT = {**dict.fromkeys(('p', 'blockquote', *_HEADINGS), '\n\n'), **_EMPHASIS}


class _HtmlToMd:
    """Minimal HTML -> Markdown converter for the DOM fallback path.

    Links and <pre> blocks are written as \\x00-delimited markers first and
    turned into Markdown at the end, once their whole content is known.
    Unknown tags (including AI Studio's ms-cmark-node wrappers) add nothing.
    """
    def __init__(self):
        self._r = []
        self._lists = []
        self._pre = False
        self._code = False

    def convert(self, html: str) -> str:
        parser = _P(self)
        parser.feed(html or '')
        parser.close()
        text = ''.join(self._r)
        text = self._links(text)
        text = self._pre_blocks(text)
        text = re.sub(r'\n{3,}', '\n\n', text)
        return text.strip()

    def _o(self, s):
        self._r.append(s)

    def _links(self, text):
        def repl(m):
            href, inner = m.group(1).strip(), m.group(2)
            inner = inner.replace('\x00L\x00', '').replace('\x00T\x00', '').replace('\x00E\x00', '')
            inner = inner.strip() or href
            return f'[{inner}]({href})' if href else inner
        return re.sub('\x00L\x00(.*?)\x00T\x00(.*?)\x00E\x00', repl, text, flags=re.DOTALL)

    def _pre_blocks(self, text):
        def repl(m):
            return f'\n\n```\n{m.group(1).rstrip()}\n```\n\n'
        return re.sub('\x00P\x00(.*?)\x00Q\x00', repl, text, flags=re.DOTALL)

    def start(self, tag, attrs):
        attrs = dict(attrs)
        if tag in _OPEN_TEXT:
            self._o(_OPEN_TEXT[tag])
        elif tag == 'code' and not self._pre:  # inline code; <pre><code> stays raw
            self._code = True
            self._o('`')
        elif tag == 'pre':
            self._pre = True
            self._o('\x00P\x00')
        elif tag == 'a':
            self._o('\x00L\x00' + attrs.get('href', '') + '\x00T\x00')
        elif tag == 'img':
            self._o(f"![{attrs.get('alt', '')}]({attrs.get('src', '')})")
        elif tag in ('ul', 'ol'):
            # ('ol', n): n is the number of the last item written
            first = int(attrs.get('start', '1')) if tag == 'ol' else 1
            self._lists.append((tag, first - 1))
            self._o('\n\n')
        elif tag == 'li' and self._lists:
            self._list_item()

    def _list_item(self):
        kind, number = self._lists[-1]
        if kind == 'ul':
            self._o('\n- ')
        else:
            self._lists[-1] = (kind, number + 1)
            self._o(f'\n{number + 1}. ')

    def end(self, tag):
        if tag in _CLOSE_TEXT:
            self._o(_CLOSE_TEXT[tag])
        elif tag == 'code' and not self._pre:
            self._code = False
            self._o('`')
        elif tag == 'pre':
            self._pre = False
            self._o('\x00Q\x00')
        elif tag == 'a':
            self._o('\x00E\x00')
        elif tag in ('ul', 'ol'):
            if self._lists:
                self._lists.pop()
            self._o('\n\n')

    def data(self, d):
        if self._pre or self._code:
            self._o(d)
        else:
            self._o(d.replace('\\', '\\\\').replace('`', '\\`'))


class _P(HTMLParser):
    def __init__(self, c):
        super().__init__(convert_charrefs=True)
        self._c = c
    def handle_starttag(self, tag, attrs):
        self._c.start(tag, attrs)
    def handle_endtag(self, tag):
        self._c.end(tag)
    def handle_data(self, data):
        self._c.data(data)


def extract_dom_fallback(page) -> dict:
    """Last-resort DOM scrape -> entries (text via cmark HTML, images as
    screenshot bytes). Thought flags via positional heuristic."""
    with contextlib.suppress(Exception):
        page.wait_for_selector('.chat-session-content .chat-turn-container', timeout=30000)
    time.sleep(3)
    n = page.evaluate("""() => {
        const s = document.querySelector('.chat-session-content');
        return s ? s.querySelectorAll('.chat-turn-container').length : 0;
    }""")
    entries = []
    seen = set()
    for i in range(n):
        page.evaluate("""(i) => {
            const s = document.querySelector('.chat-session-content');
            const t = s?.querySelectorAll('.chat-turn-container');
            t?.[i]?.scrollIntoView({block: 'center', behavior: 'instant'});
        }""", i)
        time.sleep(0.3)
        r = page.evaluate("""(i) => {
            const t = document.querySelectorAll('.chat-turn-container')[i];
            if (!t) return null;
            const cls = (t.className || '').toLowerCase();
            const role = cls.includes(' user') ? 'user' : (cls.includes(' model') ? 'model' : 'unknown');
            const parts = [];
            t.querySelectorAll('ms-text-chunk').forEach(c => {
                const cm = c.querySelector('.cmark-node') || c;
                parts.push(cm.innerHTML || '');
            });
            const img = t.querySelector('ms-image-chunk');
            return {role, html: parts.join('\\n\\n'), hasImg: !!img};
        }""", i)
        if not r:
            continue
        images = []
        if r.get('hasImg'):
            handle = page.evaluate_handle("""(i) => {
                const t = document.querySelectorAll('.chat-turn-container')[i];
                return t?.querySelector('ms-image-chunk');
            }""", i)
            if handle:
                with contextlib.suppress(Exception):
                    images.append(handle.screenshot())
                handle.dispose()
        md = _HtmlToMd().convert(r.get('html', ''))
        if (md and len(md) > 5) or images:
            key = md[:100]
            if key not in seen or images:
                seen.add(key)
                entries.append({'role': r['role'], 'text': md, 'thought': False,
                                'images': images, 'attachments': [], 'error': None})
    midx = [i for i, e in enumerate(entries) if e['role'] == 'model']
    for i, e in enumerate(entries):
        if e['role'] == 'model':
            nxt = next((j for j in midx if j > i), None)
            if nxt is not None and not any(x['role'] == 'user' for x in entries[i + 1:nxt]):
                e['thought'] = True
    return {'title': '', 'entries': entries}


# ---------------------------------------------------------------------------
# Main (scrape mode)
# ---------------------------------------------------------------------------
def _fallback_extract(page, url: str, first: dict | None = None) -> tuple[dict | None, str]:
    """Run intercept/DOM fallbacks in a secondary tab so `s.page` stays undisturbed."""
    ctx = getattr(page, 'context', None)
    new_page = getattr(ctx, 'new_page', None)
    temp: Any = new_page() if callable(new_page) else None
    target: Any = temp if temp is not None else page
    try:
        parsed = intercept_rpc(target, url)
        if _is_readable(parsed):
            return parsed, 'intercept'
        target.goto(url, wait_until='domcontentloaded', timeout=60000)
        parsed = extract_dom_fallback(target)
        if first and first['entries'] and not any(
                entry['text'].strip() for entry in parsed['entries']):
            return first, 'rpc'
        return parsed, 'dom'
    finally:
        if temp is not None:
            with contextlib.suppress(Exception):
                temp.close()


class GoogleAIStudio(engine.Provider):
    """What only AI Studio does; the engine does the rest."""

    name = PROVIDER
    folder = 'Google AI Studio'
    description = 'Save Google AI Studio chats to the database (update by default).'
    pace = 0.0
    max_concurrency = 3

    def open(self, page):
        ensure_logged_in(page)
        init_replay(page)
        return SimpleNamespace(page=page, drive=DriveClient(page), listing_complete=True)

    def listing(self, s) -> list[engine.ChatRef]:
        s.listing_complete = True
        try:
            chats = list_prompts(s.page)
        except Exception as e:
            s.listing_complete = False
            emit(None, 'warning', PROVIDER,
                 message=f'ListPrompts failed ({e}); reading the library page instead')
            chats = get_chat_list(s.page)
        return [engine.ChatRef(id=c['id'], title=c.get('title', ''),
                               updated_at=c.get('updated_at'), data=c) for c in chats]

    def from_url(self, s, url: str) -> engine.ChatRef:
        cid = url.rsplit('/prompts/', maxsplit=1)[-1].split('?', maxsplit=1)[0].split('#', maxsplit=1)[0]
        return engine.ChatRef(id=cid, data={'id': cid, 'url': url.split('?', maxsplit=1)[0], 'title': ''})

    def fetch(self, s, ref: engine.ChatRef) -> engine.Fetched:
        """Three ways to read a chat, each tried when the previous one returns
        nothing: the RPC called directly ('rpc', also saved as raw.json), the
        RPC captured while the page loads the chat ('intercept'), and the page
        itself ('dom'). The manifest records which one worked. When none finds
        any text, the first one's attachments and notes are saved."""
        url = (ref.data or {}).get('url') or f'https://aistudio.google.com/prompts/{ref.id}'
        status, text = rpc_call(s.page, 'ResolveDriveResource', [ref.id])
        first = parsed = parse_rpc(json.loads(text)) if status == 200 else None
        path = 'rpc'
        if not _is_readable(parsed):
            parsed, path = _fallback_extract(s.page, url, first=first)
        if parsed is None:
            raise RuntimeError('all extraction paths failed')
        chat = entries_to_chat(parsed, ref.id, url, drive=s.drive)
        if unread := sum(UNREADABLE in turn.text for turn in chat.turns):
            emit(None, 'warning', PROVIDER, ref.title or ref.id, message=(
                f'{unread} message(s) have an attachment of a kind this version cannot '
                'read; the chat was saved with a note in its place'))
        raw = None
        if path == 'rpc':
            try:
                raw = json.loads(text)
            except ValueError as e:
                emit(None, 'warning', PROVIDER, ref.title or ref.id,
                     message=f'raw.json was not saved: {e}')
        return engine.Fetched(chat, raw=raw, detail=f'path: {path}', extra={'path': path})

    def confirm_status(self, s, chat_id: str) -> str:
        try:
            status, text = rpc_call(s.page, 'ResolveDriveResource', [chat_id], retries=1)
        except Exception:
            return 'unconfirmed'
        if status == 404:
            return 'deleted'
        if status != 200:
            return 'unconfirmed'
        try:
            parsed = parse_rpc(json.loads(text))
        except Exception:
            return 'unconfirmed'
        return 'active' if parsed and parsed.get('entries') else 'unconfirmed'


SPEC = GoogleAIStudio()


if __name__ == '__main__':
    raise SystemExit(SPEC.main())
