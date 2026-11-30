"""What the window says: provider names, status lines, times and lists.

No Flet here, so all of it is tested without the GUI extra.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from ..core import browser, config, status
from ..core.events import ProgressEvent
from ..core.service import ALL_PROVIDERS, present

DISPLAY_NAMES = {
    'googleaistudio': 'Google AI Studio',
    'deepseek': 'DeepSeek',
    'kimi': 'Kimi',
    'chatgpt': 'ChatGPT',
    'claude': 'Claude',
    'googlegemini': 'Google Gemini',
    'antigravity': 'Google Antigravity',
    'claudecode': 'Claude Code',
    'codex': 'Codex',
}

# Events about one chat: they move the progress bar and the status line.
CHAT_PROGRESS = frozenset({'chat_started', 'chat_skipped', 'chat_completed',
                           'chat_planned', 'error'})


def percent(text: str) -> float | None:
    """The share done in a download progress line such as '40% of 199.3 MiB'."""
    found = re.search(r'(\d+)%', text)
    return min(1.0, int(found.group(1)) / 100) if found else None


def configured_providers(root: Path) -> list[str]:
    chosen, _, _ = config.selected_providers(root, ALL_PROVIDERS, present=present)
    return chosen


def disabled_text(name: str) -> str:
    """Why a provider's row is off: the settings, or nothing to read on this computer."""
    return 'Disabled in settings' if present(name) else 'Not found on this computer'


def when(text: str | None, now: datetime | None = None) -> str:
    """A saved time as people say it: today 15:15, yesterday 09:02, 29 Nov 15:15,
    3 Mar 2025 (the text itself when it is not a time)."""
    if not text:
        return ''
    try:
        moment = datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return text
    now = now or datetime.now()
    days, clock = (now.date() - moment.date()).days, moment.strftime('%H:%M')
    if days == 0:
        return f'today {clock}'
    if days == 1:
        return f'yesterday {clock}'
    if moment.year == now.year:
        return f'{moment.day} {moment.strftime("%b")} {clock}'
    return f'{moment.day} {moment.strftime("%b %Y")}'


def _counts(info: status.ProviderStatus) -> list[str]:
    parts = [f'{info.chats} chats']
    total_distinct = info.chats + info.archived_chats + info.deleted_chats
    if info.chat_folders > total_distinct:
        parts.append(f'{info.chat_folders - total_distinct} older copies')
    if info.archived_chats:
        parts.append(f'{info.archived_chats} archived')
    if info.deleted_chats:
        parts.append(f'{info.deleted_chats} deleted')
    return parts


def status_text(info: status.ProviderStatus, now: datetime | None = None) -> str:
    """A provider's row, short enough for one line; `status_details` has the rest."""
    if not info.present:
        checked = f' · checked {when(info.last_checked, now)}' if info.last_checked else ''
        return f'No chats saved yet{checked}'
    parts = _counts(info)
    if info.last_sync:
        parts.append(f'updated {when(info.last_sync, now)}')
    if info.last_checked and (not info.last_sync or info.last_checked > info.last_sync):
        parts.append(f'checked {when(info.last_checked, now)}')
    failed = (info.last_run or {}).get('failed')
    if failed:
        parts.append(f'{failed} failed last time')
    if info.last_error:
        parts.append('last attempt failed')
    return ' · '.join(parts)


def status_details(info: status.ProviderStatus) -> str:
    """Everything known about a provider's saved chats, for the row's tooltip."""
    if not info.present:
        return (f'No chats saved yet\nLast checked: {info.last_checked}' if info.last_checked
                else 'No chats saved yet')
    lines = [' · '.join(_counts(info)) + ' in the database']
    if info.last_sync:
        lines.append(f'Last download: {info.last_sync}')
    if info.last_checked:
        lines.append(f'Last checked: {info.last_checked}')
    if info.last_run:
        lines.append(f'Last run: {info.last_run["ok"]} saved, {info.last_run["failed"]} failed')
    if info.last_error:
        lines.append(f'Last attempt failed: {info.last_error}')
    return '\n'.join(lines)


def names_text(names: list[str]) -> str:
    """'A', 'A and B', 'A, B and C'."""
    return names[0] if len(names) == 1 else f'{", ".join(names[:-1])} and {names[-1]}'


def review_items(events: list[ProgressEvent]) -> tuple[list[tuple[ProgressEvent, str]], list[str]]:
    """Combine planned fetches and lifecycle moves per chat and collect brake warnings."""
    by_key: dict[tuple[str, str], tuple[ProgressEvent, list[str]]] = {}
    warnings: list[str] = []
    for event in events:
        if event.kind == 'warning' and 'Mass-change brake' in event.message:
            name = DISPLAY_NAMES.get(event.provider, event.provider)
            warnings.append(f'{name}: {event.message}' if name else event.message)
        elif event.kind == 'chat_planned' and event.message.startswith(('fetch', 'move')):
            key = (event.provider, event.detail or event.title)
            if key in by_key:
                by_key[key][1].append(event.message)
            else:
                by_key[key] = (event, [event.message])
    return [(ev, ' + '.join(acts)) for ev, acts in by_key.values()], warnings


def browser_status_text(root: Path) -> str:
    """The browser Setup found, or what to do without one."""
    chrome = browser.find_chrome(root)
    if chrome:
        basename = chrome.replace('\\', '/').rsplit('/', 1)[-1].lower()
        label = 'Microsoft Edge' if basename.startswith('msedge') else 'Chrome'
        return f'{label} detected: {chrome}'
    bundled = browser.find_playwright_chromium()
    if bundled:
        return f'Playwright Chromium detected: {bundled}'
    sandboxed = browser.flatpak_browser()
    if sandboxed:
        return (f'{sandboxed} is installed as a Flatpak, which this app cannot use — '
                'use Download Chromium in the main window, install Chrome from '
                'google.com/chrome, or enter a browser\'s path below.')
    return ('No Chrome or Chromium found — use Download Chromium in the main window, '
            'install Chrome, or enter its path below.')
