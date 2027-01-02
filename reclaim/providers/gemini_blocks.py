"""Gemini's inserted blocks (step lists, web images, place cards) as Markdown.

An answer's text holds a placeholder address for each block, and the block
itself is elsewhere in the answer, as a tree of lists. In `candidate[12]`:

  dict '89'   blocks, each [tree, [placeholder]]. The tree's dicts say the kind:
              67 a step list · 76 a place card · 60/61 cards with a title, a text
              and pictures · 49 an interactive visual (only its id is sent) ·
              59/69 suggested follow-up questions · 70 a "was this useful?" poll
  dict '81'   places named in the text, [.., [placeholder], .., name, .., details]
  dict '4'    the places on a map
  list [7]    generated images, [[.., image], [placeholder]]

A text is [None, 0, text, styles]; a list of blocks inside a block is at [11]
(bullets) or [12] (numbers). A picture is [[[address], ..], [[page], title, ..],
None, [[thumbnail], ..], .., [placeholder, None, caption]].

Gemini changes these positions without notice, so nothing here fails on an
unexpected value: that part is left out, and the rest of the answer is kept.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

_PLACEHOLDER = re.compile(r'(?P<link>\]\()?(?P<url>http://googleusercontent\.com/\w+/[\w-]+)')
_MAP = 'http://googleusercontent.com/map_content/'
_GOOGLE_FILE_HOST = re.compile(
    r'(?:[\w-]+\.)+(?:googleusercontent\.com|gstatic\.com|usercontent\.google\.com)',
    re.IGNORECASE)
_LH_GOOGLE_HOST = re.compile(r'lh\d\.google\.com', re.IGNORECASE)
_SIZED_IMAGE = re.compile(r'https://lh\d\.googleusercontent\.com/')
_STYLES = {1: '*', 2: '**', 3: '`'}
_NOT_SAVED = '*[interactive visual, not saved]*'
_IGNORED = ('59', '69', '70')  # follow-up questions and the poll


@dataclass
class Picture:
    """A file to download from Google, and the page to link when that fails."""
    name: str
    url: str
    page: str = ''
    is_image: bool = False  # known before the download, whatever the name says


@dataclass
class Inserted:
    """What an answer's text says once its blocks are in place."""
    text: str
    pictures: list[Picture] = field(default_factory=list)


def _at(value, *path) -> Any:
    """`value[a][b]…`, or None when any step of the path is missing."""
    for step in path:
        if not isinstance(value, list) or len(value) <= step:
            return None
        value = value[step]
    return value


def _list(value, *path) -> list:
    found = _at(value, *path)
    return found if isinstance(found, list) else []


def _string(value, *path) -> str:
    found = _at(value, *path)
    return found if isinstance(found, str) else ''


def _has_parent_segment(path: str) -> bool:
    return any('..' in re.split(r'[/\\]', variant) for variant in (path, unquote(path)))


def is_google_file(url: str) -> bool:
    """Whether an address is on one of Google's own file servers."""
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    host = parts.hostname or ''
    if (parts.scheme.lower() != 'https' or not host
            or parts.username is not None or parts.password is not None
            or not parts.path.startswith('/') or _has_parent_segment(parts.path)):
        return False
    if _GOOGLE_FILE_HOST.fullmatch(host):
        return True
    return bool(_LH_GOOGLE_HOST.fullmatch(host) and parts.path.startswith('/gg/'))


def uploaded(prompt) -> list[Picture]:
    """The files attached to a user's prompt section. Those of this message are
    at [4][0][3]; [4][0][4] repeats the files of the messages before it."""
    return [_original(item) for item in _list(prompt, 4, 0, 3) if isinstance(item, list)]


def _original(item: list) -> Picture:
    """An uploaded or generated file: name at [2], address at [3]. Without a
    size at its end, an image's address gives a small copy; `=s0` is the original."""
    url = _string(item, 3)
    return Picture(_string(item, 2) or 'file', f'{url}=s0' if _SIZED_IMAGE.match(url) else url)


def _generated(candidate) -> list[tuple[str, Picture]]:
    """(placeholder, image) of each image the answer generated."""
    found = []
    for group in _list(candidate, 12, 7):
        for item in _list(group):
            image = _at(item, 0, 3)
            if isinstance(image, list) and _string(image, 3):
                found.append((_string(item, 1, 0), _original(image)))
    return found


