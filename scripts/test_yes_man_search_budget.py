"""Budget-aware advertisement through real serializers and mocked HTTP."""
from copy import deepcopy
import json
import unittest
from unittest.mock import MagicMock, patch

import yes_man
import test_yes_man_search_delivery as delivery


class SearchBudgetTests(unittest.TestCase):
    def setUp(self):
        self.fixture=delivery.SearchDeliveryTests()

    def model_call(self, api, protocol, turn, count):
        response=self.fixture.response(api,protocol,True)
        if api=='responses':
            template=response['output'].pop()
            response['output'].extend(dict(template,id=f'fc-{turn}-{i}',call_id=f'call-{turn}-{i}')
                                      for i in range(count))
        else:
            message=response['message'] if protocol=='Ollama' else response['choices'][0]['message']
            template=message['tool_calls'][0]
            message['tool_calls']=[dict(template,id=f'call-{turn}-{i}') for i in range(count)]
        return response

    def run_reply(self, api, protocol, batches, **kwargs):
        opener=MagicMock()
        responses=[self.model_call(api,protocol,turn,count) for turn,count in enumerate(batches)]
        responses.append(self.fixture.response(api,protocol))
        opener.open.side_effect=[self.fixture.stream(data) for data in responses]
        history=[{'role':'user','content':'Find reviews'}]; before=deepcopy(history)
        results={'results':[{'url':f'https://reviews.example/{i}','snippet':'snippet'} for i in range(5)]}
        with patch('yes_man.build_opener',return_value=opener), \
             patch('yes_man_search.search',return_value=results) as search, \
             patch('yes_man_sources.retrieve_page',return_value={
                 'ok':True,'text':'Review evidence','final_url':None}) as fetch:
            answer=yes_man.reply(self.fixture.config(api,protocol),history,**kwargs)
        self.assertIn('Final answer',answer)
        self.assertEqual(history,before)
        self.assertEqual(search.call_count,sum(batches))
        self.assertEqual(fetch.call_count,3)  # Article budget is independent.
        self.assertEqual(opener.open.call_count,len(batches)+1)
        payloads=[json.loads(call.args[0].data) for call in opener.open.call_args_list]
        used=0
        for index,payload in enumerate(payloads):
            names=[tool['name'] if api=='responses' else tool['function']['name']
                   for tool in payload.get('tools',[])]
            self.assertEqual('web_search' in names,used<3)
            if api=='responses':
                outputs=[item for item in payload['input'] if item.get('type')=='function_call_output']
                directive=payload['input'][0]['content']
            else:
                outputs=[item for item in payload['messages'] if item.get('role')=='tool']
                directive=payload['messages'][0]['content']
            self.assertEqual(len(outputs),used)
            self.assertEqual('budget is exhausted' in directive,used==3)
            if used==3: self.assertIn('do not invent facts',directive)
            if index<len(batches): used+=batches[index]
        return payloads

    def test_one_two_three_searches_and_final_answers_all_protocols(self):
        for api,protocol in (('responses','OpenAI compatible'),('chat_completions','OpenAI compatible'),
                             ('chat_completions','Ollama')):
            for batches in ([1],[1,1],[1,1,1],[3],[2,1],[1,2]):
                with self.subTest(api=api,protocol=protocol,batches=batches):
                    self.run_reply(api,protocol,batches)

    def test_oversized_or_exhausted_batches_execute_nothing_extra(self):
        for api in ('responses','chat_completions'):
            for batches,executed,remaining in (([4],0,3),([2,2],2,1),([1,1,1,1],3,0)):
                with self.subTest(api=api,batches=batches):
                    opener=MagicMock()
                    opener.open.side_effect=[self.fixture.stream(self.model_call(api,'OpenAI compatible',turn,count))
                                             for turn,count in enumerate(batches)]
                    with patch('yes_man.build_opener',return_value=opener), \
                         patch('yes_man_search.search',return_value={'results':[]}) as search:
                        with self.assertRaises(ValueError) as caught:
                            yes_man.reply(self.fixture.config(api),[])
                    error=str(caught.exception)
                    self.assertIn('limit is 3 calls per reply',error)
                    self.assertIn(str(remaining)+' remaining',error)
                    self.assertIn('Model requested '+str(batches[-1]),error)
                    self.assertIn('this batch was not executed',error)
                    self.assertNotIn('more specific',error)
                    self.assertEqual(search.call_count,executed)
                    self.assertEqual(opener.open.call_count,len(batches))

    def test_new_requests_get_fresh_budget(self):
        for _ in range(2): self.run_reply('responses','OpenAI compatible',[3])

    def test_mcp_definitions_and_permissions_survive_exhausted_search_budget(self):
        document={'schema_version':1,'servers':[{'id':'server-1','name':'Server','enabled':True,
            'transport':'streamable-http','url':'https://mcp.example/mcp','tool_permissions':{
                'health':{'enabled':True,'approval':'always_ask'},
                'disabled':{'enabled':False,'approval':'always_allow'}}}]}
        tools=[{'name':name,'description':'Inspect','inputSchema':{'type':'object'}}
               for name in ('health','disabled')]
        before=deepcopy(document)
        handler=MagicMock()
        for api in ('responses','chat_completions'):
            with patch('mcp_servers.load',return_value=document):
                payloads=self.run_reply(api,'OpenAI compatible',[3],discovered_by_server={'server-1':tools},
                                        mcp_response_handler=handler)
            names=[[tool['name'] if api=='responses' else tool['function']['name']
                    for tool in payload.get('tools',[])] for payload in payloads]
            self.assertEqual(len(names[0]),2)
            self.assertEqual(names[1],[name for name in names[0] if name!='web_search'])
        handler.assert_not_called()
        self.assertEqual(document,before)


if __name__=='__main__': unittest.main()
