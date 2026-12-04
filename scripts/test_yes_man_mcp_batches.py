"""Sequential batches through real serializers/coordinator, mocked external I/O."""
from copy import deepcopy
import json
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

import yes_man
import yes_man_mcp_runtime as runtime
import yes_man_mcp_terminal as terminal
from yes_man_request import RequestContext, RequestCancelled
import test_yes_man_mcp_chaining as chaining
import test_yes_man_search_delivery as delivery


class BatchTests(unittest.TestCase):
    def run_batch(self, api='responses', protocol='OpenAI compatible', batches=None, *, decisions=(),
                  revoke_after=None, cancel_after=None, duplicate_ids=False, corrupt_result=False):
        server,tools,mapping,aliases=chaining.McpChainingTests().fixture()
        batches=batches or [['list_profiles','list_series']]
        events=[]; prompts=[]; requests=[]; payloads=[]; statuses=[]; answers=[]
        context=RequestContext(); before=deepcopy((server,tools)); choice=iter(decisions)
        def model(request, **kwargs):
            payloads.append(json.loads(request.data)); turn=len(payloads)-1
            if turn<len(batches):
                calls=[]
                for index,name in enumerate(batches[turn]):
                    call={'type':'function','function':{'name':name if name=='web_search' else aliases[name],
                          'arguments':json.dumps({'query':'fixture'}) if name=='web_search' else '{}'}}
                    if protocol!='Ollama' or duplicate_ids: call['id']=('same' if duplicate_ids else f'call-{turn}-{index}')
                    calls.append(call)
                if api=='responses':
                    data={'status':'completed','output':[
                        {'type':'reasoning','id':f'r-{turn}','summary':[],'encrypted_content':'opaque'}]+[
                        {'type':'function_call','id':f'fc-{turn}-{i}','call_id':call['id'],**call['function']}
                        for i,call in enumerate(calls)]}
                else:
                    message={'role':'assistant','content':'','tool_calls':calls}
                    data={'message':message} if protocol=='Ollama' else {'choices':[{'message':message}]}
            else: data=delivery.SearchDeliveryTests().response(api,protocol)
            return delivery.SearchDeliveryTests().stream(data)
        def execute(method, params, **kwargs):
            self.assertEqual(method,'tools/call')
            events.append(params['name']); requests.append(deepcopy(params))
            if revoke_after and len(requests)==1: server['tool_permissions'][revoke_after]['enabled']=False
            if cancel_after==len(requests): context.cancel()
            return {'content':[{'type':'text','text':'Result '+params['name']}]}
        def prompt(proposal,resolve):
            prompts.append(proposal); events.append('ask:'+proposal['tool_name'])
            resolve(next(choice,True))
        def handler(message,mapping,protocol,context=None):
            result=terminal.mcp_tool_response(message,mapping,protocol,context,on_approval=prompt)
            statuses.append(json.loads(result['tool_message']['content'])['status'])
            if corrupt_result:
                result['tool_message']['tool_call_id']='wrong'
            return result
        transport=Mock(); transport.request.side_effect=execute
        opener=MagicMock(); opener.open.side_effect=model
        def search(*args):
            events.append('web_search'); return {'results':[]}
        error=None
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch.object(runtime,'create_runtime_transport',return_value=transport), \
             patch('yes_man.build_opener',return_value=opener), patch('yes_man_search.search',side_effect=search), \
             patch.dict('sys.modules',{'gi':None,'gi.repository':None,'yes_man_mcp_approval':None}):
            try:
                answers.append(yes_man.reply(delivery.SearchDeliveryTests().config(api,protocol),
                    [{'role':'user','content':'Fixture operation'}],context,
                    discovered_by_server={'server':tools},mcp_response_handler=handler))
            except (ValueError,RequestCancelled) as failure: error=failure
        if not revoke_after: self.assertEqual((server,tools),before)
        return dict(error=error,events=events,prompts=prompts,calls=requests,payloads=payloads,
                    statuses=statuses,answers=answers,aliases=aliases)

    def outputs(self, payload, api):
        return ([item for item in payload['input'] if item.get('type')=='function_call_output']
                if api=='responses' else [item for item in payload['messages'] if item.get('role')=='tool'])

    def test_two_three_and_mixed_batches_all_protocols_preserve_order_and_correlation(self):
        for api,protocol in (('chat_completions','OpenAI compatible'),('responses','OpenAI compatible'),
                             ('chat_completions','Ollama')):
            for batch in (['list_profiles','list_series'],['list_profiles','list_series','list_episodes'],
                          ['list_profiles','web_search','list_series']):
                with self.subTest(api=api,protocol=protocol,batch=batch):
                    result=self.run_batch(api,protocol,[batch])
                    self.assertIsNone(result['error'])
                    self.assertEqual(result['events'],batch)
                    self.assertEqual(result['answers'],['Final answer'])
                    outputs=self.outputs(result['payloads'][-1],api)
                    self.assertEqual(len(outputs),len(batch))
                    for index,(name,item) in enumerate(zip(batch,outputs)):
                        content=json.loads(item['output'] if api=='responses' else item['content'])
                        if name=='web_search': self.assertEqual(content['results'],[])
                        else: self.assertEqual(content['result']['content'][0]['text'],'Result '+name)
                        if protocol=='Ollama': self.assertEqual(item['tool_name'],name if name=='web_search' else result['aliases'][name])
                        else: self.assertEqual(item['call_id'] if api=='responses' else item['tool_call_id'],f'call-0-{index}')

    def test_ask_denial_and_revocation_are_separate_per_call(self):
        for api,protocol in (('responses','OpenAI compatible'),('chat_completions','OpenAI compatible'),
                             ('chat_completions','Ollama')):
            result=self.run_batch(api,protocol,[['create_playlist','create_playlist','list_profiles']],decisions=(True,False))
            self.assertIsNone(result['error'])
            self.assertEqual(result['statuses'],['success','denied','success'])
            self.assertEqual([row['name'] for row in result['calls']],['create_playlist','list_profiles'])
            self.assertEqual(len({row['invocation_id'] for row in result['prompts']}),2)
            self.assertEqual(result['events'],['ask:create_playlist','create_playlist','ask:create_playlist','list_profiles'])
            result=self.run_batch(api,protocol,[['list_profiles','list_series','list_episodes']],revoke_after='list_series')
            self.assertIsNone(result['error'])
            self.assertEqual(result['statuses'],['success','error','success'])
            self.assertEqual(result['events'],['list_profiles','list_episodes'])

    def test_cancellation_and_uncertain_delivery_stop_remaining_calls_without_retry(self):
        result=self.run_batch(batches=[['list_profiles','list_series','list_episodes']],cancel_after=1)
        self.assertIsInstance(result['error'],RequestCancelled)
        self.assertEqual(result['events'],['list_profiles'])
        self.assertEqual(len(result['payloads']),1)
        result=self.run_batch(batches=[['list_profiles','list_series']],corrupt_result=True)
        self.assertIn('Post-execution',str(result['error']))
        self.assertEqual(result['events'],['list_profiles'])
        self.assertEqual(len(result['payloads']),1)

    def test_duplicate_or_replayed_ids_never_repeat_execution(self):
        result=self.run_batch(batches=[['list_profiles','list_series']],duplicate_ids=True)
        self.assertIsInstance(result['error'],ValueError)
        self.assertEqual(result['calls'],[])
        result=self.run_batch(batches=[['list_profiles'],['list_profiles']],duplicate_ids=True)
        self.assertIsInstance(result['error'],ValueError)
        self.assertEqual(result['events'],['list_profiles'])

    def test_repeated_ollama_names_correlate_in_original_order_without_ids(self):
        result=self.run_batch('chat_completions','Ollama',[['list_profiles','list_profiles','list_series']])
        self.assertIsNone(result['error'])
        self.assertEqual(result['events'],['list_profiles','list_profiles','list_series'])
        outputs=self.outputs(result['payloads'][-1],'chat_completions')
        self.assertEqual([row['tool_name'] for row in outputs],[
            result['aliases']['list_profiles'],result['aliases']['list_profiles'],result['aliases']['list_series']])

    def test_budget_exhaustion_and_continuations_remain_bounded(self):
        result=self.run_batch(batches=[['list_profiles']*9])
        self.assertIn('8 calls remaining; 9 requested',str(result['error']))
        self.assertEqual(result['calls'],[])
        result=self.run_batch(batches=[['list_profiles']*3,['list_series']*3,['list_episodes']*3])
        self.assertIn('2 calls remaining; 3 requested',str(result['error']))
        self.assertEqual(len(result['calls']),6)
        result=self.run_batch(batches=[['list_profiles']*8])
        self.assertIsNone(result['error'])
        names={tool['name'] for tool in result['payloads'][-1].get('tools',[])}
        self.assertEqual(names,{'web_search'})
        self.assertEqual(len(result['calls']),8)
        result=self.run_batch(batches=[['list_profiles','list_series'],['list_episodes'],['list_profiles']])
        self.assertIsNone(result['error'])
        self.assertEqual(len(result['payloads']),4)
        self.assertEqual(len(result['calls']),4)
        result=self.run_batch(batches=[['list_profiles'],['list_series'],
                                      ['list_episodes','list_profiles','create_playlist']])
        self.assertIsNone(result['error'])
        self.assertEqual(len(result['calls']),5)
        self.assertEqual(len(result['prompts']),1)

    def test_disabled_tool_in_initial_batch_rejects_before_any_invocation(self):
        # Fixture's disabled alias cannot be obtained from the trusted mapping;
        # a forged model name must fail before even the first valid call.
        server,tools,mapping,aliases=chaining.McpChainingTests().fixture()
        server['tool_permissions']['list_series']['enabled']=False
        messages=[{'role':'assistant','tool_calls':[{'id':'a','type':'function','function':{
            'name':aliases['list_profiles'],'arguments':'{}'}},{'id':'b','type':'function','function':{
            'name':aliases['list_series'],'arguments':'{}'}}]}]
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch('yes_man._completion',side_effect=messages),patch.object(terminal,'coordinate_tool_invocation') as execute:
            with self.assertRaisesRegex(ValueError,'unavailable tool'):
                yes_man.reply(delivery.SearchDeliveryTests().config(),[],discovered_by_server={'server':tools},
                              mcp_response_handler=terminal.mcp_tool_response)
            execute.assert_not_called()


if __name__=='__main__': unittest.main()
