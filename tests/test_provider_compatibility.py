"""Synthetic regressions for provider formats reviewed in October 2026.

No live accounts, credentials, chats, or external network calls are used.
Source formats and remaining limits are recorded in docs/UPSTREAM_REVIEW.md.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from reclaim.core import browser, engine, render
from reclaim.core.batchexecute import decode_response
from reclaim.core.events import ProgressEvent, routed
from reclaim.core.writer import write_chat
from reclaim.providers import chatgpt, chatgpt_import, claude, deepseek, googlegemini, kimi

FIXTURES = Path(__file__).parent / 'fixtures'


def rpc_response(rpcid: str, payload: list) -> str:
    # Real envelope: telemetry and an RPC record can share the same frame.
    frame = json.dumps([['di', 1], ['wrb.fr', rpcid, json.dumps(payload), None]])
    return ")]}'\n\n" + str(len(frame.encode('utf-16-le')) // 2) + '\n' + frame


def message(text: str, **metadata) -> dict:
    return {'message': {'author': {'role': 'assistant'},
                        'content': {'content_type': 'text', 'parts': [text]},
                        'metadata': metadata}}


class TestVisibleAnswers(unittest.TestCase):
    def test_saved_answers_survive_mixed_reasoning_messages(self):
        claude_data = json.loads((FIXTURES / 'claude_sample.json').read_text(encoding='utf-8'))
        kimi_data = json.loads((FIXTURES / 'kimi_messages_sample.json').read_text(encoding='utf-8'))
        gemini_data = json.loads((FIXTURES / 'gemini_read_sample.json').read_text(encoding='utf-8'))
        kimi_chat, _ = kimi.parse_chat({'id': 'synthetic-kimi'}, list(reversed(kimi_data['messages'])))
        chats = [
            (claude.parse_chat(claude_data, 'synthetic-claude', 'https://example.com'),
             'Current answer', 'hidden reasoning trace'),
            (kimi_chat, 'Here is the answer:', 'reasoning about e...'),
            (googlegemini.read_to_chat(googlegemini.parse_read(gemini_data),
                                      'synthetic-gemini', 'https://example.com'),
             'e ≈ 2.71828', ''),
        ]
        with tempfile.TemporaryDirectory() as directory:
            for chat, answer, hidden in chats:
                with self.subTest(provider=chat.provider):
                    saved = write_chat(chat, Path(directory) / chat.provider)
                    markdown = Path(saved['md']).read_text(encoding='utf-8')
                    canonical = json.loads((Path(saved['dir']) / 'chat.json').read_text(encoding='utf-8'))
                    visible = '\n'.join(turn['text'] for turn in canonical['turns'])
                    self.assertIn(answer, markdown)
                    self.assertIn(answer, visible)
                    self.assertTrue(canonical['had_thoughts'])
                    if hidden:
                        self.assertNotIn(hidden, markdown)
                        self.assertNotIn(hidden, visible)

    def test_reasoning_only_messages_keep_omission_metadata(self):
        data = {'chat_messages': [{'sender': 'assistant', 'content': [
            {'type': 'thinking', 'thinking': 'synthetic hidden reasoning'}]}]}
        chat = claude.parse_chat(data, 'synthetic', 'https://example.com')
        self.assertTrue(chat.had_thoughts)
        self.assertEqual(chat.visible_turns(), [])


class TestGoogleTransport(unittest.TestCase):
    def test_rpc_record_can_be_in_the_first_and_only_frame(self):
        payload = [None, None, [['c_synthetic', 'A title']]]
        self.assertEqual(decode_response(rpc_response('MaZiqc', payload), 'MaZiqc'), payload)

    def test_selects_requested_rpc_among_other_results_and_telemetry(self):
        records = [['wrb.fr', 'other', json.dumps(['wrong'])],
                   ['wrb.fr', 'MaZiqc', json.dumps(['correct'])]]
        self.assertEqual(decode_response(")]}'\n" + json.dumps(records), 'MaZiqc'), ['correct'])

    def test_line_delimited_response_with_unicode(self):
        records = json.dumps([['wrb.fr', 'MaZiqc', json.dumps(['𐐀'])]], ensure_ascii=False)
        text = ")]}'\n5\n[[0]]\n999\n" + records + '\n'
        self.assertEqual(decode_response(text, 'MaZiqc'), ['𐐀'])

    def test_wrong_rpc_missing_payload_and_login_html_fail(self):
        for text in (rpc_response('other', []), '<html>Sign in</html>',
                     json.dumps([['wrb.fr', 'MaZiqc', None]])):
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                decode_response(text, 'MaZiqc')


class TestGoogleLogin(unittest.TestCase):
    def test_sign_in_page_carrying_the_destination_is_not_logged_in(self):
        ready = browser.on_host('aistudio.google.com')
        self.assertFalse(ready('https://accounts.google.com/v3/signin/accountchooser'
                               '?continue=https://aistudio.google.com/library'))
        self.assertFalse(ready('https://aistudio.google.com.example.net/library'))
        self.assertTrue(ready('https://aistudio.google.com/library'))


class TestGeminiCompatibility(unittest.TestCase):
    @staticmethod
    def turn(reply_id: str, when: int, question: str, answer: str, thinking=None) -> list:
        candidate: list = [None] * 38
        candidate[1] = [answer]
        candidate[37] = thinking
        return [['c_synthetic', reply_id], None, [[question]], [[candidate]], [when, 0]]

    def test_current_metadata_shape_and_newest_first_order(self):
        newest = self.turn('r2', 1780000100, 'Second question', 'Second answer')
        oldest = self.turn('r1', 1780000000, 'First question', 'First answer', ['synthetic hidden'])
        chat = googlegemini.read_to_chat(googlegemini.parse_read([[newest, oldest]]),
                                        'c_synthetic', 'https://example.com')
        self.assertEqual([turn.text for turn in chat.visible_turns()],
                         ['First question', 'First answer', 'Second question', 'Second answer'])
        self.assertTrue(chat.had_thoughts)
        self.assertNotIn('synthetic hidden', repr(chat))

    def test_cursor_pagination_and_payload(self):
        pages = [rpc_response('MaZiqc', [None, 'next &/=', [['c_one', 'First']]]),
                 rpc_response('MaZiqc', [None, None, [['c_two', 'Second']]])]
        with patch.object(googlegemini, 'rpc_call', side_effect=[(200, text) for text in pages]) as call:
            chats, reqid = googlegemini.list_chats(None, {}, 100)
        self.assertEqual([chat['id'] for chat in chats], ['c_one', 'c_two'])
        self.assertEqual(reqid, 102)
        self.assertEqual(call.call_args_list[1].args[3], [100, 'next &/=', [0, None, 1]])

    def test_repeated_cursor_and_unknown_shape_fail(self):
        for payloads in ([[None, 'same', [['c_one', 'First']]]] * 2,
                         [[None, None, {'changed': 'shape'}]]):
            with self.subTest(payloads=payloads):
                responses = [(200, rpc_response('MaZiqc', payload)) for payload in payloads]
                with patch.object(googlegemini, 'rpc_call', side_effect=responses):
                    with self.assertRaises(RuntimeError):
                        googlegemini.list_chats(None, {}, 1)

    def test_empty_or_unrecognized_read_cannot_create_successful_archive(self):
        with patch.object(googlegemini, 'rpc_call', return_value=(200, rpc_response('hNvQHb', []))):
            with self.assertRaisesRegex(RuntimeError, 'no readable messages'):
                googlegemini.fetch_chat(None, {}, 'c_synthetic', 1)


class TestChatGPTCompatibility(unittest.TestCase):
    def test_null_and_underestimated_totals_do_not_truncate(self):
        pages = [{'items': [{'id': 'first'}], 'total': None},
                 {'items': [{'id': 'second'}], 'total': 1}, {'items': [], 'total': None}]
        with patch.object(chatgpt, '_get', side_effect=pages) as get:
            chats = chatgpt.list_conversations(None, 'synthetic-token')
        self.assertEqual([chat['id'] for chat in chats], ['first', 'second'])
        self.assertIn('offset=2', get.call_args.args[2])

    def test_repeated_page_cannot_report_complete_history(self):
        with patch.object(chatgpt, '_get', return_value={'items': [{'id': 'same'}], 'total': None}):
            with self.assertRaisesRegex(RuntimeError, 'no progress'):
                chatgpt.list_conversations(None, 'synthetic-token')

    def test_interactive_reply_markdown_used_by_native_and_offline_import(self):
        node = message('<box>DIL.useState(...)</box>',
                       model_dil_v2={'fallbackMarkdown': '# Answer\n\nUse `x <escape><</escape> 2`.'})
        native, _ = chatgpt._node_to_turn(node)
        imported = chatgpt_import._node_to_turn(node)
        assert native is not None and imported is not None
        self.assertEqual(native.text, '# Answer\n\nUse `x < 2`.')
        self.assertEqual(native.text, imported.text)

    def test_code_content_and_thinking_preambles(self):
        node = message('ignored parts')
        node['message']['content'] = {'content_type': 'code', 'language': 'python',
                                      'text': 'print("synthetic")'}
        native, _ = chatgpt._node_to_turn(node)
        assert native is not None
        self.assertIn('```python\nprint("synthetic")\n```', native.text)
        node['message']['metadata']['is_thinking_preamble_message'] = True
        self.assertEqual(chatgpt._node_to_turn(node), (None, []))
        self.assertIsNone(chatgpt_import._node_to_turn(node))

    def test_chat_fetched_by_url_keeps_its_project_folder(self):
        def fetched(_page, _token, conv_id, _title=''):
            chat = chatgpt_import.parse_conversation(
                {'id': conv_id, 'title': f'Chat {conv_id}', 'current_node': 'one',
                 'mapping': {'one': message('Synthetic answer')}})
            assert chat is not None
            return chat, {'gizmo_type': 'snorlax', 'gizmo_id': 'g-p-synthetic'}
        session = SimpleNamespace(page=None, token='synthetic-token', project_names=None)
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(chatgpt, 'fetch_conversation', side_effect=fetched), \
                patch.object(chatgpt, 'list_projects',
                             return_value=[{'id': 'g-p-synthetic', 'name': 'Research'}]) as projects, \
                patch.object(chatgpt.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
            out = Path(tmp)
            by_url = chatgpt.SPEC.from_url(session, 'https://chatgpt.com/c/url')
            listed = engine.ChatRef(id='listed', data={'id': 'listed', 'title': '', '_project': None})
            engine.download(chatgpt.SPEC, session, [by_url, listed], out, save_raw=False)
            self.assertTrue((out / 'Research' / 'Chat url' / 'Chat url.md').exists())
            self.assertTrue((out / 'Chat listed' / 'Chat listed.md').exists())
            self.assertEqual(projects.call_count, 1)  # looked up once, for the URL chat only

    def test_rate_limits_wait_for_retry_after_and_report_429(self):
        page = Mock()
        page.evaluate.side_effect = [{'status': 429, 'text': '', 'retryAfter': '7'},
                                     {'status': 429, 'text': '', 'retryAfter': None},
                                     {'status': 200, 'text': '{"ok": true}', 'retryAfter': None}]
        with patch.object(chatgpt.time, 'sleep') as sleep:
            self.assertEqual(chatgpt._get(page, 'synthetic-token', 'https://chatgpt.com/x'),
                             {'ok': True})
        self.assertEqual([c.args[0] for c in sleep.call_args_list],
                         [7.0, chatgpt.RATE_LIMIT_WAITS[1]])
        page.evaluate.side_effect = None
        page.evaluate.return_value = {'status': 429, 'text': '', 'retryAfter': None}
        with patch.object(chatgpt.time, 'sleep') as sleep:
            with self.assertRaisesRegex(RuntimeError, 'HTTP 429: rate limited'):
                chatgpt._get(page, 'synthetic-token', 'https://chatgpt.com/x')
        self.assertEqual(sleep.call_count, len(chatgpt.RATE_LIMIT_WAITS))

    def test_tool_calls_are_skipped_but_missing_recipient_is_kept(self):
        search = message('{"search_query": [{"q": "synthetic"}]}')
        search['message']['recipient'] = 'web.run'
        search['message']['content'] = {'content_type': 'code', 'language': 'unknown',
                                        'text': '{"search_query": [{"q": "synthetic"}]}'}
        memory = message('Remember the synthetic preference.')
        memory['message']['recipient'] = 'bio'
        for node in (search, memory):
            self.assertEqual(chatgpt._node_to_turn(node), (None, []))
            self.assertIsNone(chatgpt_import._node_to_turn(node))
        answer = message('Visible answer')
        answer['message']['recipient'] = 'all'
        exported = message('Exported answer')  # official exports may omit recipient
        native, _ = chatgpt._node_to_turn(answer)
        imported = chatgpt_import._node_to_turn(exported)
        assert native is not None and imported is not None
        self.assertEqual(native.text, 'Visible answer')
        self.assertEqual(imported.text, 'Exported answer')

    def test_content_reference_markers_become_displayed_text(self):
        cite = '\ue200cite\ue202turn0search3\ue201'
        memory = '\ue200memcite\ue202turn0memory1\ue201'
        files = ['\ue200filecite\ue202turn1file0\ue201', '\ue200filecite\ue202turn1file1\ue201']
        link = '\ue200url\ue202Release notes\ue202turn0search0\ue201'
        entity = '\ue200entity\ue202["turn0business0","Cafe [One]"]\ue201'
        widget = '\ue200genui\ue202{"suggest_automation": {"label": "Remind me"}}\ue201'
        text = (f'Rates rose – twice. {cite}{memory}\nSee rules {files[0]} {files[1]}.\n'
                f'Read {link}. Visit {entity}.\n{widget}\nEnd \ue200unknown\ue202x\ue201.')
        refs = [
            {'type': 'grouped_webpages', 'matched_text': cite,
             'items': [{'title': 'Rates', 'url': 'https://example.com/rates',
                        'attribution': 'Example News'}]},
            {'type': 'hidden', 'matched_text': memory, 'safe_urls': []},
            *({'type': 'file', 'matched_text': m, 'name': 'rules.pdf'} for m in files),
            {'type': 'url', 'matched_text': link, 'title': 'Release notes',
             'safe_urls': ['https://example.com/release'],
             'item': {'url': 'https://example.com/release?utm_source=chatgpt.com'}},
            {'type': 'entity', 'matched_text': entity, 'name': 'Cafe [One]'},
            {'type': 'dil', 'matched_text': widget, 'alt': None},
            {'type': 'sources_footnote', 'matched_text': ' ',
             'sources': [{'title': 'Rates', 'url': 'https://example.com/rates',
                          'attribution': 'Example News'}]},
        ]
        node = message(text, content_references=refs)
        expected = ('Rates rose – twice. ([Example News](<https://example.com/rates>))\n'
                    'See rules (rules.pdf).\n'
                    'Read [Release notes](<https://example.com/release>). Visit Cafe \\[One\\].\n'
                    '\nEnd .\n\n'
                    '**Sources:**\n\n- [Example News](<https://example.com/rates>)')
        native, _ = chatgpt._node_to_turn(node)
        imported = chatgpt_import._node_to_turn(node)
        assert native is not None and imported is not None
        self.assertEqual(native.text, expected)
        self.assertEqual(imported.text, expected)

    def test_unclosed_marker_cannot_stall_the_parser(self):
        # CodeQL py/redos: the old pattern needed ~45 s for this input.
        import time
        from reclaim.providers import chatgpt_references
        text = '\ue200cite' + '\ue202' * 30 + ' trailing text'
        started = time.perf_counter()
        resolved = chatgpt_references.resolve(text, {})
        self.assertLess(time.perf_counter() - started, 1.0)
        self.assertEqual(resolved, 'cite trailing text')

    def test_unreferenced_markers_in_interactive_markdown(self):
        fallback = ('Go to \ue200url\ue202Docs\ue202https://example.com/docs\ue201 or '
                    '\ue200url\ue202Notes\ue202turn0search1\ue201 near '
                    '\ue200entity\ue202["turn0place0","Old Town"]\ue201.\n'
                    '\ue200image_group\ue202{"query": ["synthetic"]}\ue201'
                    '\ue200cite\ue202turn0search9\ue201 Done.')
        node = message('<box>widget</box>', model_dil_v2={'fallbackMarkdown': fallback})
        native, _ = chatgpt._node_to_turn(node)
        assert native is not None
        self.assertEqual(native.text, 'Go to [Docs](<https://example.com/docs>) or Notes '
                                      'near Old Town.\n Done.')

    def test_uploads_in_metadata_are_materialized_with_pdf_extension(self):
        node = message('Uploaded document', attachments=[{'id': 'file-synthetic', 'name': 'notes'}])
        conversation = {'mapping': {'one': node}, 'current_node': 'one'}
        with (patch.object(chatgpt, '_get', return_value=conversation),
              patch.object(chatgpt, '_download_asset',
                           return_value=(b'%PDF synthetic', {'mime_type': 'application/pdf'}))):
            chat, _ = chatgpt.fetch_conversation(None, 'synthetic-token', 'synthetic')
        self.assertEqual(chat.turns[0].attachments[0].filename, 'notes.pdf')
        self.assertEqual(chat.turns[0].attachments[0].data, b'%PDF synthetic')

    def test_project_cursor_is_encoded_and_cannot_loop(self):
        pages = [{'items': [], 'cursor': 'next &/='}] * 2
        with patch.object(chatgpt, '_get', side_effect=pages) as get:
            with self.assertRaisesRegex(RuntimeError, 'repeated project cursor'):
                chatgpt.list_projects(None, 'synthetic-token')
        self.assertIn('cursor=next+%26%2F%3D', get.call_args.args[2])


def export_chain(cid: str, *messages: dict, update_time: float = 1) -> dict:
    """An official-export conversation: messages without recipient or channel."""
    mapping = {}
    ids = [f'{cid}-{i}' for i in range(len(messages))]
    for i, msg in enumerate(messages):
        mapping[ids[i]] = {'id': ids[i], 'parent': ids[i - 1] if i else None,
                           'children': [ids[i + 1]] if i + 1 < len(ids) else [], 'message': msg}
    return {'conversation_id': cid, 'title': f'Chat {cid}', 'update_time': update_time,
            'current_node': ids[-1], 'mapping': mapping}


def export_text(role: str, text: str) -> dict:
    return {'author': {'role': role}, 'content': {'content_type': 'text', 'parts': [text]},
            'metadata': {}}


def export_thoughts() -> dict:
    return {'author': {'role': 'assistant'},
            'content': {'content_type': 'thoughts', 'thoughts': [{'summary': 'Plan'}]}, 'metadata': {}}


class TestChatGPTOfficialExport(unittest.TestCase):
    def test_thinking_preambles_are_left_out_of_exports(self):
        conv = export_chain('t', export_text('user', 'Question'), export_thoughts(),
                            export_text('assistant', 'Checking the docs'), export_thoughts(),
                            {'author': {'role': 'assistant'}, 'metadata': {},
                             'content': {'content_type': 'reasoning_recap', 'content': '12s'}},
                            export_text('assistant', 'Answer'))
        chat = chatgpt_import.parse_conversation({**conv, 'id': 't'})
        assert chat is not None
        self.assertEqual([t.text for t in chat.turns], ['Question', 'Answer'])
        consecutive = export_chain('c', export_text('user', 'Every morning'),
                                   export_text('assistant', 'Monday report'),
                                   export_text('assistant', 'Tuesday report'))
        chat = chatgpt_import.parse_conversation({**consecutive, 'id': 'c'})
        assert chat is not None
        self.assertEqual(len(chat.turns), 3)

    def test_split_export_folder_and_zip(self):
        import zipfile
        first = [export_chain('a', export_text('user', 'old'), update_time=5),
                 export_chain('b', export_text('user', 'b'))]
        second = [export_chain('a', export_text('user', 'new'), update_time=9),
                  {'file_name': 'not a conversation'}]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'export'
            folder.mkdir()
            (folder / 'conversations-000.json').write_text(json.dumps(first))
            (folder / 'conversations-001.json').write_text(json.dumps(second))
            (folder / 'library_files.json').write_text(json.dumps([{'mapping': {}}]))
            found = {c['id']: c for c in chatgpt_import.collect_conversations(folder)}
            self.assertEqual(sorted(found), ['a', 'b'])
            self.assertEqual(found['a']['update_time'], 9)
            archive = Path(tmp) / 'export.zip'
            with zipfile.ZipFile(archive, 'w') as bundle:
                bundle.write(folder / 'conversations-000.json', 'chatgpt/conversations-000.json')
                bundle.write(folder / 'conversations-001.json', 'chatgpt/conversations-001.json')
                bundle.write(folder / 'library_files.json', 'chatgpt/library_files.json')
            self.assertEqual(sorted(c['id'] for c in chatgpt_import.collect_conversations(archive)),
                             ['a', 'b'])
            single = Path(tmp) / 'conversations.json'
            single.write_text(json.dumps({'conversations': first}))
            self.assertEqual(len(chatgpt_import.collect_conversations(single)), 2)

    def test_writing_block_drafts_keep_subject_and_content(self):
        directive = '\ue200cite\ue202turn0writing0\ue201'
        refs = [{'type': 'client_defined_widget', 'matched_text': directive, 'alt': '',
                 'data': {'widget_type': 'writing_block', 'subject': 'Status [Q4]',
                          'content': 'Everything is green.'}}]
        node = message(f'Intro {directive}', content_references=refs)
        native, _ = chatgpt._node_to_turn(node)
        imported = chatgpt_import._node_to_turn(node)
        expected = 'Intro **Status \\[Q4\\]**\n\nEverything is green.'
        assert native is not None and imported is not None
        self.assertEqual(native.text, expected)
        self.assertEqual(imported.text, expected)

    def test_official_export_writing_directives_keep_drafts_and_literal_examples(self):
        email = ':::writing{variant="email" id="draft-1" subject="Plan [Q4]"}\nDraft text.\n:::'
        note = ':::writing{variant="chat_message" id="draft-2"}\nShort note.\n:::'
        example = f'~~~~markdown\n{email}\n~~~~'
        incomplete = ':::writing{variant="email"}\nIncomplete draft.'
        conv = export_chain(
            'drafts', export_text('user', email),
            export_text('assistant', f'Options:\n\n{email}\n\n{note}\n\n{example}\n\n{incomplete}'),
        )
        chat = chatgpt_import.parse_conversation({**conv, 'id': 'drafts'})
        assert chat is not None
        self.assertEqual(chat.turns[0].text, email)
        self.assertEqual(chat.turns[1].text,
                         f'Options:\n\n**Plan \\[Q4\\]**\n\nDraft text.\n\nShort note.\n\n'
                         f'{example}\n\n{incomplete}')

    def test_canvas_create_update_and_version_gap_replay(self):
        create_call = {
            'author': {'role': 'assistant'}, 'recipient': 'canmore.create_textdoc',
            'channel': 'final',
            'content': {'content_type': 'text',
                        'parts': [json.dumps({'name': 'hello', 'type': 'code/python',
                                              'content': 'print(1)\nprint(2)'})]},
            'metadata': {},
        }
        create_reply = {
            'author': {'role': 'tool', 'name': 'canmore.create_textdoc'}, 'recipient': 'all',
            'content': {'content_type': 'text', 'parts': ['ok']},
            'metadata': {'canvas': {'textdoc_id': 'doc1', 'title': 'Hello',
                                    'textdoc_type': 'code/python', 'version': 1}},
        }
        update_call = {
            'author': {'role': 'assistant'}, 'recipient': 'canmore.update_textdoc',
            'content': {'content_type': 'code',
                        'text': json.dumps({'updates': [{'pattern': r'print\(2\)',
                                                         'replacement': 'print(3)'}]})},
            'metadata': {},
        }
        update_reply = {
            'author': {'role': 'tool', 'name': 'canmore.update_textdoc'}, 'recipient': 'all',
            'content': {'content_type': 'text', 'parts': ['ok']},
            'metadata': {'canvas': {'textdoc_id': 'doc1', 'title': 'Hello',
                                    'textdoc_type': 'code/python', 'from_version': 1,
                                    'version': 2}},
        }
        gap_call = {
            'author': {'role': 'assistant'}, 'recipient': 'canmore.update_textdoc',
            'content': {'content_type': 'code',
                        'text': json.dumps({'updates': [{'pattern': 'missing',
                                                         'replacement': 'print(9)'}]})},
            'metadata': {},
        }
        gap_reply = {
            'author': {'role': 'tool', 'name': 'canmore.update_textdoc'}, 'recipient': 'all',
            'content': {'content_type': 'text', 'parts': ['ok']},
            'metadata': {'canvas': {'textdoc_id': 'doc1', 'title': 'Hello',
                                    'textdoc_type': 'code/python', 'from_version': 5,
                                    'version': 6}},
        }
        conv = export_chain('canvas', export_text('user', 'Make a script'),
                            create_call, create_reply, update_call, update_reply,
                            gap_call, gap_reply)
        with patch.object(chatgpt, '_get', return_value=conv):
            live_chat, raw = chatgpt.fetch_conversation(None, 'synthetic-token', 'canvas')
        imported = chatgpt_import.parse_conversation({**conv, 'id': 'canvas'})
        assert imported is not None
        self.assertEqual([t.text for t in live_chat.turns], [t.text for t in imported.turns])
        self.assertEqual(raw['mapping']['canvas-2']['message']['author']['role'], 'tool')
        self.assertIn('**Canvas: Hello**\n\n```python\nprint(1)\nprint(2)\n```', imported.turns[1].text)
        self.assertIn('**Canvas: Hello (edited)**\n\n```python\nprint(1)\nprint(3)\n```',
                      imported.turns[2].text)
        self.assertIn('This edit could not be applied to the earlier text', imported.turns[3].text)
        self.assertIn('```python\nprint(9)\n```', imported.turns[3].text)

        # Official exports omit `recipient` on Canvas calls; mismatched recipients still reject.
        no_recip_create = {
            'author': {'role': 'assistant'},
            'content': {'content_type': 'code',
                        'text': json.dumps({'name': 'doc', 'type': 'document',
                                            'content': 'Draft line'})},
            'metadata': {},
        }
        no_recip_reply = {
            'author': {'role': 'tool', 'name': 'canmore.create_textdoc'},
            'content': {'content_type': 'text', 'parts': ['ok']},
            'metadata': {'canvas': {'textdoc_id': 'doc2', 'title': 'Doc',
                                    'textdoc_type': 'document', 'version': 1}},
        }
        mismatch_call = {
            'author': {'role': 'assistant'}, 'recipient': 'web.run',
            'content': {'content_type': 'text', 'parts': ['{}']}, 'metadata': {},
        }
        mismatch_reply = {
            'author': {'role': 'tool', 'name': 'canmore.update_textdoc'},
            'content': {'content_type': 'text', 'parts': ['ok']},
            'metadata': {'canvas': {'textdoc_id': 'doc2', 'title': 'Doc', 'version': 2}},
        }
        exported_conv = export_chain('canvas-exp', export_text('user', 'Draft'),
                                     no_recip_create, no_recip_reply,
                                     mismatch_call, mismatch_reply)
        exp_chat = chatgpt_import.parse_conversation({**exported_conv, 'id': 'canvas-exp'})
        assert exp_chat is not None
        self.assertEqual(len(exp_chat.turns), 2)
        self.assertEqual(exp_chat.turns[1].text, '**Canvas: Doc**\n\nDraft line')
        self.assertNotIn('is_visually_hidden_from_conversation', no_recip_create['metadata'])

    def test_canvas_full_rewrite_with_multiple_is_applied_once(self):
        # ChatGPT's tool instructions ask for ".*" rewrites; models often send
        # `"multiple": true`, where `finditer` also yields the empty match at
        # the end of the text.
        def step(tool: str, body: dict, version: int) -> tuple[dict, dict]:
            call = {'author': {'role': 'assistant'}, 'recipient': tool,
                    'content': {'content_type': 'code', 'text': json.dumps(body)},
                    'metadata': {}}
            canvas = {'textdoc_id': 'doc3', 'title': 'Notes', 'textdoc_type': 'document',
                      'version': version}
            if version > 1:
                canvas['from_version'] = version - 1
            reply = {'author': {'role': 'tool', 'name': tool},
                     'content': {'content_type': 'text', 'parts': ['ok']},
                     'metadata': {'canvas': canvas}}
            return call, reply

        conv = export_chain(
            'rewrite', export_text('user', 'Write notes'),
            *step('canmore.create_textdoc',
                  {'name': 'notes', 'type': 'document', 'content': 'First draft'}, 1),
            *step('canmore.update_textdoc',
                  {'updates': [{'pattern': '.*', 'multiple': True,
                                'replacement': 'Second draft'}]}, 2),
            *step('canmore.update_textdoc',
                  {'updates': [{'pattern': r'[\s\S]*', 'multiple': True,
                                'replacement': r'\g<0>\nAppendix'}]}, 3),
        )
        with patch.object(chatgpt, '_get', return_value=conv):
            live_chat, _ = chatgpt.fetch_conversation(None, 'synthetic-token', 'rewrite')
        imported = chatgpt_import.parse_conversation({**conv, 'id': 'rewrite'})
        assert imported is not None
        self.assertEqual([t.text for t in live_chat.turns], [t.text for t in imported.turns])
        self.assertEqual([t.text for t in imported.turns[2:]], [
            '**Canvas: Notes (edited)**\n\nSecond draft',
            '**Canvas: Notes (edited)**\n\nSecond draft\nAppendix',
        ])


class TestClaudeCompatibility(unittest.TestCase):
    def test_short_offset_pages_do_not_hide_remaining_chats(self):
        pages = [[{'uuid': 'one'}], [{'uuid': 'two'}], []]
        with patch.object(claude, '_get', side_effect=pages) as get:
            chats = claude.list_chats(None, 'synthetic-org')
        self.assertEqual([chat['id'] for chat in chats], ['one', 'two'])
        self.assertIn('offset=2', get.call_args.args[1])

    def test_cursor_envelopes_and_legacy_offset_lists(self):
        pages = [{'conversations': [{'uuid': 'one', 'name': 'First'}], 'nextCursor': 'next &/='},
                 {'items': [{'uuid': 'two', 'name': 'Second'}]}]
        with patch.object(claude, '_get', side_effect=pages) as get:
            chats = claude.list_chats(None, 'synthetic-org')
        self.assertEqual([chat['id'] for chat in chats], ['one', 'two'])
        self.assertIn('cursor=next+%26%2F%3D', get.call_args.args[1])
        with (patch.object(claude, 'LIST_LIMIT', 1),
              patch.object(claude, '_get', side_effect=[[{'uuid': 'one'}], []]) as get):
            self.assertEqual(len(claude.list_chats(None, 'synthetic-org')), 1)
        self.assertIn('offset=1', get.call_args.args[1])

    def test_cycles_do_not_hang_message_traversal(self):
        messages = [{'uuid': 'one', 'parent_message_uuid': 'two'},
                    {'uuid': 'two', 'parent_message_uuid': 'one'}]
        self.assertEqual(len(claude.active_lineage(messages, 'two')), 2)
        mapping = {'root': {'children': ['one']}, 'one': {'parent': 'root', 'children': ['one']}}
        self.assertEqual(len(chatgpt_import._linearize(mapping, None)), 2)


class TestKimiCompatibility(unittest.TestCase):
    def test_string_text_blocks_and_tool_messages(self):
        turn, _ = kimi._msg_to_turn({'role': 'assistant', 'blocks': [{'type': 'TEXT', 'text': 'An answer'}]})
        assert turn is not None
        self.assertEqual(turn.text, 'An answer')
        self.assertEqual(kimi._msg_to_turn({'role': 'tool', 'content': 'Internal output'}), (None, []))

    def test_empty_final_page_ends_listing_but_unknown_shape_fails(self):
        pages = [{'chats': [{'id': 'one'}], 'nextPageToken': 'next'}, {}]
        with patch.object(kimi, '_api', side_effect=pages):
            self.assertEqual([c['id'] for c in kimi.list_chats(None, 'synthetic-token')], ['one'])
        with patch.object(kimi, '_api', return_value={'error': 'synthetic'}):
            with self.assertRaisesRegex(RuntimeError, 'list shape'):
                kimi.list_chats(None, 'synthetic-token')

    def test_repeated_cursor_and_reported_message_truncation_fail(self):
        data = {'chats': [{'id': 'one'}], 'nextPageToken': 'same'}
        with patch.object(kimi, '_api', return_value=data):
            with self.assertRaisesRegex(RuntimeError, 'repeated conversation cursor'):
                kimi.list_chats(None, 'synthetic-token')
        with patch.object(kimi, '_api', return_value={'messages': [], 'nextPageToken': 'more'}):
            with self.assertRaisesRegex(RuntimeError, 'refusing to save an incomplete chat'):
                kimi.list_messages(None, 'synthetic-token', 'synthetic-chat')


class TestDeepSeekCompatibility(unittest.TestCase):
    def test_single_pass_cursor_follows_each_rows_pinned_flag(self):
        # Shape seen live: pinned=true lists pinned chats first, then unpinned ones.
        pages = [{'chat_sessions': [{'id': 'pinned', 'pinned': True, 'updated_at': 300},
                                    {'id': 'pinned-old', 'pinned': True, 'updated_at': 50}],
                  'has_more': True},
                 {'chat_sessions': [{'id': 'pinned-old', 'pinned': True, 'updated_at': 50},
                                    {'id': 'recent', 'pinned': False, 'updated_at': 200}],
                  'has_more': True},
                 {'chat_sessions': [{'id': 'recent', 'pinned': False, 'updated_at': 200},
                                    {'id': 'older', 'pinned': False, 'updated_at': 100}],
                  'has_more': False}]
        with patch.object(deepseek, '_api_get', side_effect=pages) as get:
            chats = deepseek.list_chats(None)
        self.assertEqual([chat['id'] for chat in chats], ['pinned', 'pinned-old', 'recent', 'older'])
        self.assertEqual([call.args[2] for call in get.call_args_list], [
            {'lte_cursor.pinned': 'true'},
            {'lte_cursor.pinned': 'true', 'lte_cursor.updated_at': 50},
            {'lte_cursor.pinned': 'false', 'lte_cursor.updated_at': 200}])

    def test_stuck_pagination_is_an_error(self):
        # Live failure of the old two-pass listing: the same page again with has_more.
        data = {'chat_sessions': [{'id': 'same', 'pinned': False, 'updated_at': 100}],
                'has_more': True}
        with patch.object(deepseek, '_api_get', return_value=data):
            with self.assertRaisesRegex(RuntimeError, 'database may be incomplete'):
                deepseek.list_chats(None)
        missing_time = {'chat_sessions': [{'id': 'one'}], 'has_more': True}
        with patch.object(deepseek, '_api_get', return_value=missing_time):
            with self.assertRaisesRegex(RuntimeError, 'database may be incomplete'):
                deepseek.list_chats(None)

    def test_business_error_cannot_fall_back_to_cached_success(self):
        page = Mock()
        page.evaluate.return_value = {'status': 200, 'text': json.dumps(
            {'code': 0, 'data': {'biz_code': 7, 'biz_data': {'chat_sessions': []}}})}
        with self.assertRaisesRegex(RuntimeError, 'rejected the request'):
            deepseek._api_get(page, 'chat_session/fetch_page')

    def test_direct_content_and_active_branch_exclude_reasoning(self):
        record = {'code': 0, 'data': {'biz_data': {
            'chat_session': {'id': 'synthetic', 'current_message_id': 3},
            'chat_messages': [
                {'message_id': 1, 'parent_id': None, 'role': 'USER', 'content': 'A question'},
                {'message_id': 2, 'parent_id': 1, 'role': 'ASSISTANT', 'content': 'An old branch'},
                {'message_id': 3, 'parent_id': 1, 'role': 'ASSISTANT', 'content': 'The current answer',
                 'thinking_content': 'Synthetic hidden reasoning'},
            ]}}}
        chat = deepseek.record_to_chat(record)
        self.assertEqual([turn.text for turn in chat.visible_turns()], ['A question', 'The current answer'])
        self.assertTrue(chat.had_thoughts)
        self.assertNotIn('Synthetic hidden reasoning', repr(chat))

    def test_preview_merges_cached_ids_without_downloading_messages_or_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'archive'
            args = deepseek.SPEC.parse_args(['--dry-run', '-o', str(output)])
            with (patch.object(deepseek, 'ensure_logged_in'),
                  patch.object(deepseek, 'list_chats', return_value=[{'id': 'remote', 'title': 'Remote'}]),
                  patch.object(deepseek, 'read_summaries', return_value=[{'id': 'cached', 'title': 'Cached'}]),
                  patch.object(deepseek, 'fetch_record') as fetch,
                  contextlib.redirect_stdout(io.StringIO()) as stdout):
                self.assertEqual(deepseek.SPEC.run_session(None, args), 0)
            self.assertIn('Remote', stdout.getvalue())
            self.assertIn('Cached', stdout.getvalue())
            fetch.assert_not_called()
            self.assertFalse(output.exists())

    def test_selected_remote_chat_is_fetched_and_written(self):
        record = {'data': {'chat_session': {'id': 'remote', 'title': 'Synthetic remote'},
                           'chat_messages': [{'role': 'USER', 'content': 'A remote question'},
                                             {'role': 'ASSISTANT', 'content': 'A remote answer'}]}}
        listed = engine.ChatRef(id='remote', title='Synthetic remote',
                                data={'id': 'remote', 'title': 'Synthetic remote'})
        with tempfile.TemporaryDirectory() as directory:
            with (patch.object(deepseek, 'fetch_record', return_value=record) as fetch,
                  contextlib.redirect_stdout(io.StringIO())):
                results = engine.download(deepseek.SPEC, SimpleNamespace(page=None), [listed],
                                          Path(directory), save_raw=False)
            self.assertTrue(results[0]['ok'])
            fetch.assert_called_once_with(None, 'remote')
            markdown = next(Path(directory).rglob('*.md')).read_text()
            self.assertIn('A remote question', markdown)
            self.assertIn('A remote answer', markdown)


class TestChatGPTUpstreamDec2026(unittest.TestCase):
    def test_interactive_image_group_resolves_async_images(self):
        from reclaim.providers import chatgpt_references

        text = 'Gallery:\n\ue200image_group\ue202{"query":["alpine lake"]}\ue201'
        metadata = {
            'model_dil_v2': {
                'appData': {
                    'opGenui': {
                        'componentResults': {
                            'w1': {
                                'componentName': 'AsyncImage',
                                'state': {
                                    'images': [{
                                        'image_search_query': 'alpine lake',
                                        'title': 'Lake View',
                                        'content_url': 'https://images.example/lake.jpg',
                                        'url': 'https://example.invalid/lake',
                                    }, {
                                        'image_search_query': 'other query',
                                        'title': 'Ignored',
                                        'content_url': 'https://images.example/other.jpg',
                                    }],
                                },
                            },
                        },
                    },
                },
            },
        }
        resolved = chatgpt_references.resolve(text, metadata)
        self.assertIn('[![Lake View](<https://images.example/lake.jpg>)]'
                      '(<https://example.invalid/lake>)', resolved)
        self.assertNotIn('Ignored', resolved)

    def test_octet_stream_image_is_saved_as_inline_image(self):
        png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 16
        turn = chatgpt.Turn(role='user', text='See attached')
        node = {'message': {'metadata': {'attachments': [{'id': 'file-old1', 'name': 'photo'}]}}}
        with patch.object(chatgpt, '_download_asset',
                          return_value=(png, {'mime_type': 'application/octet-stream'})):
            chatgpt._add_files(object(), 'tok', 'chat-1', turn, node, ['file-old1'])
        self.assertEqual(turn.images, [png])
        self.assertEqual(turn.attachments, [])

    def test_interpreter_sandbox_image_file_and_missed_retry(self):
        png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 16
        csv_data = b'a,b\n1,2\n'
        conv = {
            'title': 'Interpreter test',
            'current_node': 'm2',
            'mapping': {
                'm1': {
                    'id': 'm1', 'parent': None, 'children': ['m2'],
                    'message': {'id': 'm1', 'author': {'role': 'user'},
                                'content': {'content_type': 'text', 'parts': ['Plot this']}},
                },
                'm2': {
                    'id': 'm2', 'parent': 'm1', 'children': [],
                    'message': {
                        'id': 'm2', 'author': {'role': 'assistant'}, 'recipient': 'all',
                        'content': {
                            'content_type': 'text',
                            'parts': [(
                                'Here is your chart:\n\n'
                                '![Chart](sandbox:/mnt/data/chart.png)\n\n'
                                'Download [table](sandbox:/mnt/data/summary (1).csv) '
                                'and [missing](sandbox:/mnt/data/gone.pdf).'
                            )],
                        },
                    },
                },
            },
        }
        calls = []

        def fake_sandbox(_page, _tok, conv_id, msg_id, path):
            calls.append((conv_id, msg_id, path))
            if path.endswith('chart.png'):
                return png, {'status': 'success', 'mime_type': 'image/png'}
            if path.endswith('summary (1).csv'):
                return csv_data, {'status': 'success', 'mime_type': 'text/csv',
                                  'file_name': 'summary (1).csv'}
            return None, {'status': 'error', 'error_code': 'ace_pod_expired'}

        missed = []
        events: list[ProgressEvent] = []
        with (patch.object(chatgpt, '_get', return_value=conv),
              patch.object(chatgpt, '_download_sandbox', side_effect=fake_sandbox),
              patch.object(engine, 'missed', side_effect=lambda p, what: missed.append((p, what))),
              routed(events.append)):
            chat, _ = chatgpt.fetch_conversation(object(), 'tok', 'conv-42')

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], ('conv-42', 'm2', '/mnt/data/chart.png'))
        self.assertEqual(calls[1], ('conv-42', 'm2', '/mnt/data/summary (1).csv'))
        reply = chat.turns[1]
        self.assertEqual(reply.images, [png])
        self.assertNotIn('sandbox:/mnt/data/chart.png', reply.text)
        self.assertEqual([a.filename for a in reply.attachments], ['summary (1).csv'])
        self.assertEqual(reply.attachments[0].data, csv_data)
        self.assertEqual(missed, [])
        warnings = [e.message for e in events if e.kind == 'warning']
        self.assertEqual(len(warnings), 1)
        self.assertIn('generated file gone.pdf (ace_pod_expired)', warnings[0])

    def test_googlegemini_signed_out_redirects_to_signin_and_waits(self):
        class _Page:
            def __init__(self):
                self.url = 'about:blank'
                self.html = '<html><body>Sign in</body></html>'
                self.visits: list[str] = []
                self.reloads = 0

            def goto(self, url, **_kw):
                self.url = url
                self.visits.append(url)
                return None

            def reload(self, **_kw):
                self.reloads += 1

            def content(self):
                return self.html

            @staticmethod
            def is_closed():
                return False

        page = _Page()

        def finish_login(*_args, **_kw):
            page.url = googlegemini.APP_URL
            page.html = '<script>{"SNlM0e": "synthetic-at", "cfb2h": "synthetic-bl", "FdrFJe": "synthetic-sid"}</script>'

        with (patch.object(googlegemini.time, 'sleep'),
              patch.object(browser.time, 'sleep'),
              patch.object(browser, 'set_window_bounds'),
              patch.object(browser, 'ask_for_login', side_effect=finish_login) as ask,
              patch.object(browser, 'login_done') as done):
            tokens = googlegemini.ensure_logged_in(page)
        self.assertEqual(tokens, {'SNlM0e': 'synthetic-at',
                                  'cfb2h': 'synthetic-bl',
                                  'FdrFJe': 'synthetic-sid'})
        self.assertEqual(page.visits, [googlegemini.APP_URL, googlegemini.SIGN_IN_URL])
        self.assertEqual(page.reloads, 1)
        ask.assert_called_once()
        done.assert_called_once()

        signed_out = _Page()
        with (patch.object(googlegemini.time, 'sleep'),
              patch.object(browser, 'emit'),
              browser.no_login_wait()):
            with self.assertRaises(browser.LoginRequiredError):
                googlegemini.ensure_logged_in(signed_out)
        self.assertEqual(signed_out.visits, [googlegemini.APP_URL])

    def test_multiline_titles_are_collapsed_for_chats_logs_and_markdown(self):
        raw_title = 'Draft Plan\nPart 2\n'
        conv = {
            'id': 'conv-nl',
            'title': raw_title,
            'current_node': 'm1',
            'mapping': {
                'm1': {'id': 'm1', 'parent': None, 'children': [],
                       'message': {'id': 'm1', 'author': {'role': 'user'},
                                   'content': {'content_type': 'text', 'parts': ['Hello']}}},
            },
        }
        with patch.object(chatgpt, '_get', return_value=conv):
            chat, _ = chatgpt.fetch_conversation(object(), 'tok', 'conv-nl')
        self.assertEqual(chat.title, 'Draft Plan Part 2')

        with patch.object(chatgpt, 'list_all_conversations',
                          return_value=[{'id': 'conv-nl', 'title': raw_title, 'update_time': 10}]):
            refs = chatgpt.SPEC.listing(SimpleNamespace(page=object(), token='tok', listing_complete=False))
        self.assertEqual(refs[0].title, 'Draft Plan Part 2')

        imported = chatgpt_import.parse_conversation(conv)
        assert imported is not None
        self.assertEqual(imported.title, 'Draft Plan Part 2')

        self.assertEqual(
            render.describe(ProgressEvent('chat_completed', 'chatgpt',
                                         title='Line 1\nLine 2\n', message='2 turns')),
            'Line 1 Line 2 — saved (2 turns)',
        )
        with tempfile.TemporaryDirectory() as tmp:
            bad = chatgpt.Chat(
                id='c-nl', title='Line 1\nLine 2\n',
                source_url='https://chatgpt.com/c/c-nl',
                turns=[chatgpt.Turn(role='user', text='Hello')], provider='chatgpt',
            )
            stats = write_chat(bad, Path(tmp))
            first_line = Path(stats['md']).read_text(encoding='utf-8').splitlines()[0]
            self.assertEqual(first_line, '# Line 1 Line 2')


if __name__ == '__main__':
    unittest.main()
