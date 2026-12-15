"""Bound routing and live worker isolation using mocked model/terminal I/O."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import yes_man_execution as execution
import yes_man_execution_mode_store as store
from yes_man_request import RequestContext, RequestCancelled
import yes_man_ui as ui
import test_yes_man_thinking as thinking
import test_yes_man_delivery_reporting as delivery


class ExecutionRoutingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        patcher = patch.object(store, 'config_dir', return_value=self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_context_default_immutable_mode_and_identity(self):
        context = RequestContext()
        self.assertEqual(context.execution_mode, 'standard')
        self.assertIsNot(context, RequestContext())
        with self.assertRaises(FrozenInstanceError): context.execution_mode = 'policy'
        with self.assertRaises(FrozenInstanceError): del context.execution_mode
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(lambda _: context.cancel(), range(16)))
        self.assertTrue(context.is_cancelled())
        with self.assertRaises(RequestCancelled): context.raise_if_cancelled()
        self.assertEqual(context.execution_mode, 'standard')

    def test_invalid_bindings_are_not_coerced(self):
        for mode in (None, '', 'STANDARD', ' policy', 0, True, {}, []):
            with self.subTest(mode=mode), self.assertRaises(ValueError): RequestContext(mode)

    def test_standard_routes_original_inputs_once_and_ignores_mode_in_llm_config(self):
        config = {'execution_mode': 'policy', 'api_key': 'test-private'}
        messages = [{'role': 'user', 'content': 'Hello'}]
        context = RequestContext()
        handler = Mock()
        with patch('yes_man.reply', return_value='Answer') as reply, \
                patch.object(execution, 'policy_reply') as policy, patch.object(store, 'load') as load:
            self.assertEqual(execution.execute_request(config, messages, context=context,
                                                      mcp_response_handler=handler), 'Answer')
        reply.assert_called_once_with(config, messages, context=context, mcp_response_handler=handler)
        self.assertIs(reply.call_args.args[0], config)
        self.assertIs(reply.call_args.args[1], messages)
        policy.assert_not_called()
        load.assert_not_called()

    def test_policy_success_uses_bound_policy_route_without_standard_or_tools(self):
        context = RequestContext('policy')
        config = {}; messages = [{'role': 'user', 'content': 'Hello'}]
        with patch('yes_man.reply') as reply, \
                patch.object(execution, 'policy_reply', return_value='Policy answer') as policy, \
                patch.object(store, 'load') as load, \
                patch('yes_man_mcp_runtime.coordinate_tool_invocation') as dispatch:
            self.assertEqual(execution.execute_request(config, messages, context=context), 'Policy answer')
        policy.assert_called_once_with(config, messages, context=context)
        self.assertIs(policy.call_args.kwargs['context'], context)
        reply.assert_not_called()
        dispatch.assert_not_called()
        load.assert_not_called()

    def test_read_only_policy_passes_ui_status_and_validated_projection(self):
        context=RequestContext('policy')
        messages=[{'role':'user','content':'What tools are listed?'}]
        selected={'policy_id':'policy-test','policy_revision':1,'selection_revision':1,'revision':{}}
        ui_status={'status':'in_progress','total':2,'completed':1,'failed':0}
        projection={'status':'incomplete','tools':[],'omitted_tool_count':0}
        with patch('yes_man_policy_conversation.classify_read_only_policy',
                   return_value={'path':'reasoning','requires_tools':False}), \
                patch('yes_man_policy_conversation.policy_discovery_task',return_value=None), \
                patch('yes_man_policy_operation.explicit_policy_sequence',return_value=None), \
                patch('yes_man_policy_operation.explicit_policy_operation',return_value=None), \
                patch('yes_man_policy_operation.natural_policy_operation',return_value=None), \
                patch('yes_man_llm_policy_resolver.resolve_selected_roles',return_value=selected), \
                patch('yes_man_policy_tool_registry.project_policy_capabilities_for_discovery',
                      return_value=projection) as project, \
                patch('yes_man_policy_conversation.orchestrate_read_only_policy',
                      return_value={'status':'success','text':'Grounded answer'}) as orchestrate:
            result=execution.policy_reply({},messages,context=context,policy_discovery_metadata={'cache':{}},
                                          policy_discovery_status=ui_status)
        self.assertEqual(result,'Grounded answer')
        project.assert_called_once_with({'cache':{}},ui_status)
        self.assertEqual(orchestrate.call_args.kwargs['capability_projection'],projection)
        self.assertEqual(orchestrate.call_args.kwargs['ui_discovery_status'],ui_status)
        self.assertIs(orchestrate.call_args.kwargs['routing_enabled'],True)

    def test_explicit_single_and_sequence_routes_skip_read_only_projection(self):
        import yes_man_policy_tool_registry as registry
        selected={'policy_id':'policy-test','policy_revision':1,'selection_revision':1,'revision':{}}
        messages=[{'role':'user','content':'Execute the explicitly requested operation.'}]
        status={'status':'complete','total':1,'completed':1,'failed':0}
        for route in ('single','sequence'):
            with self.subTest(route=route):
                context=RequestContext('policy')
                operation={'operation':'single'}
                sequence={'operations':[operation]}
                with patch('yes_man_policy_conversation.classify_read_only_policy',
                           return_value={'path':'reasoning','requires_tools':False}), \
                        patch('yes_man_policy_conversation.policy_discovery_task',return_value=None), \
                        patch('yes_man_policy_operation.explicit_policy_sequence',
                              return_value=sequence if route=='sequence' else None), \
                        patch('yes_man_policy_operation.explicit_policy_operation',
                              return_value=operation if route=='single' else None), \
                        patch('yes_man_llm_policy_resolver.resolve_selected_roles',return_value=selected), \
                        patch.object(registry,'project_policy_capabilities_for_discovery') as project, \
                        patch('yes_man_policy_operation.run_single_policy_operation',
                              return_value={'status':'success','text':'Single result'}) as single, \
                        patch('yes_man_policy_operation.run_two_policy_operations',
                              return_value={'status':'success','text':'Sequence result'}) as sequential, \
                        patch('yes_man_policy_continuation._invoke_policy_model') as routing_model:
                    result=execution.policy_reply({},messages,context=context,
                        policy_discovery_metadata={'trusted':'cache'},policy_discovery_status=status)
                self.assertEqual(result,'Sequence result' if route=='sequence' else 'Single result')
                project.assert_not_called()
                if route=='single':
                    single.assert_called_once()
                    sequential.assert_not_called()
                else:
                    sequential.assert_called_once()
                    single.assert_not_called()
                routing_model.assert_not_called()

    def test_policy_rejects_standard_tool_capabilities_without_execution(self):
        handler = Mock()
        with patch('yes_man.reply') as reply:
            with self.assertRaisesRegex(ValueError, '^Policy read-only chat does not support tool capabilities.$'):
                execution.execute_request({'api_key': 'test-private'}, [], context=RequestContext('policy'),
                                          mcp_response_handler=handler, manual_mcp_call={'ignored': True})
        reply.assert_not_called()
        handler.assert_not_called()

    def test_policy_error_and_cancellation_have_no_fallback(self):
        for error in (ValueError('Unavailable'), RequestCancelled('Cancelled')):
            with patch.object(execution, 'policy_reply', side_effect=error) as policy, \
                    patch('yes_man.reply') as reply:
                with self.assertRaises(type(error)):
                    execution.execute_request({}, [], context=RequestContext('policy'))
                policy.assert_called_once()
                reply.assert_not_called()

    def test_cancel_before_route_starts_no_engine(self):
        for mode in ('standard', 'policy'):
            context = RequestContext(mode)
            context.cancel()
            with patch('yes_man.reply') as reply, patch.object(execution, 'policy_reply') as policy:
                with self.assertRaises(RequestCancelled): execution.execute_request({}, [], context=context)
            reply.assert_not_called()
            policy.assert_not_called()

    def test_standard_error_timeout_and_cancel_never_retry_or_fallback(self):
        for error in (ValueError('Model failure'), TimeoutError('Timed out'), RequestCancelled('Cancelled')):
            with patch('yes_man.reply', side_effect=error) as reply, patch.object(execution, 'policy_reply') as policy:
                with self.assertRaises(type(error)):
                    execution.execute_request({}, [], context=RequestContext())
            reply.assert_called_once()
            policy.assert_not_called()

    def test_cancellation_during_standard_discards_response_without_replay(self):
        context = RequestContext()
        def complete(*args, **kwargs):
            context.cancel()
            return 'Late result'
        with patch('yes_man.reply', side_effect=complete) as reply, patch.object(execution, 'policy_reply') as policy:
            with self.assertRaises(RequestCancelled): execution.execute_request({}, [], context=context)
        reply.assert_called_once()
        policy.assert_not_called()

    def test_unbound_or_forged_context_rejected(self):
        with patch('yes_man.reply') as reply:
            for context in (None, {'execution_mode': 'standard'}, SimpleNamespace(execution_mode='standard')):
                with self.assertRaises(ValueError): execution.execute_request({}, [], context=context)
        reply.assert_not_called()

    def test_live_legacy_request_reads_entry_and_submission_not_during_execution(self):
        def route(config, messages, *, context, **kwargs):
            self.assertEqual(load.call_count, 2)
            with patch.object(store, 'load', side_effect=AssertionError('Execution must use its bound context.')) as during:
                result = execution.execute_request(config, messages, context=context, **kwargs)
                during.assert_not_called()
            return result
        with patch.object(store, 'load', wraps=store.load) as load, \
                patch.object(ui, 'execute_request', side_effect=route):
            nav, _, contexts, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['h', 'i', '\n', 'finish', '\x00', '\x1b'])
        self.assertEqual(load.call_args_list, [call(), call()])
        self.assertEqual(calls, 1)
        self.assertEqual(contexts[0].execution_mode, 'standard')
        self.assertEqual(nav.yes_man_messages[-1]['content'], 'New answer')
        self.assertFalse((self.directory/store.FILENAME).exists())

    def test_saved_change_before_and_during_worker_cannot_redirect_bound_standard(self):
        original_begin = ui._begin_request
        bound = []
        def begin(nav, *, expected_mode=None):
            result = original_begin(nav, expected_mode=expected_mode)
            bound.append(result[2])
            store.save({'execution_mode': 'policy'})
            return result
        def route(config, messages, *, context, **kwargs):
            self.assertIs(context, bound[0])
            self.assertEqual(context.execution_mode, 'standard')
            store.save({'execution_mode': 'standard'})
            store.save({'execution_mode': 'policy'})
            self.assertEqual(load.call_count, 2)
            with patch.object(store, 'load', side_effect=AssertionError('Execution must not reread saved mode.')) as during:
                result = execution.execute_request(config, messages, context=context, **kwargs)
                during.assert_not_called()
            return result
        with patch.object(ui, '_begin_request', side_effect=begin), \
                patch.object(ui, 'execute_request', side_effect=route), \
                patch.object(store, 'load', wraps=store.load) as load, \
                patch.object(execution, 'policy_reply') as policy:
            nav, _, _, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['h', 'i', '\n', 'finish', '\x00', '\x1b'], 'Standard answer')
        self.assertEqual(load.call_args_list, [call(), call()])
        self.assertEqual(calls, 1)
        policy.assert_not_called()
        self.assertEqual(nav.yes_man_messages[-1]['content'], 'Standard answer')
        self.assertEqual(store.load()['execution_mode'], 'policy')

    def test_policy_error_can_switch_back_to_standard_without_restart(self):
        store.save({'execution_mode': 'policy'})
        with patch.object(execution, 'policy_reply', side_effect=ValueError('Controlled Policy failure')) as policy:
            nav, _, _, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['h', 'i', '\n', 'finish', '\x00', '\x1b'])
        policy.assert_called_once()
        self.assertEqual(calls, 0)
        nav.menu = Mock(return_value=0)
        ui.configure_execution_mode(nav)
        self.assertEqual(store.load()['execution_mode'], 'standard')
        self.assertFalse(ui._execution_state(nav)['uncertain'])

    def test_live_policy_skips_standard_mcp_capability_preparation(self):
        store.save({'execution_mode': 'policy'})
        original = ui._begin_request
        def begin(nav, *, expected_mode=None):
            binding = original(nav, expected_mode=expected_mode)
            nav.yes_man_mcp_discovered = {'s': {'tools': [], 'connection_identity': 'unused'}}
            return binding
        with patch.object(ui, '_begin_request', side_effect=begin), \
                patch('embedded_client.request') as ipc, patch('mcp_servers.load') as servers, \
                patch.object(execution, 'policy_reply', side_effect=ValueError('Controlled Policy failure')) as policy:
            nav, _, _, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['h', 'i', '\n', 'finish', '\x00', '\x1b'])
        ipc.assert_not_called()
        servers.assert_not_called()
        policy.assert_called_once()
        self.assertEqual(policy.call_args.kwargs['context'].execution_mode, 'policy')
        self.assertEqual(calls, 0)
        self.assertIn({'role': 'error', 'content': 'Controlled Policy failure'}, nav.yes_man_display_messages)

    def test_completed_model_does_not_clear_uncertain_mcp_cleanup(self):
        nav, _ = delivery.DeliveryReportingTests().run_chat({'ok': False})
        state = ui._execution_state(nav)
        self.assertTrue(state['uncertain'])
        with patch.object(ui, '_execution_state', return_value=state):
            nav, _, _, calls = thinking.ThinkingIndicatorTests().run_chat(
                ['h', 'i', '\n', 'finish', '\x00', '\x1b'])
            self.assertEqual(calls, 1)
            ui.configure_execution_mode(nav)
        self.assertEqual(nav.message, ui.MODE_UNCERTAIN)
        self.assertTrue(state['uncertain'])
        self.assertFalse(state['active'])

    def test_manual_call_keeps_central_approval_and_disabled_rejection(self):
        import json
        import yes_man_mcp_runtime as runtime
        import yes_man_mcp_terminal as terminal
        from test_yes_man_standalone_mcp import server_fixture
        from test_yes_man_search_delivery import SearchDeliveryTests
        for api, protocol in (('chat_completions', 'OpenAI compatible'),
                              ('responses', 'OpenAI compatible'), ('chat_completions', 'Ollama')):
            for enabled, allowed in ((True, True), (True, False), (False, True)):
                with self.subTest(api=api, protocol=protocol, enabled=enabled, allowed=allowed):
                    server, tools, _, _ = server_fixture('always_ask', enabled)
                    transport = Mock()
                    transport.request.return_value = {'content': [{'type': 'text', 'text': 'Verified'}]}
                    context = RequestContext()
                    decisions = []
                    def approve(proposal, resolve):
                        decisions.append(proposal['invocation_id'])
                        resolve(allowed)
                    def bridge(message, mapping, protocol, context=None):
                        return terminal.mcp_tool_response(message, mapping, protocol, context, on_approval=approve)
                    with patch.dict('sys.modules', {'gi': None, 'gi.repository': None, 'yes_man_mcp_approval': None}), \
                            patch('mcp_servers.load', return_value={'schema_version': 1, 'servers': [server]}), \
                            patch.object(runtime, 'create_runtime_transport', return_value=transport), \
                            patch('yes_man._completion', return_value={'role': 'assistant', 'content': 'Final answer'}) as model:
                        kwargs = dict(context=context, discovered_by_server={'s': tools}, mcp_response_handler=bridge,
                                      manual_mcp_call={'server_id': 's', 'tool_name': 'inspect', 'arguments': {}})
                        config = SearchDeliveryTests().config(api, protocol)
                        if enabled:
                            self.assertEqual(execution.execute_request(config, [], **kwargs), 'Final answer')
                            model.assert_called_once()
                            conversation = model.call_args.args[1]
                            self.assertEqual(json.loads(conversation[-1]['content'])['status'],
                                             'success' if allowed else 'denied')
                            self.assertEqual(len(decisions), 1)
                        else:
                            with self.assertRaisesRegex(ValueError, 'no longer available or authorized'):
                                execution.execute_request(config, [], **kwargs)
                            model.assert_not_called()
                            self.assertEqual(decisions, [])
                    if enabled and allowed:
                        transport.request.assert_called_once_with('tools/call', {'name': 'inspect', 'arguments': {}}, timeout=10)
                        transport.close.assert_called_once()
                    else: transport.request.assert_not_called()


if __name__ == '__main__': unittest.main()
