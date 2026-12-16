"""Optional JSON-object transport contract; isolated from live providers."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

import yes_man
import yes_man_llm_controller as controller
import yes_man_llm_invocation as invocation
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_state import PolicyRequestState
from yes_man_request import RequestContext


class StructuredOutputTransportTests(unittest.TestCase):
    POLICY={'policy_id':'structured-output-tests','policy_revision':1,
            'selection_revision':1,'revision':{}}
    MESSAGES=[{'role':'user','content':'Return a short JSON object.'}]
    CONNECTION={'protocol':'OpenAI compatible','api_protocol':'chat_completions',
                'structured_output':None,
                'url':'https://gateway.example/v1','model':'test-model',
                'api_key':'private-test-key','verify_tls':True}
    RESOLVED={'id':'saved-llm-identity','record_id':'saved-record',
              'display_name':'Test model','revision':{},'policy_id':'structured-output-tests',
              'role':'routing','connection':CONNECTION}
    DEFINITION={'type':'function','function':{'name':'ping_test','description':'Test function.',
        'parameters':{'type':'object','properties':{},'additionalProperties':False}}}

    @staticmethod
    def worker(function,*args):
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(function,*args).result(timeout=5)

    def config(self,api='chat_completions',protocol='OpenAI compatible'):
        return dict(yes_man.DEFAULT,protocol=protocol,api_protocol=api,
                    url='https://gateway.example/v1',model='test-model',api_key='private-test-key')

    def test_controller_and_invocation_propagate_application_option_once(self):
        selected=dict(self.POLICY)
        routing=dict(self.RESOLVED,connection=dict(self.CONNECTION,structured_output='json_object'))
        resolved={'policy_id':selected['policy_id'],'roles':{'routing':routing}}
        context=RequestContext('policy')
        response={'role':'assistant','content':'{"ok":true}'}
        with patch.object(controller,'resolve_selected_roles',return_value=resolved) as resolve, \
             patch.object(yes_man,'_completion',return_value=response) as completion:
            result=self.worker(controller.invoke_policy_role,selected,'routing',
                {'messages':self.MESSAGES,'structured_output':'json_object'},context)
        self.assertEqual(result['status'],'success')
        self.assertEqual(result['text'],'{"ok":true}')
        resolve.assert_called_once()
        completion.assert_called_once()
        self.assertEqual(completion.call_args.kwargs['structured_output'],'json_object')
        self.assertEqual(completion.call_count,1)

    def test_chat_completions_json_object_and_absent_option_payloads(self):
        _,_,payload=yes_man._completion_request(self.config(),self.MESSAGES,
                                                 structured_output='json_object')
        self.assertEqual(payload['response_format'],{'type':'json_object'})
        _,_,legacy=yes_man._completion_request(self.config(),self.MESSAGES)
        self.assertEqual(legacy,{'model':'test-model','messages':self.MESSAGES,'stream':False})
        self.assertNotIn('response_format',legacy)

    def test_responses_json_object_and_absent_option_payloads(self):
        _,_,payload=yes_man._completion_request(self.config('responses'),self.MESSAGES,
                                                 structured_output='json_object')
        self.assertEqual(payload['text'],{'format':{'type':'json_object'}})
        _,_,legacy=yes_man._completion_request(self.config('responses'),self.MESSAGES)
        self.assertEqual(legacy,{'model':'test-model','input':self.MESSAGES,'stream':False,
                                 'store':False,'include':['reasoning.encrypted_content']})
        self.assertNotIn('text',legacy)

    def test_invalid_option_values_are_rejected_before_transport(self):
        with patch.object(yes_man,'_completion') as completion:
            for invalid in ('json_schema','JSON_OBJECT',True,None,{},['json_object']):
                with self.subTest(invalid=invalid):
                    result=invocation.invoke_role_model(self.RESOLVED,
                        {'messages':self.MESSAGES,'structured_output':invalid},RequestContext('policy'))
                    self.assertEqual(result['status'],'error')
                    self.assertEqual(result['reason'],'invalid_model_request')
            completion.assert_not_called()

    def test_native_ollama_endpoint_rejects_option_without_transport(self):
        ollama=dict(self.CONNECTION,protocol='Ollama',api_protocol='chat_completions',
                    url='http://localhost:11434')
        resolved=dict(self.RESOLVED,connection=ollama)
        with patch.object(yes_man,'_completion') as completion:
            result=invocation.invoke_role_model(resolved,
                {'messages':self.MESSAGES,'structured_output':'json_object'},RequestContext('policy'))
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['reason'],'structured_output_unsupported')
        completion.assert_not_called()

    def test_provider_rejection_does_not_retry_or_fall_back(self):
        selected=dict(self.POLICY)
        routing=dict(self.RESOLVED,connection=dict(self.CONNECTION,structured_output='json_object'))
        resolved={'policy_id':selected['policy_id'],'roles':{'routing':routing}}
        with patch.object(controller,'resolve_selected_roles',return_value=resolved) as resolve, \
             patch.object(yes_man,'_completion',side_effect=RuntimeError('private provider response')) as completion:
            result=self.worker(controller.invoke_policy_role,selected,'routing',
                {'messages':self.MESSAGES,'structured_output':'json_object'},RequestContext('policy'))
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['reason'],'model_request_failed')
        resolve.assert_called_once()
        completion.assert_called_once()

    def test_model_response_cannot_change_saved_connection_capability(self):
        resolved={**self.RESOLVED,'connection':dict(self.CONNECTION,structured_output='json_object')}
        original=dict(resolved['connection'])
        response={'role':'assistant','content':'{"structured_output":null,"protocol":"Ollama"}'}
        with patch.object(yes_man,'_completion',return_value=response) as completion:
            result=invocation.invoke_role_model(resolved,{'messages':self.MESSAGES},RequestContext('policy'))
        self.assertEqual(result['status'],'success')
        self.assertEqual(resolved['connection'],original)
        completion.assert_called_once()

    def test_native_tool_choice_and_response_normalization_remain_unchanged(self):
        call={'type':'function','id':'call-1','function':{'name':'ping_test','arguments':'{}'}}
        response={'role':'assistant','content':'','tool_calls':[call]}
        with patch.object(yes_man,'_completion',return_value=response) as completion:
            result=invocation.invoke_role_model(self.RESOLVED,{
                'messages':self.MESSAGES,'tool_definitions':[self.DEFINITION],
                'tool_choice':'ping_test'},RequestContext('policy'))
        self.assertEqual(result['status'],'success')
        self.assertEqual(result['tool_calls'],[call])
        self.assertNotIn('structured_output',completion.call_args.kwargs)
        self.assertEqual(completion.call_args.kwargs['tool_choice'],'ping_test')
        completion.assert_called_once()
        for api,expected_choice in (
                ('chat_completions',{'type':'function','function':{'name':'ping_test'}}),
                ('responses',{'type':'function','name':'ping_test'})):
            with self.subTest(api=api):
                _,_,payload=yes_man._completion_request(self.config(api),self.MESSAGES,
                    tool_definitions=[self.DEFINITION],tool_choice='ping_test')
                self.assertEqual(payload['tool_choice'],expected_choice)
                self.assertIn('tools',payload)
                self.assertNotIn('response_format',payload)
                self.assertNotIn('text',payload)

    def test_routing_stage_does_not_enable_structured_output_yet(self):
        context=RequestContext('policy')
        projection={'status':'complete','tools':[],'omitted_tool_count':0}
        status={'status':'empty','total':0,'completed':0,'failed':0}
        state=PolicyRequestState(self.POLICY['policy_id'],context)
        continuation=PolicyModelContinuation(state,self.POLICY,context,read_only=True,
            capability_projection=projection,ui_discovery_status=status)
        snapshot=state.snapshot()
        plan=continuation.reserve({'request_id':snapshot['request_id'],'stage_id':None,
                                   'decision':'routing'})
        request={'messages':[{'role':'system','content':'Return a JSON proposal.'},
                             {'role':'user','content':'Hello.'}],
                 'tool_definitions':[]}
        with patch('yes_man_policy_continuation._invoke_policy_model',return_value={
                'status':'success','text':'{"outcome":"conversation"}',
                'tool_calls':[],'message':{'role':'assistant','content':'{"outcome":"conversation"}'}}) as invoke:
            result=self.worker(continuation.invoke_routing,plan['stage_id'],request)
        self.assertEqual(result['status'],'success')
        self.assertEqual(result['proposal'],{'outcome':'conversation'})
        invoke.assert_called_once()
        self.assertNotIn('structured_output',invoke.call_args.args[2])


if __name__=='__main__': unittest.main()
