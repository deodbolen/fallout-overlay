"""Mode preference UI and admission guards; no real terminal or network."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yes_man_execution_mode_store as store
import yes_man_execution as execution
import yes_man_ui as ui
import test_yes_man_thinking as thinking
import test_yes_man_delivery_reporting as delivery


class ExecutionModeUITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.patch = patch.object(store, 'config_dir', return_value=self.directory)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def nav(self, choice=2):
        return SimpleNamespace(menu=Mock(return_value=choice), message='')

    def test_legacy_labels_and_cancel_are_read_only(self):
        nav = self.nav()
        ui.configure_execution_mode(nav)
        self.assertEqual(nav.menu.call_args.args[1], ['Standard [Saved]', 'Policy (Experimental)', 'Cancel'])
        self.assertIn('Runtime: Standard available', nav.menu.call_args.kwargs['detail'])
        self.assertIn(ui.POLICY_UNAVAILABLE, nav.menu.call_args.kwargs['detail'])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_explicit_choices_round_trip_without_touching_other_files(self):
        originals = {'yes-man.json': b'{"api_key":"private","profiles":[]}',
                     'mcp-servers.json': b'{"permissions":"unchanged"}', 'history.json': b'[]'}
        for name, content in originals.items(): (self.directory/name).write_bytes(content)
        with patch('yes_man.reply') as reply:
            for choice, mode in ((1, 'policy'), (0, 'standard')):
                nav = self.nav(choice)
                ui.configure_execution_mode(nav)
                self.assertEqual(store.load(), {'execution_mode': mode})
                reopened = self.nav()
                ui.configure_execution_mode(reopened)
                self.assertIn('[Saved]', reopened.menu.call_args.args[1][choice])
                if mode == 'policy': self.assertIn(ui.POLICY_UNAVAILABLE, nav.message)
            reply.assert_not_called()
        for name, content in originals.items(): self.assertEqual((self.directory/name).read_bytes(), content)
        self.assertEqual(set(store.load()), {'execution_mode'})

    def test_stale_selection_is_rejected_without_retry(self):
        nav = self.nav()
        def concurrent_edit(*args, **kwargs):
            store.save({'execution_mode': 'policy'})
            return 0
        nav.menu.side_effect = concurrent_edit
        ui.configure_execution_mode(nav)
        self.assertIn('changed elsewhere', nav.message)
        self.assertEqual(store.load()['execution_mode'], 'policy')

    def test_corrupt_storage_is_not_reset_or_exposed(self):
        path = self.directory/store.FILENAME
        raw = b'{"execution_mode":"secret-unsupported-value"}'
        path.write_bytes(raw)
        nav = self.nav(0)
        ui.configure_execution_mode(nav)
        nav.menu.assert_not_called()
        self.assertEqual(nav.message, ui.MODE_CONFIGURATION_ERROR)
        self.assertEqual(path.read_bytes(), raw)
        with self.assertRaisesRegex(ValueError, 'invalid or unreadable'):
            ui._begin_request(nav)
        self.assertNotIn('secret', nav.message)

    def test_policy_chat_never_enters_standard_pipeline(self):
        store.save({'execution_mode': 'policy'})
        with patch.object(execution, 'policy_reply', return_value='Controlled Policy answer') as policy:
            nav, frames, contexts, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['h', 'i', '\n', 'finish', '\x00', '\x1b'])
        policy.assert_called_once()
        self.assertEqual(calls, 0)
        self.assertEqual(contexts[0].execution_mode, 'policy')
        self.assertIs(policy.call_args.kwargs['context'], contexts[0])
        self.assertIn({'role': 'assistant', 'content': 'Controlled Policy answer'}, frames[-1]['messages'])
        self.assertFalse(ui._execution_state(nav)['active'])

    def test_multiline_paste_and_shift_enter_submit_once_in_both_modes(self):
        for mode in ('standard','policy'):
            with self.subTest(mode=mode):
                paste='first line\n'+('x'*600)+'\nlast line'
                actions=[('paste',paste),'shift_enter','!','\n','finish','\x00','\x1b']
                with patch.object(ui.execution_mode_store,'load',return_value={'execution_mode':mode}):
                    nav, frames, contexts, calls, paste_requests=thinking.ThinkingIndicatorTests().run_chat(
                        actions,mode=mode,reply_override='answer',policy_reply_override='answer')
                self.assertEqual(nav.yes_man_messages[2],{'role':'user','content':paste+'\n!'})
                self.assertEqual(contexts[0].execution_mode,mode)
                self.assertEqual(calls,1 if mode=='standard' else 0)
                self.assertEqual(paste_requests,[0])

    def test_native_yes_man_bracketed_paste_mode_covers_menu_and_both_modes(self):
        for mode in ('standard','policy'):
            with self.subTest(mode=mode):
                output=[]
                nav=self.nav(choice=5)
                fake_stdout=SimpleNamespace(fileno=lambda:1)
                with patch.object(ui,'portrait',return_value=False), \
                     patch.object(ui.os,'isatty',return_value=True), \
                     patch.object(ui.os,'write',side_effect=lambda fd,data: output.append(data)), \
                     patch.object(ui,'_start_yes_man_discovery',return_value=None), \
                     patch.object(ui,'_collect_yes_man_discovery',return_value=None), \
                     patch('sys.stdout',fake_stdout), \
                     patch('yes_man.settings',return_value=dict(__import__('yes_man').DEFAULT,model='test')):
                    nav.menu.return_value=5
                    # The top-level run owns the mode; menu exit performs cleanup.
                    ui.run(nav)
                self.assertIn(b'\x1b[?2004h',output)
                self.assertIn(b'\x1b[?2004l',output)

    def test_active_switch_is_rejected_before_menu_and_again_before_save(self):
        nav = self.nav(1)
        state, token, _ = ui._begin_request(nav)
        ui.configure_execution_mode(nav)
        nav.menu.assert_not_called()
        self.assertEqual(nav.message, ui.MODE_BUSY)
        state['active'].discard(token)
        nav.menu.side_effect = lambda *a, **k: (state['active'].add(object()), 1)[1]
        ui.configure_execution_mode(nav)
        self.assertEqual(nav.message, ui.MODE_BUSY)
        self.assertFalse((self.directory/store.FILENAME).exists())

    def test_preference_is_bound_at_submission(self):
        nav = self.nav()
        state, token, first = ui._begin_request(nav)
        store.save({'execution_mode': 'policy'})
        self.assertEqual(first.execution_mode, 'standard')
        state['active'].discard(token)
        state, token, second = ui._begin_request(nav)
        self.assertEqual(second.execution_mode, 'policy')
        state['active'].discard(token)

    def test_invalid_mode_at_submission_preserves_draft_and_history(self):
        with patch.object(store, 'load', side_effect=[{'execution_mode': 'standard'},
                                                    ValueError('private configuration')]) as load:
            nav, frames, _, calls = thinking.ThinkingIndicatorTests().run_chat(['h', 'i', '\n', '\x1b'])
        self.assertEqual(load.call_count, 2)
        self.assertEqual(calls, 0)
        self.assertEqual(len(nav.yes_man_messages), 2)
        self.assertEqual(ui.MODE_CONFIGURATION_ERROR, frames[-1]['status'])
        self.assertFalse(ui._execution_state(nav)['active'])

    def assert_mode_mismatch_rejected(self, entry_mode, submission_mode):
        fields=[]
        text_field=ui.TextField
        def make_field(*args, **kwargs):
            field=text_field(*args, **kwargs)
            fields.append(field)
            return field
        modes=[{'execution_mode':entry_mode},{'execution_mode':submission_mode}]
        with patch.object(store, 'load', side_effect=modes) as load, \
                patch.object(ui, 'TextField', side_effect=make_field), \
                patch.object(ui, 'execute_request') as execute, \
                patch.object(execution, 'policy_reply') as policy, \
                patch.object(ui, 'terminal_mcp_approval') as approval, \
                patch('yes_man_mcp_runtime.coordinate_tool_invocation') as dispatch:
            nav, frames, contexts, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['d', 'r', 'a', 'f', 't', '\n', '\x1b'])

        self.assertEqual(load.call_count, 2)
        self.assertEqual(nav.yes_man_messages, [
            {'role':'user','content':'Earlier question'},
            {'role':'assistant','content':'Earlier answer'}])
        self.assertEqual(len(fields), 1)
        self.assertEqual(fields[0].value, 'draft')
        self.assertIn('Reopen Yes Man', frames[-1]['status'])
        self.assertEqual(contexts, [])
        self.assertEqual(calls, 0)
        self.assertFalse(ui._execution_state(nav)['active'])
        execute.assert_not_called()
        policy.assert_not_called()
        approval.assert_not_called()
        dispatch.assert_not_called()

    def test_standard_entry_policy_submission_is_rejected_without_activity(self):
        self.assert_mode_mismatch_rejected('standard', 'policy')

    def test_policy_entry_standard_submission_is_rejected_without_activity(self):
        self.assert_mode_mismatch_rejected('policy', 'standard')

    def test_invalid_mode_at_chat_entry_stops_before_rendering_or_submission(self):
        with patch.object(store, 'load', side_effect=ValueError('private configuration')) as load, \
                patch.object(ui, '_begin_request') as begin:
            nav, frames, contexts, calls = thinking.ThinkingIndicatorTests().run_chat([])
        load.assert_called_once_with()
        begin.assert_not_called()
        self.assertEqual(frames, [])
        self.assertEqual(contexts, [])
        self.assertEqual(calls, 0)
        self.assertEqual(len(nav.yes_man_messages), 2)
        self.assertEqual(nav.message, ui.MODE_CONFIGURATION_ERROR)
        self.assertNotIn('private', nav.message)
        self.assertFalse(ui._execution_state(nav)['active'])

    def test_settings_entry_preserves_connection_and_profile_actions(self):
        from browser import Navigator, SETTINGS_TABS
        nav = Navigator.__new__(Navigator)
        nav.sections = ['⚙️']
        nav.section = 0
        nav.settings_index = SETTINGS_TABS.index('LLM Connections')
        nav.screen = Mock()
        nav.screen.getmaxyx.return_value = (40, 140)
        with patch('crt_settings.running', return_value=False):
            page, _, labels, actions = nav.rows()
        self.assertEqual(labels, ['Connection settings', 'Select LLM profile', 'Yes Man execution mode', 'LLM Policies'])
        self.assertEqual(actions, [11, 15, 18, 19])
        with patch.object(ui, 'configure_execution_mode') as modes:
            nav.activate(page, 2, actions)
        modes.assert_called_once_with(nav)

    def test_cancelled_worker_blocks_selection_until_it_finishes(self):
        harness = thinking.ThinkingIndicatorTests()
        original = ui._begin_request
        captured = []
        def begin(nav, *, expected_mode=None):
            result = original(nav, expected_mode=expected_mode)
            captured.append(nav)
            return result
        original_cancel = ui.RequestContext.cancel
        def cancel(context):
            original_cancel(context)
            if captured:
                ui.configure_execution_mode(captured[-1])
                self.assertEqual(captured[-1].message, ui.MODE_BUSY)
        with patch.object(ui, '_begin_request', side_effect=begin), patch.object(ui.RequestContext, 'cancel', cancel):
            nav, _, _, calls = harness.run_chat(['h', 'i', '\n', '\x1b'])
        self.assertEqual(calls, 0)
        self.assertFalse(ui._execution_state(nav)['active'])
        nav.menu = Mock(return_value=1)
        ui.configure_execution_mode(nav)
        self.assertEqual(store.load()['execution_mode'], 'policy')

    def test_standard_success_error_and_timeout_release_activity(self):
        for response in ('Answer', ValueError('Failed'), TimeoutError('Timed out')):
            nav, _, _, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['h', 'i', '\n', 'finish', '\x00', '\x1b'], response)
            self.assertEqual(calls, 1)
            self.assertFalse(ui._execution_state(nav)['active'])
            self.assertFalse(ui._execution_state(nav)['uncertain'])

    def test_unconfirmed_mcp_delivery_blocks_switch_not_standard(self):
        for outcome, uncertain in ((None, False), ({'ok': False}, True)):
            nav, _ = delivery.DeliveryReportingTests().run_chat(outcome)
            state = ui._execution_state(nav)
            self.assertFalse(state['active'])
            self.assertEqual(state['uncertain'], uncertain)
            nav.menu = Mock(return_value=2)
            ui.configure_execution_mode(nav)
            if uncertain:
                nav.menu.assert_not_called()
                self.assertEqual(nav.message, ui.MODE_UNCERTAIN)
                _, token, _ = ui._begin_request(nav)
                state['active'].discard(token)
            else: nav.menu.assert_called_once()

    def test_save_failure_preserves_preference_and_sanitizes_error(self):
        nav = self.nav(1)
        with patch.object(store, 'save', side_effect=OSError('private-key')):
            ui.configure_execution_mode(nav)
        self.assertNotIn('private-key', nav.message)
        self.assertEqual(store.load()['execution_mode'], 'standard')

    def test_yes_man_menu_keeps_profile_selection_and_adds_mode(self):
        nav = self.nav()
        nav.menu.side_effect = [2, 3, 4, 5]
        context = ui.RequestContext()
        with patch.object(ui, '_start_yes_man_discovery', return_value={'context': context}), \
                patch.object(ui, '_collect_yes_man_discovery'), patch.object(ui, 'select_profile') as profiles, \
                patch.object(ui, 'configure_execution_mode') as modes, \
                patch('yes_man_prompt_debugger_ui.run') as debugger:
            ui.run(nav)
        profiles.assert_called_once_with(nav)
        modes.assert_called_once_with(nav)
        debugger.assert_called_once_with(nav)
        self.assertEqual(nav.menu.call_count, 4)
        self.assertEqual(nav.menu.call_args.args[1],
                         ['Chat', 'New conversation', 'Select LLM profile', 'Execution mode', 'Prompt Debugger', 'Back'])
        self.assertTrue(context.is_cancelled())


if __name__ == '__main__': unittest.main()
