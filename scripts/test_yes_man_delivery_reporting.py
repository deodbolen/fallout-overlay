"""Exercise the real chat reporting path with mocked IPC/model operations."""
from contextlib import ExitStack
from copy import deepcopy
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yes_man
import yes_man_ui
from yes_man_mcp_runtime import eligible_tools, model_tool_definitions


class DeliveryReportingTests(unittest.TestCase):
    def run_chat(self, outcome, show_response=False):
        config = dict(yes_man.DEFAULT, model='test-model', api_key='test-secret', search_enabled=False)
        server = {'id': 'test-server', 'name': 'Test server', 'transport': 'streamable-http',
                  'url': 'https://mcp.example/mcp', 'enabled': True,
                  'tool_permissions': {'health': {'enabled': True, 'approval': 'always_allow'}}}
        tools = [{'name': 'health', 'description': 'Read health', 'inputSchema': {'type': 'object'}}]
        model_name = model_tool_definitions(eligible_tools(server, tools))[0]['definition']['function']['name']
        call = {'role': 'assistant', 'content': '', 'tool_calls': [{
            'id': 'call_1', 'type': 'function', 'function': {'name': model_name, 'arguments': '{}'}}]}
        if outcome is None:
            outcome = {'ok': True, 'tool_message': yes_man.format_mcp_tool_result({
                'status': 'success', 'invocation_id': 'test-invocation', 'call_index': 0,
                'model_tool_name': model_name, 'tool_call_id': 'call_1',
                'result': {'content': [{'type': 'text', 'text': 'Health is good.'}]}}, 'OpenAI compatible')}
        screen = Mock()
        screen.getmaxyx.return_value = (40, 120)
        nav = SimpleNamespace(screen=screen, yes_man_messages=[], yes_man_mcp_discovered={
            server['id']: {'connection_identity': yes_man_ui._mcp_discovery_identity(server), 'tools': tools}})

        def immediate_thread(*, target, daemon):
            return SimpleNamespace(start=target)

        with ExitStack() as stack:
            stack.enter_context(patch.object(yes_man_ui.execution_mode_store, 'load',
                                            return_value={'execution_mode': 'standard'}))
            stack.enter_context(patch.dict('os.environ', {'FALLOUT_EMBEDDED_SOCKET': '/unused/mock.sock'}))
            stack.enter_context(patch('yes_man.settings', return_value=config))
            stack.enter_context(patch('navigator_settings.see_mcp_response', return_value=show_response))
            stack.enter_context(patch('mcp_servers.load', return_value={'schema_version': 1, 'servers': [server]}))
            stack.enter_context(patch('yes_man_ui._collect_yes_man_discovery', return_value=None))
            stack.enter_context(patch('yes_man_ui._exit_requested', threading.Event()))
            stack.enter_context(patch('yes_man_ui.install_exit_handler'))
            stack.enter_context(patch('yes_man_ui.portrait', return_value=True))
            stack.enter_context(patch('yes_man_ui.cursor'))
            stack.enter_context(patch('yes_man_ui.curses.mousemask', return_value=(0, 0)))
            stack.enter_context(patch('yes_man_ui.chat_panel', return_value=(0, 20)))
            stack.enter_context(patch('yes_man_ui.read_key', side_effect=['h', 'i', '\n', '\x1b']))
            stack.enter_context(patch('yes_man_ui.threading.Thread', side_effect=immediate_thread))
            stack.enter_context(patch('embedded_client.request', return_value={'single_tool_response': True, 'terminal_approval': True}))
            bridge = stack.enter_context(patch('embedded_client.mcp_tool_response', return_value=deepcopy(outcome)))
            completion = stack.enter_context(patch('yes_man._completion', side_effect=[call, {'content': 'All good.'}]))
            yes_man_ui.chat(nav)
            bridge.assert_called_once()
            completion_calls = completion.call_count
            if outcome.get('ok') is True:
                self.assertEqual(completion.call_args.args[1][-1],outcome['tool_message'])
        return nav, completion_calls

    def test_successful_delivery_hides_raw_result_by_default_and_keeps_answer(self):
        nav, calls = self.run_chat(None)
        self.assertEqual(calls, 2)
        self.assertFalse([row for row in nav.yes_man_display_messages if row['role'] == 'error'])
        self.assertFalse(any('Health is good.' in row['content'] for row in nav.yes_man_display_messages))
        tool_entries = [row for row in nav.yes_man_display_messages if row['role'] == 'tool']
        self.assertEqual(len(tool_entries), 2)
        self.assertIn('requested. Waiting for approval or execution.', tool_entries[0]['content'])
        self.assertEqual(tool_entries[1]['content'],'health: success')
        self.assertTrue(all(row['_hidden'] for row in tool_entries))
        self.assertEqual(nav.yes_man_messages[-1], {'role': 'assistant', 'content': 'All good.'})
        self.assertFalse(any(row['role'] == 'notice' and row['content'] == 'Yes Man is thinking…'
                             for row in nav.yes_man_display_messages))

    def test_opt_in_shows_raw_response_without_changing_model_continuation(self):
        nav,calls=self.run_chat(None,show_response=True)
        self.assertEqual(calls,2)
        self.assertTrue(any('Health is good.' in row['content'] for row in nav.yes_man_display_messages))
        self.assertFalse(any(row.get('_hidden') for row in nav.yes_man_display_messages))
        self.assertEqual(nav.yes_man_messages[-1],{'role':'assistant','content':'All good.'})

    def test_raw_error_content_and_structured_data_are_also_opt_in(self):
        outcome={'ok':True,'tool_message':yes_man.format_mcp_tool_result({
            'status':'success','invocation_id':'test','call_index':0,
            'model_tool_name':'mcp_'+'a'*52,'tool_call_id':'call_1',
            'result':{'isError':True,'content':[{'type':'text','text':'Raw server error detail'}],
                      'structuredContent':{'raw_detail':42}}},'OpenAI compatible')}
        for enabled in (False,True):
            nav,_=self.run_chat(outcome,show_response=enabled)
            text='\n'.join(row['content'] for row in nav.yes_man_display_messages)
            self.assertIn('health: error',text)
            self.assertEqual('Raw server error detail' in text,enabled)
            self.assertEqual('raw_detail' in text,enabled)
            failure=next(row for row in nav.yes_man_display_messages if row.get('_mcp_status')=='error')
            self.assertFalse(failure['_hidden'])

    def test_sanitized_delivery_errors_appear_once_with_warning(self):
        for detail in ('MCP result exceeds the navigator bridge limit or could not be returned.',
                       'MCP response could not be handled or formatted.',
                       'MCP response bridge could not start.'):
            with self.subTest(detail=detail):
                nav, calls = self.run_chat({'ok': False, 'error': detail})
                errors = [row['content'] for row in nav.yes_man_display_messages if row['role'] == 'error']
                self.assertEqual(calls, 1)
                self.assertEqual(len(errors), 1)
                self.assertIn(detail, errors[0])
                self.assertIn('Execution outcome may be unknown; no retry was attempted.', errors[0])
                self.assertFalse(any(row['role'] == 'error' for row in nav.yes_man_messages))

    def test_missing_or_nonstring_error_uses_one_safe_fallback(self):
        for outcome in ({'ok': False}, {'ok': False, 'error': None}, {'ok': False, 'error': {'secret': 'test-secret'}}):
            with self.subTest(outcome=outcome):
                nav, calls = self.run_chat(outcome)
                errors = [row['content'] for row in nav.yes_man_display_messages if row['role'] == 'error']
                self.assertEqual(calls, 1)
                self.assertEqual(errors, ['MCP response could not be returned. Execution outcome may be unknown; no retry was attempted.'])

    def test_arbitrary_unsanitized_error_is_not_displayed(self):
        nav, _ = self.run_chat({'ok': False, 'error': 'Server exception includes test-secret https://private.example'})
        errors = [row['content'] for row in nav.yes_man_display_messages if row['role'] == 'error']
        self.assertEqual(len(errors), 1)
        self.assertNotIn('test-secret', errors[0])
        self.assertNotIn('private.example', errors[0])


if __name__ == '__main__':
    unittest.main()
