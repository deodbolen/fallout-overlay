"""Rejection-only diagnostics from the exact request-local advertised snapshot."""
import json
import unittest
from unittest.mock import Mock, patch

import yes_man
import yes_man_mcp_runtime as runtime


class ToolRejectionTests(unittest.TestCase):
    def fixture(self):
        original='dailyroll_list_profiles'
        tool={'name':original,'description':'Inspect profiles','inputSchema':{'type':'object'}}
        server={'id':'server','name':'MCP','transport':'streamable-http','url':'https://mcp.example',
                'bearer_token':'mcp-credential-never-display','enabled':True,
                'tool_permissions':{original:{'enabled':True,'approval':'always_ask'}}}
        records=runtime.model_tool_definitions(runtime.eligible_tools(server,[tool]))
        alias=records[0]['definition']['function']['name']
        return original,tool,server,alias

    def rejected(self, requested, *, after_search=False):
        original,tool,server,alias=self.fixture()
        config=dict(yes_man.DEFAULT,model='test',api_key='private-key-42')
        def call(name, identifier, arguments='{}'):
            return {'role':'assistant','tool_calls':[{'id':identifier,'type':'function',
                    'function':{'name':name,'arguments':arguments}}]}
        replies=[call(requested,'rejected','{"token":"argument-secret"}')]
        if after_search:
            replies.insert(0,{'tool_calls':[{'id':'search-'+str(i),'type':'function','function':{
                'name':'web_search','arguments':'{"query":"fixture"}'}} for i in range(3)]})
        handler=Mock()
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch('yes_man._completion',side_effect=replies) as complete, \
             patch('yes_man_search.search',return_value={'results':[]}), \
             patch('yes_man_sources.retrieve_page') as fetch:
            with self.assertRaises(ValueError) as caught:
                yes_man.reply(config,[],discovered_by_server={'server':[tool]},mcp_response_handler=handler)
        handler.assert_not_called(); fetch.assert_not_called()
        error=str(caught.exception)
        self.assertIn('Model requested an unavailable tool. No tool was executed.',error)
        for secret in ('private-key-42','mcp-credential-never-display','argument-secret','Authorization:','https://mcp.example'):
            self.assertNotIn(secret,error)
        diagnostic=json.loads(error.split(' Tool diagnostic: ',1)[1])
        return diagnostic,alias,complete

    def test_invented_name_has_no_advertised_identity_or_alternative(self):
        report,alias,complete=self.rejected('invented_profiles_tool')
        self.assertEqual(report['requested_function'],'invented_profiles_tool')
        self.assertEqual(report['advertised_function_count'],2)
        self.assertFalse(report['exact_advertised_match'])
        self.assertFalse(report['mcp_name_has_different_advertised_identifier'])
        self.assertEqual(report['different_advertised_identifiers'],[])
        self.assertEqual(complete.call_count,1)

    def test_original_mcp_name_reports_exact_advertised_alias_without_routing(self):
        report,alias,_=self.rejected('dailyroll_list_profiles')
        self.assertFalse(report['exact_advertised_match'])
        self.assertTrue(report['mcp_name_has_different_advertised_identifier'])
        self.assertEqual(report['different_advertised_identifiers'],[alias])
        self.assertEqual(report['different_advertised_identifier_count'],1)

    def test_count_tracks_tools_advertised_after_search_budget_is_exhausted(self):
        report,alias,complete=self.rejected('dailyroll_list_profiles',after_search=True)
        self.assertEqual(report['advertised_function_count'],1)
        self.assertEqual(complete.call_args.kwargs['tool_definitions'],[])
        self.assertEqual(report['different_advertised_identifiers'],[alias])

    def test_reflected_keys_tokens_control_sequences_and_argument_text_are_hidden(self):
        for name in ('private-key-42','prefix_private-key-42_suffix','Bearer access-token',
                     'access_token_123','mcp-credential-never-display','sk_live_placeholder',
                     'invented\x1b[31mname','{"token":"do-not-print"}'):
            report,_,_=self.rejected(name)
            self.assertIn('[redacted',report['requested_function'])
            self.assertNotIn('do-not-print',json.dumps(report))

    def test_valid_advertised_mcp_name_executes_normally_without_diagnostic(self):
        original,tool,server,alias=self.fixture()
        call={'role':'assistant','tool_calls':[{'id':'valid','type':'function','function':{'name':alias,'arguments':'{}'}}]}
        outcome={'ok':True,'tool_message':yes_man.format_mcp_tool_result({
            'status':'denied','call_index':0,'model_tool_name':alias,'tool_call_id':'valid'},'OpenAI compatible')}
        handler=Mock(return_value=outcome)
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch('yes_man._completion',side_effect=[call,{'content':'Denied as requested.'}]), \
             patch('yes_man._unavailable_tool_diagnostic',side_effect=AssertionError('No diagnostic on valid calls')):
            self.assertEqual(yes_man.reply(dict(yes_man.DEFAULT,model='test'),[],
                discovered_by_server={'server':[tool]},mcp_response_handler=handler),'Denied as requested.')
        handler.assert_called_once()


if __name__=='__main__': unittest.main()
