"""Visual design system and shared Flet building blocks.

Anchors the app on the indigo/teal palette of the Reclaim My Chats icon,
provides semantic status badges, consistent cards, banners, and folder opening.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .icons import icon_bytes

if TYPE_CHECKING:
    import flet as ft
else:
    try:
        import flet as ft
    except ImportError:  # The CLI intentionally has no GUI dependency.
        ft = None

# Brand accent colors matching the desktop icon (scripts/pack_desktop.py).
BRAND_INDIGO = '#3B5BDB'
BRAND_TEAL = '#0F766E'

_STATUS_TONES: dict[str, str] = {
    'Synced': 'success',
    'Saved': 'success',
    'Up to date': 'success',
    'Connected': 'success',
    'Checked': 'success',
    'Captured': 'success',
    'Syncing': 'active',
    'Checking': 'active',
    'Capturing': 'active',
    'Running': 'active',
    'Needs login': 'warning',
    'Stopped': 'warning',
    'Error': 'error',
    'Deleted': 'error',
    'Archived': 'warning',
    'Delete local copy': 'error',
    'Move to Deleted': 'error',
    'Move to Archived': 'warning',
    'Restore to Active': 'success',
    'New': 'active',
    'Updated': 'active',
    'Restored': 'success',
    'Re-download': 'active',
    'Download': 'active',
    'Never synced': 'neutral',
    'Off': 'muted',
    'Not detected': 'muted',
}


def brand_badge(name: str, size: int = 30, *, key: str | None = None) -> Any:
    """Crisp Retina brand icon tile for a provider or `'reclaim'`."""
    assert ft is not None
    return ft.Image(
        src=icon_bytes(name),
        width=size,
        height=size,
        fit=ft.BoxFit.CONTAIN,
        filter_quality=ft.FilterQuality.HIGH,
        semantics_label=name,
        key=key,
    )


def apply_theme(page: Any, mode: str = 'system') -> None:
    """Configure Material 3 indigo/teal/amber theme and light/dark mode on `page`."""
    if ft is None:
        return
    page.theme = ft.Theme(
        color_scheme_seed=BRAND_INDIGO,
        color_scheme=ft.ColorScheme(
            secondary_container='#CCFBF1',
            on_secondary_container='#115E59',
            tertiary_container='#FEF3C7',
            on_tertiary_container='#92400E',
        ),
        use_material3=True,
    )
    page.dark_theme = ft.Theme(
        color_scheme_seed=BRAND_INDIGO,
        color_scheme=ft.ColorScheme(
            secondary_container='#134E4A',
            on_secondary_container='#99F6E4',
            tertiary_container='#451A03',
            on_tertiary_container='#FDE68A',
        ),
        use_material3=True,
    )
    page.theme_mode = {
        'light': ft.ThemeMode.LIGHT,
        'dark': ft.ThemeMode.DARK,
    }.get(mode, ft.ThemeMode.SYSTEM)


def _label_tone(label: str) -> str:
    if label.endswith(('new', 'pending')):
        return 'active'
    if label in _STATUS_TONES:
        return _STATUS_TONES[label]
    if ' · ' in label:
        priority = {'error': 4, 'warning': 3, 'active': 2, 'success': 1, 'neutral': 0, 'muted': 0}
        return max((_STATUS_TONES.get(part, 'neutral') for part in label.split(' · ')),
                   key=lambda t: priority.get(t, 0), default='neutral')
    return 'neutral'


def pill_colors(label: str) -> tuple[Any, Any]:
    """(background, foreground) colors for a semantic status pill."""
    assert ft is not None
    tone = _label_tone(label)
    if tone == 'success':
        return ft.Colors.SECONDARY_CONTAINER, ft.Colors.ON_SECONDARY_CONTAINER
    if tone == 'active':
        return ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER
    if tone == 'warning':
        return ft.Colors.TERTIARY_CONTAINER, ft.Colors.ON_TERTIARY_CONTAINER
    if tone == 'error':
        return ft.Colors.ERROR_CONTAINER, ft.Colors.ON_ERROR_CONTAINER
    if tone == 'muted':
        return ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE_VARIANT
    return ft.Colors.SURFACE_CONTAINER_HIGHEST, ft.Colors.ON_SURFACE_VARIANT


def style_pill(box: Any, text: Any, label: str) -> None:
    """Update a status pill's text and semantic colors together."""
    bg, fg = pill_colors(label)
    text.value = label
    text.color = fg
    box.bgcolor = bg


