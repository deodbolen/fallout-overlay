"""Wrapped display cache correctness and unchanged-keystroke regression tests."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from chat_transcript import ChatTranscript
from text_entry import TextField
import yes_man_ui as ui


def original_lines(messages, width):
    lines = []
    for message in messages:
        lines.append({'user': 'YOU', 'assistant': 'YES MAN', 'error': 'ERROR',
                      'tool': 'MCP TOOL', 'notice': 'SYSTEM'}.get(message['role'], 'SYSTEM'))
        for line in message['content'].splitlines():
            lines.extend(ui.wrap_chat_line(line, width))
        lines.append('')
    return lines


class Screen:
    def __init__(self, height=50, width=160):
        self.height, self.width = height, width
        self.output = []
    def getmaxyx(self): return self.height, self.width
    def addnstr(self, *args): self.output.append(args)
    def move(self, *args): pass
    def refresh(self): pass


class TranscriptCacheTests(unittest.TestCase):
    def setUp(self):
        self.messages = [{'role': 'user', 'content': 'hello world\n日本語 emoji 😀 e\u0301'},
                         {'role': 'assistant', 'content': 'A long unbroken token: abcdefghijklmnopqrstuvwxyz'},
                         {'role': 'notice', 'content': ''},
                         {'role': 'error', 'content': 'Error details\n\nA final line.'}]

    def assert_original(self, transcript, width=12):
        self.assertEqual(transcript.wrapped_lines(width, ui.wrap_chat_line), original_lines(transcript, width))

    def test_matches_original_at_multiple_widths_and_roles(self):
        transcript = ChatTranscript(self.messages + [{'role': 'tool', 'content': '{}'}, {'role': 'other', 'content': 'status'}])
        for width in (1, 8, 12, 80):
            self.assert_original(transcript, width)

    def test_unchanged_reads_do_not_wrap_or_scan_messages(self):
        transcript = ChatTranscript(self.messages * 100)
        expected = list(transcript.wrapped_lines(40, ui.wrap_chat_line))
        with patch.object(ChatTranscript, '__getitem__', side_effect=AssertionError('history scan')):
            for _ in range(20):
                self.assertEqual(transcript.wrapped_lines(40, Mock(side_effect=AssertionError('rewrap'))), expected)

    def test_append_wraps_only_new_content_and_preserves_input(self):
        original = deepcopy(self.messages)
        transcript = ChatTranscript(self.messages)
        transcript.wrapped_lines(12, ui.wrap_chat_line)
        wrap = Mock(wraps=ui.wrap_chat_line)
        transcript.append({'role': 'tool', 'content': 'first line\nsecond line'})
        transcript.wrapped_lines(12, wrap)
        self.assertEqual(wrap.call_count, 2)
        self.assert_original(transcript)
        self.assertEqual(self.messages, original)

    def test_content_and_role_edits_reuse_other_message_wrapping(self):
        transcript = ChatTranscript(self.messages)
        transcript.wrapped_lines(12, ui.wrap_chat_line)
        transcript[1]['content'] = 'replacement'
        wrap = Mock(wraps=ui.wrap_chat_line)
        transcript.wrapped_lines(12, wrap)
        wrap.assert_called_once_with('replacement', 12)
        self.assert_original(transcript)
        transcript[0].update(role='notice', content='updated')
        self.assert_original(transcript)
        transcript[0] |= {'content': 'updated again'}
        self.assert_original(transcript)

    def test_removal_replacement_insertion_slices_and_clear(self):
        transcript = ChatTranscript(self.messages)
        self.assert_original(transcript)
        del transcript[1]
        self.assert_original(transcript)
        transcript[-1] = {'role': 'tool', 'content': 'new result'}
        transcript.insert(0, {'role': 'notice', 'content': 'prepended'})
        self.assert_original(transcript)
        transcript[1:2] = [{'role': 'user', 'content': 'slice one'}, {'role': 'assistant', 'content': 'slice two'}]
        self.assert_original(transcript)
        transcript.reverse()
        self.assert_original(transcript)
        del transcript[::2]
        self.assert_original(transcript)
        transcript.clear()
        self.assertEqual(transcript.wrapped_lines(12, ui.wrap_chat_line), [])
        transcript[::-1] = []
        self.assert_original(transcript)

    def test_changed_width_rewraps_and_repeated_width_does_not(self):
        transcript = ChatTranscript(self.messages)
        transcript.wrapped_lines(12, ui.wrap_chat_line)
        wrap = Mock(wraps=ui.wrap_chat_line)
        transcript.wrapped_lines(20, wrap)
        self.assertGreater(wrap.call_count, 0)
        self.assert_original(transcript, 20)
        transcript.wrapped_lines(20, Mock(side_effect=AssertionError('rewrap')))

    def test_plain_list_callers_detect_in_place_changes(self):
        nav = SimpleNamespace(screen=Screen(), draw=lambda *a, **k: None)
        messages = deepcopy(self.messages)
        with patch.object(ui.curses, 'color_pair', return_value=0), patch.object(ui.curses, 'has_colors', return_value=False):
            ui.chat_panel(nav, messages, TextField(), 0, 'Ready', True)
            messages[0]['content'] = 'changed'
            messages.pop()
            ui.chat_panel(nav, messages, TextField(), 0, 'Ready', True)
        width = 160 - int(160 * .35) - 5
        self.assertEqual(nav.yes_man_transcript_layout.wrapped_lines(width, ui.wrap_chat_line), original_lines(messages, width))

    def test_input_redraw_scroll_and_resize(self):
        transcript = ChatTranscript([{'role': 'assistant', 'content': 'message '+str(i)} for i in range(100)])
        nav = SimpleNamespace(screen=Screen(), draw=lambda *a, **k: None)
        field = TextField('draft')
        with patch.object(ui.curses, 'color_pair', return_value=0), patch.object(ui.curses, 'has_colors', return_value=False):
            bottom, visible = ui.chat_panel(nav, transcript, field, 10**9, 'Ready', True)
            width = 160 - int(160 * .35) - 5
            self.assertEqual(bottom, len(original_lines(transcript, width)) - visible)
            with patch.object(ui, 'wrap_chat_line', side_effect=AssertionError('keystroke rewrap')):
                for _ in range(10):
                    field.edit('a')
                    self.assertEqual(ui.chat_panel(nav, transcript, field, 5, 'Changed status', True)[0], 5)
            transcript.append({'role': 'tool', 'content': 'new result'})
            self.assertEqual(ui.chat_panel(nav, transcript, field, 5, 'Ready', True)[0], 5)
            bottom, visible = ui.chat_panel(nav, transcript, field, 10**9, 'Ready', True)
            self.assertEqual(bottom, len(original_lines(transcript, width)) - visible)
            nav.screen.width = 100
            offset, _ = ui.chat_panel(nav, transcript, field, 5, 'Ready', True)
            self.assertEqual(offset, 5)
            width = 100 - int(100 * .35) - 5
            self.assertEqual(transcript.wrapped_lines(width, ui.wrap_chat_line), original_lines(transcript, width))
            with patch.object(ui, 'wrap_chat_line', side_effect=AssertionError('height-only rewrap')):
                nav.screen.height = 40
                ui.chat_panel(nav, transcript, field, offset, 'Ready', True)


if __name__ == '__main__':
    unittest.main()
