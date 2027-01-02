"""Gemini's images and inserted blocks (step lists, places, web images).
Offline, with synthetic answers shaped like the service's."""

from __future__ import annotations

import copy
import random
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from reclaim.core import engine, retry
from reclaim.core.events import ProgressEvent, routed
from reclaim.core.model import Chat
from reclaim.providers import gemini_blocks, googlegemini

PNG = b'\x89PNG synthetic'
HOST = 'http://googleusercontent.com'
BLOCK = f'{HOST}/lmdx_content/Synthetic'
CHAT_URL = 'https://gemini.google.com/app/c-1'


def text(value: str, *styles: tuple[int, int, int]) -> list:
    return [None, 0, value, [[a, b, [[None, None, None, None, s]]] for a, b, s in styles]]


def at(length: int, **slots) -> list:
    """A list of `length` with `slots` (`at7=...`) filled in."""
    row: list = [None] * length
    for name, value in slots.items():
        row[int(name.removeprefix('at'))] = value
    return row


def answer(value: str, *blocks: tuple[str, object], **slots) -> list:
    """An answer candidate whose text is `value`, with '89' blocks."""
    inserted = at(8, at0={'89': [[tree, [url]] for url, tree in blocks]}, **slots)
    return at(38, at1=[value], at12=inserted)


def uploaded(name: str, url: str) -> list:
    return at(16, at1=1, at2=name, at3=url, at11='image/png')


def web_image(caption: str, thumbnail: str) -> list:
    return at(8, at0=[['https://site.example/full.png'], None, 512, 354],
              at1=[['https://site.example/page'], 'A page about it'],
              at3=[[thumbnail], None, 380, 263], at7=[f'{HOST}/lmdx_image/1', None, caption])


def place(name: str, placeholder: str) -> list:
    details = at(16, at7='+00 1', at8='Main Street 1', at14='https://maps.google.com/?cid=1')
    return [['im_1'], [placeholder], ['id'], name, 2, [None, None, None, details]]


def chat(turn: list, page=None) -> tuple[Chat, list[str]]:
    events: list[ProgressEvent] = []
    with routed(events.append):
        result = googlegemini.read_to_chat(googlegemini.parse_read([[turn]]), 'c-1', CHAT_URL,
                                           'Synthetic', page)
    return result, [e.message for e in events if e.kind == 'warning']


def turn_of(prompt: list, candidate: list) -> list:
    return [['c-1', 'r-1'], None, [prompt], [[candidate]]]


