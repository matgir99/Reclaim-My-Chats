"""Offline parser/writer tests — no browser required.

Run: python3.14 -m unittest discover tests   (or ./run_tests.sh)
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reclaim.core.batchexecute import (build_f_req, decode_response,
                                       error_message, parse_frames)
from reclaim.core.model import Attachment, Chat, Turn
from reclaim.core.writer import img_ext, slugify, write_chat
from reclaim.providers.claude import active_lineage, parse_chat
from reclaim.providers.googleaistudio import entries_to_chat, parse_rpc
from reclaim.providers.googlegemini import (extract_tokens, parse_list,
                                            parse_read, read_to_chat)
from reclaim.providers.aistudio_files import parse_prompt_file
from reclaim.providers.chatgpt_import import parse_conversation
from reclaim.providers.deepseek import record_to_chat
from reclaim.providers.kept_vault import parse_vault_file
from reclaim.exporters.haevn_md import chat_to_haevn_md, export_zip

FIX = Path(__file__).resolve().parent / 'fixtures'


class TestAistudioParse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parsed = parse_rpc(json.loads((FIX / 'aistudio_sample.json').read_text()))

    def test_title(self):
        self.assertEqual(self.parsed['title'], 'Synthetic AI Studio Chat')

    def test_entries_and_roles(self):
        roles = [e['role'] for e in self.parsed['entries']]
        self.assertEqual(roles, ['user', 'model', 'model', 'model', 'model', 'user'])

    def test_thought_flag_structural(self):
        thoughts = [e['thought'] for e in self.parsed['entries']]
        self.assertEqual(thoughts, [False, True, False, False, False, False])

    def test_image_decoded(self):
        imgs = [e for e in self.parsed['entries'] if e['images']]
        self.assertEqual(len(imgs), 1)
        self.assertTrue(imgs[0]['images'][0].startswith(b'\x89PNG'))

    def test_attachment_ids(self):
        atts = [e for e in self.parsed['entries'] if e['attachments']]
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0]['attachments'][0], '1AbCdEfGhIjKlMnOpQrStUvWxYz12345')

    def test_empty_groups_skipped(self):
        # group 1 has a single empty user turn -> must not appear
        self.assertEqual(len(self.parsed['entries']), 6)

    def test_entries_to_chat_without_drive(self):
        chat = entries_to_chat(self.parsed, 'chat-id-1', 'https://x')
        self.assertEqual(chat.id, 'chat-id-1')
        self.assertTrue(chat.had_thoughts)
        self.assertEqual(len(chat.visible_turns()), 5)
        att = chat.turns[-1].attachments[0]
        self.assertIsNone(att.data)  # no drive client -> link only
        self.assertIn('drive.google.com', att.source_url)


class TestAistudioPromptFile(unittest.TestCase):
    chat: ClassVar[Chat]

    @classmethod
    def setUpClass(cls):
        chat = parse_prompt_file(
            json.loads((FIX / 'aistudio_prompt_file.json').read_text()),
            chat_id='synthetic-drive-id', title='Prompt File Chat')
        assert chat is not None
        cls.chat = chat

    def test_parsed(self):
        self.assertIsNotNone(self.chat)
        self.assertEqual(self.chat.title, 'Prompt File Chat')

    def test_thoughts_from_is_thought(self):
        self.assertTrue(self.chat.had_thoughts)
        vis = self.chat.visible_turns()
        self.assertEqual(len(vis), 3)  # thought chunk excluded

    def test_image_from_inline_data(self):
        imgs = [t for t in self.chat.turns if t.images]
        self.assertEqual(len(imgs), 1)
        self.assertTrue(imgs[0].images[0].startswith(b'\x89PNG'))

    def test_attachment_from_file_data(self):
        atts = self.chat.turns[0].attachments
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0].filename, 'notes.pdf')
        self.assertIn('drive.google.com', atts[0].source_url)

    def test_non_prompt_json_rejected(self):
        self.assertIsNone(parse_prompt_file({'hello': 'world'}))


class TestDeepseekRecord(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chat = record_to_chat(json.loads((FIX / 'deepseek_sample.json').read_text()))

    def test_title_and_url(self):
        self.assertEqual(self.chat.title, 'Synthetic DeepSeek Chat')
        self.assertIn('synthetic-chat-id-0001', self.chat.source_url)

    def test_think_excluded(self):
        self.assertEqual(len(self.chat.turns), 2)
        self.assertNotIn('citation', self.chat.turns[0].text)

    def test_latex_preserved(self):
        self.assertIn('$P(A|B) = \\frac{P(B|A)P(A)}{P(B)}$', self.chat.turns[1].text)

    def test_citation_mapped(self):
        self.assertIn('[-1](https://example.com/bayes)', self.chat.turns[1].text)
        self.assertNotIn('[citation:1]', self.chat.turns[1].text)

    def test_file_fragments_become_attachments(self):
        atts = self.chat.turns[0].attachments
        self.assertEqual(len(atts), 2)
        self.assertEqual(atts[0].filename, 'bayes_notes.pdf')
        self.assertEqual(atts[0].kind, 'document')
        self.assertEqual(atts[1].filename, 'chart.png')
        self.assertEqual(atts[1].kind, 'image')
        self.assertTrue(atts[0].source_url.startswith(
            'https://chat.deepseek.com/file?file_id='))
        self.assertIsNone(atts[0].data)  # downloaded later by materialize_attachments


class TestKeptVault(unittest.TestCase):
    chat: ClassVar[Chat]

    @classmethod
    def setUpClass(cls):
        chat = parse_vault_file(FIX / 'kept_vault' / 'kimi' /
                                '2026-01-01_synthetic-kimi-chat.md')
        assert chat is not None
        cls.chat = chat

    def test_frontmatter(self):
        self.assertIsNotNone(self.chat)
        self.assertEqual(self.chat.id, 'kimi-synthetic-0001')
        self.assertEqual(self.chat.title, 'Synthetic Kimi Chat')
        self.assertEqual(self.chat.provider, 'kept/kimi')

    def test_roles_and_thinking_stripped(self):
        self.assertEqual([t.role for t in self.chat.turns], ['user', 'model'])
        body = self.chat.turns[1].text
        self.assertNotIn('kept:thinking', body)
        self.assertNotIn('kept:tools', body)
        self.assertNotIn('The user asks about', body)
        self.assertNotIn('search(q=', body)

    def test_latex_and_datauri_image(self):
        model_turn = self.chat.turns[1]
        self.assertIn('$e \\approx 2.71828$', model_turn.text)
        self.assertEqual(len(model_turn.images), 1)
        self.assertTrue(model_turn.images[0].startswith(b'\x89PNG'))
        self.assertNotIn('data:image', model_turn.text)  # link stripped; writer re-adds

    def test_garbage_rejected(self):
        tmp = FIX / '_garbage.md'
        tmp.write_text('no frontmatter, no messages')
        try:
            self.assertIsNone(parse_vault_file(tmp))
        finally:
            tmp.unlink()


class TestChatGPTImport(unittest.TestCase):
    chat: ClassVar[Chat]

    @classmethod
    def setUpClass(cls):
        conv = json.loads((FIX / 'chatgpt_export_sample.json').read_text())[0]
        chat = parse_conversation(conv)
        assert chat is not None
        cls.chat = chat

    def test_parsed(self):
        self.assertIsNotNone(self.chat)
        self.assertEqual(self.chat.title, 'Synthetic ChatGPT Chat')
        self.assertIn('conv-synthetic-0001', self.chat.source_url)

    def test_current_branch_linearized(self):
        texts = [t.text for t in self.chat.turns]
        self.assertIn('current branch reply', texts[-1])
        self.assertNotIn('old branch reply (not current)', ' '.join(texts))

    def test_hidden_system_and_thoughts_skipped(self):
        all_text = ' '.join(t.text for t in self.chat.turns)
        self.assertNotIn('system prompt', all_text)
        self.assertNotIn('planning how to draw a cat', all_text)

    def test_asset_pointer_becomes_note(self):
        model_turns = [t for t in self.chat.turns if t.role == 'model']
        self.assertEqual(len(model_turns), 1)
        self.assertIn('[image: not included in official export]',
                      model_turns[0].text)
        self.assertIn('$e \\approx 2.71828$', model_turns[0].text)


class TestWriter(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_full_write(self):
        chat = Chat(id='x1', title='Test: Chat/Name?', source_url='https://x',
                    turns=[
                        Turn('user', 'hello'),
                        Turn('model', 'thinking...', thought=True),
                        Turn('model', 'answer part 1', images=[b'\x89PNGfake']),
                        Turn('model', 'answer part 2'),
                        Turn('user', 'with files', attachments=[
                            Attachment('report.pdf', data=b'%PDF-fake'),
                            Attachment('report.pdf', data=b'%PDF-fake2'),  # name collision
                            Attachment('lost.txt', data=None,
                                       source_url='https://drive.example/f'),
                        ]),
                    ], provider='test')
        stats = write_chat(chat, self.tmp)
        slug = slugify(chat.title)
        md = (self.tmp / slug / f'{slug}.md').read_text()

        self.assertEqual(slug, 'Test ChatName')
        self.assertNotIn('thinking...', md)                 # thought filtered
        self.assertEqual(md.count('## Assistant'), 1)       # merged model sections
        self.assertIn('![image_1.png](image_1.png)', md)
        self.assertIn('[report.pdf](report.pdf)', md)
        self.assertIn('[report_1.pdf](report_1.pdf)', md)   # dedup
        self.assertIn('**Attachment (not downloaded):** [lost.txt]', md)
        self.assertIn('Model reasoning (thinking) turns were omitted', md)
        self.assertTrue((self.tmp / slug / 'report.pdf').exists())
        self.assertTrue((self.tmp / slug / 'report_1.pdf').exists())
        self.assertTrue((self.tmp / slug / 'image_1.png').exists())
        self.assertEqual(stats['images'], 1)
        self.assertEqual(stats['docs'], 2)
        self.assertEqual(stats['links'], 1)

    def test_local_media_link_targets(self):
        chat = Chat(id='links', title='Files', source_url='https://example.org',
                    turns=[Turn('user', 'Files', attachments=[
                        Attachment('my report.pdf', data=b'pdf'),
                        Attachment('my report.pdf', data=b'copy'),
                        Attachment('a picture.png', kind='image', data=b'png'),
                        Attachment('remote.txt', data=None,
                                   source_url='https://example.org/a%20b#c'),
                    ])], provider='test')
        write_chat(chat, self.tmp)
        folder = self.tmp / 'Files'
        md = (folder / 'Files.md').read_text(encoding='utf-8')
        self.assertIn('[my report.pdf](my%20report.pdf)', md)
        self.assertIn('[my report_1.pdf](my%20report_1.pdf)', md)
        self.assertIn('![a picture.png](a%20picture.png)', md)
        self.assertIn('[remote.txt](https://example.org/a%20b#c)', md)
        self.assertEqual((folder / 'my report_1.pdf').read_bytes(), b'copy')
        payload = json.loads((folder / 'chat.json').read_text(encoding='utf-8'))
        self.assertEqual(payload['turns'][0]['attachments'][0]['filename'], 'my report.pdf')

    def test_img_ext(self):
        self.assertEqual(img_ext(b'\x89PNG\r\n'), '.png')
        self.assertEqual(img_ext(b'\xff\xd8\xff\xe0'), '.jpg')
        self.assertEqual(img_ext(b'GIF89a'), '.gif')
        self.assertEqual(img_ext(b'RIFF\x00\x00\x00\x00WEBP'), '.webp')
        self.assertEqual(img_ext(b'RIFF\x00\x00\x00\x00WAVEfmt '), '.bin')
        self.assertEqual(img_ext(b'???'), '.bin')
        from reclaim.core.writer import sanitize_filename
        self.assertEqual(sanitize_filename('CON .txt'), '_CON .txt')

    def test_error_and_thought_notes(self):
        chat = Chat(id='x2', title='Notes', source_url='https://x',
                    turns=[Turn('user', 'q'),
                           Turn('model', 'thoughts', thought=True,
                                error='An internal error has occurred.')],
                    provider='test')
        write_chat(chat, self.tmp)
        md = (self.tmp / 'Notes' / 'Notes.md').read_text()
        self.assertIn('API-side error', md)
        self.assertIn('thinking', md)

    def test_chat_json_dump(self):
        chat = Chat(id='x3', title='Json Dump', source_url='https://x',
                    turns=[Turn('user', 'hi'),
                           Turn('model', 'yo', images=[b'\x89PNGfake'],
                                attachments=[Attachment('a.pdf', data=b'%PDF'),
                                             Attachment('b.txt', data=None,
                                                        source_url='https://u')]),
                           Turn('model', 'think', thought=True)],
                    provider='test')
        write_chat(chat, self.tmp)
        payload = json.loads((self.tmp / 'Json Dump' / 'chat.json').read_text())
        self.assertEqual(payload['id'], 'x3')
        self.assertEqual(payload['provider'], 'test')
        self.assertTrue(payload['had_thoughts'])
        self.assertEqual(len(payload['turns']), 2)  # thoughts excluded
        self.assertEqual(payload['turns'][1]['images'], ['image_1.png'])
        atts = payload['turns'][1]['attachments']
        self.assertEqual(atts[0], {'filename': 'a.pdf', 'kind': 'document',
                                   'saved': True})
        self.assertFalse(atts[1]['saved'])
        self.assertEqual(atts[1]['source_url'], 'https://u')


if __name__ == '__main__':
    unittest.main()


class TestHaevnExport(unittest.TestCase):
    def test_haevn_md_shape(self):
        payload = {
            'id': 'abc', 'title': 'T "Quoted"', 'provider': 'aistudio',
            'turns': [
                {'role': 'user', 'text': 'question', 'images': [], 'attachments': []},
                {'role': 'model', 'text': 'answer', 'images': ['image_1.png'],
                 'attachments': [{'filename': 'doc.pdf', 'kind': 'document',
                                  'saved': True},
                                 {'filename': 'lost.txt', 'kind': 'document',
                                  'saved': False, 'source_url': 'https://u',
                                  'description': 'lost.txt'}]},
            ],
        }
        md = chat_to_haevn_md(payload)
        self.assertIn('title: "T \\"Quoted\\""', md)
        self.assertIn('source: "AI Studio"', md)
        self.assertIn('conversation_id: "abc"', md)
        self.assertIn('<!-- HAEVN: role="user" -->', md)
        self.assertIn('<!-- HAEVN: role="assistant" -->', md)
        self.assertIn('![image_1.png](image_1.png)', md)
        self.assertIn('**Attachment:** [doc.pdf](doc.pdf)', md)
        self.assertIn('**Attachment (not downloaded):** [lost.txt](https://u)', md)
        self.assertIn('source: "Gemini"', chat_to_haevn_md({'id': 'g1', 'title': 'G', 'provider': 'googlegemini', 'turns': []}))
        self.assertIn('source: "Claude"', chat_to_haevn_md({'id': 'c1', 'title': 'C', 'provider': 'claude', 'turns': []}))
        self.assertIn('source: "Kimi"', chat_to_haevn_md({'id': 'k1', 'title': 'K', 'provider': 'kimi', 'turns': []}))

    def test_haevn_local_media_targets(self):
        md = chat_to_haevn_md({'turns': [{
            'images': ['photo (1).png'],
            'attachments': [
                {'filename': 'notes#2.pdf', 'saved': True},
                {'filename': '50%25.png', 'kind': 'image', 'saved': True},
                {'filename': 'remote.txt', 'source_url': 'https://example.org/a%20b#c'},
            ],
        }]})
        self.assertIn('![photo (1).png](photo%20%281%29.png)', md)
        self.assertIn('[notes#2.pdf](notes%232.pdf)', md)
        self.assertIn('![50%25.png](50%2525.png)', md)
        self.assertIn('[remote.txt](https://example.org/a%20b#c)', md)

    def test_zip_links_resolve_relative_to_the_markdown(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chat = Chat(id='zip', title='My Chat', source_url='https://example.org',
                        turns=[Turn('user', 'Files', attachments=[
                            Attachment('my report.pdf', data=b'pdf'),
                        ])], provider='chatgpt')
            write_chat(chat, root / 'ChatGPT' / 'Project')
            out = root / 'export.zip'
            export_zip(root, out)
            with zipfile.ZipFile(out) as z:
                md = z.read('ChatGPT/Project/My Chat.md').decode()
                self.assertIn('[my report.pdf](My%20Chat/my%20report.pdf)', md)
                self.assertEqual(z.read('ChatGPT/Project/My Chat/my report.pdf'), b'pdf')

    def test_export_zip_from_written_chats(self):
        import tempfile
        root = Path(tempfile.mkdtemp())
        try:
            chat = Chat(id='z1', title='Zed', source_url='https://x',
                        turns=[Turn('user', 'q'),
                               Turn('model', 'a', images=[b'\x89PNGfake'])],
                        provider='aistudio')
            write_chat(chat, root / 'Google AI Studio')
            out = root / 'export.zip'
            stats = export_zip(root, out)
            self.assertEqual(stats['chats'], 1)
            self.assertEqual(stats['media'], 1)
            import zipfile
            names = zipfile.ZipFile(out).namelist()
            self.assertIn('Google AI Studio/Zed.md', names)
            self.assertIn('Google AI Studio/Zed/image_1.png', names)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class TestKimiProvider(unittest.TestCase):
    chat: ClassVar[Chat]

    @classmethod
    def setUpClass(cls):
        import reclaim.providers.kimi as kimi
        data = json.loads((FIX / 'kimi_messages_sample.json').read_text())
        msgs = list(reversed(data['messages']))  # provider reverses newest-first
        cls.chat, _ = kimi.parse_chat({'id': 'k1', 'name': 'Kimi Test'}, msgs)

    def test_chronological_order(self):
        self.assertEqual(self.chat.turns[0].role, 'user')
        self.assertIn('What is e?', self.chat.turns[0].text)

    def test_blocks_and_think_flag(self):
        mixed_turns = [t for t in self.chat.visible_turns() if t.had_thoughts]
        self.assertEqual(len(mixed_turns), 1)
        self.assertIn('Here is the answer:', mixed_turns[0].text)
        self.assertTrue(self.chat.had_thoughts)

    def test_text_content(self):
        vis = self.chat.visible_turns()
        self.assertIn('$e \\approx 2.718$', vis[-1].text)


class TestChatGPTProvider(unittest.TestCase):
    def test_failed_project_listing_cannot_report_a_complete_archive(self):
        from reclaim.providers import chatgpt as cg
        with (patch.object(cg, 'list_projects', return_value=[{'id': 'p', 'name': 'Example'}]),
              patch.object(cg, 'list_project_conversations', side_effect=RuntimeError('HTTP 503')),
              patch.object(cg, 'list_conversations') as main_list):
            with self.assertRaisesRegex(RuntimeError, 'database may be incomplete'):
                cg.list_all_conversations(None, 'synthetic-token')
            main_list.assert_not_called()


    def test_list_projects_pagination(self):
        import reclaim.providers.chatgpt as cg
        pages = [
            {'items': [{'gizmo': {'gizmo': {'id': 'g-p-aaa',
                                            'display': {'name': 'Alpha'}}}}],
             'cursor': 2},
            {'items': [{'gizmo': {'gizmo': {'id': 'g-p-bbb',
                                            'display': {'name': 'Beta'}}}}],
             'cursor': None},
        ]
        calls = iter(pages)
        orig = cg._get
        cg._get = lambda page, token, url: next(calls)
        try:
            projs = cg.list_projects(None, 'tok')
        finally:
            cg._get = orig
        self.assertEqual(projs, [{'id': 'g-p-aaa', 'name': 'Alpha'},
                                 {'id': 'g-p-bbb', 'name': 'Beta'}])

    def test_list_all_conversations_dedup_and_project_tag(self):
        import reclaim.providers.chatgpt as cg
        orig = cg.list_conversations, cg.list_projects,             cg.list_project_conversations
        cg.list_conversations = lambda page, tok: [
            {'id': 'c1', 'title': 'Main'},   # dup of project -> skipped
            {'id': 'c3', 'title': 'Unfiled'}]
        cg.list_projects = lambda page, tok: [{'id': 'g-p-x', 'name': 'Proj'}]
        cg.list_project_conversations = lambda page, tok, gid: [
            {'id': 'c1', 'title': 'Main'},  # also in main -> project tag wins
            {'id': 'c2', 'title': 'InProject'}]
        try:
            items = cg.list_all_conversations(None, 'tok')
        finally:
            (cg.list_conversations, cg.list_projects,
             cg.list_project_conversations) = orig
        # projects are processed FIRST: c1 (also in main) keeps project tag
        self.assertEqual([c['id'] for c in items], ['c1', 'c2', 'c3'])
        self.assertEqual(items[0]['_project'], 'Proj')
        self.assertEqual(items[1]['_project'], 'Proj')
        self.assertIsNone(items[2]['_project'])

    def test_node_asset_collection(self):
        import reclaim.providers.chatgpt as cg
        data = json.loads((FIX / 'chatgpt_api_sample.json').read_text())
        nodes = cg._linearize(data['mapping'], data['current_node'])
        self.assertEqual(len(nodes), 2)
        turn, assets = cg._node_to_turn(nodes[1])
        assert turn is not None
        self.assertEqual(assets, ['file-XYZ123'])
        self.assertIn('Here it is:', turn.text)
        self.assertIn('As you can see...', turn.text)

    def test_asset_regex_variants(self):
        import reclaim.providers.chatgpt as cg
        m1 = cg._ASSET_RE.search('file-service://file-ABC123')
        assert m1 is not None
        self.assertEqual(m1.group(1), 'file-ABC123')
        m2 = cg._ASSET_RE.search('sediment://file_ABC123')
        assert m2 is not None
        self.assertEqual(m2.group(1), 'file_ABC123')


class TestBatchexecute(unittest.TestCase):
    def test_build_f_req_payload_is_stringified(self):
        req = build_f_req('MaZiqc', [200])
        # [[["MaZiqc","[200]",null,"generic"]]] — payload is a JSON STRING
        outer = json.loads(req)
        self.assertEqual(outer[0][0][0], 'MaZiqc')
        self.assertEqual(outer[0][0][1], '[200]')
        self.assertEqual(outer[0][0][3], 'generic')

    def test_parse_frames(self):
        # payloads must not START with digits (they would merge with the
        # length prefix); JSON payloads always start with a quote/bracket
        payloads = ['"12"', '["x"]', '"ok"']
        text = ''.join(f'{len(x)}{x}' for x in payloads)
        self.assertEqual(parse_frames(text), payloads)

    def test_parse_frames_utf16_units(self):
        # frame length is in UTF-16 units: a non-BMP char counts 2.
        # (non-emoji test char: Deseret capital LONG I, U+10400)
        smb = '\U00010400'
        frame = smb + 'ok'                # 2 + 1 + 1 = 4 units
        self.assertEqual(parse_frames(f'4{frame}'), [frame])
        frame2 = 'a' + smb + 'b'          # 1 + 2 + 1 = 4 units
        self.assertEqual(parse_frames(f'4{frame2}'), [frame2])

    def test_parse_frames_newline_delimited(self):
        # real wire format: {length}\n{content} per frame
        text = ")]}'\n\n3\n\"a\"\n4\n\"bc\"\n15\n[[[1, 2], [3]]]"
        self.assertEqual(parse_frames(text), ['"a"', '"bc"', '[[[1, 2], [3]]]'])

    def test_parse_frames_nonbmp_before_later_frame(self):
        # a non-BMP char in an early frame must not desync later frames
        smb = '\U00010400'
        a = smb + 'x'                     # 3 units
        b = '["y"]'                       # 5 units
        self.assertEqual(parse_frames(f'3\n{a}\n5\n{b}'), [a, b])

    def test_parse_frames_tolerates_prefix_and_truncation(self):
        frames = parse_frames(')]}\'\n 4"ab"5cd')
        self.assertEqual(frames, ['"ab"'])  # truncated final frame dropped
        self.assertEqual(parse_frames(''), [])

    def test_decode_response_reads_legacy_bare_third_frame(self):
        # Legacy synthetic captures put a bare result in frame [2]. Current
        # wrb.fr records are covered by the provider compatibility tests.
        text = ")]}'\n3\"a\"4\"bc\"15[[[1, 2], [3]]]"
        self.assertEqual(decode_response(text), [[[1, 2], [3]]])

    def test_error_message(self):
        self.assertIsNone(error_message([[1, 2]]))
        m1 = error_message([1013, 'x'])
        assert m1 is not None
        self.assertIn('1013', m1)
        m2 = error_message([1037, 'x'])
        assert m2 is not None
        self.assertIn('quota', m2)
        m3 = error_message([1060, 'x'])
        assert m3 is not None
        self.assertIn('1060', m3)


class TestClaudeParse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((FIX / 'claude_sample.json').read_text())

    def chat(self):
        return parse_chat(self.data, 'conv-claude-0001',
                          'https://claude.ai/chat/conv-claude-0001')

    def test_active_lineage_filters_branches(self):
        msgs = self.data['chat_messages']
        lineage = active_lineage(msgs, self.data['current_leaf_message_uuid'])
        self.assertEqual([m['uuid'] for m in lineage], ['m1', 'm2', 'm4', 'm5'])
        # fallback: missing leaf -> full array (never render nothing)
        self.assertEqual(len(active_lineage(msgs, None)), 5)

    def test_parse_chat_shape(self):
        chat = self.chat()
        self.assertEqual(chat.title, 'Synthetic Claude Chat')
        self.assertEqual([t.role for t in chat.turns],
                         ['user', 'model', 'model', 'user'])
        texts = [t.text for t in chat.turns]
        self.assertEqual(texts[0], 'Hello Claude')
        self.assertEqual(texts[1], 'Hi! How can I help?')
        self.assertNotIn('old branch reply', ' '.join(texts))  # branch excluded
        self.assertEqual(texts[2], 'Current answer')
        self.assertEqual(texts[3], 'Uploaded doc question')

    def test_thinking_removed_without_hiding_answer(self):
        chat = self.chat()
        model_turns = [t for t in chat.turns if t.role == 'model']
        self.assertEqual(len(model_turns), 2)
        self.assertFalse(model_turns[0].thought)
        self.assertFalse(model_turns[1].thought)
        self.assertTrue(model_turns[1].had_thoughts)
        self.assertNotIn('hidden reasoning trace', model_turns[1].text)
        self.assertTrue(chat.had_thoughts)

    def test_tool_blocks_skipped(self):
        chat = self.chat()
        texts = ' '.join(t.text for t in chat.turns)
        self.assertNotIn('web_search', texts)

    def test_attachments_and_files(self):
        last = self.chat().turns[-1]
        docs = [a for a in last.attachments if a.kind == 'document']
        imgs = [a for a in last.attachments if a.kind == 'image']
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0].filename, 'notes.pdf')
        self.assertEqual(docs[0].data, b'PDF TEXT')  # extracted content saved
        self.assertEqual(len(imgs), 1)
        self.assertEqual(imgs[0].filename, 'chart.png')
        self.assertIsNone(imgs[0].data)  # fetched page-side later
        self.assertEqual(imgs[0].source_url,
                         'https://cdn.claude.ai/preview/img1.png')

    def test_source_url_and_provider(self):
        chat = self.chat()
        self.assertEqual(chat.provider, 'claude')
        self.assertIn('conv-claude-0001', chat.source_url)


class TestGeminiParse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.list_data = json.loads((FIX / 'gemini_list_sample.json').read_text())
        cls.read_data = json.loads((FIX / 'gemini_read_sample.json').read_text())

    def test_parse_list_rows(self):
        chats = parse_list(self.list_data)
        self.assertEqual([c['id'] for c in chats], ['c-1', 'c-2'])
        self.assertEqual(chats[0]['title'], 'Gemini chat one')
        self.assertEqual(chats[0]['updated_at'], 1784827950)  # epoch seconds
        self.assertEqual(chats[1]['updated_at'], 1784827900)

    def test_parse_list_empty_or_unknown(self):
        self.assertEqual(parse_list([]), [])
        self.assertEqual(parse_list([[None, 'nope']]), [])

    def test_parse_read_turns(self):
        turns = parse_read(self.read_data)
        self.assertEqual([t['role'] for t in turns],
                         ['user', 'model', 'user', 'model'])
        self.assertEqual(turns[0]['text'], 'What is e?')
        self.assertEqual(turns[1]['text'], 'e \u2248 2.71828')
        self.assertFalse(turns[1]['thought'])
        self.assertTrue(turns[1]['had_thoughts'])  # turn[37] describes removed reasoning
        self.assertFalse(turns[3]['thought'])

    def test_read_to_chat(self):
        chat = read_to_chat(parse_read(self.read_data), 'c-1',
                            'https://gemini.google.com/app/c-1', 'Gemini chat one')
        self.assertEqual(chat.title, 'Gemini chat one')
        self.assertEqual(chat.provider, 'googlegemini')
        self.assertEqual(len(chat.turns), 4)
        self.assertTrue(chat.had_thoughts)

    def test_extract_tokens(self):
        html = ('<script>var x = {"SNlM0e":"at123","cfb2h":"bl456",'
                '"FdrFJe":"sid789"}</script>')
        tokens = extract_tokens(html)
        self.assertEqual(tokens, {'SNlM0e': 'at123', 'cfb2h': 'bl456',
                                  'FdrFJe': 'sid789'})
        self.assertEqual(extract_tokens('<html></html>'), {})
