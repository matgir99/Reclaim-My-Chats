"""Flet desktop frontend for native database updates.

`main` starts the app (`reclaim gui`, the `reclaim-gui` command and the
packaged app); `ReclaimWindow` is the window. Its parts:

| Module | What it holds |
|:--|:--|
| `window.py` | The layout, banners, problems that stop runs, button handlers |
| `parts.py` | Flet, the provider table, a banner row, the provider grid, opening a folder |
| `runs.py` | The progress section, a run's events, its result, the review, the Chromium download |
| `settings.py` | The Settings and Setup dialogs |
| `diagnostics.py` | The Diagnostics dialog and capturing a chat |
| `database_dialogs.py` | Tidy duplicates, and Archived & deleted |
| `text.py` | What the window says: names, status lines, times (no Flet) |
"""

from __future__ import annotations

import contextlib
import os
import sys

from ..core import logs
from .parts import ft
from .text import DISPLAY_NAMES, status_details, status_text, when
from .window import Controller, ReclaimWindow

__all__ = ['DISPLAY_NAMES', 'Controller', 'ReclaimWindow', 'app', 'ft', 'main',
           'status_details', 'status_text', 'when']


async def app(page) -> None:
    window = ReclaimWindow(page)
    await window.refresh_archive()
    await window.check_release_update()
    await window.run_startup_check_if_enabled()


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
