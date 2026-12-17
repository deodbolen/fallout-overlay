"""Request-scoped thinking UI lifecycle; no GTK, network, or MCP execution."""
from contextlib import ExitStack
from copy import deepcopy
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yes_man
import yes_man_ui as ui
from yes_man_request import RequestCancelled
from chat_transcript import ChatTranscript
from text_entry import TextField


class ThinkingIndicatorTests(unittest.TestCase):
    def setUp(self):
        mode_loader = patch.object(ui.execution_mode_store, 'load',
                                   return_value={'execution_mode': 'standard'})
        mode_loader.start()
        self.addCleanup(mode_loader.stop)

    def run_chat(self, actions, response='New answer', *, expected_notices=(), mode='standard',
                 reply_override=None, policy_reply_override=None):
        history = [{'role': 'user', 'content': 'Earlier question'},
                   {'role': 'assistant', 'content': 'Earlier answer'}]
        # Identical text can be legitimate historical data. It must not be
        # selected for deletion merely because it resembles an old indicator.
        legitimate = {'role': 'notice', 'content': 'Yes Man is thinking…'}
        screen = Mock()
        screen.getmaxyx.return_value = (40, 120)
        nav = SimpleNamespace(screen=screen, yes_man_messages=deepcopy(history))
        nav.yes_man_display_source = nav.yes_man_messages
        nav.yes_man_display_messages = ChatTranscript(history + [legitimate])
        jobs = []
        frames = []
        contexts = []
        paste_request_counts=[]
        script = iter(actions)

        def deferred_thread(*, target, daemon):
            return SimpleNamespace(start=lambda: jobs.append(target))

        def panel(nav, transcript, field, offset, status, native, *args, thinking_context=None):
            active = thinking_context is not None and not thinking_context.is_cancelled()
            if active and (not contexts or contexts[-1] is not thinking_context):
                contexts.append(thinking_context)
            frames.append({'thinking': active, 'messages': [dict(row) for row in transcript], 'status': status})
            return 0, 20

        def read(*args):
            action = next(script)
            if action in ('finish', 'cancel'):
                if action == 'cancel': contexts[-1].cancel()
                jobs.pop(0)()
                return '\x00'
            return action

        with ExitStack() as stack:
            stack.enter_context(patch('yes_man.settings', return_value=dict(yes_man.DEFAULT, model='test', search_enabled=False)))
            stack.enter_context(patch('yes_man_ui._collect_yes_man_discovery', return_value=None))
            stack.enter_context(patch('yes_man_ui._exit_requested', threading.Event()))
            stack.enter_context(patch('yes_man_ui.install_exit_handler'))
            stack.enter_context(patch('yes_man_ui.portrait', return_value=True))
            stack.enter_context(patch('yes_man_ui.cursor'))
            stack.enter_context(patch('yes_man_ui.curses.mousemask', return_value=(0, 0)))
            stack.enter_context(patch('yes_man_ui.chat_panel', side_effect=panel))
            if any(isinstance(action,tuple) and action and action[0]=='paste' for action in actions):
                def read_terminal(screen,*args):
                    action=read(*args)
                    if isinstance(action,tuple) and action and action[0]=='paste':
                        paste_screen=Mock()
                        paste_screen.get_wch.side_effect=list('\x1b[200~'+action[1]+'\x1b[201~')
                        from navigator_input import read_key as decode_key
                        event=decode_key(paste_screen,*args)
                        if not (isinstance(event,tuple) and event[0]=='paste'):
                            raise AssertionError('Bracketed paste was not decoded as one event')
                        if len(jobs): raise AssertionError('Pasting started an LLM worker')
                        paste_request_counts.append(0)
                        return event
                    return action
                stack.enter_context(patch('yes_man_ui.read_key',side_effect=read_terminal))
            else:
                stack.enter_context(patch('yes_man_ui.read_key', side_effect=read))
            stack.enter_context(patch('yes_man_ui.threading.Thread', side_effect=deferred_thread))
            options = {'side_effect': response} if isinstance(response, (Exception, list)) else {'return_value': response}
            reply = stack.enter_context(patch('yes_man.reply', **options))
            if reply_override is not None:
                reply.side_effect=None
                reply.return_value=reply_override
            if policy_reply_override is not None: stack.enter_context(patch('yes_man_execution.policy_reply',return_value=policy_reply_override))
            if mode!='standard': stack.enter_context(patch('yes_man_ui.execution_mode_store.load',return_value={'execution_mode':mode}))
            ui.chat(nav)
            # Complete any abandoned worker after exit: cancellation must stop
            # it publishing a late response or a new thinking entry.
            for job in jobs: job()
            calls = reply.call_count
        self.assertEqual(nav.yes_man_messages[:2], history)
        # Callers must enumerate exact additional notices; retain the original
        # indicator-like historical notice and reject all unexpected notices.
        self.assertEqual([row for row in nav.yes_man_display_messages if row['role'] == 'notice'],
                         [legitimate] + deepcopy(list(expected_notices)))
        if paste_request_counts:
            return nav, frames, contexts, calls, paste_request_counts
        return nav, frames, contexts, calls

    def test_success_removes_only_the_request_indicator(self):
        nav, frames, contexts, calls = self.run_chat(['h', 'i', '\n', 'finish', '\x00', '\x1b'])
        self.assertTrue(any(frame['thinking'] for frame in frames))
        self.assertFalse(frames[-1]['thinking'])
        self.assertEqual(calls, 1)
        self.assertEqual(nav.yes_man_messages[-1], {'role': 'assistant', 'content': 'New answer'})
        self.assertIn({'role': 'assistant', 'content': 'New answer'}, frames[-1]['messages'])

    def test_error_and_timeout_remove_indicator_without_retry(self):
        for error in (ValueError('Request failed.'), TimeoutError('Model request timed out.')):
            with self.subTest(kind=type(error).__name__):
                nav, frames, _, calls = self.run_chat(['h', 'i', '\n', 'finish', '\x00', '\x1b'], error)
                self.assertTrue(any(frame['thinking'] for frame in frames))
                self.assertFalse(frames[-1]['thinking'])
                self.assertEqual(calls, 1)
                self.assertEqual([row['content'] for row in nav.yes_man_display_messages if row['role'] == 'error'], [str(error)])

    def test_cancelled_request_and_exit_leave_no_orphan(self):
        for ending in (['cancel', '\x00', '\x1b'], ['\x1b']):
            with self.subTest(ending=ending):
                nav, frames, contexts, calls = self.run_chat(['h', 'i', '\n'] + ending)
                self.assertTrue(any(frame['thinking'] for frame in frames))
                self.assertTrue(contexts[-1].is_cancelled())
                self.assertEqual(calls, 0)
                self.assertFalse(any(row['role'] == 'error' for row in nav.yes_man_display_messages))
                if ending[0] == 'cancel':
                    self.assertFalse(frames[-1]['thinking'])
                    self.assertNotIn('thinking', frames[-1]['status'])

    def test_sequential_requests_have_distinct_indicator_owners(self):
        actions = ['h', 'i', '\n', 'finish', '\x00', 'n', 'e', 'x', 't', '\n', 'finish', '\x00', '\x1b']
        nav, frames, contexts, calls = self.run_chat(actions, ['First answer', 'Second answer'])
        self.assertEqual(calls, 2)
        self.assertEqual(len(contexts), 2)
        self.assertIsNot(contexts[0], contexts[1])
        self.assertFalse(frames[-1]['thinking'])
        self.assertEqual([row['content'] for row in nav.yes_man_messages if row['role'] == 'assistant'],
                         ['Earlier answer', 'First answer', 'Second answer'])

    def test_worker_cancellation_exception_marks_request_cancelled(self):
        nav, frames, contexts, calls = self.run_chat(
            ['h', 'i', '\n', 'finish', '\x00', '\x1b'], RequestCancelled('Cancelled'))
        self.assertEqual(calls, 1)
        self.assertTrue(contexts[-1].is_cancelled())
        self.assertFalse(frames[-1]['thinking'])
        self.assertFalse(any(row['role'] == 'error' for row in nav.yes_man_display_messages))

    def test_transient_tail_disappears_without_stale_cached_lines(self):
        class Screen:
            def __init__(self): self.output = []
            def getmaxyx(self): return 40, 120
            def addnstr(self, *args): self.output.append(args)
            def move(self, *args): pass
            def refresh(self): pass
        screen = Screen()
        nav = SimpleNamespace(screen=screen, draw=lambda *a, **k: screen.output.clear())
        transcript = ChatTranscript([{'role': 'assistant', 'content': 'actual answer '+str(i)} for i in range(80)])
        context = ui.RequestContext()
        field = TextField('draft')
        with patch.object(ui.curses, 'color_pair', return_value=0), patch.object(ui.curses, 'has_colors', return_value=False):
            ui.chat_panel(nav, transcript, field, 10**9, 'Ready', True)
            width = 120 - int(120 * .35) - 5
            cached = transcript.wrapped_lines(width, ui.wrap_chat_line)
            before = list(cached)
            active_offset, visible = ui.chat_panel(nav, transcript, field, 10**9, 'Ready', True, thinking_context=context)
            self.assertTrue(any('Yes Man is thinking…' in row[2] for row in screen.output))
            context.cancel()
            with patch.object(ui, 'wrap_chat_line', side_effect=AssertionError('cached transcript rewrapped')):
                offset, _ = ui.chat_panel(nav, transcript, field, active_offset, 'Ready', True, thinking_context=context)
                self.assertEqual(offset, max(0, len(before) - visible))
                self.assertFalse(any('Yes Man is thinking…' in row[2] for row in screen.output))
                ui.chat_panel(nav, transcript, field, offset, 'Ready', True)
            self.assertIs(transcript.wrapped_lines(width, ui.wrap_chat_line), cached)
            self.assertEqual(cached, before)
            self.assertEqual(len(transcript), 80)


if __name__ == '__main__':
    unittest.main()
