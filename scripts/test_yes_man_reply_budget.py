"""Trusted reply budgets through real request serializers and mocked tools."""
import re
from copy import deepcopy
import unittest
from unittest.mock import patch

import yes_man
from yes_man_request import RequestContext, RequestCancelled
import test_yes_man_mcp_batches as batches
import test_yes_man_search_delivery as delivery


PROTOCOLS = (('chat_completions', 'OpenAI compatible'), ('responses', 'OpenAI compatible'),
             ('chat_completions', 'Ollama'))


class ReplyBudgetTests(unittest.TestCase):
    def notice(self, payload, api):
        messages = payload['input'] if api == 'responses' else payload['messages']
        directive = messages[0]['content']
        match = re.search(r'Remaining model requests \(including current\): (\d+); '
                          r'Remaining MCP executions: (\d+); Remaining web searches: (\d+)', directive)
        self.assertIsNotNone(match)
        self.assertIn('Reserve the final model request for a user-facing answer', directive)
        remaining = tuple(map(int, match.groups()))
        allowance = 0 if remaining[0] == 1 else remaining[1]
        self.assertIn('Maximum MCP calls permitted in your next response: '+str(allowance)+'.', directive)
        self.assertIn('entire batch to be rejected before execution', directive)
        self.assertIn('Use already collected evidence when sufficient', directive)
        self.assertIn('request no more MCP calls than this allowance', directive)
        return remaining

    def test_next_response_allowance_at_eight_three_one_and_zero(self):
        for api, protocol in PROTOCOLS:
            with self.subTest(api=api, protocol=protocol):
                result = batches.BatchTests().run_batch(api, protocol,
                    [['list_profiles']*5, ['list_series']*2, ['list_episodes']])
                self.assertIsNone(result['error'])
                self.assertEqual([self.notice(payload, api) for payload in result['payloads']],
                                 [(6,8,3), (5,3,3), (4,1,3), (3,0,3)])
                self.assertEqual(len(result['calls']), 8)
                self.assertEqual(result['answers'], ['Final answer'])

    def test_over_budget_batches_are_not_split_retried_or_partially_executed(self):
        for api, protocol in PROTOCOLS:
            for used, requested in ((0,9), (5,5), (7,2), (8,1)):
                with self.subTest(api=api, protocol=protocol, used=used, requested=requested):
                    earlier = [['list_profiles']*used] if used else []
                    result = batches.BatchTests().run_batch(api, protocol,
                        earlier + [['create_playlist']*requested + ['web_search']])
                    self.assertIsInstance(result['error'], ValueError)
                    self.assertIn('budget', str(result['error']))
                    self.assertEqual(len(result['payloads']), len(earlier)+1)
                    self.assertEqual(result['events'], ['list_profiles']*used)
                    self.assertEqual(len(result['calls']), used)
                    self.assertEqual(result['prompts'], [])
                    self.assertEqual(self.notice(result['payloads'][-1], api)[1], 8-used)

    def test_six_requests_and_answer_only_final_all_protocols(self):
        for api, protocol in PROTOCOLS:
            with self.subTest(api=api, protocol=protocol):
                result = batches.BatchTests().run_batch(api, protocol, [['list_profiles']] * 5)
                self.assertIsNone(result['error'])
                self.assertEqual(result['answers'], ['Final answer'])
                self.assertEqual(len(result['payloads']), 6)
                self.assertEqual(len(result['calls']), 5)
                for index, payload in enumerate(result['payloads']):
                    self.assertEqual(self.notice(payload, api), (6-index, 8-index, 3))
                    if index < 5: self.assertTrue(payload.get('tools'))
                    else:
                        self.assertFalse(payload.get('tools'))
                        self.assertNotIn('tool_choice', payload)
                        self.assertIn('This is the final model request',
                                      (payload['input'] if api == 'responses' else payload['messages'])[0]['content'])
                outputs = batches.BatchTests().outputs(result['payloads'][-1], api)
                self.assertEqual(len(outputs), 5)

    def test_single_batched_and_search_counters_are_independent(self):
        calls = [['list_profiles']*3 + ['web_search'], ['list_series']*2 + ['web_search'],
                 ['list_episodes', 'web_search'], ['list_profiles'], ['list_series']]
        expected = [(6,8,3), (5,5,2), (4,3,1), (3,2,0), (2,1,0), (1,0,0)]
        for api, protocol in PROTOCOLS:
            with self.subTest(api=api, protocol=protocol):
                result = batches.BatchTests().run_batch(api, protocol, calls)
                self.assertIsNone(result['error'])
                self.assertEqual([self.notice(payload, api) for payload in result['payloads']], expected)
                self.assertEqual(len(result['calls']), 8)
                self.assertEqual(result['events'].count('web_search'), 3)
                self.assertEqual(len(batches.BatchTests().outputs(result['payloads'][-1], api)), 11)

    def test_last_turn_tools_execute_nothing_and_never_retry(self):
        for api, protocol in PROTOCOLS:
            for last in (['list_profiles'], ['web_search'], ['create_playlist'], ['list_series', 'web_search']):
                with self.subTest(api=api, protocol=protocol, last=last):
                    result = batches.BatchTests().run_batch(api, protocol, [['list_profiles']]*5 + [last])
                    self.assertIn('final request is answer-only', str(result['error']))
                    self.assertIn('this tool batch was not executed', str(result['error']))
                    self.assertEqual(len(result['payloads']), 6)
                    self.assertEqual(result['events'], ['list_profiles']*5)
                    self.assertEqual(result['prompts'], [])
                    self.assertEqual(len(result['calls']), 5)
                    self.assertFalse(result['payloads'][-1].get('tools'))

    def test_denied_attempt_consumes_budget_without_permission_promotion(self):
        result = batches.BatchTests().run_batch(batches=[['create_playlist'], ['list_profiles']], decisions=(False,))
        self.assertIsNone(result['error'])
        self.assertEqual(result['statuses'], ['denied', 'success'])
        self.assertEqual([self.notice(payload, 'responses') for payload in result['payloads']],
                         [(6,8,3), (5,7,3), (4,6,3)])
        self.assertEqual([call['name'] for call in result['calls']], ['list_profiles'])

    def test_manual_invocation_does_not_consume_a_model_request(self):
        from test_yes_man_mcp_chaining import McpChainingTests
        server, tools, _, aliases = McpChainingTests().fixture()
        model_messages = []
        invocations = []
        def model(config, conversation, **kwargs):
            model_messages.append(deepcopy(conversation))
            index = len(model_messages)-1
            if index == 5:
                self.assertEqual(kwargs['tool_definitions'], [])
                self.assertIsNone(kwargs['mcp_snapshot'])
                return {'role': 'assistant', 'content': 'Final answer'}
            return {'role': 'assistant', 'content': '', 'tool_calls': [{
                'id': 'model-'+str(index), 'type': 'function',
                'function': {'name': aliases['list_profiles'], 'arguments': '{}'}}]}
        def handler(message, mapping, protocol, context=None):
            call = message['tool_calls'][0]
            invocations.append(call['id'])
            return {'ok': True, 'tool_message': yes_man.format_mcp_tool_result({
                'status': 'success', 'invocation_id': 'test-'+str(len(invocations)),
                'call_index': 0, 'model_tool_name': call['function']['name'],
                'tool_call_id': call['id'], 'result': {'content': [{'type': 'text', 'text': 'Verified'}]}}, protocol)}
        with patch('mcp_servers.load', return_value={'schema_version': 1, 'servers': [server]}), \
                patch('yes_man._completion', side_effect=model) as completion:
            answer = yes_man.reply(delivery.SearchDeliveryTests().config(), [],
                discovered_by_server={'server': tools}, mcp_response_handler=handler,
                manual_mcp_call={'server_id': 'server', 'tool_name': 'list_profiles', 'arguments': {}})
        self.assertEqual(answer, 'Final answer')
        self.assertEqual(completion.call_count, 6)
        self.assertEqual(len(invocations), 6)
        self.assertEqual(len(set(invocations)), 6)
        for index, conversation in enumerate(model_messages):
            self.assertEqual(self.notice({'messages': conversation}, 'chat_completions'), (6-index, 7-index, 3))

    def test_cancel_and_request_errors_do_not_retry(self):
        context = RequestContext()
        with patch('yes_man._completion', side_effect=TimeoutError('Timed out')) as completion:
            with self.assertRaises(TimeoutError):
                yes_man.reply(delivery.SearchDeliveryTests().config(), [], context)
            completion.assert_called_once()
        context.cancel()
        with patch('yes_man._completion') as completion:
            with self.assertRaises(RequestCancelled):
                yes_man.reply(delivery.SearchDeliveryTests().config(), [], context)
            completion.assert_not_called()
        result = batches.BatchTests().run_batch(batches=[['list_profiles', 'list_series']], cancel_after=1)
        self.assertIsInstance(result['error'], RequestCancelled)
        self.assertEqual(len(result['payloads']), 1)
        self.assertEqual(result['events'], ['list_profiles'])


if __name__ == '__main__': unittest.main()
