"""Database view: overview, archived & deleted chats, and storage cleanup."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import config, database, lifecycle, locks, status, tidy
from .text import DISPLAY_NAMES, DISPLAY_ORDER, format_bytes
from .theme import brand_badge, card, ft, status_pill

if TYPE_CHECKING:
    from .window import ReclaimWindow


def _retire(archive: Path, local_subdir: str | None = None) -> list[tidy.DuplicateCopy]:
    with locks.hold(archive, 'update'):
        return tidy.retire_duplicates(archive, local_subdir=local_subdir)


def _restore(archive: Path, selected: list[lifecycle.StateChatEntry],
             local_subdir: str | None = None) -> int:
    with locks.hold(archive, 'update'):
        return sum(1 for entry in selected
                   if lifecycle.restore_state_chat(archive, entry,
                                                   local_subdir=local_subdir) is not None)


def _delete(archive: Path, selected: list[lifecycle.StateChatEntry],
            local_subdir: str | None = None) -> int:
    with locks.hold(archive, 'update'):
        return sum(1 for entry in selected
                   if lifecycle.delete_state_chat_permanently(archive, entry,
                                                              local_subdir=local_subdir))


def _compress(archive: Path, files: list[Path]) -> tuple[int, int]:
    with locks.hold(archive, 'update'):
        return tidy.compress_raw_files(archive, files)


def _scan_storage(archive: Path,
                  local_subdir: str | None = None) -> tuple[int, list[tidy.DuplicateCopy], list[Path], int]:
    total_bytes = sum(p.stat().st_size for p in archive.rglob('*')
                      if p.is_file() and not p.is_symlink())
    dupes = tidy.find_duplicates(archive, local_subdir=local_subdir)
    raw_files = tidy.plain_raw_files(archive, local_subdir=local_subdir)
    raw_bytes = sum(f.stat().st_size for f in raw_files)
    return total_bytes, dupes, raw_files, raw_bytes


class DatabaseView:
    """Full-page database manager replacing the Tidy and Archived & Deleted modals."""

    def __init__(self, window: ReclaimWindow):
        assert ft is not None
        self.window = window
        self._section = 'archived'
        self._state_filter = 'all'
        self._provider_filter = 'all'
        self._entries: list[lifecycle.StateChatEntry] = []
        self._entry_checks: list[tuple[lifecycle.StateChatEntry, Any]] = []
        self._dupes: list[tidy.DuplicateCopy] = []
        self._raw_files: list[Path] = []
        self._raw_bytes = 0

        self.archive_path = ft.Text(
            str(window.database_path() or ''), size=12,
            color=ft.Colors.ON_SURFACE_VARIANT, selectable=True, key='archive-path',
        )
        self.total_chats = ft.Text('0', size=22, weight=ft.FontWeight.BOLD, key='db-total-chats')
        self.active_chats = ft.Text('0', size=16, weight=ft.FontWeight.W_600)
        self.archived_count = ft.Text('0', size=16, weight=ft.FontWeight.W_600)
        self.deleted_count = ft.Text('0', size=16, weight=ft.FontWeight.W_600)
        self.disk_size = ft.Text('—', size=16, weight=ft.FontWeight.W_600, key='db-disk-size')

        self.open_folder_btn = ft.FilledButton(
            'Open folder', icon=ft.Icons.FOLDER_OPEN,
            on_click=self._open_archive, key='open-archive',
        )
        self.change_folder_btn = ft.OutlinedButton(
            'Change folder', icon=ft.Icons.SETTINGS,
            on_click=lambda _: window.navigate('settings'), key='db-change-folder',
        )
        self.section_toggle = ft.SegmentedButton(
            selected={'archived'},
            segments=[
                ft.Segment(value='archived', label=ft.Text('Archived & deleted'),
                           icon=ft.Icon(ft.Icons.ARCHIVE_OUTLINED)),
                ft.Segment(value='cleanup', label=ft.Text('Storage & cleanup'),
                           icon=ft.Icon(ft.Icons.CLEANING_SERVICES)),
            ],
            on_change=self._switch_section,
            key='database-section-tabs',
        )
        self.archived_panel = self._build_archived_panel()
        self.cleanup_panel = self._build_cleanup_panel()
        self.cleanup_panel.visible = False
        self.root = self._build_layout()

    def _stat_tile(self, label: str, value: Any) -> Any:
        assert ft is not None
        return ft.Column([
            value,
            ft.Text(label, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=2)

    def _build_layout(self) -> Any:
        assert ft is not None
        header = ft.Row([
            ft.Column([
                ft.Text('Database', size=24, weight=ft.FontWeight.BOLD),
                self.archive_path,
            ], spacing=2, expand=True),
            ft.Row([self.change_folder_btn, self.open_folder_btn], spacing=8, tight=True),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER)

        overview = card(ft.Row([
            self._stat_tile('Total chats', self.total_chats),
            self._stat_tile('Active', self.active_chats),
            self._stat_tile('Archived', self.archived_count),
            self._stat_tile('Deleted', self.deleted_count),
            self._stat_tile('Disk size', self.disk_size),
        ], alignment=ft.MainAxisAlignment.SPACE_AROUND), padding=14, key='db-overview-card')

        body = ft.Column([
            overview,
            ft.Row([self.section_toggle]),
            self.archived_panel,
            self.cleanup_panel,
        ], spacing=14, scroll=ft.ScrollMode.AUTO, expand=True,
           horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

        return ft.Column([header, body], spacing=14, expand=True,
                         horizontal_alignment=ft.CrossAxisAlignment.STRETCH, key='view-database')

    def _build_archived_panel(self) -> Any:
        assert ft is not None
        self.state_filter = ft.SegmentedButton(
            selected={'all'},
            segments=[
                ft.Segment(value='all', label=ft.Text('All')),
                ft.Segment(value='archived', label=ft.Text('Archived')),
                ft.Segment(value='deleted', label=ft.Text('Deleted')),
            ],
            on_change=self._on_filter_change,
            key='archived-state-filter',
        )
        self.provider_filter = ft.Dropdown(
            value='all', width=185, dense=True,
            options=[
                ft.DropdownOption(key='all', text='All sources'),
                *(ft.DropdownOption(key=p, text=DISPLAY_NAMES[p]) for p in DISPLAY_ORDER),
            ],
            on_select=self._on_provider_filter,
            key='archived-provider-filter',
        )
        self.select_all_cb = ft.Checkbox(
            label='Select all', value=False, on_change=self._toggle_all_entries,
            key='archived-select-all',
        )
        self.restore_btn = ft.FilledButton(
            'Restore (0)', icon=ft.Icons.RESTORE, on_click=self._restore_selected,
            disabled=True, key='restore-selected',
        )
        self.delete_btn = ft.OutlinedButton(
            'Delete permanently (0)', icon=ft.Icons.DELETE_OUTLINE,
            on_click=self._ask_delete_selected, disabled=True, key='delete-selected',
        )
        self.entries_list = ft.Column([], spacing=6, key='archived-entries-list')
        return card(ft.Column([
            ft.Text('Archived & deleted chats', size=15, weight=ft.FontWeight.W_600),
            ft.Row([
                self.state_filter,
                self.provider_filter,
            ], spacing=10, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Text(
                'By default, when a chat is archived or deleted at a provider, Reclaim moves its '
                'local folder aside instead of deleting it (configurable in Settings). Restore any '
                'chat or remove it permanently.',
                size=12, color=ft.Colors.ON_SURFACE_VARIANT,
            ),
            ft.Row([
                self.select_all_cb,
                ft.Row([self.restore_btn, self.delete_btn], spacing=8, tight=True),
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN, wrap=True),
            ft.Divider(height=1),
            self.entries_list,
        ], spacing=10), key='archived-deleted-panel')

    def _build_cleanup_panel(self) -> Any:
        assert ft is not None
        self.dupes_summary = ft.Text('Scanning for duplicate chat folders…', size=13,
                                     selectable=True, key='dupes-summary')
        self.dupes_list = ft.Column([], spacing=4, key='dupes-list')
        self.clean_dupes_btn = ft.FilledButton(
            'Clean up duplicates', icon=ft.Icons.CLEANING_SERVICES,
            on_click=self._clean_duplicates, disabled=True, key='confirm-tidy',
        )
        dupes_card = card(ft.Column([
            ft.Row([
                ft.Column([
                    ft.Text('Duplicate copies', size=15, weight=ft.FontWeight.W_600),
                    self.dupes_summary,
                ], spacing=2, expand=True),
                self.clean_dupes_btn,
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Text(
                'Updated chats are always overwritten in place during Sync. This check only '
                'looks for leftover duplicate folders with the same chat ID (for example from a '
                'cloud-drive conflict or older app version) whose messages are already in the '
                'latest copy, and cleans them up automatically after each full sync.',
                size=12, color=ft.Colors.ON_SURFACE_VARIANT,
            ),
            self.dupes_list,
        ], spacing=10), key='duplicates-card')

        self.compress_summary = ft.Text('Scanning saved provider JSON files…', size=13,
                                        selectable=True, key='compress-summary')
        self.compress_now_btn = ft.FilledButton(
            'Compress existing files', icon=ft.Icons.COMPRESS,
            on_click=self._compress_existing, disabled=True, key='compress-existing',
        )
        self.compress_switch = ft.Switch(
            label='Compress provider JSON backup files (raw.json.gz) during Sync',
            value=True, on_change=self._toggle_compress_raw,
            key='settings-compress-raw',
        )
        compress_card = card(ft.Column([
            ft.Row([
                ft.Column([
                    ft.Text('Backup data compression', size=15, weight=ft.FontWeight.W_600),
                    self.compress_summary,
                ], spacing=2, expand=True),
                self.compress_now_btn,
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Text(
                'Alongside each readable Markdown chat and its attachments, Reclaim stores a '
                'technical JSON copy of the provider’s original data (raw.json) for recovery '
                'and future format updates. Compressing those JSON files (raw.json.gz) shrinks '
                'them by ~80% while leaving all your Markdown files and attachments untouched '
                'and directly readable.',
                size=12, color=ft.Colors.ON_SURFACE_VARIANT,
            ),
            self.compress_switch,
        ], spacing=10), key='compression-card')

        return ft.Column([dupes_card, compress_card], spacing=12,
                         horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                         key='storage-cleanup-panel')

    def _switch_section(self, e) -> None:
        selected = next(iter(e.control.selected), 'archived')
        self._section = selected
        self.archived_panel.visible = selected == 'archived'
        self.cleanup_panel.visible = selected == 'cleanup'
        self.window.page.update()

    def _on_filter_change(self, e) -> None:
        self._state_filter = next(iter(e.control.selected), 'all')
        self._render_entries()
        self.window.page.update()

    def _on_provider_filter(self, e) -> None:
        self._provider_filter = e.control.value or 'all'
        self._render_entries()
        self.window.page.update()

    def _open_archive(self, _=None) -> None:
        path = self.window.database_path()
        if path is not None:
            self.window.open(path)

    def update_overview(self, archive: Path, infos: list[status.ProviderStatus]) -> None:
        self.archive_path.value = str(archive)
        active = sum(i.chats for i in infos)
        archived = sum(i.archived_chats for i in infos)
        deleted = sum(i.deleted_chats for i in infos)
        self.total_chats.value = f'{active + archived + deleted:,}'
        self.active_chats.value = f'{active:,}'
        self.archived_count.value = f'{archived:,}'
        self.deleted_count.value = f'{deleted:,}'
        flagged = archived + deleted
        self.window.set_nav_badge('database', str(flagged) if flagged else '')

    def set_busy(self, busy: bool) -> None:
        self.compress_switch.disabled = busy or self.window.settings_error is not None
        self._sync_action_buttons(busy)

    def _sync_action_buttons(self, busy: bool | None = None) -> None:
        is_busy = (self.window.runs.running or self.window.blocked) if busy is None else busy
        selected_count = sum(1 for _, cb in self._entry_checks if cb.value)
        self.restore_btn.content = f'Restore ({selected_count})'
        self.restore_btn.disabled = is_busy or selected_count == 0
        self.delete_btn.content = f'Delete permanently ({selected_count})'
        self.delete_btn.disabled = is_busy or selected_count == 0
        safe_dupes = sum(1 for c in self._dupes if not c.has_unique_turns)
        self.clean_dupes_btn.content = (
            f'Clean up duplicates ({safe_dupes})' if safe_dupes else 'Clean up duplicates'
        )
        self.clean_dupes_btn.disabled = is_busy or safe_dupes == 0
        self.compress_now_btn.disabled = is_busy or not self._raw_files

    async def refresh(self) -> None:
        """Scan archived/deleted chats, duplicates, and disk usage asynchronously."""
        window = self.window
        archive = window.database_path()
        if archive is None or window.settings_error is not None:
            return
        self.compress_switch.value = config.compress_raw(window.root)
        state = await asyncio.to_thread(database.inspect, archive)
        if not state.usable:
            self.disk_size.value = '—'
            self._entries, self._dupes, self._raw_files, self._raw_bytes = [], [], [], 0
            self._render_entries()
            self._render_cleanup()
            window.page.update()
            return
        local_sub = config.local_agents_subdir(window.root)
        self._entries = await asyncio.to_thread(lifecycle.list_state_chats, archive,
                                                local_subdir=local_sub)
        total_bytes, self._dupes, self._raw_files, self._raw_bytes = await asyncio.to_thread(
            _scan_storage, archive, local_sub,
        )
        self.disk_size.value = format_bytes(total_bytes)
        self._render_entries()
        self._render_cleanup()
        window.page.update()

    def _render_entries(self) -> None:
        assert ft is not None
        filtered = [
            e for e in self._entries
            if (self._state_filter == 'all' or e.state == self._state_filter)
            and (self._provider_filter == 'all' or e.provider == self._provider_filter)
        ]
        self._entry_checks = []
        rows: list[Any] = []
        for entry in filtered:
            cb = ft.Checkbox(value=False, on_change=self._on_entry_check,
                             key=f'state-chat-{entry.provider}-{entry.chat_id}')
            self._entry_checks.append((entry, cb))
            pill, _ = status_pill('Archived' if entry.state == 'archived' else 'Deleted')
            rows.append(ft.Row([
                cb,
                brand_badge(entry.provider, size=24),
                ft.Column([
                    ft.Text(entry.title or '(untitled)', size=13, weight=ft.FontWeight.W_500),
                    ft.Text(DISPLAY_NAMES.get(entry.provider, entry.provider), size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT),
                ], spacing=1, expand=True),
                pill,
                ft.IconButton(
                    icon=ft.Icons.FOLDER_OPEN, icon_size=18, tooltip='Open chat folder',
                    on_click=lambda _, p=entry.folder: self.window.open(p),
                    key=f'open-state-{entry.chat_id}',
                ),
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=8))
        if not rows:
            empty = ('No archived or deleted chats in the database.'
                     if not self._entries else 'No chats match the current filters.')
            rows = [ft.Text(empty, size=13, color=ft.Colors.ON_SURFACE_VARIANT)]
        self.entries_list.controls = rows
        self.select_all_cb.value = False
        self.select_all_cb.disabled = not filtered
        self._sync_action_buttons()

    def _render_cleanup(self) -> None:
        assert ft is not None
        safe = sum(1 for c in self._dupes if not c.has_unique_turns)
        kept = len(self._dupes) - safe
        if not self._dupes:
            self.dupes_summary.value = 'No duplicate chat folders found.'
            self.dupes_list.controls = []
        else:
            parts = []
            if safe:
                parts.append(f'{safe} safe to clean up')
            if kept:
                parts.append(f'{kept} kept (unique branch text)')
            self.dupes_summary.value = f'{len(self._dupes)} duplicate folder(s): ' + ', '.join(parts)
            self.dupes_list.controls = [
                ft.Text(
                    f'· {DISPLAY_NAMES.get(c.provider, c.provider)}: {c.title} — '
                    + ('kept (contains unique branch text)' if c.has_unique_turns
                       else f'{c.stale_dir.name} → {c.keep_dir.name}'),
                    size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True,
                )
                for c in self._dupes[:25]
            ]
        if self._raw_files:
            est = format_bytes(int(self._raw_bytes * 0.8))
            self.compress_summary.value = (
                f'{len(self._raw_files):,} uncompressed raw.json file(s) '
                f'({format_bytes(self._raw_bytes)}; compressing saves ~{est}).'
            )
            self.compress_now_btn.content = f'Compress {len(self._raw_files):,} files'
        else:
            self.compress_summary.value = 'All provider JSON backup files are compressed.'
            self.compress_now_btn.content = 'Compress existing files'
        self._sync_action_buttons()

    def _on_entry_check(self, _=None) -> None:
        checked = sum(1 for _, cb in self._entry_checks if cb.value)
        self.select_all_cb.value = bool(self._entry_checks) and checked == len(self._entry_checks)
        self._sync_action_buttons()
        self.window.page.update()

    def _toggle_all_entries(self, e) -> None:
        val = bool(e.control.value)
        for _, cb in self._entry_checks:
            cb.value = val
        self._sync_action_buttons()
        self.window.page.update()

    def _chosen_entries(self) -> list[lifecycle.StateChatEntry]:
        return [entry for entry, cb in self._entry_checks if cb.value]

    async def _run_locked(self, work, *args, status_text: str = ''):
        window, runs = self.window, self.window.runs
        if runs.running or window.controller.busy:
            window.error('Another sync operation is already running.')
            return None
        runs.set_running(True, can_stop=False)
        if status_text:
            runs.current.value = status_text
        window.page.update()
        try:
            return await asyncio.to_thread(work, *args)
        except locks.LockedError as exc:
            window.lock_dialog(exc)
            return None
        except (OSError, ValueError) as exc:
            window.error(str(exc))
            return None
        finally:
            if status_text:
                runs.current.value = 'Ready to sync'
            runs.set_running(False)

    async def _restore_selected(self, _=None) -> None:
        archive = self.window.database_path()
        selected = self._chosen_entries()
        if archive is None or not selected:
            return
        local_sub = config.local_agents_subdir(self.window.root)
        count = await self._run_locked(_restore, archive, selected, local_sub,
                                       status_text=f'Restoring {len(selected)} chat(s)…')
        if count is not None:
            self.window.runs.set_summary(f'Restored {count} chat(s) back to active folders.')
        await self.window.refresh_archive()
        await self.refresh()

    def _ask_delete_selected(self, _=None) -> None:
        assert ft is not None
        archive = self.window.database_path()
        selected = self._chosen_entries()
        if archive is None or not selected:
            return
        window = self.window

        async def confirm(_=None) -> None:
            window.page.pop_dialog()
            local_sub = config.local_agents_subdir(window.root)
            count = await self._run_locked(_delete, archive, selected, local_sub,
                                           status_text=f'Deleting {len(selected)} chat(s)…')
            if count is not None:
                window.runs.set_summary(f'Permanently deleted {count} chat folder(s).')
            await window.refresh_archive()
            await self.refresh()

        window.page.show_dialog(ft.AlertDialog(
            modal=True,
            key='confirm-permanent-delete',
            title=ft.Text('Delete permanently?'),
            content=ft.SelectionArea(content=ft.Text(
                f'This permanently deletes {len(selected)} chat folder(s) from disk '
                'and cannot be undone.'
            )),
            actions=[
                ft.OutlinedButton('Cancel', on_click=lambda _: window.page.pop_dialog(),
                                  key='cancel-delete'),
                ft.FilledButton('Delete permanently', on_click=confirm,
                                key='confirm-delete-now'),
            ],
        ))

    async def _clean_duplicates(self, _=None) -> None:
        archive = self.window.database_path()
        if archive is None:
            return
        local_sub = config.local_agents_subdir(self.window.root)
        retired = await self._run_locked(_retire, archive, local_sub,
                                         status_text='Cleaning up duplicate folders…')
        if retired is not None:
            self.window.runs.set_summary(f'Cleaned up {len(retired)} older duplicate folder(s).')
        await self.window.refresh_archive()
        await self.refresh()

    def _toggle_compress_raw(self, e) -> None:
        try:
            config.update(self.window.root, compress_raw=bool(e.control.value))
        except (OSError, ValueError) as exc:
            self.compress_switch.value = config.compress_raw(self.window.root)
            self.window.error(f'Could not save setting: {exc}')
            self.window.page.update()

    async def _compress_existing(self, _=None) -> None:
        window, runs = self.window, self.window.runs
        archive = window.database_path()
        if archive is None or not self._raw_files or runs.running:
            return
        files = list(self._raw_files)
        result = await self._run_locked(
            _compress, archive, files,
            status_text=f'Compressing {len(files):,} raw response files…',
        )
        if result is not None:
            count, saved = result
            runs.set_summary(
                f'Compressed {count:,} file(s); saved {format_bytes(saved)} on disk.'
            )
            await self.refresh()