# ---------------------------------------------------------------------------
# Pieces of a block
# ---------------------------------------------------------------------------
def _is_text(node) -> bool:
    return (isinstance(node, list) and len(node) > 2 and node[0] is None
            and node[1] in (None, 0) and isinstance(node[2], str)
            and all(rest is None or isinstance(rest, list) for rest in node[3:4]))


def _styled(node: list) -> str:
    """A text with its italic, bold and code ranges marked."""
    text = node[2]
    if any(ord(char) > 0xFFFF for char in text):
        return text.strip()  # ranges may count such characters twice
    spans = [span for span in (_span(text, item) for item in _list(node, 3)) if span]
    out: list[str] = []
    open_spans: list[tuple[int, str]] = []  # (end, mark), the innermost last
    position = 0

    def advance(to: int) -> None:
        nonlocal position
        out.append(text[position:to])
        position = to

    # The outer range first; for one range, code goes inside the others.
    for start, end, mark in sorted(spans, key=lambda s: (s[0], -s[1], s[2] == '`')):
        while open_spans and open_spans[-1][0] <= start:
            advance(open_spans[-1][0])
            out.append(open_spans.pop()[1])
        if open_spans and (end > open_spans[-1][0] or open_spans[-1][1] == '`'):
            continue  # crosses another range, or is inside code
        advance(start)
        out.append(mark)
        open_spans.append((end, mark))
    while open_spans:
        advance(open_spans[-1][0])
        out.append(open_spans.pop()[1])
    advance(len(text))
    return ''.join(out).strip()


def _span(text: str, item) -> tuple[int, int, str] | None:
    """(start, end, mark) of a styled range, without the spaces at its ends."""
    start, end, style = _at(item, 0) or 0, _at(item, 1), _at(item, 2, 0, 4)
    mark = _STYLES.get(style) if isinstance(style, int) else None
    if not (mark and isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text)):
        return None
    inside = text[start:end]
    if not inside.strip() or (mark == '`' and '`' in inside):
        return None
    return start + len(inside) - len(inside.lstrip()), end - len(inside) + len(inside.rstrip()), mark


def _link(label: str, url: str) -> str:
    label = re.sub(r'([\[\]])', r'\\\1', label)
    return f'[{label}](<{url}>)' if url else label


def _is_picture(node) -> bool:
    return (isinstance(node, list) and _string(node, 7, 0).startswith('http://googleusercontent.com/')
            and bool(_string(node, 3, 0, 0) or _string(node, 0, 0, 0)))


def _picture(node: list) -> tuple[str, Picture | None]:
    """A web image as a caption, and Google's copy of it. The image's own
    website is linked but never contacted."""
    caption = _string(node, 7, 2) or _string(node, 20) or _string(node, 1, 1) or 'image'
    page = _string(node, 1, 0, 0)
    source = _string(node, 1, 1) or _string(node, 0, 10) or page
    line = (f'*Image: {caption}* — {_link(source, page)}' if source and source != caption
            else f'*Image: {_link(caption, page)}*')
    copies = (_string(node, 3, 0, 0), _string(node, 0, 0, 0))
    url = next((copy for copy in copies if is_google_file(copy)), '')
    return line, Picture(caption, url, page, is_image=True) if url else None


def _place(name: str, details) -> str:
    """A place as a link to Google Maps with its address, phone and website."""
    maps, website = _string(details, 14), _string(details, 15)
    facts = [_string(details, 8), _string(details, 7), website and f'<{website}>']
    return ' — '.join([f'**{_link(name, maps)}**', ', '.join(fact for fact in facts if fact)]).rstrip(' —')


def _place_card(card) -> list[str]:
    name = _string(card, 1)
    return [_place(name, _at(card, 4, 1, 0, 3))] if name else []