def status_pill(label: str, *, key: str | None = None) -> tuple[Any, Any]:
    """Create a (container, text) semantic pill pair."""
    assert ft is not None
    bg, fg = pill_colors(label)
    text = ft.Text(label, size=11, weight=ft.FontWeight.W_600, color=fg,
                   no_wrap=True, key=key)
    box = ft.Container(
        content=text,
        bgcolor=bg,
        padding=ft.Padding.symmetric(horizontal=9, vertical=3),
        border_radius=ft.BorderRadius.all(12),
    )
    return box, text


def card(content: Any, *, padding: int = 16, key: str | None = None,
         visible: bool = True, bgcolor: Any = None) -> Any:
    """Surface card with subtle Material 3 border and rounded corners."""
    assert ft is not None
    return ft.Container(
        content=content,
        bgcolor=bgcolor or ft.Colors.SURFACE_CONTAINER_LOW,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=ft.BorderRadius.all(12),
        padding=ft.Padding.all(padding),
        visible=visible,
        key=key,
    )


def section_label(title: str, subtitle: str = '', *, icon: Any = None) -> Any:
    """Compact section heading with optional icon and caption."""
    assert ft is not None
    lead: list[Any] = []
    if icon is not None:
        lead.append(ft.Icon(icon, size=16, color=ft.Colors.ON_SURFACE_VARIANT))
    lead.append(ft.Text(title, size=13, weight=ft.FontWeight.W_600,
                        color=ft.Colors.ON_SURFACE_VARIANT))
    if subtitle:
        lead.append(ft.Text(f'·  {subtitle}', size=12, color=ft.Colors.ON_SURFACE_VARIANT))
    return ft.Row(lead, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER)


def banner_row(text: Any, buttons: list[Any], *, icon: Any = None,
               icon_color: Any = None) -> Any:
    """Banner layout with wrapping text on the left and non-wrapping actions on the right.

    Avoids placing an expanding Text inside a wrapping Row, which Flutter cannot lay out.
    """
    assert ft is not None
    items: list[Any] = []
    if icon is not None:
        items.append(ft.Icon(icon, size=20, color=icon_color))
    items.append(text)
    if buttons:
        items.append(ft.Row(buttons, spacing=8, tight=True))
    return ft.Row(items, spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER)


def collapsible_section(
    title: str,
    subtitle: str,
    content: Any,
    page: Any,
    *,
    title_size: int = 13,
    title_weight: Any = None,
    key: str | None = None,
) -> Any:
    """Collapsible disclosure panel with clickable header and chevron."""
    assert ft is not None
    chevron = ft.Icon(ft.Icons.EXPAND_MORE, size=20, color=ft.Colors.ON_SURFACE_VARIANT)
    body = ft.Container(
        content=content,
        visible=False,
        padding=ft.Padding.only(top=10, bottom=4),
    )

    def toggle(_=None) -> None:
        body.visible = not body.visible
        chevron.icon = ft.Icons.EXPAND_LESS if body.visible else ft.Icons.EXPAND_MORE
        page.update()

    header = ft.Container(
        content=ft.Row([
            ft.Column([
                ft.Text(title, size=title_size, weight=title_weight or ft.FontWeight.W_500),
                ft.Text(subtitle, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ], spacing=2, expand=True),
            chevron,
        ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        padding=ft.Padding.symmetric(horizontal=4, vertical=6),
        border_radius=ft.BorderRadius.all(8),
        ink=True,
        on_click=toggle,
        key=key,
    )
    return ft.Column(
        [header, body],
        spacing=0,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )


def open_directory(path: Path) -> None:
    """Open `path` in the operating system's file manager."""
    if not path.is_dir():
        raise FileNotFoundError(f'Folder does not exist yet: {path}')
    if os.name == 'nt':
        os.startfile(str(path))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', str(path)])
    else:
        subprocess.Popen(['xdg-open', str(path)])
