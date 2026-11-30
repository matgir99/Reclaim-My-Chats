"""Dialogs that change the database outside a run: Tidy duplicates, and
Archived & deleted (restore, or delete permanently after a confirmation).
Each change holds the database's lock, as a run does."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from ..core import database, lifecycle, locks, tidy
from .parts import ft
from .text import DISPLAY_NAMES

if TYPE_CHECKING:
    from .window import ReclaimWindow


def _retire(archive: Path) -> list[tidy.DuplicateCopy]:
    with locks.hold(archive, 'update'):
        return tidy.retire_duplicates(archive)


def _restore(archive: Path, selected: list[lifecycle.StateChatEntry]) -> int:
    with locks.hold(archive, 'update'):
        return sum(1 for entry in selected
                   if lifecycle.restore_state_chat(archive, entry) is not None)


def _delete(archive: Path, selected: list[lifecycle.StateChatEntry]) -> int:
    with locks.hold(archive, 'update'):
        return sum(1 for entry in selected
                   if lifecycle.delete_state_chat_permanently(archive, entry))


class DatabaseDialogs:
    def __init__(self, window: ReclaimWindow):
        self.window = window

    async def _usable(self) -> Path | None:
        """The database folder when it can be changed, else None after saying why."""
        archive = self.window.database_path()
        if archive is None:
            return None
        state = await asyncio.to_thread(database.inspect, archive)
        if not state.usable:
            self.window.error(state.message())
            return None
        return archive

    async def _locked(self, work, *args):
        """`work(*args)` in a worker thread; None after showing the lock that stopped it."""
        try:
            return await asyncio.to_thread(work, *args)
        except locks.LockedError as exc:
            self.window.lock_dialog(exc)
            return None

    async def _done(self, message: str) -> None:
        self.window.runs.summary.value = message
        await self.window.refresh_archive()

    async def tidy(self) -> None:
        window = self.window
        archive = await self._usable()
        if archive is None:
            return
        copies = await asyncio.to_thread(tidy.find_duplicates, archive)
        rows: list[ft.Control] = [
            ft.Text(
                f'{DISPLAY_NAMES.get(c.provider, c.provider)}: {c.title}'
                + (' (kept: contains unique branch text)' if c.has_unique_turns
                   else f' ({c.stale_dir.name} -> {c.keep_dir.name})'),
                selectable=True,
            )
            for c in copies
        ] or [ft.Text('No duplicate chat folders found.')]
        safe_count = sum(1 for c in copies if not c.has_unique_turns)

        async def confirm(_=None) -> None:
            window.page.pop_dialog()
            try:
                retired = await self._locked(_retire, archive)
            except OSError as exc:
                window.error(f'Could not tidy duplicates: {exc}')
                return
            if retired is not None:
                await self._done(f'Retired {len(retired)} stale duplicate folder(s).')

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            key='tidy-dialog',
            title='Tidy duplicates',
            content=ft.Container(
                width=580,
                content=ft.Column(rows, spacing=8, scroll=ft.ScrollMode.AUTO, height=340),
            ),
            actions=[
                ft.OutlinedButton('Close', on_click=lambda _: window.page.pop_dialog(),
                                  key='close-tidy'),
                ft.FilledButton('Retire duplicates', on_click=confirm,
                                key='confirm-tidy', disabled=safe_count == 0),
            ],
        ))

    async def archived_deleted(self) -> None:
        window = self.window
        archive = await self._usable()
        if archive is None:
            return
        entries = await asyncio.to_thread(lifecycle.list_state_chats, archive)
        items = [
            (entry, ft.Checkbox(
                label=f'[{DISPLAY_NAMES.get(entry.provider, entry.provider)} · {entry.state}] '
                      f'{entry.title}',
                value=False, key=f'state-chat-{entry.provider}-{entry.chat_id}'))
            for entry in entries
        ]
        rows: list[ft.Control] = [
            ft.Row([
                cb,
                ft.TextButton('Open', on_click=lambda _, p=entry.folder: window.open(p),
                              key=f'open-state-{entry.chat_id}'),
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
            for entry, cb in items
        ] or [ft.Text('No archived or deleted chats in the database.')]

        def chosen() -> list[lifecycle.StateChatEntry]:
            return [entry for entry, cb in items if cb.value]

        async def restore(_=None) -> None:
            selected = chosen()
            if not selected:
                return
            window.page.pop_dialog()
            count = await self._locked(_restore, archive, selected)
            if count is not None:
                await self._done(f'Restored {count} chat(s) back to active folders.')

        def ask_delete(_=None) -> None:
            selected = chosen()
            if not selected:
                return
            window.page.pop_dialog()
            self._confirm_delete(archive, selected)

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            key='archived-deleted-dialog',
            title='Archived & deleted chats',
            content=ft.Container(
                width=600,
                content=ft.Column(rows, spacing=6, scroll=ft.ScrollMode.AUTO, height=340),
            ),
            actions=[
                ft.OutlinedButton('Close', on_click=lambda _: window.page.pop_dialog(),
                                  key='close-state-review'),
                ft.Button('Restore selected', on_click=restore,
                          key='restore-selected', disabled=not entries),
                ft.OutlinedButton('Delete permanently', on_click=ask_delete,
                                  key='delete-selected', disabled=not entries),
            ],
        ))

    def _confirm_delete(self, archive: Path, selected: list[lifecycle.StateChatEntry]) -> None:
        window = self.window

        async def delete(_=None) -> None:
            window.page.pop_dialog()
            count = await self._locked(_delete, archive, selected)
            if count is not None:
                await self._done(f'Permanently deleted {count} chat folder(s).')

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            key='confirm-permanent-delete',
            title='Delete permanently?',
            content=ft.Text(
                f'This permanently deletes {len(selected)} chat folder(s) from '
                '_Archived/_Deleted on disk and cannot be undone.'),
            actions=[
                ft.OutlinedButton('Cancel', on_click=lambda _: window.page.pop_dialog(),
                                  key='cancel-delete'),
                ft.FilledButton('Delete permanently', on_click=delete,
                                key='confirm-delete-now'),
            ],
        ))