class TestBlocks(unittest.TestCase):
    def test_steps_keep_their_lists_and_styles(self):
        bullets = at(12, at11=[[[[[None, text('one')]]], [[[None, text('two')]]]]])
        numbers = at(13, at12=[[[[[None, text('first')]]], [[[None, text('second')]]]], 1])
        tree = [[{'67': [[
            [text('Install'), text('Required'),
             [[None, text('Run make and wait', (4, 8, 3), (13, 17, 2))], bullets, numbers]],
            [text('Finish'), None, [[None, text('Done.')]]],
        ]]}]]
        result = gemini_blocks.insert(f'Before\n{BLOCK}\nAfter', answer('', (BLOCK, tree)))
        self.assertEqual(result.text, (
            'Before\n\n'
            '**1. Install** (Required)\n\nRun `make` and **wait**\n\n'
            '- one\n- two\n\n1. first\n2. second\n\n'
            '**2. Finish**\n\nDone.\n\nAfter'))
        self.assertEqual(result.pictures, [])

    def test_follow_up_questions_leave_nothing(self):
        tree = [[{'69': [[[text('Ask more?'), 'Ask more?']], text('Go on')]}]]
        result = gemini_blocks.insert(f'Answer\n\n{BLOCK}\n\nEnd', answer('', (BLOCK, tree)))
        self.assertEqual(result.text, 'Answer\n\nEnd')

    def test_a_web_image_is_taken_from_google_and_its_page_linked(self):
        tree = [[[None, None, [None, [[web_image('A red car', 'https://t0.gstatic.com/i?q=1')]]]],
                 {'70': [text('Was this image useful?')]}]]
        result = gemini_blocks.insert(BLOCK, answer('', (BLOCK, tree)))
        self.assertEqual(result.text,
                         '*Image: A red car* — [A page about it](<https://site.example/page>)')
        self.assertEqual(result.pictures, [gemini_blocks.Picture(
            'A red car', 'https://t0.gstatic.com/i?q=1', 'https://site.example/page',
            is_image=True)])

    def test_an_image_only_on_its_own_website_is_linked_not_fetched(self):
        for caption, line in (
                ('A red car', '*Image: A red car* — [A page about it](<https://site.example/page>)'),
                ('', '*Image: [A page about it](<https://site.example/page>)*')):
            with self.subTest(caption):
                tree = [[[None, None, [None, [[web_image(caption, 'https://site.example/t.png')]]]]]]
                result = gemini_blocks.insert(BLOCK, answer('', (BLOCK, tree)))
                self.assertEqual((result.text, result.pictures), (line, []))

    def test_places_become_map_links_and_cards(self):
        link, card = f'{HOST}/map_location_reference/1', f'{HOST}/map_location_reference/10'
        candidate = answer('', (card, [[{'76': [
            None, 'Gym', None, None, [None, [place('Gym', card)[5]]]]}]]))
        candidate[12][0]['81'] = [place('Gym', link)]
        result = gemini_blocks.insert(
            f'{HOST}/map_content/0\n{card}\n[Gym]({link}) is open.', candidate)
        self.assertEqual(result.text, (
            '*[map of the places below]*\n\n'
            '**[Gym](<https://maps.google.com/?cid=1>)** — Main Street 1, +00 1\n\n'
            '[Gym](https://maps.google.com/?cid=1) is open.'))

    def test_a_card_and_an_interactive_visual(self):
        card = [[{'60': [[[{'61': [3, [None, None, 'Knee'], [None, None, 'It was injured.']]}]]]}]]
        self.assertEqual(gemini_blocks.insert(BLOCK, answer('', (BLOCK, card))).text,
                         '**Knee**\n\nIt was injured.')
        visual = [[{'49': ['im_1', '600px']}]]
        self.assertEqual(gemini_blocks.insert(BLOCK, answer('', (BLOCK, visual))).text,
                         '*[interactive visual, not saved]*')

    def test_other_text_is_left_as_it_is(self):
        unknown = f'See {HOST}/something_new/1\n\n\n\nend '
        for candidate in (answer(''), [None, ['x']], None):
            self.assertEqual(gemini_blocks.insert(unknown, candidate).text.strip(), unknown.strip())
        plain = '  code\n\n\n\nmore\n'
        self.assertEqual(gemini_blocks.insert(plain, answer('')).text, plain)


    def test_styles_inside_one_another(self):
        for styles, expected in (
                (((0, 5, 1), (0, 5, 2)), '***hello*** you'),
                (((0, 9, 2), (0, 5, 3)), '**`hello` you**'),
                (((0, 5, 3), (0, 5, 2)), '**`hello`** you'),
                (((0, 7, 2), (6, 9, 1)), '**hello y**ou'),   # the ranges cross
                (((5, 9, 2),), 'hello **you**')):
            with self.subTest(styles):
                self.assertEqual(gemini_blocks._styled(text('hello you', *styles)), expected)

    def test_blocks_that_share_a_placeholder_are_all_kept(self):
        first, second = ([[None, text(value)]] for value in ('One', 'Two'))
        self.assertEqual(
            gemini_blocks.insert(BLOCK, answer('', (BLOCK, first), (BLOCK, second))).text,
            'One\n\nTwo')

    def test_an_unexpected_value_never_fails(self):
        steps = [[{'67': [[[text('Do', (0, 2, 2)), text('Now'), [[None, text('It')]]]]]},
                  [None, None, [None, [[web_image('A car', 'https://t0.gstatic.com/i')]]]],
                  {'76': [None, 'Gym', None, None, [None, [place('Gym', BLOCK)[5]]]]}]]
        candidate = answer('', (BLOCK, steps), at7=[[
            [[None, None, None, uploaded('a.png', 'https://lh3.googleusercontent.com/a')],
             [BLOCK]]]])
        candidate[12][0]['81'] = [place('Gym', f'{HOST}/map_location_reference/1')]
        odd = random.Random(7)

        def damage(value):
            if odd.random() < 0.04:
                return odd.choice([None, 600, 'im_1', [], {}, [None, 3, 'x', 600], True, 1.5])
            if isinstance(value, list):
                return [damage(item) for item in value]
            if isinstance(value, dict):
                return {key: damage(item) for key, item in value.items()}
            return value
        for _ in range(3000):
            broken = damage(copy.deepcopy(candidate))
            result = gemini_blocks.insert(f'Kept {BLOCK}\n{BLOCK}', broken)
            self.assertTrue(result.text.startswith('Kept'))
            gemini_blocks.uploaded(broken)


