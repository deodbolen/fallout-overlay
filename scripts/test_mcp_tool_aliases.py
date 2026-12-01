"""Readable aliases, exact trusted routing, and non-executing legacy replay."""
from copy import deepcopy
import base64
import hashlib
import json
import re
import unittest
from unittest.mock import MagicMock, patch

import yes_man
import yes_man_mcp_runtime as runtime
from yes_man_mcp_authorization import InvocationApproval


def eligible(server_id='server-1', name='dailyroll_list_episodes', approval='always_ask'):
    return {'server_id': server_id, 'name': name, 'description': 'Read episode information.',
            'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}},
            'permission': {'tool_name': name, 'enabled': True, 'approval': approval}}


def old_alias(record):
    encoded = json.dumps((record['server_id'], record['name']), ensure_ascii=True, separators=(',', ':')).encode('ascii')
    return 'mcp_' + base64.b32encode(hashlib.sha256(encoded).digest()).decode('ascii').rstrip('=').lower()


class ReadableAliasTests(unittest.TestCase):
    def test_deterministic_readable_alias_and_existing_identity_hash(self):
        source = eligible()
        before = deepcopy(source)
        first = runtime.model_tool_definitions([source])[0]
        name = first['definition']['function']['name']
        self.assertEqual(name, 'mcp_dailyroll_list_episodes__' + old_alias(source)[4:24])
        self.assertEqual(runtime.model_tool_definitions([source])[0], first)
        self.assertEqual(source, before)
        renamed_display = dict(source, description='Different description')
        self.assertEqual(runtime.model_tool_definitions([renamed_display])[0]['definition']['function']['name'], name)
        self.assertRegex(name, runtime.MCP_TOOL_ALIAS_PATTERN)

    def test_unusual_names_are_portable_and_original_identity_is_preserved(self):
        for original in ('a' * 256, 'dailyroll/search episodes', '工具😀', '___', '  spaced name  ', '42.health', 'Épisodes', 'web_search'):
            with self.subTest(original=original):
                records = runtime.model_tool_definitions([eligible(name=original)])
                alias = records[0]['definition']['function']['name']
                self.assertLessEqual(len(alias), 56)
                self.assertTrue(alias.isascii())
                self.assertIsNotNone(re.fullmatch(runtime.MCP_TOOL_ALIAS_PATTERN, alias))
                readable, tag = alias[4:].rsplit('__', 1)
                self.assertLessEqual(len(readable), 30)
                self.assertEqual(len(tag), 20)
                self.assertNotEqual(alias, 'web_search')
                mapping = runtime.build_tool_mapping(records)
                self.assertEqual(mapping[alias]['tool_name'], original)
                self.assertEqual(mapping[alias]['server_id'], 'server-1')
        long_alias = runtime.model_tool_definitions([eligible(name='a' * 256)])[0]['definition']['function']['name']
        self.assertEqual(len(long_alias), 56)

    def test_cross_server_names_and_sanitization_collisions_are_distinct(self):
        sources = [eligible('one'), eligible('two'), eligible('one', 'a/b'), eligible('one', 'a b'),
                   eligible('one', 'x' * 30 + 'one'), eligible('one', 'x' * 30 + 'two')]
        records = runtime.model_tool_definitions(sources)
        names = [record['definition']['function']['name'] for record in records]
        self.assertEqual(len(set(names)), len(sources))
        mapping = runtime.build_tool_mapping(records)
        self.assertEqual([(mapping[name]['server_id'], mapping[name]['tool_name']) for name in names],
                         [(record['server_id'], record['name']) for record in sources])

    def test_actual_alias_collision_and_duplicate_identity_fail_closed(self):
        with patch.object(runtime.base64, 'b32encode', return_value=b'a' * 52):
            with self.assertRaisesRegex(ValueError, 'Conflicting model-facing'):
                runtime.model_tool_definitions([eligible(name='x' * 30 + 'one'), eligible(name='x' * 30 + 'two')])
        with self.assertRaisesRegex(ValueError, 'Duplicate eligible'):
            runtime.model_tool_definitions([eligible(), eligible()])

    def test_trusted_mapping_controls_routing_not_argument_claims(self):
        records = runtime.model_tool_definitions([eligible()])
        mapping = runtime.build_tool_mapping(records)
        alias = next(iter(mapping))
        arguments = {'server_id': 'attacker', 'tool_name': 'other', 'approval': 'always_allow'}
        message = {'tool_calls': [{'id': 'call_1', 'type': 'function', 'function': {'name': alias, 'arguments': json.dumps(arguments)}}]}
        identified = yes_man.identify_mcp_tool_calls(message, mapping)[0]
        self.assertEqual(identified['trusted_identity'], mapping[alias])
        self.assertEqual(identified['trusted_identity']['approval'], 'always_ask')
        self.assertEqual(identified['arguments'], arguments)
        forged = alias[:-1] + ('b' if alias[-1] != 'b' else 'c')
        message['tool_calls'][0]['function']['name'] = forged
        self.assertEqual(yes_man.identify_mcp_tool_calls(message, mapping), [])
        with self.assertRaises(ValueError):
            yes_man.identify_mcp_tool_calls(message, {forged: mapping[alias]})

    def test_legacy_mapping_cannot_authorize_new_calls(self):
        record = eligible()
        records = runtime.model_tool_definitions([record])
        alias = records[0]['definition']['function']['name']
        mapping = runtime.build_tool_mapping(records)
        legacy = old_alias(record)
        records[0]['definition']['function']['name'] = legacy
        with self.assertRaisesRegex(ValueError, 'Legacy MCP aliases cannot authorize'):
            runtime.build_tool_mapping(records)
        message = {'tool_calls': [{'id': 'old_call', 'function': {'name': legacy, 'arguments': '{}'}}]}
        self.assertEqual(yes_man.identify_mcp_tool_calls(message, mapping), [])
        self.assertNotEqual(legacy, alias)

    def test_current_permission_and_single_use_approval_still_bind_exact_identity(self):
        record = eligible()
        mapping = runtime.build_tool_mapping(runtime.model_tool_definitions([record]))
        alias = next(iter(mapping))
        server = {'id': record['server_id'], 'name': 'Server', 'transport': 'streamable-http',
                  'url': 'https://mcp.example/mcp', 'enabled': True,
                  'tool_permissions': {record['name']: {'enabled': True, 'approval': 'always_ask'}}}
        document = {'schema_version': 1, 'servers': [server]}
        with patch('mcp_servers.load', return_value=document):
            self.assertEqual(runtime.revalidate_tool_permission(alias, mapping), mapping[alias])
            server['tool_permissions'][record['name']]['enabled'] = False
            with self.assertRaises(ValueError):
                runtime.revalidate_tool_permission(alias, mapping)
            server['enabled'] = False
            self.assertEqual(runtime.eligible_tools(server, [{'name': record['name'], 'description': 'Read', 'inputSchema': {'type': 'object'}}]), [])
        approval = InvocationApproval('invocation', alias, record['server_id'], record['name'], {})
        approval.record_decision(True)
        with self.assertRaises(ValueError):
            approval.consume('invocation', old_alias(record), record['server_id'], record['name'], {})
        self.assertTrue(approval.consume('invocation', alias, record['server_id'], record['name'], {}))
        with self.assertRaises(ValueError):
            approval.consume('invocation', alias, record['server_id'], record['name'], {})
        cancelled = InvocationApproval('cancelled', alias, record['server_id'], record['name'], {})
        cancelled.record_decision(True)
        cancelled.cancel()
        with self.assertRaises(ValueError):
            cancelled.consume('cancelled', alias, record['server_id'], record['name'], {})

    def test_chat_completions_and_responses_send_the_same_alias(self):
        definitions = [record['definition'] for record in runtime.model_tool_definitions([eligible()])]
        alias = definitions[0]['function']['name']
        original = deepcopy(definitions)
        for protocol in ('chat_completions', 'responses'):
            with self.subTest(protocol=protocol):
                config = dict(yes_man.DEFAULT, model='test', api_protocol=protocol, search_enabled=False)
                data = ({'choices': [{'message': {'role': 'assistant', 'content': 'Hello'}}]}
                        if protocol == 'chat_completions' else {'status': 'completed', 'output': [{
                            'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Hello'}]}]})
                opener = MagicMock()
                opener.open.return_value.__enter__.return_value.read.return_value = json.dumps(data).encode()
                with patch('yes_man.build_opener', return_value=opener):
                    self.assertEqual(yes_man._completion(config, [{'role': 'user', 'content': 'Hi'}],
                                                       tool_definitions=definitions)['content'], 'Hello')
                payload = json.loads(opener.open.call_args.args[0].data)
                sent = payload['tools'][0]
                self.assertEqual(sent['function']['name'] if protocol == 'chat_completions' else sent['name'], alias)
        self.assertEqual(definitions, original)

    def test_completed_legacy_history_replays_but_new_legacy_calls_are_rejected(self):
        source = eligible()
        legacy = old_alias(source)
        alias = runtime.model_tool_definitions([source])[0]['definition']['function']['name']
        for protocol in ('OpenAI compatible', 'Ollama'):
            with self.subTest(protocol=protocol):
                def assistant(name, call_id):
                    return {'role': 'assistant', 'content': '', 'tool_calls': [{
                        'type': 'function', 'id': call_id, 'function': {'name': name, 'arguments': '{}'}}]}
                def denied(name, call_id):
                    return yes_man.format_mcp_tool_result({'status': 'denied', 'call_index': 0,
                        'model_tool_name': name, 'tool_call_id': call_id}, protocol)
                history = [{'role': 'user', 'content': 'Earlier request'}, assistant(legacy, 'old_call'),
                           denied(legacy, 'old_call'), {'role': 'assistant', 'content': 'Earlier answer'},
                           {'role': 'user', 'content': 'New request'}]
                before = deepcopy(history)
                current = assistant(alias, 'new_call')
                result = denied(alias, 'new_call')
                continued = yes_man.prepare_mcp_conversation_continuation(history, current, result, protocol)
                self.assertEqual(continued, before + [current, result])
                self.assertEqual(history, before)
                with self.assertRaisesRegex(ValueError, 'legacy-mcp-alias-rediscover-tools'):
                    yes_man.prepare_mcp_conversation_continuation(history, assistant(legacy, 'new_call'),
                                                                  denied(legacy, 'new_call'), protocol)


if __name__ == '__main__':
    unittest.main()
