"""Requests to a provider: one retry policy for every provider.

Providers make their requests from inside the logged-in browser page. Each
request is a function returning the page-side response:
`{'status': int, 'text': str, 'retryAfter': str | None}`. `send` decides
what happens next, the same way for every service:

- 200 is returned.
- 401 and 403 stop at once: retrying cannot repair an expired login.
- 429 (rate limited) waits as long as the service asks in Retry-After (at
  most five minutes), otherwise 15, 30, 60 and 120 seconds. These waits do
  not use up the ordinary retries.
- 500, 502, 503, 504 and failed requests (a page reload, a network drop)
  are retried with short pauses.
- Any other status stops, unless the caller asked to handle it itself.

A request that fails for good raises `RequestFailed`, which carries the HTTP
status of the last response. Decide what a failure means from that status, as
`is_not_found` does, never from the message: the message can contain "404" for
other reasons, such as the digits of a chat id.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

RATE_LIMIT_WAITS = (15, 30, 60, 120)
MAX_RATE_LIMIT_WAIT = 300
TRANSIENT = (500, 502, 503, 504)
_recorder = threading.local()
_HTML_START = re.compile(r'^\s*(?:<!doctype|<html)\b', re.IGNORECASE)


class RequestFailed(RuntimeError):
    """A request that ended without a usable response.

    `status` is the HTTP status of the last response, or None when no response
    arrived (a page reload, a network drop). `detail` holds a concise server
    reason when available."""

    def __init__(self, message: str, status: int | None = None, detail: str = ''):
        super().__init__(message)
        self.status = status
        self.detail = detail


class AuthError(RequestFailed):
    """The service refused the login (HTTP 401 or 403)."""


def _clean_line(val) -> str:
    if isinstance(val, str) and val.strip():
        return ' '.join(val.splitlines()).strip()[:120]
    return ''


def _json_detail(data: dict) -> str:
    for key in ('detail', 'error_message', 'message', 'error_code'):
        if detail := _clean_line(data.get(key)):
            return detail
    err = data.get('error')
    if detail := _clean_line(err):
        return detail
    if isinstance(err, dict):
        for key in ('message', 'code', 'type'):
            if detail := _clean_line(err.get(key)):
                return detail
    return ''


def response_detail(raw_text) -> str:
    """Short single-line reason extracted from an error response body."""
    text = str(raw_text or '').strip()
    if not text:
        return ''
    with contextlib.suppress(ValueError, TypeError):
        data = json.loads(text)
        if isinstance(data, dict) and (detail := _json_detail(data)):
            return detail
    if _HTML_START.match(text[:256]):
        return ''
    return ' '.join(text.splitlines()).strip()[:120]


def is_not_found(exc: BaseException) -> bool:
    """True when the service answered HTTP 404, which is how a chat that no
    longer exists is recognised. Any other failure (a rate limit, a server
    error, a refused login, a dropped connection) says nothing about the chat."""
    return isinstance(exc, RequestFailed) and exc.status == 404


@contextmanager
def recording() -> Iterator[list[dict]]:
    """Record every response `send` receives in this thread during the block."""
    previous = getattr(_recorder, 'responses', None)
    responses: list[dict] = []
    _recorder.responses = responses
    try:
        yield responses
    finally:
        _recorder.responses = previous


def _record(what: str, response: dict) -> None:
    recorded = getattr(_recorder, 'responses', None)
    if recorded is not None:
        recorded.append({'request': what, 'status': response.get('status'),
                         'text': str(response.get('text') or '')})


def _parse_retry_after(retry_after) -> float | None:
    """Positive finite delay in seconds from a numeric or HTTP-date Retry-After header."""
    if isinstance(retry_after, bool) or retry_after is None:
        return None
    if isinstance(retry_after, (int, float)):
        seconds = float(retry_after)
    elif isinstance(retry_after, str):
        text = retry_after.strip()
        if not text:
            return None
        try:
            seconds = float(text)
        except ValueError:
            try:
                when = parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError, OverflowError):
                return None
            if when is None:
                return None
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = (when - datetime.now(UTC)).total_seconds()
    else:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def rate_limit_wait(retry_after, index: int) -> float:
    """Seconds to wait after the `index`-th rate limit in a row."""
    seconds = _parse_retry_after(retry_after)
    if seconds is None:
        return RATE_LIMIT_WAITS[index]
    return min(max(seconds, 1.0), MAX_RATE_LIMIT_WAIT)


_REAL_SLEEP = time.sleep


def _should_stop() -> bool:
    from . import engine
    return engine.should_stop()


def _wait(seconds: float) -> bool:
    """Sleep up to `seconds`, returning True if stopped. Calls `time.sleep(seconds)`
    directly when patched in tests so mocked sleep assertions stay exact."""
    if _should_stop():
        return True
    if seconds <= 0:
        return False
    if time.sleep is not _REAL_SLEEP:
        time.sleep(seconds)
        return _should_stop()
    end = time.monotonic() + seconds
    while (remaining := end - time.monotonic()) > 0:
        if _should_stop():
            return True
        time.sleep(min(0.2, remaining))
    return _should_stop()


def _backoff(attempt: int, retries: int) -> bool:
    """A short pause before the next attempt (2 s, then 4 s...), none after the last.
    Returns True when stopped."""
    if attempt < retries:
        return _wait(2 * attempt)
    return False


def _binary_retry_errors() -> tuple[type[BaseException], ...]:
    """Network/timeout exceptions that should trigger a binary download retry."""
    errors: list[type[BaseException]] = [TimeoutError, OSError]
    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError:
        return tuple(errors)
    errors.append(PlaywrightError)
    return tuple(errors)


def fetch_binary(page, url: str, *, timeout: int = 120000, retries: int = 2):
    """Fetch binary bytes via `page.request.get`, retrying once on transient 5xx/errors."""
    last_exc: BaseException | None = None
    retry_errors = _binary_retry_errors()
    for attempt in range(max(1, retries)):
        try:
            resp = page.request.get(url, timeout=timeout)
        except retry_errors as exc:
            last_exc = exc
            if attempt + 1 < retries and not _wait(1.0):
                continue
            raise
        if resp.status not in TRANSIENT or attempt + 1 >= retries:
            return resp
        if _wait(1.0):
            return resp
    assert last_exc is not None
    raise last_exc


def _rate_or_auth_wait(status, retry_after, auth: int, limited: int,
                       auth_retries: int) -> tuple[str, int, int]:
    """Wait and return ('auth'|'rate'|'exhausted'|'stopped'|'none', new_auth, new_limited)."""
    if status in (401, 403) and auth < auth_retries:
        return ('stopped' if _wait(2) else 'auth'), auth + 1, limited
    if status == 429 and limited < len(RATE_LIMIT_WAITS):
        wait_s = rate_limit_wait(retry_after, limited)
        return ('stopped' if _wait(wait_s) else 'rate'), auth, limited + 1
    if status == 429:
        return 'exhausted', auth, limited
    return 'none', auth, limited


def _check_error_status(response: dict, *, what: str) -> tuple[str, str]:
    """Raise `AuthError` on 401/403, else return `(last_error, detail)`."""
    status = response.get('status')
    detail = response_detail(response.get('text', ''))
    if status in (401, 403):
        suffix = f' ({detail})' if detail else ''
        raise AuthError(f'{what}: HTTP {status}, the login was refused. '
                        f'Log in again and retry.{suffix}', status, detail=detail)
    return f'HTTP {status}: {str(response.get("text", ""))[:120]}', detail


def _try_call(call: Callable[[], dict], *, what: str, record: bool) -> tuple[dict | None, str]:
    try:
        response = call()
    except Exception as exc:  # a request that failed inside the page
        return None, str(exc)
    if record:
        _record(what, response)
    return response, ''


def send(call: Callable[[], dict], *, what: str, retries: int = 3,
         give_back: tuple[int, ...] = (), return_errors: bool = False,
         auth_retries: int = 0, record: bool = True) -> dict:
    """Run `call` until it gives a final response, and return that response.

    `give_back` lists statuses the caller handles itself (for example a 404
    meaning "deleted"). `return_errors` returns every final response instead
    of raising, for callers that fall back to another method; a service that
    keeps rate limiting still raises, since a fallback would be limited too. `auth_retries`
    allows a few retries of 401/403 after a short pause, for services whose
    page finishes setting up its credentials after loading.

    Three separate budgets: `retries` for failed requests and server errors,
    RATE_LIMIT_WAITS for 429s, and `auth_retries` for 401/403."""
    last = 'no response'
    last_status: int | None = None
    last_detail = ''
    attempt = limited = auth = 0
    while attempt < retries:
        response, exc_text = _try_call(call, what=what, record=record)
        if response is None:
            last, last_status, last_detail = exc_text, None, ''
            attempt += 1
            if _backoff(attempt, retries):
                raise RequestFailed(f'{what} cancelled: stopped by user', last_status)
            continue
        status = response.get('status')
        last_status = status if isinstance(status, int) else None
        if status == 200 or status in give_back:
            return response
        action, auth, limited = _rate_or_auth_wait(
            status, response.get('retryAfter'), auth, limited, auth_retries)
        if action in ('auth', 'rate'):
            continue
        if action == 'stopped':
            raise RequestFailed(f'{what} cancelled: stopped by user', last_status)
        if action == 'exhausted':  # every rate-limit wait is used up
            last, last_detail = 'HTTP 429: rate limited by the service; retry later', ''
            break
        final = status in (401, 403) or status not in TRANSIENT or attempt + 1 >= retries
        if final and return_errors:
            return response
        last, last_detail = _check_error_status(response, what=what)
        if final:
            break
        attempt += 1
        if _backoff(attempt, retries):
            raise RequestFailed(f'{what} cancelled: stopped by user', last_status)
    raise RequestFailed(f'{what} failed: {last}', last_status, detail=last_detail)
