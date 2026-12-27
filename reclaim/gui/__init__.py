"""Flet desktop frontend for Reclaim My Chats.

`main` starts the app (`reclaim gui`, `reclaim-gui`, and the packaged desktop app);
`ReclaimWindow` is the application shell:

| Module | Responsibility |
|:--|:--|
| `window.py` | Left-sidebar shell, view switching, notices, dialogs, lifecycle |
| `sync_view.py` | Sync home view: grouped Cloud & Local sources, direct toggles, quick sync |
| `database_view.py` | Database overview, archived & deleted manager, duplicates & compression |
| `settings_view.py` | Storage folders, existing-DB discovery, browser, startup & theme |
| `diagnostics_view.py` | System health, connection tests, logs, and bug-report capture |
| `onboarding.py` | Guided first-run setup shown only before first configuration |
| `runs.py` | Worker-thread execution, live activity strip, login prompt, review dialogs |
| `icons.py` | Embedded 3x Retina brand icons for Reclaim My Chats and all 9 providers |
| `theme.py` | Material 3 indigo/teal design system, semantic pills, cards, badges |
| `text.py` | Plain-English copy, ordering, formatting, and review grouping (no Flet) |
"""

from __future__ import annotations

import contextlib
import os
import sys

from ..core import logs
from .text import DISPLAY_NAMES, status_details, status_text, when
from .theme import ft
from .window import Controller, ReclaimWindow

__all__ = ['DISPLAY_NAMES', 'Controller', 'ReclaimWindow', 'app', 'ft', 'main',
           'status_details', 'status_text', 'when']


async def app(page) -> None:
    import asyncio

    window = ReclaimWindow(page)
    await window.refresh_archive()
    await asyncio.gather(
        window.check_release_update(),
        window.run_startup_check_if_enabled(),
    )


def _report_startup_error(message: str) -> None:
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    elif os.name == 'nt':
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, message, 'Reclaim My Chats', 0x10)


def main() -> int:
    if ft is None:
        _report_startup_error(
            'The GUI requires Flet. Install it with: pip install "reclaimmychats[gui]"',
        )
        return 2
    try:
        ft.run(app)
    except Exception as exc:
        logged = False
        with contextlib.suppress(OSError):
            logs.get_logger().exception('Reclaim My Chats failed to start')
            logs.close_logger()
            logged = True
        if sys.stderr is not None:
            raise
        suffix = f'\n\nDetails were written to:\n{logs.log_file()}' if logged else ''
        _report_startup_error(f'Reclaim My Chats could not start: {exc}{suffix}')
        return 1
    return 0
