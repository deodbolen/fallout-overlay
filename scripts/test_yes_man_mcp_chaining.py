"""Inspect actual serialized continuation payloads; all model/MCP I/O mocked."""
from copy import deepcopy
import json
import unittest
from unittest.mock import MagicMock, Mock, patch

import yes_man
import yes_man_mcp_runtime as runtime
import yes_man_mcp_terminal as terminal
from yes_man_request import RequestContext, RequestCancelled
import test_yes_man_search_delivery as delivery


class McpChainingTests(unittest.TestCase):
    def fixture(self):
        names=['list_profiles','list_series','list_episodes','create_playlist']+['extra_'+str(i) for i in range(24)]
        tools=[{'name':name,'description':'Tool '+name,'inputSchema':{
            'type':'object','properties':{'input':{'type':'string'}},'additionalProperties':False}} for name in names]
        server={'id':'server','name':'Configured MCP server','transport':'streamable-http',
            'url':'https://mcp.example/mcp','enabled':True,'tool_permissions':{name:{
                'enabled':True,'approval':'always_ask' if name=='create_playlist' else 'always_allow'} for name in names}}
        server['tool_permissions']['extra_23']['enabled']=False
        records=runtime.model_tool_definitions(runtime.eligible_tools(server,tools))
        mapping=runtime.build_tool_mapping(records)
        aliases={binding['tool_name']:alias for alias,binding in mapping.items()}
        return server,tools,mapping,aliases

    def run_chain(self, api, protocol, names, *, allow=True, revoke=None, cancel_after_first=False,
                  force_batch=False):
        server,tools,mapping,aliases=self.fixture(); before=deepcopy((server,tools))
        config=delivery.SearchDeliveryTests().config(api,protocol)
        history=[{'role':'user','content':'Complete the requested multi-step operation.'}]
        original=deepcopy(history)
        payloads=[]; prompts=[]; tool_requests=[]; context=RequestContext()
        def model(request, **kwargs):
            payloads.append(json.loads(request.data)); index=len(payloads)-1
            self.assertEqual(kwargs['timeout'],90)
            if index<len(names):
                name=names[index]
                call={'role':'assistant','content':'','tool_calls':[{'type':'function','id':f'call-{index}',
                      'function':{'name':aliases[name],'arguments':'{"input":"fixture"}'}}]}
                if force_batch: call['tool_calls'].append({'type':'function','id':'other',
                    'function':{'name':aliases['list_series'],'arguments':'{}'}})
                if protocol=='Ollama':
                    for item in call['tool_calls']: item.pop('id',None)
                if api=='responses':
                    output=[{'type':'reasoning','id':f'reason-{index}','summary':[],'encrypted_content':'opaque'}]
                    output.extend({'type':'function_call','id':f'fc-{index}-{i}','call_id':item['id'],
                                   **item['function']} for i,item in enumerate(call['tool_calls']))
                    data={'status':'completed','output':output}
                else: data={'message':call} if protocol=='Ollama' else {'choices':[{'message':call}]}
            else:
                data=delivery.SearchDeliveryTests().response(api,protocol)
            return delivery.SearchDeliveryTests().stream(data)
        opener=MagicMock(); opener.open.side_effect=model
        transport=Mock()
        def tools_call(method, params, **kwargs):
            self.assertEqual(method,'tools/call')
            tool_requests.append(deepcopy(params))
            if len(tool_requests)==1:
                if revoke: server['tool_permissions'][revoke]['enabled']=False
                if cancel_after_first: context.cancel()
            return {'content':[{'type':'text','text':'Real mocked result '+params['name']}],
                    'structuredContent':{'tool':params['name']}}
        transport.request.side_effect=tools_call
        def present(proposal,resolve):
            prompts.append(proposal)
            resolve(allow)
        def handler(message,mapping,protocol,context=None):
            return terminal.mcp_tool_response(message,mapping,protocol,context,on_approval=present)
        error=None; answer=None
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch.object(runtime,'create_runtime_transport',return_value=transport), \
             patch('yes_man.build_opener',return_value=opener), \
             patch.dict('sys.modules',{'gi':None,'gi.repository':None,'yes_man_mcp_approval':None}):
            try:
                answer=yes_man.reply(config,history,context,discovered_by_server={'server':tools},mcp_response_handler=handler)
            except (ValueError,RequestCancelled) as failure: error=failure
        self.assertEqual(history,original)
        if not revoke: self.assertEqual((server,tools),before)
        return SimpleResult(answer,error,payloads,prompts,tool_requests,aliases,tools,transport)

    def tool_names(self, payload, api):
        return {tool['name'] if api=='responses' else tool['function']['name'] for tool in payload.get('tools',[])}

    def test_three_read_calls_keep_all_eligible_definitions_and_results_each_turn(self):
        for api,protocol in (('chat_completions','OpenAI compatible'),('responses','OpenAI compatible'),
                             ('chat_completions','Ollama')):
            with self.subTest(api=api,protocol=protocol):
                result=self.run_chain(api,protocol,['list_profiles','list_series','list_episodes'])
                self.assertIsNone(result.error)
                self.assertEqual(result.answer,'Final answer')
                self.assertEqual([call['name'] for call in result.calls],['list_profiles','list_series','list_episodes'])
                self.assertEqual(result.prompts,[])
                expected={'web_search',*result.aliases.values()}
                self.assertEqual(len(expected),28)  # 27 allowed MCP tools plus built-in search.
                for index,payload in enumerate(result.payloads):
                    self.assertEqual(self.tool_names(payload,api),expected)
                    schemas={tool['name']:tool['parameters'] for tool in payload['tools']} if api=='responses' else {
                        tool['function']['name']:tool['function']['parameters'] for tool in payload['tools']}
                    for tool in result.tools[:-1]: self.assertEqual(schemas[result.aliases[tool['name']]],tool['inputSchema'])
                    outputs=([item for item in payload['input'] if item.get('type')=='function_call_output']
                             if api=='responses' else [item for item in payload['messages'] if item.get('role')=='tool'])
                    self.assertEqual(len(outputs),index)
                    for call_index,item in enumerate(outputs):
                        content=item['output'] if api=='responses' else item['content']
                        self.assertEqual(json.loads(content)['status'],'success')
                        self.assertEqual(json.loads(content)['result']['structuredContent']['tool'],
                                         ['list_profiles','list_series','list_episodes'][call_index])
                        if protocol!='Ollama': self.assertEqual(item['call_id'] if api=='responses' else item['tool_call_id'],f'call-{call_index}')
                        else: self.assertEqual(item['tool_name'],result.aliases[['list_profiles','list_series','list_episodes'][call_index]])
                self.assertEqual(len(result.payloads),4)

    def test_second_tool_gets_its_own_approval_and_denial_prevents_execution(self):
        for api in ('chat_completions','responses'):
            for allow in (True,False):
                with self.subTest(api=api,allow=allow):
                    result=self.run_chain(api,'OpenAI compatible',['list_profiles','create_playlist'],allow=allow)
                    self.assertIsNone(result.error)
                    self.assertEqual(len(result.prompts),1)
                    self.assertEqual(result.prompts[0]['tool_name'],'create_playlist')
                    self.assertEqual([call['name'] for call in result.calls],
                                     ['list_profiles','create_playlist'] if allow else ['list_profiles'])
                    self.assertEqual(result.answer,'Final answer')

    def test_repeated_approval_required_calls_get_distinct_invocations(self):
        for api,protocol in (('responses','OpenAI compatible'),('chat_completions','Ollama')):
            result=self.run_chain(api,protocol,['create_playlist','create_playlist'])
            self.assertIsNone(result.error)
            self.assertEqual(len(result.calls),2)
            self.assertEqual(len({prompt['invocation_id'] for prompt in result.prompts}),2)

    def test_revocation_cancellation_mixed_calls_and_bound_remain_fail_closed(self):
        result=self.run_chain('responses','OpenAI compatible',['list_profiles','list_series'],revoke='list_series')
        self.assertIsInstance(result.error,ValueError)
        self.assertEqual(len(result.calls),1)
        self.assertNotIn(result.aliases['list_series'],self.tool_names(result.payloads[1],'responses'))
        result=self.run_chain('responses','OpenAI compatible',['list_profiles','list_series'],cancel_after_first=True)
        self.assertIsInstance(result.error,RequestCancelled)
        self.assertEqual(len(result.calls),1)
        self.assertEqual(len(result.payloads),1)
        result=self.run_chain('responses','OpenAI compatible',['list_profiles'],force_batch=True)
        self.assertIsNone(result.error)
        self.assertEqual([call['name'] for call in result.calls],['list_profiles','list_series'])
        result=self.run_chain('responses','OpenAI compatible',[
            'list_profiles','list_series','list_episodes','list_profiles','list_series','create_playlist'])
        self.assertIn('final request is answer-only',str(result.error))
        self.assertEqual(len(result.payloads),6)
        self.assertEqual(len(result.calls),5)
        self.assertEqual(result.prompts,[])


class SimpleResult:
    def __init__(self, answer,error,payloads,prompts,calls,aliases,tools,transport):
        self.answer,self.error,self.payloads,self.prompts,self.calls=answer,error,payloads,prompts,calls
        self.aliases,self.tools,self.transport=aliases,tools,transport


if __name__=='__main__': unittest.main()
