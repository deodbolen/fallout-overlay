"""Exact request-local compatibility aliases, never fuzzy or authorization paths."""
from copy import deepcopy
import json
import unittest
from unittest.mock import MagicMock, Mock, patch

import yes_man
import yes_man_mcp_runtime as runtime
import yes_man_mcp_terminal as terminal
import test_yes_man_search_delivery as delivery
from yes_man_tools import ToolRegistry


class NameCompatibilityTests(unittest.TestCase):
    def fixture(self, *, collision=False, enabled=True, policy='always_ask'):
        name='dailyroll_list_series'
        servers=[{'id':identifier,'name':'Configured server','transport':'streamable-http',
                  'url':'https://mcp.example','enabled':True,'tool_permissions':{
                      name:{'enabled':enabled,'approval':policy}}} for identifier in ('one','two')[:2 if collision else 1]]
        tool={'name':name,'description':'Inspect series','inputSchema':{'type':'object'}}
        discovered={server['id']:[tool] for server in servers}
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':servers}):
            snapshot=runtime.prepare_conversation_mcp_tools(ToolRegistry(),discovered)
        return servers,discovered,snapshot

    def message(self, name):
        return {'role':'assistant','content':'','tool_calls':[{'type':'function','id':'call-1',
                'function':{'name':name,'arguments':'{}'}}]}

    def test_correct_canonical_names_are_unchanged_and_not_re_registered(self):
        _,_,snapshot=self.fixture()
        canonical=next(iter(snapshot['tool_mapping']))
        self.assertRegex(canonical,r'^mcp_dailyroll_list_series__[a-z2-7]{20}$')
        message=self.message(canonical); before=deepcopy((message,snapshot))
        self.assertIs(yes_man._normalize_mcp_compatibility_names(message,[],snapshot),message)
        self.assertEqual((message,snapshot),before)

    def test_only_explicit_complete_short_alias_is_accepted(self):
        _,_,snapshot=self.fixture()
        canonical=next(iter(snapshot['tool_mapping']))
        short='mcp_dailyroll_list_series'
        registry=yes_man._mcp_alias_candidates([],snapshot)
        self.assertEqual(registry[short],(canonical,))
        diagnostic=yes_man._unavailable_tool_diagnostic(short,[],snapshot,'')
        report=json.loads(diagnostic.split(' Tool diagnostic: ',1)[1])
        self.assertFalse(report['exact_advertised_match'])
        self.assertTrue(report['mcp_name_has_different_advertised_identifier'])
        self.assertEqual(report['different_advertised_identifiers'],[canonical])
        message=self.message(short); before=deepcopy(message)
        normalized=yes_man._normalize_mcp_compatibility_names(message,[],snapshot)
        self.assertEqual(normalized['tool_calls'][0]['function']['name'],canonical)
        self.assertEqual(normalized['tool_calls'][0]['id'],'call-1')
        self.assertEqual(normalized['tool_calls'][0]['function']['arguments'],'{}')
        self.assertEqual(message,before)
        for invalid in ('mcp_dailyroll_list','mcp_dailyroll_list_series_extra','MCP_dailyroll_list_series',
                        canonical[:-1],canonical[:-5], 'dailyroll_list_series'):
            message=self.message(invalid)
            self.assertIs(yes_man._normalize_mcp_compatibility_names(message,[],snapshot),message)

    def test_cross_server_and_sanitized_namespace_collisions_stay_ambiguous(self):
        _,_,snapshot=self.fixture(collision=True)
        message=self.message('mcp_dailyroll_list_series')
        self.assertIs(yes_man._normalize_mcp_compatibility_names(message,[],snapshot),message)
        self.assertEqual(len(yes_man._mcp_alias_candidates([],snapshot)['mcp_dailyroll_list_series']),2)
        diagnostic=yes_man._unavailable_tool_diagnostic('mcp_dailyroll_list_series',[],snapshot,'')
        self.assertIn('"different_advertised_identifier_count": 2',diagnostic)
        records=runtime.model_tool_definitions([{'server_id':'one','name':name,'description':'Inspect',
            'inputSchema':{'type':'object'},'permission':{'tool_name':name,'enabled':True,'approval':'always_allow'}}
            for name in ('tool/a','tool a')])
        snapshot={'definitions':[row['definition'] for row in records],'tool_mapping':runtime.build_tool_mapping(records)}
        self.assertEqual(len(yes_man._mcp_alias_candidates([],snapshot)['mcp_tool_a']),2)
        message=self.message('mcp_tool_a')
        self.assertIs(yes_man._normalize_mcp_compatibility_names(message,[],snapshot),message)

    def test_disabled_tools_and_forged_registries_never_get_aliases(self):
        _,_,snapshot=self.fixture(enabled=False)
        self.assertEqual(yes_man._mcp_alias_candidates([],snapshot),{})
        message=self.message('mcp_dailyroll_list_series')
        self.assertIs(yes_man._normalize_mcp_compatibility_names(message,[],snapshot),message)
        _,_,snapshot=self.fixture()
        snapshot['tool_mapping'][next(iter(snapshot['tool_mapping']))]['server_id']='forged'
        with self.assertRaises(ValueError): yes_man._normalize_mcp_compatibility_names(message,[],snapshot)

    def test_short_alias_cannot_shadow_an_advertised_builtin(self):
        _,_,snapshot=self.fixture()
        builtin={'type':'function','function':{'name':'mcp_dailyroll_list_series',
            'description':'Existing registered function','parameters':{'type':'object'}}}
        self.assertNotIn('mcp_dailyroll_list_series',yes_man._mcp_alias_candidates([builtin],snapshot))
        message=self.message('mcp_dailyroll_list_series')
        self.assertIs(yes_man._normalize_mcp_compatibility_names(message,[builtin],snapshot),message)

    def test_responses_native_replay_is_correlated_before_normalization(self):
        _,_,snapshot=self.fixture(); canonical=next(iter(snapshot['tool_mapping']))
        message=self.message('mcp_dailyroll_list_series')
        message['_responses_output']=[{'type':'reasoning','id':'reason','summary':[],'encrypted_content':'opaque'},
            {'type':'function_call','id':'fc-1','call_id':'call-1','name':'mcp_dailyroll_list_series','arguments':'{}'}]
        before=deepcopy(message)
        normalized=yes_man._normalize_mcp_compatibility_names(message,[],snapshot)
        self.assertEqual(normalized['_responses_output'][1]['name'],canonical)
        self.assertEqual(normalized['_responses_output'][0],message['_responses_output'][0])
        self.assertEqual(message,before)
        message['_responses_output'][1]['call_id']='wrong'
        with self.assertRaisesRegex(ValueError,'correlation'):
            yes_man._normalize_mcp_compatibility_names(message,[],snapshot)

    def test_live_reply_paths_preserve_permissions_and_reject_ambiguous_or_disabled_names(self):
        for api,protocol in (('chat_completions','OpenAI compatible'),('responses','OpenAI compatible'),
                             ('chat_completions','Ollama')):
            for mode in ('canonical','allow','deny','always_allow','disabled','ambiguous','invented','revoked'):
                with self.subTest(api=api,protocol=protocol,mode=mode):
                    self.run_reply(api,protocol,mode)

    def run_reply(self, api, protocol, mode):
        servers,discovered,snapshot=self.fixture(collision=mode=='ambiguous',enabled=mode!='disabled',
                                                policy='always_allow' if mode=='always_allow' else 'always_ask')
        canonical=next(iter(snapshot['tool_mapping']),None)
        requested=canonical if mode=='canonical' else 'invented' if mode=='invented' else 'mcp_dailyroll_list_series'
        message=self.message(requested)
        response=delivery.SearchDeliveryTests().response(api,protocol,True)
        if api=='responses': response['output'][-1].update(name=requested,arguments='{}')
        else:
            envelope=response['message'] if protocol=='Ollama' else response['choices'][0]['message']
            envelope['tool_calls']=message['tool_calls']
        opener=MagicMock(); opener.open.side_effect=[delivery.SearchDeliveryTests().stream(response),
            delivery.SearchDeliveryTests().stream(delivery.SearchDeliveryTests().response(api,protocol))]
        transport=Mock(); transport.request.return_value={'content':[{'type':'text','text':'Result'}]}
        prompts=[]; before=deepcopy(servers)
        def present(proposal,resolve):
            prompts.append(proposal)
            if mode=='revoked': servers[0]['tool_permissions']['dailyroll_list_series']['enabled']=False
            resolve(mode!='deny')
        def handler(message,mapping,protocol,context=None):
            return terminal.mcp_tool_response(message,mapping,protocol,context,on_approval=present)
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':servers}), \
             patch('yes_man.build_opener',return_value=opener), \
             patch.object(runtime,'create_runtime_transport',return_value=transport) as factory, \
             patch.dict('sys.modules',{'gi':None,'gi.repository':None,'yes_man_mcp_approval':None}):
            kwargs=dict(discovered_by_server=discovered,mcp_response_handler=handler)
            if mode in ('disabled','ambiguous','invented'):
                with self.assertRaisesRegex(ValueError,'unavailable tool'):
                    yes_man.reply(delivery.SearchDeliveryTests().config(api,protocol),[],**kwargs)
            else:
                self.assertEqual(yes_man.reply(delivery.SearchDeliveryTests().config(api,protocol),[],**kwargs),'Final answer')
        if mode in ('canonical','allow','always_allow'):
            transport.request.assert_called_once_with('tools/call',{'name':'dailyroll_list_series','arguments':{}},timeout=10)
        else: factory.assert_not_called()
        self.assertEqual(len(prompts),1 if mode in ('canonical','allow','deny','revoked') else 0)
        if mode!='revoked': self.assertEqual(servers,before)
        initial=json.loads(opener.open.call_args_list[0].args[0].data)
        names=[tool['name'] if api=='responses' else tool['function']['name'] for tool in initial.get('tools',[])]
        self.assertNotIn('mcp_dailyroll_list_series',names)
        if canonical: self.assertIn(canonical,names)
        if mode not in ('disabled','ambiguous','invented'):
            continued=json.loads(opener.open.call_args_list[-1].args[0].data)
            if api=='responses':
                replay=[item for item in continued['input'] if item.get('type')=='function_call']
                self.assertEqual(replay[0]['name'],canonical)
                self.assertEqual(replay[0]['call_id'],'call-1')
            else:
                assistant=next(item for item in continued['messages'] if item.get('tool_calls'))
                self.assertEqual(assistant['tool_calls'][0]['function']['name'],canonical)
                self.assertEqual(assistant['tool_calls'][0]['id'],'call-1')


if __name__=='__main__': unittest.main()