class TestFiles(unittest.TestCase):
    ADDRESS = 'https://lh3.googleusercontent.com/gg/synthetic'

    def fetched(self, turn: list, status: int = 200, body: bytes = PNG,
                kind: str = 'image/png', landed: str = '') -> tuple[Chat, list[str], list[str]]:
        asked: list[str] = []

        def fetch(_page, url, **_kwargs):
            asked.append(url)
            return SimpleNamespace(status=status, body=lambda: body, url=landed or url,
                                   headers={'content-type': kind})
        with patch.object(retry, 'fetch_binary', fetch):
            result, warned = chat(turn, page=object())
        return result, warned, asked

    def test_an_uploaded_image_is_saved_once_at_full_size(self):
        image = uploaded('chart.png', self.ADDRESS)
        older = uploaded('older.png', self.ADDRESS + '-older')
        prompt = ['', None, None, None, [[None, None, None, [image], [image, older]]]]
        result, warned, asked = self.fetched(turn_of(prompt, answer('An answer')))
        self.assertEqual(asked, [f'{self.ADDRESS}=s0'])
        self.assertEqual([(a.filename, a.kind, a.data) for a in result.turns[0].attachments],
                         [('chart.png', 'image', PNG)])
        self.assertEqual((result.turns[0].role, warned), ('user', []))

    def test_a_generated_image_replaces_its_placeholder(self):
        placeholder = f'{HOST}/image_generation_content/3'
        candidate = answer(f'{placeholder}\n\n', at7=[[
            [[None, None, None, uploaded('made.png', self.ADDRESS)], [placeholder]]]])
        result, _, asked = self.fetched(turn_of(['Draw it'], candidate))
        self.assertEqual(asked, [f'{self.ADDRESS}=s0'])
        self.assertEqual((result.turns[1].text, result.turns[1].attachments[0].filename),
                         ('', 'made.png'))

    def test_generated_images_are_kept_without_a_placeholder(self):
        def generated(name: str, placeholder: list | None) -> list:
            return [[None, None, None, uploaded(name, f'{self.ADDRESS}-{name}')], placeholder]
        shared = [f'{HOST}/image_generation_content/0']
        for value in ('', 'Here they are', shared[0]):
            with self.subTest(value):
                candidate = answer(value, at7=[[
                    generated('a.png', shared), generated('b.png', shared),
                    generated('c.png', None)]])
                result, _, _ = self.fetched(turn_of(['Draw'], candidate))
                self.assertEqual([a.filename for a in result.turns[1].attachments],
                                 ['a.png', 'b.png', 'c.png'])

    def test_a_web_image_is_named_after_its_caption(self):
        tree = [[[None, None, [None, [[web_image('Mr. T ' * 20, 'https://t0.gstatic.com/i')]]]]]]
        result, _, _ = self.fetched(turn_of(['Show it'], answer(BLOCK, (BLOCK, tree))))
        name = result.turns[1].attachments[0].filename
        self.assertTrue(name.endswith('.png') and len(name) <= 80, name)

    def test_an_image_keeps_its_name_when_another_is_gone(self):
        blocks = [(f'{BLOCK}{n}', [[[None, None, [None, [[web_image(
            'A goal', f'https://t0.gstatic.com/{n}')]]]]]]) for n in (1, 2)]
        turn = turn_of(['Show'], answer('\n'.join(url for url, _ in blocks), *blocks))
        self.assertEqual([a.filename for a in self.fetched(turn)[0].turns[1].attachments],
                         ['A goal.png', 'A goal 2.png'])

        def one_gone(_page, url, **_kwargs):
            return SimpleNamespace(status=404 if url.endswith('/1') else 200, url=url,
                                   body=lambda: PNG, headers={'content-type': 'image/png'})
        with patch.object(retry, 'fetch_binary', one_gone):
            result, _ = chat(turn, page=object())
        self.assertEqual([(a.filename, a.data) for a in result.turns[1].attachments],
                         [('A goal', None), ('A goal 2.png', PNG)])

    def test_names_that_differ_only_in_extension_stay_apart(self):
        def picture(name: str, *, web: bool = True) -> gemini_blocks.Picture:
            return gemini_blocks.Picture(name, self.ADDRESS, is_image=web)
        entries = [{'files': [picture('Photo'), picture('Photo.png'), picture('Chart')]},
                   {'files': [picture('chart.png', web=False)]}, {'role': 'model'}]
        self.assertEqual([[file.name for file in entry['files']]
                          for entry in googlegemini._with_file_names(entries)],
                         [['Photo', 'Photo 2', 'Chart 2'], ['chart.png'], []])

    def test_a_long_name_keeps_its_extension(self):
        sentence = 'Report v1. Final summary of the year'
        for name, saved in (('x' * 90 + '.pdf', 'x' * 76 + '.pdf'), (sentence, sentence)):
            with self.subTest(name):
                prompt = ['See', None, None, None,
                          [[None, None, None, [uploaded(name, self.ADDRESS)]]]]
                result, _, _ = self.fetched(turn_of(prompt, answer('Yes')), body=b'%PDF')
                self.assertEqual(result.turns[0].attachments[0].filename, saved)

    def test_a_sign_in_page_is_not_saved_as_an_uploaded_page(self):
        prompt = ['See', None, None, None, [[None, None, None, [
            uploaded('page.html', self.ADDRESS)]]]]
        result, warned, _ = self.fetched(turn_of(prompt, answer('Yes')), kind='text/html',
                                         landed='https://accounts.google.com/signin')
        self.assertIsNone(result.turns[0].attachments[0].data)
        self.assertEqual(warned, [
            'could not save file page.html (a web page came instead of the file)'])

    def test_a_missed_file_is_linked_and_reported(self):
        prompt = ['See it', None, None, None,
                  [[None, None, None, [uploaded('chart.png', self.ADDRESS)]]]]
        cases: list[tuple[dict[str, Any], str]] = [
            ({'status': 503}, 'HTTP 503'), ({'body': b''}, 'empty'),
            ({'kind': 'text/html; charset=utf-8'}, 'a web page came instead of the file')]
        for answered, why in cases:
            with self.subTest(why):
                result, warned, _ = self.fetched(turn_of(prompt, answer('Yes')), **answered)
                file = result.turns[0].attachments[0]
                self.assertEqual((file.data, file.source_url), (None, CHAT_URL))
                self.assertEqual(warned, [f'could not save file chart.png ({why})'])

    def test_a_picture_google_no_longer_has_is_not_tried_again(self):
        tree = [[[None, None, [None, [[web_image('A goal', 'https://t0.gstatic.com/i')]]]]]]
        with patch.object(engine, 'missed') as missed:
            result, warned, _ = self.fetched(turn_of(['Show'], answer(BLOCK, (BLOCK, tree))),
                                             status=404)
        missed.assert_not_called()
        self.assertEqual(warned, [
            'Google no longer has A goal (HTTP 404), so the chat was saved without it'])
        file = result.turns[1].attachments[0]
        self.assertEqual((file.kind, file.source_url), ('image', 'https://site.example/page'))

    def test_only_google_is_asked(self):
        for address, why in (('https://googleusercontent.com.example.net/x', 'unknown address'),
                             ('http://lh3.googleusercontent.com/x', 'unknown address'),
                             (None, 'Gemini gave no address for it')):
            with self.subTest(address):
                prompt = ['See', None, None, None, [[None, None, None, [
                    at(16, at2='notes.pdf', at3=address)]]]]
                _, warned, asked = self.fetched(turn_of(prompt, answer('Yes')))
                self.assertEqual(asked, [])
                self.assertEqual(warned, [f'could not save file notes.pdf ({why})'])

    def test_is_google_file_allows_gg_generated_images_and_rejects_traversal_and_lookalikes(self):
        allowed = (
            'https://lh3.googleusercontent.com/abc',
            'https://t0.gstatic.com/images?q=1',
            'https://contribution.usercontent.google.com/download?id=1',
            'https://lh3.google.com/gg/abc123',
        )
        rejected = (
            'http://lh3.google.com/gg/abc123',
            'https://lh3.google.com/rd-gg/abc123',
            'https://lh3.google.com/a/abc123',
            'https://lh3.google.com/u/0/abc123',
            'https://lh3.google.com.evil.com/gg/abc123',
            'https://user@lh3.google.com/gg/abc123',
            'https://lh3.google.com/gg/../a/abc123',
            'https://lh3.google.com/gg/%2e%2e/a/abc123',
            'https://lh3.googleusercontent.com/x/../y',
            'https://googleusercontent.com.example.net/x',
        )
        for url in allowed:
            with self.subTest(allowed=url):
                self.assertTrue(gemini_blocks.is_google_file(url))
        for url in rejected:
            with self.subTest(rejected=url):
                self.assertFalse(gemini_blocks.is_google_file(url))

    def test_gg_generated_image_is_not_rewritten_with_size_suffix(self):
        gg_url = 'https://lh3.google.com/gg/abc123'
        candidate = answer('', at7=[[[[None, None, None, at(4, at2='gen.png', at3=gg_url)], ['p1']]]])
        result = gemini_blocks.insert('p1', candidate)
        self.assertEqual(result.pictures, [gemini_blocks.Picture('gen.png', gg_url)])

    def test_from_url_handles_multi_account_query_and_fragment(self):
        provider = googlegemini.SPEC
        for url in (
            'https://gemini.google.com/app/abc123',
            'https://gemini.google.com/u/1/app/abc123/',
            'https://gemini.google.com/u/0/app/abc123?hl=en#top',
        ):
            with self.subTest(url=url):
                self.assertEqual(provider.from_url(None, url).id, 'abc123')


if __name__ == '__main__':
    unittest.main()
