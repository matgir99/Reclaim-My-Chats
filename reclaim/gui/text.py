"""Plain-English copy, provider ordering, formatting, and review grouping.

No Flet imports here so all formatting logic is tested without the GUI extra.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from ..core import browser, config, status
from ..core.events import ProgressEvent
from ..core.service import ALL_PROVIDERS, present, uses_browser

DISPLAY_NAMES = {
    'chatgpt': 'ChatGPT',
    'claude': 'Claude',
    'googlegemini': 'Google Gemini',
    'googleaistudio': 'Google AI Studio',
    'deepseek': 'DeepSeek',
    'kimi': 'Kimi',
    'antigravity': 'Google Antigravity',
    'claudecode': 'Claude Code',
    'codex': 'Codex',
}

CLOUD_PROVIDERS = ('chatgpt', 'claude', 'googlegemini', 'googleaistudio', 'deepseek', 'kimi')
LOCAL_PROVIDERS = ('antigravity', 'claudecode', 'codex')
DISPLAY_ORDER = CLOUD_PROVIDERS + LOCAL_PROVIDERS

# Events about one chat: they move the progress bar and the live status line.
CHAT_PROGRESS = frozenset({'chat_started', 'chat_skipped', 'chat_completed',
                           'chat_planned', 'error'})

_ACTION_LABELS = {
    'fetch (new)': 'New',
    'fetch (updated)': 'Updated',
    'fetch (restored)': 'Restored',
    'fetch (changed)': 'Updated',
    'fetch (archived)': 'Archived',
    'fetch (fresh)': 'Re-download',
    'move (archived)': 'Move to Archived',
    'move (deleted)': 'Move to Deleted',
    'move (permanently_deleted)': 'Delete local copy',
    'move (active)': 'Restore to Active',
}


def percent(text: str) -> float | None:
    """The share done in a download progress line such as '40% of 199.3 MiB'."""
    found = re.search(r'(\d+)%', text)
    return min(1.0, int(found.group(1)) / 100) if found else None


def format_bytes(size: int) -> str:
    """Human-readable file size ('142 MB', '1.4 GB', '840 KB')."""
    if size < 1024:
        return f'{size} B'
    value = float(size)
    for unit in ('KB', 'MB', 'GB', 'TB'):
        value /= 1024
        if value < 1024 or unit == 'TB':
            return f'{value:,.1f} {unit}' if value < 10 else f'{value:,.0f} {unit}'
    return f'{size} B'


def configured_providers(root: Path) -> list[str]:
    chosen, _, _ = config.selected_providers(root, ALL_PROVIDERS, present=present)
    return [name for name in DISPLAY_ORDER if name in chosen]


def ordered_providers(providers: list[str] | tuple[str, ...]) -> list[str]:
    selected = set(providers)
    return [name for name in DISPLAY_ORDER if name in selected]


def inactive_text(name: str) -> str:
    """Why a source is off: toggled off by the user, or not installed locally."""
    if not uses_browser(name) and not present(name):
        return 'Not detected on this computer'
    return 'Off · toggle on to include in Sync all'


def login_comes_later(event: ProgressEvent) -> bool:
    """A login that is needed, but that the browser window is not waiting for yet."""
    return event.kind == 'login_needed' and 'requires a login' in event.message


def error_text(message: str) -> str:
    """A failure with its reason first. A failed request starts with its address, which
    fills a source's one line; the full message stays in the tooltip and the log."""
    return re.sub(r'^[\w ]*https?://\S+?(?:: | failed: )', '', message, count=1)


def when(text: str | None, now: datetime | None = None) -> str:
    """A saved time as people say it: today 15:15, yesterday 09:02, 29 Nov 15:15."""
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


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f'{count:,} {singular if count == 1 else (plural or singular + "s")}'


def _counts(info: status.ProviderStatus) -> list[str]:
    parts = [_plural(info.chats, 'chat')]
    total_distinct = info.chats + info.archived_chats + info.deleted_chats
    if info.chat_folders > total_distinct:
        parts.append(_plural(info.chat_folders - total_distinct, 'older copy', 'older copies'))
    if info.archived_chats:
        parts.append(f'{info.archived_chats:,} archived')
    if info.deleted_chats:
        parts.append(f'{info.deleted_chats:,} deleted')
    return parts


def status_text(info: status.ProviderStatus, now: datetime | None = None) -> str:
    """Concise single-line stats for a source card; `status_details` holds full details."""
    if not info.present:
        checked = f' · checked {when(info.last_checked, now)}' if info.last_checked else ''
        return f'No chats saved yet{checked}'
    parts = _counts(info)
    if info.last_sync:
        parts.append(f'synced {when(info.last_sync, now)}')
    elif info.last_checked:
        parts.append(f'checked {when(info.last_checked, now)}')
    failed = (info.last_run or {}).get('failed')
    if failed:
        parts.append(f'{failed} failed last run')
    if info.last_error:
        parts.append('last sync failed')
    return ' · '.join(parts)


