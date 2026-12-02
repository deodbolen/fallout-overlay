"""Mocked HTTP search lifecycles; no real gateway, search, or MCP calls."""
from copy import deepcopy
import io
import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
import yes_man
from yes_man_request import RequestContext, RequestCancelled


class SearchDeliveryTests(unittest.TestCase):
    def config(self, api='responses', protocol='OpenAI compatible'):
        return dict(yes_man.DEFAULT, model='test', api_protocol=api, protocol=protocol,
                    url='https://gateway.example/v1', api_key='private-key', search_enabled=True)

    def response(self, api, protocol, call=False):
        function={'name':'web_search','arguments':'{"query":"movie reviews"}'}
        if api=='responses':
            output=([{'type':'reasoning','id':'reasoning-1','summary':[],'encrypted_content':'opaque'},
                     {'type':'function_call','id':'fc-1','call_id':'call-1',**function}]
                    if call else [{'type':'message','role':'assistant','content':[
                        {'type':'output_text','text':'Final answer'}]}])
            return {'status':'completed','output':output}
        message=({'role':'assistant','content':'','tool_calls':[
            {'type':'function','id':'call-1','function':function}]}
            if call else {'role':'assistant','content':'Final answer'})
        return {'message':message} if protocol=='Ollama' else {'choices':[{'message':message}]}

    def stream(self, data):
        stream=MagicMock()
        stream.__enter__.return_value.read.return_value=json.dumps(data).encode()
        return stream

    def gateway_timeout(self):
        return HTTPError('https://gateway.example/v1/responses',504,'Gateway Timeout',{},
                         io.BytesIO(b'{"error":{"message":"private-key sensitive query"}}'))

    def test_text_and_search_round_trips_all_protocols(self):
        for api,protocol in (('responses','OpenAI compatible'),('chat_completions','OpenAI compatible'),
                             ('chat_completions','Ollama')):
            for mode in ('text','success','empty','failed'):
                with self.subTest(api=api,protocol=protocol,mode=mode):
                    history=[{'role':'user','content':'Find reviews'}]; original=deepcopy(history)
                    responses=[self.response(api,protocol,True),self.response(api,protocol)]
                    if mode=='text': responses=responses[1:]
                    opener=MagicMock(); opener.open.side_effect=[self.stream(data) for data in responses]
                    results={'results':[] if mode=='empty' else [
                        {'url':'https://reviews.example/article','title':'Review','snippet':'Snippet'}]}
                    with patch('yes_man.build_opener',return_value=opener), \
                         patch('yes_man_search.search',return_value=results) as search, \
                         patch('yes_man_sources.retrieve_page',return_value={
                             'ok':True,'text':'Retrieved review','final_url':'https://reviews.example/article'}) as fetch:
                        if mode=='failed': search.side_effect=ValueError('Web search failed. Check SearXNG connectivity.')
                        answer=yes_man.reply(self.config(api,protocol),history)
                    self.assertIn('Final answer',answer)
                    self.assertEqual(history,original)
                    self.assertEqual(search.call_count,0 if mode=='text' else 1)
                    self.assertEqual(fetch.call_count,1 if mode=='success' else 0)
                    self.assertEqual(opener.open.call_count,1 if mode=='text' else 2)
                    self.assertTrue(all(call.kwargs['timeout']==90 for call in opener.open.call_args_list))
                    if mode=='text': continue
                    payload=json.loads(opener.open.call_args.args[0].data)
                    if api=='responses':
                        self.assertEqual(payload['tools'][0]['name'],'web_search')
                        self.assertEqual(payload['tools'][0]['type'],'function')
                        self.assertTrue(any(item.get('type')=='reasoning' for item in payload['input']))
                        outputs=[item for item in payload['input'] if item.get('type')=='function_call_output']
                        self.assertEqual(len(outputs),1)
                        self.assertEqual(outputs[0]['call_id'],'call-1')
                        result=json.loads(outputs[0]['output'])
                    else:
                        tool=payload['messages'][-1]
                        self.assertEqual(tool['tool_name'] if protocol=='Ollama' else tool['tool_call_id'],
                                         'web_search' if protocol=='Ollama' else 'call-1')
                        result=json.loads(tool['content'])
                    if mode=='failed': self.assertIn('Web search failed',result['error'])
                    elif mode=='empty': self.assertEqual(result['results'],[])
                    else: self.assertEqual(result['results'][0]['page']['text'],'Retrieved review')

    def test_gateway_504_before_execution_is_distinct_and_sanitized(self):
        opener=MagicMock(); opener.open.side_effect=self.gateway_timeout()
        with patch('yes_man.build_opener',return_value=opener), patch('yes_man_search.search') as search:
            with self.assertRaises(ValueError) as caught: yes_man.reply(self.config(),[])
        error=str(caught.exception)
        for phrase in ('before local tool execution','Gateway returned HTTP 504','web search was not invoked'):
            self.assertIn(phrase,error)
        for phrase in ('private-key','sensitive query','Local LLM request timed out'): self.assertNotIn(phrase,error)
        search.assert_not_called()
        self.assertEqual(opener.open.call_count,1)

    def test_continuation_504_reports_actual_search_attempt_and_failure(self):
        for failed in (False,True):
            with self.subTest(failed=failed):
                opener=MagicMock()
                opener.open.side_effect=[self.stream(self.response('responses','OpenAI compatible',True)),self.gateway_timeout()]
                with patch('yes_man.build_opener',return_value=opener), \
                     patch('yes_man_search.search',return_value={'results':[]}) as search:
                    if failed: search.side_effect=ValueError('Web search failed.')
                    with self.assertRaises(ValueError) as caught: yes_man.reply(self.config(),[])
                self.assertIn('Model continuation failed',str(caught.exception))
                self.assertIn('attempted: 1; failed: '+str(int(failed)),str(caught.exception))
                self.assertIn('HTTP 504',str(caught.exception))
                search.assert_called_once()
                self.assertEqual(opener.open.call_count,2)

    def test_local_timeout_direct_or_urlerror_is_not_gateway_504(self):
        for failure in (TimeoutError('sensitive'),URLError(TimeoutError('sensitive'))):
            opener=MagicMock(); opener.open.side_effect=failure
            with patch('yes_man.build_opener',return_value=opener), patch('yes_man_search.search') as search:
                with self.assertRaises(ValueError) as caught: yes_man.reply(self.config(),[])
            self.assertIn('Local LLM request timed out',str(caught.exception))
            self.assertNotIn('504',str(caught.exception))
            self.assertNotIn('sensitive',str(caught.exception))
            search.assert_not_called()
            self.assertEqual(opener.open.call_count,1)

    def test_continuation_timeout_and_parse_failure_do_not_repeat_search(self):
        malformed=self.stream({})
        for failure,expected in ((TimeoutError(), 'Local LLM request timed out'),
                                 (malformed, 'Invalid or incomplete Responses API reply')):
            opener=MagicMock()
            opener.open.side_effect=[self.stream(self.response('responses','OpenAI compatible',True)),failure]
            with patch('yes_man.build_opener',return_value=opener), \
                 patch('yes_man_search.search',return_value={'results':[]}) as search:
                with self.assertRaises(ValueError) as caught: yes_man.reply(self.config(),[])
            self.assertIn('Model continuation failed',str(caught.exception))
            self.assertIn(expected,str(caught.exception))
            self.assertIn('attempted: 1; failed: 0',str(caught.exception))
            search.assert_called_once()
            self.assertEqual(opener.open.call_count,2)

    def test_search_server_http_failure_remains_a_local_tool_result(self):
        model=MagicMock()
        model.open.side_effect=[self.stream(self.response('responses','OpenAI compatible',True)),
                                self.stream(self.response('responses','OpenAI compatible'))]
        failure=self.gateway_timeout()
        self.addCleanup(failure.close)
        searxng=MagicMock(); searxng.open.side_effect=failure
        with patch('yes_man.build_opener',return_value=model), \
             patch('yes_man_search.build_opener',return_value=searxng), \
             patch('yes_man_sources.retrieve_page') as fetch:
            self.assertEqual(yes_man.reply(self.config(),[]),'Final answer')
        payload=json.loads(model.open.call_args.args[0].data)
        tool=next(item for item in payload['input'] if item.get('type')=='function_call_output')
        self.assertIn('Web search failed',json.loads(tool['output'])['error'])
        self.assertNotIn('private-key',tool['output'])
        searxng.open.assert_called_once()
        fetch.assert_not_called()

    def test_cancellation_wins_over_transport_failure(self):
        context=RequestContext()
        def cancelled(*args,**kwargs):
            context.cancel()
            raise self.gateway_timeout()
        opener=MagicMock(); opener.open.side_effect=cancelled
        with patch('yes_man.build_opener',return_value=opener), patch('yes_man_search.search') as search:
            with self.assertRaises(RequestCancelled): yes_man.reply(self.config(),[],context=context)
        search.assert_not_called()


if __name__=='__main__': unittest.main()
