"""Turns from a coding agent's session, shared by the Claude Code and Codex providers.

A message from the user starts a user turn; everything the agent does until
the next one is one assistant turn: its replies as paragraphs and a line for
each action it took (ran a command, edited a file), as the agent's own window
shows them. Thinking is left out (noted, as for the other providers).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath

from ..core.model import Attachment, Turn

SHORT = 100  # characters of a command or query kept in an action line


def short(text: str, limit: int = SHORT) -> str:
    """The first line of `text`, at most `limit` characters ('…' when cut)."""
    lines = str(text or '').strip().splitlines()
    first = lines[0].strip() if lines else ''
    if len(first) > limit or len(lines) > 1:
        return first[:limit].rstrip() + '…'
    return first


def file_name(path: str) -> str:
    """The last part of a path written on any system."""
    text = str(path or '').rstrip('/\\')
    return (PureWindowsPath(text) if '\\' in text else PurePosixPath(text)).name or text


def code(text: str) -> str:
    """`text` as inline code, with a fence that its own backticks cannot close."""
    ticks = '`' * (max((len(m) for m in re.findall(r'`+', text)), default=0) + 1)
    pad = ' ' if text.startswith('`') or text.endswith('`') else ''
    return f'{ticks}{pad}{text}{pad}{ticks}'


def project_name(cwd: str) -> str | None:
    """The folder a session ran in, as its project; None when unknown."""
    name = file_name(cwd)
    return name or None


@dataclass
class _Segment:
    role: str
    # Paragraphs, and runs of action lines (each line in a list of its own,
    # so a result that arrives later can still mark it as failed).
    parts: list[str | list[list[str]]] = field(default_factory=list)
    images: list[bytes] = field(default_factory=list)
    links: list[Attachment] = field(default_factory=list)
    thoughts: bool = False
    error: str | None = None

    def say(self, text: str) -> None:
        if text and text.strip():
            self.parts.append(text.strip())

    def action(self, line: str) -> list[str]:
        if not self.parts or isinstance(self.parts[-1], str):
            self.parts.append([])
        run = self.parts[-1]
        assert isinstance(run, list)
        cell = [line]
        run.append(cell)
        return cell

    def turn(self) -> Turn | None:
        text = '\n\n'.join(part if isinstance(part, str)
                            else '\n'.join(f'- *{cell[0]}*' for cell in part)
                            for part in self.parts)
        shown = bool(text or self.images or self.links)
        if not shown and not self.thoughts:
            return None
        return Turn(role=self.role, text=text, images=self.images, attachments=self.links,
                    error=self.error, thought=self.thoughts and not shown,
                    had_thoughts=self.thoughts)


class Transcript:
    """The turns of one session, built in order."""

    def __init__(self) -> None:
        self.segments: list[_Segment] = []
        self._actions: dict[str, list[str]] = {}

    def _agent(self) -> _Segment:
        if not self.segments or self.segments[-1].role != 'model':
            self.segments.append(_Segment('model'))
        return self.segments[-1]

    def user(self, text: str, images: list[bytes] | None = None,
             links: list[Attachment] | None = None) -> None:
        if not (text.strip() or images or links):
            return
        segment = _Segment('user')
        segment.say(text)
        segment.images.extend(images or [])
        segment.links.extend(links or [])
        self.segments.append(segment)

    def say(self, text: str) -> None:
        self._agent().say(text)

    def thought(self) -> None:
        self._agent().thoughts = True

    def agent_images(self, images: list[bytes]) -> None:
        """Images the agent's actions showed (a screenshot, a generated picture)."""
        if images:
            self._agent().images.extend(images)

    def error(self, message: str, who: str) -> None:
        if message.strip():
            segment = self._agent()
            segment.say(f'> {who}: {message.strip()}')
            segment.error = message.strip()

    def action(self, line: str, action_id: str = '') -> None:
        if line:
            cell = self._agent().action(line)
            if action_id:
                self._actions[action_id] = cell

    def failed(self, action_id: str) -> None:
        """Marks the line of an action whose result says it failed."""
        cell = self._actions.pop(action_id, None)
        if cell is not None and not cell[0].endswith('(failed)'):
            cell[0] += ' (failed)'

    def turns(self) -> list[Turn]:
        return [t for t in (s.turn() for s in self.segments) if t is not None]


def first_line_title(text: str, limit: int = 80) -> str:
    """A title from the first words of a message."""
    return short(re.sub(r'\s+', ' ', text or ''), limit)


def relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)