def status_details(info: status.ProviderStatus) -> str:
    """Full status tooltip for a source card."""
    if not info.present:
        return (f'No chats saved yet\nLast checked: {info.last_checked}' if info.last_checked
                else 'No chats saved yet')
    lines = [' · '.join(_counts(info)) + ' in the database']
    if info.last_sync:
        lines.append(f'Last sync: {info.last_sync}')
    if info.last_checked:
        lines.append(f'Last checked: {info.last_checked}')
    if info.last_run:
        lines.append(f'Last run: {info.last_run["ok"]} saved, {info.last_run["failed"]} failed')
    if info.last_error:
        lines.append(f'Last error: {info.last_error}')
    return '\n'.join(lines)


def initial_badge(info: status.ProviderStatus, active: bool) -> str:
    """Honest semantic badge for a source's idle state (never a misleading 'Ready')."""
    if not active:
        if not uses_browser(info.provider) and not present(info.provider):
            return 'Not detected'
        return 'Off'
    if info.last_error:
        return 'Error'
    if info.present and info.last_sync:
        return 'Synced'
    if info.present:
        return 'Saved'
    return 'Never synced'


def last_sync_summary(infos: list[status.ProviderStatus], now: datetime | None = None) -> str:
    """Header subtitle: total saved chats plus most recent sync time."""
    total = sum(i.chats + i.archived_chats + i.deleted_chats for i in infos)
    times = [i.last_sync for i in infos if i.last_sync]
    base = f'{_plural(total, "chat")} in the database'
    if not times:
        return base
    return f'{base} · Last synced {when(max(times), now)}'


def names_text(names: list[str]) -> str:
    """'A', 'A and B', 'A, B and C'."""
    return names[0] if len(names) == 1 else f'{", ".join(names[:-1])} and {names[-1]}'


def startup_text(pending: int, unchecked: list[str], *, any_checked: bool) -> str:
    """The status line after the quiet startup check: `pending` chats to sync, and the
    sources (display names) that failed, were stopped or never started. It says
    everything is synced only when every source was checked."""
    if not any_checked and not pending:
        return 'No sources were checked'
    if pending:
        text = f'{pending:,} new or updated {"chat" if pending == 1 else "chats"} ready to sync'
    elif unchecked:
        text = 'No new or changed chats found'
    else:
        return 'Everything is synced'
    if unchecked:
        text += f' · {names_text(unchecked)} {"was" if len(unchecked) == 1 else "were"} not checked'
    return text


def friendly_action(raw: str) -> str:
    """Translate internal engine plan text into plain English."""
    if raw in _ACTION_LABELS:
        return _ACTION_LABELS[raw]
    if raw.startswith('fetch'):
        return 'Download'
    if raw.startswith('move'):
        return raw.replace('move (', 'Move to ').rstrip(')')
    return raw


def review_items(events: list[ProgressEvent]) -> tuple[list[tuple[ProgressEvent, str]], list[str]]:
    """Combine planned downloads and moves per chat and collect safety-brake warnings."""
    by_key: dict[tuple[str, str], tuple[ProgressEvent, list[str]]] = {}
    warnings: list[str] = []
    for event in events:
        if event.kind == 'warning' and 'Mass-change brake' in event.message:
            name = DISPLAY_NAMES.get(event.provider, event.provider)
            warnings.append(f'{name}: {event.message}' if name else event.message)
        elif event.kind == 'chat_planned' and event.message.startswith(('fetch', 'move')):
            key = (event.provider, event.detail or event.title)
            label = friendly_action(event.message)
            if key in by_key:
                if label not in by_key[key][1]:
                    by_key[key][1].append(label)
            else:
                by_key[key] = (event, [label])
    return [(ev, ' · '.join(acts)) for ev, acts in by_key.values()], warnings


def pending_counts(events: list[ProgressEvent]) -> dict[str, int]:
    """Count planned changes per provider from a preview or startup check."""
    items, _ = review_items(events)
    counts: dict[str, int] = {}
    for event, _ in items:
        counts[event.provider] = counts.get(event.provider, 0) + 1
    return counts


def browser_status_text(root: Path) -> str:
    """Detected browser summary for Settings and Onboarding."""
    explicit = browser.configured_chrome(root)
    if explicit and not browser.chrome_exists(explicit):
        return (f'Configured browser not found: {explicit}. Update or clear Custom Chrome '
                'path below, or unset RECLAIM_CHROME_PATH.')
    try:
        chrome = browser.find_chrome(root)
    except config.SettingsError:
        chrome = None
    if chrome:
        return f'{browser.browser_label(chrome)} detected: {chrome}'
    bundled = browser.find_playwright_chromium()
    if bundled:
        return f'Playwright Chromium detected: {bundled}'
    sandboxed = browser.flatpak_browser()
    if sandboxed:
        return (f'{sandboxed} is installed as a Flatpak, which this app cannot use. '
                'Download Chromium here, install Chrome, or enter a browser path below.')
    return ('No Chromium-based browser found (Chrome, Edge, Brave, Vivaldi, or Chromium). '
            'Download Chromium here or enter a browser path below.')
