"""Display-only Markdown, speaker styling, safe text, and cached redraws."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from chat_markdown import BOLD, ITALIC, CODE, HEADING, render_message, safe_text
from chat_transcript import ChatTranscript
from text_entry import TextField, cells
import yes_man_ui as ui


class Screen:
    def __init__(self, height=40, width=120):
        self.height, self.width = height, width
        self.output = []
    def getmaxyx(self): return self.height, self.width
    def addnstr(self, *args): self.output.append(args)
    def move(self, *args): pass
    def refresh(self): pass


def body(text, width=80):
    return render_message('assistant', text, width, ui.wrap_chat_line)[1:-1]


class MarkdownDisplayTests(unittest.TestCase):
    def test_bold_italic_inline_code_and_headings(self):
        cases = [('**bold**', 'bold', BOLD), ('*italic*', 'italic', ITALIC),
                 ('`a **literal**`', 'a **literal**', CODE), ('## Heading', 'Heading', HEADING | BOLD)]
        for source, expected, flags in cases:
            with self.subTest(source=source):
                lines = body(source)
                self.assertEqual(list(map(str, lines)), [expected])
                self.assertTrue(all(style & flags == flags for _, style in lines[0].runs))

    def test_nested_and_adjacent_emphasis(self):
        for source, expected in [('***both***', 'both'), ('**outer *inner***', 'outer inner'),
                                 ('*outer **inner***', 'outer inner'), ('**bold and *italic* text**', 'bold and italic text')]:
            with self.subTest(source=source):
                line = body(source)[0]
                self.assertEqual(str(line), expected)
                nested = [text for text, flags in line.runs if flags & BOLD and flags & ITALIC]
                self.assertIn('both' if source.startswith('***') else 'inner' if 'inner' in source else 'italic', ''.join(nested))

    def test_unmatched_and_escaped_markers_remain_readable(self):
        for source, expected in [('**unfinished', '**unfinished'), ('*unfinished', '*unfinished'),
                                 ('`unfinished', '`unfinished'), (r'\*literal\*', '*literal*'), ('2 * 3 = 6', '2 * 3 = 6')]:
            with self.subTest(source=source):
                self.assertEqual(str(body(source)[0]), expected)
                self.assertFalse(any(flags & (BOLD | ITALIC | CODE) for _, flags in body(source)[0].runs))

    def test_wrapping_uses_visible_text_width(self):
        lines = body('**hello world** and `code`', 11)
        self.assertEqual(list(map(str, lines)), ['hello world', 'and code'])
        self.assertEqual(lines[0].runs, (('hello world', BOLD),))
        self.assertTrue(all(cells(line) <= 11 for line in lines))

    def test_bullets_numbering_and_hanging_indent(self):
        lines = body('  - **one two three four**\n    12. *five six seven*', 14)
        self.assertEqual(str(lines[0]), '  - one two')
        self.assertTrue(str(lines[1]).startswith('    '))
        self.assertTrue(any(str(line).startswith('    12. ') for line in lines))
        self.assertTrue(all(cells(line) <= 14 for line in lines))
        self.assertEqual(str(body('* item', 20)[0]), '* item')

    def test_fences_preserve_whitespace_blank_lines_and_literal_code(self):
        source = '```python\n  x = "**not bold**"  \n\n    y = 2\n```'
        lines = body(source, 80)
        self.assertEqual(list(map(str, lines)), ['  x = "**not bold**"  ', '', '    y = 2'])
        self.assertTrue(all(flags == CODE for line in lines for _, flags in line.runs))
        narrow = body('~~~\n    abcdefghij  \n~~~', 5)
        self.assertEqual(''.join(narrow), '    abcdefghij  ')
        self.assertTrue(all(cells(line) <= 5 for line in narrow))

    def test_unicode_combining_and_code_block_resizing(self):
        source = '**日本語 😀 e\u0301**\n```\n  日本語 😀\n```'
        for width in (8, 12, 80):
            with self.subTest(width=width):
                lines = body(source, width)
                self.assertTrue(all(cells(line) <= width for line in lines))
                self.assertIn('e\u0301', ''.join(lines))
                self.assertIn('日本語', ''.join(lines))

    def test_untrusted_controls_are_never_sent_to_terminal(self):
        source = '\x1b[31mred\x1b[0m\x07\x9b2J\u202ereversed'
        rendered = ''.join(body(source))
        for control in ('\x1b', '\x07', '\x9b', '\u202e'):
            self.assertNotIn(control, rendered)
        self.assertIn('red', rendered)
        self.assertIn('?', rendered)
        self.assertEqual(safe_text('a\tb'), 'a   b')

    def test_role_and_markdown_metadata_survive_cache_scroll_resize(self):
        messages = [{'role': role, 'content': '**bold** and *italic* `code`\n## Heading\n  - list'}
                    for role in ('user', 'assistant', 'notice', 'tool', 'error')]
        original = deepcopy(messages)
        transcript = ChatTranscript(messages)
        expected = transcript.wrapped_lines(18, ui.wrap_chat_line)
        with patch('chat_transcript.render_message', side_effect=AssertionError('cached reparse')):
            for _ in range(20):
                self.assertIs(transcript.wrapped_lines(18, ui.wrap_chat_line), expected)
        resized = transcript.wrapped_lines(40, ui.wrap_chat_line)
        self.assertEqual({line.role for line in resized}, {'user', 'assistant', 'notice', 'tool', 'error'})
        self.assertTrue(any(flags & BOLD for line in resized for _, flags in line.runs))
        self.assertEqual([dict(row) for row in transcript], original)
        self.assertEqual(messages, original)


class SpeakerPresentationTests(unittest.TestCase):
    def draw(self, nav, messages, offset=10**9):
        return ui.chat_panel(nav, messages, TextField('draft'), offset, 'Ready', True)

    def test_muted_palette_colors_and_initialization_are_cached(self):
        nav = SimpleNamespace()
        with patch.object(ui.curses, 'has_colors', return_value=True), \
             patch.object(ui.curses, 'can_change_color', return_value=True), \
             patch.object(ui.curses, 'COLORS', 256, create=True), \
             patch.object(ui.curses, 'COLOR_PAIRS', 256, create=True), \
             patch.object(ui.curses, 'tigetstr', return_value=b'italic'), \
             patch.object(ui.curses, 'init_color') as color, patch.object(ui.curses, 'init_pair') as pair, \
             patch.object(ui.curses, 'color_pair', side_effect=lambda n: n << 8):
            palette = ui._chat_colors(nav)
            self.assertNotEqual(palette['user_label'], palette['assistant_label'])
            self.assertNotEqual(palette['user'], palette['assistant'])
            self.assertNotEqual(palette['tool'], palette['assistant'])
            self.assertNotEqual(palette['error'], palette['tool'])
            self.assertIs(ui._chat_colors(nav), palette)
            self.assertEqual(color.call_count, 6)
            self.assertEqual(pair.call_count, 7)
            pair.assert_called_with(8,ui.curses.COLOR_BLACK,ui.curses.COLOR_GREEN)

    def test_limited_color_and_monochrome_fallbacks(self):
        for colors, pairs, enabled in ((8, 8, True), (0, 0, False)):
            with self.subTest(colors=colors), patch.object(ui.curses, 'has_colors', return_value=enabled), \
                 patch.object(ui.curses, 'can_change_color', return_value=False), \
                 patch.object(ui.curses, 'COLORS', colors, create=True), \
                 patch.object(ui.curses, 'COLOR_PAIRS', pairs, create=True), \
                 patch.object(ui.curses, 'tigetstr', return_value=None), \
                 patch.object(ui.curses, 'init_pair') as pair, \
                 patch.object(ui.curses, 'color_pair', side_effect=lambda n: n << 8):
                palette = ui._chat_colors(SimpleNamespace())
                self.assertEqual(palette['italic'], ui.curses.A_UNDERLINE)
                self.assertNotEqual(palette['user_label'], palette['assistant_label'])
                self.assertTrue(palette['error_label'] & ui.curses.A_BOLD)
                self.assertEqual(pair.call_count, 6 if enabled else 0)

    def test_short_long_narrow_wide_scrolled_and_cached_draws(self):
        for width in (12, 24, 80, 160):
            for count in (3, 300):
                with self.subTest(width=width, count=count):
                    messages = [{'role': ('user', 'assistant', 'notice', 'tool', 'error')[i % 5],
                                 'content': '**Formatted** 日本語 *text*\n```\n  code()\n```'} for i in range(count)]
                    transcript = ChatTranscript(messages)
                    screen = Screen(width=width)
                    nav = SimpleNamespace(screen=screen, draw=lambda *a, **k: screen.output.clear())
                    with patch.object(ui.curses, 'has_colors', return_value=False):
                        self.draw(nav, transcript)
                        capacity = max(1, width - 2 - (int(width * .35) if width >= 60 else 1) - 3)
                        cached = transcript.wrapped_lines(capacity, ui.wrap_chat_line)
                        with patch('chat_transcript.render_message', side_effect=AssertionError('redraw reparse')):
                            offset, visible = self.draw(nav, transcript, 1)
                            self.assertEqual(offset, min(1, max(0, len(cached) - visible)))
                            self.assertIs(transcript.wrapped_lines(capacity, ui.wrap_chat_line), cached)
                        screen.width = width + 7
                        self.draw(nav, transcript, 1)
                    self.assertTrue(any(row[2] in ('>', '|', '!') for row in screen.output))
                    self.assertTrue(all('\x1b' not in row[2] for row in screen.output))
                    self.assertEqual([dict(row) for row in transcript], messages)


if __name__ == '__main__':
    unittest.main()
