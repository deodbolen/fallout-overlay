"""Optional JSON-object transport contract; isolated from live providers."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from urllib.error import HTTPError
import unittest
from unittest.mock import patch

import yes_man
import yes_man_llm_controller as controller
import yes_man_llm_invocation as invocation
import yes_man_mcp_runtime as mcp_runtime
import yes_man_policy_routing_schema as routing_schema
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_state import PolicyRequestState
from yes_man_request import RequestCancelled, RequestContext
from yes_man import _completion
from yes_man_tools import StructuredOutputError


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
    ROUTING_SCHEMA=routing_schema.build_routing_schema({'status':'complete','omitted_tool_count':0,
        'tools':[{'canonical_name':'mcp_service__aaaaaaaaaaaaaaaaaaaa','description':'Read items.',
            'description_truncated':False,'description_sanitized':False,'parameters':[],
            'parameters_complete':True,'omitted_parameter_count':0}]})

    @staticmethod
    def worker(function,*args):
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(function,*args).result(timeout=5)

    def config(self,api='chat_completions',protocol='OpenAI compatible'):
        return dict(yes_man.DEFAULT,protocol=protocol,api_protocol=api,
                    url='https://gateway.example/v1',model='test-model',api_key='private-test-key')

    class Response:
        def __init__(self, body): self.body=body
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def read(self, _limit=-1): return self.body

    @classmethod
    def transport(cls, body, requests):
        def capture(_opener, request, timeout):
            requests.append({'body':request.data,'timeout':timeout})
            return cls.Response(body)
        return capture

    def invoke_schema_role(self, api='chat_completions', *, connection_capability='json_schema',
                           schema=None, request_extra=None):
        resolved={**self.RESOLVED,'connection':dict(self.CONNECTION,api_protocol=api,
            structured_output=connection_capability)}
        request={'messages':self.MESSAGES,'structured_output':'json_schema',
                 'json_schema':self.ROUTING_SCHEMA if schema is None else schema}
        if request_extra:
            request.update(request_extra)
        return invocation.invoke_role_model(resolved,request,RequestContext('policy'))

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

    def test_chat_json_schema_serializes_exact_strict_provider_envelope(self):
        reply={'choices':[{'message':{'role':'assistant','content':'{"outcome":"conversation"}'},
                           'finish_reason':'stop'}]}
        requests=[]
        with patch.object(yes_man,'open_llm',side_effect=self.transport(
                json.dumps(reply).encode(),requests)):
            _completion(self.config('chat_completions'),self.MESSAGES,structured_output='json_schema',
                        json_schema=self.ROUTING_SCHEMA,
                        routing_completion_token_ceiling=invocation.ROUTING_COMPLETION_TOKEN_CEILING)
        self.assertEqual(len(requests),1)
        payload=json.loads(requests[0]['body'])
        self.assertEqual(payload['response_format'],{'type':'json_schema','json_schema':{
            'name':'routing_proposal','strict':True,'schema':self.ROUTING_SCHEMA}})
        self.assertEqual(payload['max_completion_tokens'],512)
        self.assertEqual(payload,{'model':'test-model','messages':self.MESSAGES,'stream':False,
            'response_format':{'type':'json_schema','json_schema':{'name':'routing_proposal',
                'strict':True,'schema':self.ROUTING_SCHEMA}},'max_completion_tokens':512})
        self.assertEqual(requests[0]['timeout'],90)

    def test_responses_json_schema_serializes_exact_native_envelope(self):
        reply={'status':'completed','output':[{'type':'message','role':'assistant','content':[
            {'type':'output_text','text':'{"outcome":"conversation"}'}]}]}
        requests=[]
        with patch.object(yes_man,'open_llm',side_effect=self.transport(
                json.dumps(reply).encode(),requests)):
            _completion(self.config('responses'),self.MESSAGES,structured_output='json_schema',
                        json_schema=self.ROUTING_SCHEMA,
                        routing_completion_token_ceiling=invocation.ROUTING_COMPLETION_TOKEN_CEILING)
        payload=json.loads(requests[0]['body'])
        self.assertEqual(payload['text']['format'],{'type':'json_schema','name':'routing_proposal',
            'strict':True,'schema':self.ROUTING_SCHEMA})
        self.assertEqual(payload['max_output_tokens'],512)
        self.assertEqual(payload['text']['format']['schema'],self.ROUTING_SCHEMA)
        self.assertEqual(payload,{'model':'test-model','input':self.MESSAGES,'stream':False,
            'store':False,'include':['reasoning.encrypted_content'],
            'text':{'format':{'type':'json_schema','name':'routing_proposal','strict':True,
                              'schema':self.ROUTING_SCHEMA}},'max_output_tokens':512})

    def test_serialized_json_schema_request_size_boundary_is_64_kib(self):
        config=self.config()
        schema={'description':''}
        limit=64*1024
        _,_,base=yes_man._completion_request(config,self.MESSAGES,structured_output='json_schema',
            json_schema=schema,routing_completion_token_ceiling=512)
        base_size=len(json.dumps(base,ensure_ascii=True,allow_nan=False).encode('utf-8'))
        schema['description']='x'*(limit-base_size)
        _,_,at_limit=yes_man._completion_request(config,self.MESSAGES,structured_output='json_schema',
            json_schema=schema,routing_completion_token_ceiling=512)
        self.assertEqual(len(json.dumps(at_limit,ensure_ascii=True,
                                                      allow_nan=False).encode('utf-8')),limit)
        schema['description']+='x'
        with self.assertRaises(StructuredOutputError) as raised:
            yes_man._completion_request(config,self.MESSAGES,structured_output='json_schema',
                json_schema=schema,routing_completion_token_ceiling=512)
        self.assertEqual(raised.exception.reason,'structured_output_request_too_large')

    def test_malformed_schema_options_reject_before_http(self):
        with patch.object(yes_man,'open_llm') as transport:
            for options in (
                    {'structured_output':'json_schema'},
                    {'structured_output':'json_schema','json_schema':[]},
                    {'structured_output':'json_schema','json_schema':{'bad':object()}},
                    {'json_schema':self.ROUTING_SCHEMA},
                    {'structured_output':'json_object','json_schema':self.ROUTING_SCHEMA},
                    {'structured_output':'other','json_schema':self.ROUTING_SCHEMA}):
                with self.subTest(options=options):
                    result=invocation.invoke_role_model(self.RESOLVED,
                        {'messages':self.MESSAGES,**options},RequestContext('policy'))
                    self.assertEqual(result['status'],'error')
            transport.assert_not_called()

    def test_json_schema_missing_payload_or_routing_context_has_fixed_diagnostic(self):
        with patch.object(yes_man,'open_llm') as transport:
            missing=invocation.invoke_role_model(self.RESOLVED,
                {'messages':self.MESSAGES,'structured_output':'json_schema'},RequestContext('policy'))
            self.assertEqual(missing['status'],'error')
            self.assertEqual(missing['reason'],'structured_output_invalid')
            nonrouting={**self.RESOLVED,'role':'default',
                        'connection':dict(self.CONNECTION,structured_output='json_schema')}
            wrong_role=invocation.invoke_role_model(nonrouting,{'messages':self.MESSAGES,
                'structured_output':'json_schema','json_schema':self.ROUTING_SCHEMA},RequestContext('policy'))
            self.assertEqual(wrong_role['status'],'error')
            self.assertEqual(wrong_role['reason'],'structured_output_invalid')
            transport.assert_not_called()

    def test_schema_mode_requires_routing_and_trusted_connection_capability(self):
        request={'messages':self.MESSAGES,'structured_output':'json_schema',
                 'json_schema':self.ROUTING_SCHEMA}
        for role,capability in (('default','json_schema'),('tool_execution','json_schema'),
                                ('routing',None),('routing','json_object')):
            selected=dict(self.POLICY)
            resolved_role=dict(self.RESOLVED,role=role,
                connection=dict(self.CONNECTION,structured_output=capability))
            resolved={'policy_id':selected['policy_id'],'roles':{role:resolved_role}}
            with self.subTest(role=role,capability=capability), \
                    patch.object(controller,'resolve_selected_roles',return_value=resolved), \
                    patch.object(controller,'invoke_role_model') as invoke:
                result=self.worker(controller.invoke_policy_role,selected,role,request,RequestContext('policy'))
                self.assertEqual(result['status'],'error')
                invoke.assert_not_called()

    def test_controller_passes_only_trusted_routing_schema_to_invocation(self):
        selected=dict(self.POLICY)
        routing=dict(self.RESOLVED,connection=dict(self.CONNECTION,structured_output='json_schema'))
        resolved={'policy_id':selected['policy_id'],'roles':{'routing':routing}}
        context=RequestContext('policy')
        response={'role':'assistant','content':'{"outcome":"conversation"}'}
        request={'messages':self.MESSAGES,'structured_output':'json_schema',
                 'json_schema':self.ROUTING_SCHEMA}
        with patch.object(controller,'resolve_selected_roles',return_value=resolved), \
             patch.object(yes_man,'_completion',return_value=response) as completion, \
             patch.object(mcp_runtime,'coordinate_tool_invocation') as dispatch, \
             patch.object(mcp_runtime,'invoke_authorized_tool') as authorized:
            result=self.worker(controller.invoke_policy_role,selected,'routing',request,context)
        self.assertEqual(result['status'],'success')
        self.assertEqual(completion.call_count,1)
        self.assertEqual(completion.call_args.kwargs['structured_output'],'json_schema')
        self.assertEqual(completion.call_args.kwargs['json_schema'],self.ROUTING_SCHEMA)
        self.assertEqual(completion.call_args.kwargs['routing_completion_token_ceiling'],512)
        dispatch.assert_not_called()
        authorized.assert_not_called()

    def test_stale_policy_resolution_rejects_schema_before_model_request(self):
        stale_resolution={'policy_id':'different-policy','roles':{}}
        with patch.object(controller,'resolve_selected_roles',return_value=stale_resolution) as resolve, \
                patch.object(controller,'invoke_role_model') as invoke:
            result=self.worker(controller.invoke_policy_role,self.POLICY,'routing',{
                'messages':self.MESSAGES,'structured_output':'json_schema',
                'json_schema':self.ROUTING_SCHEMA},RequestContext('policy'))
        self.assertEqual(result['status'],'error')
        resolve.assert_called_once_with(expected_revision=self.POLICY['revision'],
            expected_policy_revision=self.POLICY['policy_revision'],
            expected_selection_revision=self.POLICY['selection_revision'])
        invoke.assert_not_called()
        with patch.object(controller,'resolve_selected_roles',
                          side_effect=ValueError('stale connection credential')), \
                patch.object(controller,'invoke_role_model') as stale_invoke:
            stale_result=self.worker(controller.invoke_policy_role,self.POLICY,'routing',{
                'messages':self.MESSAGES,'structured_output':'json_schema',
                'json_schema':self.ROUTING_SCHEMA},RequestContext('policy'))
        self.assertEqual(stale_result['status'],'error')
        self.assertNotIn('stale connection credential',str(stale_result))
        stale_invoke.assert_not_called()

    def test_native_ollama_rejects_json_schema_without_transport(self):
        resolved={**self.RESOLVED,'connection':dict(self.CONNECTION,protocol='Ollama',
            url='http://localhost:11434',structured_output='json_schema')}
        with patch.object(yes_man,'open_llm') as transport:
            result=invocation.invoke_role_model(resolved,{'messages':self.MESSAGES,
                'structured_output':'json_schema','json_schema':self.ROUTING_SCHEMA},RequestContext('policy'))
        self.assertEqual(result['status'],'error')
        self.assertIn('reason',result)
        transport.assert_not_called()

    def test_chat_length_finish_reason_is_rejected_without_retry(self):
        reply={'choices':[{'message':{'role':'assistant','content':'{"outcome":'},
                           'finish_reason':'length'}]}
        requests=[]
        with patch.object(yes_man,'open_llm',side_effect=self.transport(
                json.dumps(reply).encode(),requests)):
            result=self.invoke_schema_role()
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['reason'],'provider_response_incomplete')
        self.assertEqual(len(requests),1)

    def test_incomplete_responses_result_is_rejected(self):
        reply={'status':'incomplete','incomplete_details':{'reason':'max_output_tokens'},'output':[]}
        requests=[]
        with patch.object(yes_man,'open_llm',side_effect=self.transport(
                json.dumps(reply).encode(),requests)):
            result=self.invoke_schema_role('responses')
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['reason'],'provider_response_incomplete')
        self.assertEqual(len(requests),1)

    def test_provider_schema_rejection_is_sanitized_and_never_retried(self):
        secret='private-schema-response-and-credential'
        error=HTTPError('https://gateway.example/v1/chat/completions',400,'Bad request',{},
                        BytesIO(secret.encode()))
        requests=[]
        with patch.object(yes_man,'open_llm',side_effect=self.transport_error(error,requests)), \
             patch.object(mcp_runtime,'coordinate_tool_invocation') as dispatch, \
             patch.object(mcp_runtime,'invoke_authorized_tool') as authorized:
            result=self.invoke_schema_role()
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['reason'],'structured_output_provider_rejected')
        self.assertNotIn(secret,str(result))
        self.assertEqual(len(requests),1)
        dispatch.assert_not_called()
        authorized.assert_not_called()

    @classmethod
    def transport_error(cls, error, requests):
        def reject(_opener, request, timeout):
            requests.append({'body':request.data,'timeout':timeout})
            raise error
        return reject

    def test_cancelled_schema_invocation_does_not_send_or_fallback(self):
        context=RequestContext('policy')
        context.cancel()
        with patch.object(yes_man,'open_llm') as transport:
            with self.assertRaises(RequestCancelled):
                invocation.invoke_role_model({**self.RESOLVED,'connection':dict(
                    self.CONNECTION,structured_output='json_schema')},{'messages':self.MESSAGES,
                    'structured_output':'json_schema','json_schema':self.ROUTING_SCHEMA},context)
        transport.assert_not_called()

    def test_schema_transport_preserves_existing_model_credit_reservation(self):
        context=RequestContext('policy')
        state=PolicyRequestState(self.POLICY['policy_id'],context)
        continuation=PolicyModelContinuation(state,self.POLICY,context,read_only=True,
            capability_projection={'status':'complete','tools':[],'omitted_tool_count':0},
            ui_discovery_status={'status':'empty','total':0,'completed':0,'failed':0})
        before=state.snapshot()['remaining']['model_requests']
        plan=continuation.reserve({'request_id':state.snapshot()['request_id'],'stage_id':None,
                                   'decision':'routing'})
        self.assertEqual(plan['role'],'routing')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],before-1)

    def test_invalid_option_values_are_rejected_before_transport(self):
        with patch.object(yes_man,'_completion') as completion:
            for invalid in ('JSON_OBJECT',True,None,{},['json_object']):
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