# ---------------------------------------------------------------------------
# A block's tree
# ---------------------------------------------------------------------------
class _Tree:
    """Renders one block's tree as paragraphs and collects its pictures."""

    def __init__(self) -> None:
        self.pictures: list[Picture] = []

    def paragraphs(self, node) -> Iterator[str]:
        """The tree's texts, lists and pictures, in order."""
        if _is_text(node):
            yield _styled(node)
        elif _is_picture(node):
            line, picture = _picture(node)
            if picture is None:
                yield line
            elif picture not in self.pictures:
                self.pictures.append(picture)
                yield line
        elif isinstance(node, dict):
            for kind, value in node.items():
                yield from self._kind(kind, value)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                if index in (11, 12) and isinstance(_at(child, 0), list) and node[0] is None:
                    yield self._items(child[0], numbered=index == 12)
                else:
                    yield from self.paragraphs(child)

    def _kind(self, kind: str, value) -> Iterator[str]:
        if kind == '67':
            yield from self._steps(_list(value, 0))
        elif kind == '76':
            yield from _place_card(value)
        elif kind == '49':
            yield _NOT_SAVED
        elif kind == '61':
            title, *rest = [*self.paragraphs(value)] or ['']
            yield f'**{title}**' if title and not title.startswith('*') else title
            yield from rest
        elif kind not in _IGNORED:
            yield from self.paragraphs(value)

    def _items(self, items: list, *, numbered: bool) -> str:
        lines = []
        for number, item in enumerate(items, 1):
            mark = f'{number}. ' if numbered else '- '
            body = '\n\n'.join(filter(None, self.paragraphs(item)))
            lines.append(mark + body.replace('\n', '\n' + ' ' * len(mark)))
        return '\n'.join(lines)

    def _steps(self, steps: list) -> Iterator[str]:
        for number, step in enumerate(steps, 1):
            title, note = (_styled(part) if _is_text(part := _at(step, index)) else ''
                           for index in (0, 1))
            yield f'**{number}. {title}**' + (f' ({note})' if note else '')
            yield from self.paragraphs(_at(step, 2))


def _parts(candidate, key: str) -> list:
    """The items under `key` in the dicts of an answer's inserted parts."""
    return [item for part in _list(candidate, 12) if isinstance(part, dict)
            for item in _list(part.get(key))]


def _blocks(candidate) -> dict[str, Inserted]:
    """What to write for each placeholder; blocks that share one are joined."""
    blocks: dict[str, Inserted] = {}
    for block in _parts(candidate, '89'):
        tree = _Tree()
        text = '\n\n'.join(filter(None, tree.paragraphs(_at(block, 0))))
        known = blocks.setdefault(_string(block, 1, 0), Inserted(''))
        known.text = '\n\n'.join(filter(None, (known.text, text)))
        known.pictures += tree.pictures
    for placeholder, picture in _generated(candidate):
        blocks.setdefault(placeholder, Inserted('')).pictures.append(picture)
    return blocks


def _place_links(candidate) -> dict[str, tuple[str, str]]:
    """placeholder -> (name, Google Maps address) of the places the text links."""
    return {_string(place, 1, 0): (_string(place, 3), _string(place, 5, 3, 14))
            for place in _parts(candidate, '81')}


class _Text:
    """An answer's text while its placeholders are being replaced."""

    def __init__(self, candidate) -> None:
        self.blocks = _blocks(candidate)
        self.places = _place_links(candidate)
        self.pictures: list[Picture] = []

    def add(self, pictures: list[Picture]) -> None:
        self.pictures += [picture for picture in pictures if picture not in self.pictures]

    def body(self, url: str) -> str | None:
        """What to write for a placeholder; None for one that nothing explains."""
        if url in self.blocks:
            self.add(self.blocks[url].pictures)
            return self.blocks[url].text
        if url in self.places:
            return _link(*self.places[url])
        if url.startswith(_MAP) and self.places:
            return '*[map of the places below]*'
        return None

    def _inline(self, match: re.Match) -> str:
        """A placeholder inside a line: a link's address, or a block's text."""
        if match['link']:
            _, maps = self.places.get(match['url'], ('', ''))
            return f'{match["link"]}{maps or match["url"]}'
        body = self.body(match['url'])
        return match[0] if body is None else body

    def lines(self, text: str) -> Iterator[str]:
        """The text's lines; a block on a line of its own gets empty lines around it."""
        after_block, blank = False, True
        for line in text.split('\n'):
            alone = _PLACEHOLDER.fullmatch(line.strip())
            body = self.body(alone['url']) if alone and not alone['link'] else None
            if body is None:
                if after_block and not line.strip():
                    continue
                after_block, blank = False, not line.strip()
                yield _PLACEHOLDER.sub(self._inline, line)
                continue
            if not blank:
                yield ''
            if body:
                yield from (body, '')
            after_block, blank = True, True


def insert(text: str, candidate) -> Inserted:
    """The answer's text with its blocks in place of their placeholders. An
    address that no block explains stays as it is, and a generated image is
    kept whether the text has its placeholder or not."""
    inserted = _Text(candidate)
    if _PLACEHOLDER.search(text):
        text = '\n'.join(inserted.lines(text)).strip()
    inserted.add([picture for _, picture in _generated(candidate)])
    return Inserted(text, inserted.pictures)
