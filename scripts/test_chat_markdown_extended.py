"""Additional display-only Markdown formats and cache regressions."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from chat_markdown import STRIKE, LINK, BOLD, CODE
from chat_transcript import ChatTranscript
from test_chat_presentation import body, Screen
from text_entry import cells, TextField
import yes_man_ui as ui


class ExtendedMarkdownTests(unittest.TestCase):
    def test_strike_nested_and_unmatched(self):
        line = body('~~old **bold** `literal`~~ new')[0]
        self.assertEqual(line, 'old bold literal new')
        self.assertTrue(any(text == 'bold' and flags & STRIKE and flags & BOLD for text, flags in line.runs))
        self.assertTrue(any(text == 'literal' and flags & STRIKE and flags & CODE for text, flags in line.runs))
        for source, expected in [('~~unfinished', '~~unfinished'),
                                 (r'\~\~literal\~\~', '~~literal~~'),
                                 ('`~~literal~~`', '~~literal~~')]:
            self.assertEqual(body(source)[0], expected)

    def test_links_nested_styles_and_balanced_parentheses(self):
        line = body('[**Docs**](https://example.com/a_(b))')[0]
        self.assertEqual(line, 'Docs (https://example.com/a_(b))')
        self.assertTrue(all(flags & LINK for _, flags in line.runs))
        self.assertTrue(line.runs[0][1] & BOLD)
        for source in ('[label](unfinished', '[label](bad destination)', '[label]', '[]()'):
            self.assertEqual(body(source)[0], source)
        self.assertEqual(body('`[label](url)`')[0], '[label](url)')

    def test_controls_in_links_and_visible_wrapping(self):
        lines = body('[日本語](https://example.com/\x1b]8;;bad\x07)', 12)
        self.assertTrue(all(cells(line) <= 12 for line in lines))
        self.assertNotIn('\x1b', ''.join(lines))
        self.assertNotIn('\x07', ''.join(lines))
        self.assertIn('https://', ''.join(lines))

    def test_strike_fallback_and_links_reach_curses_as_attributes(self):
        screen = Screen(width=120)
        nav = SimpleNamespace(screen=screen, draw=lambda *a, **k: screen.output.clear())
        messages = ChatTranscript([{'role': 'assistant', 'content': '~~deleted~~ [Docs](https://example.com)'}])
        with patch.object(ui.curses, 'has_colors', return_value=False), \
             patch.object(ui.curses, 'A_STRIKEOUT', 0, create=True):
            ui.chat_panel(nav, messages, TextField(), 0, 'Ready', True)
        deleted = next(call for call in screen.output if call[2] == 'deleted')
        self.assertTrue(deleted[-1] & ui.curses.A_DIM)
        self.assertTrue(deleted[-1] & ui.curses.A_UNDERLINE)
        link = next(call for call in screen.output if call[2] == 'Docs (https://example.com)')
        self.assertTrue(link[-1] & ui.curses.A_UNDERLINE)

    def test_existing_quotes_headings_and_fences_remain_display_only(self):
        source = '> **quoted**\n## Heading\n```\n~~literal~~ [label](url)\n```'
        self.assertEqual(list(map(str, body(source))),
                         ['> quoted', 'Heading', '~~literal~~ [label](url)'])

    def test_tasks_ascii_hanging_indent_and_code(self):
        for marker, expected in (('[x]', '[X]'), ('[X]', '[X]'), ('[ ]', '[ ]')):
            lines = body(marker + ' **one two three four**', 13)
            self.assertEqual(lines[0], expected + ' one two')
            self.assertTrue(str(lines[1]).startswith('    '))
            self.assertTrue(all(cells(line) <= 13 for line in lines))
        self.assertEqual(body('  - [x] Done')[0], '  - [X] Done')
        self.assertEqual(body('[q] unchanged')[0], '[q] unchanged')
        self.assertEqual(body('```\n[x] literal\n```')[0], '[x] literal')

    def test_tables_alignment_and_styling(self):
        lines = body('| Name | Qty | Mood |\n| :--- | ---: | :---: |\n| **日本語** | 2 | ~~old~~ |\n| Bob | 100 | good |', 60)
        self.assertEqual(lines[1], '-------+-----+-----')
        self.assertEqual(lines[2], '日本語 |   2 | old ')
        self.assertEqual(lines[3], 'Bob    | 100 | good')
        self.assertTrue(any(flags & BOLD for _, flags in lines[2].runs))
        self.assertTrue(any(flags & STRIKE for _, flags in lines[2].runs))
        self.assertTrue(all(cells(line) <= 60 for line in lines))

    def test_narrow_tables_preserve_values_unicode_and_headers(self):
        source = '| Language | Description |\n| --- | --- |\n| 日本語 | **one two three** 😀 |'
        for width in (4, 12, 24, 80):
            lines = body(source, width)
            self.assertTrue(all(cells(line) <= width for line in lines))
            flat = ''.join(lines)
            self.assertIn('日本語', flat)
            self.assertIn('one two three', flat)
            self.assertIn('😀', flat)
        self.assertIn('Language:', ''.join(body(source, 12)))

    def test_escaped_pipes_code_and_malformed_tables(self):
        lines = body('| A | B |\n| --- | --- |\n| a\\|b | `c|d` |\nnot a table\n| malformed |', 60)
        self.assertEqual(lines[2], 'a|b | c|d')
        self.assertIn('not a table', lines)
        self.assertIn('| malformed |', lines)
        self.assertEqual(body('| A | B |\n| -- | --- |')[1], '| -- | --- |')
        self.assertEqual(body('```\n| A | B |\n| --- | --- |\n```')[0], '| A | B |')

    def test_cache_edit_append_clear_resize_scroll_and_source(self):
        content = '~~old~~ [Docs](https://example.com)\n- [x] done\n| A | B |\n| --- | --- |\n| 日本語 | **value** |'
        messages = [{'role': 'assistant', 'content': content} for _ in range(100)]
        original = deepcopy(messages)
        transcript = ChatTranscript(messages)
        screen = Screen(width=80)
        nav = SimpleNamespace(screen=screen, draw=lambda *a, **k: screen.output.clear())
        with patch.object(ui.curses, 'has_colors', return_value=False):
            ui.chat_panel(nav, transcript, TextField(), 0, 'Ready', True)
            with patch('chat_transcript.render_message', side_effect=AssertionError('cached redraw parsed history')):
                for offset in (0, 1, 10, 50):
                    self.assertEqual(ui.chat_panel(nav, transcript, TextField('typing'), offset, 'Ready', True)[0], offset)
            screen.width = 24
            ui.chat_panel(nav, transcript, TextField(), 0, 'Ready', True)
            transcript[0]['content'] = '~~changed~~'
            self.assertIn('changed', transcript.wrapped_lines(20, ui.wrap_chat_line))
            transcript.append({'role': 'user', 'content': '[ ] new'})
            self.assertIn('[ ] new', transcript.wrapped_lines(20, ui.wrap_chat_line))
            transcript.clear()
            self.assertEqual(transcript.wrapped_lines(20, ui.wrap_chat_line), [])
        self.assertEqual(messages, original)


if __name__ == '__main__': unittest.main()
