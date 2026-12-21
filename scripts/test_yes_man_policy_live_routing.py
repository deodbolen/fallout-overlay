"""Live Policy Routing integration tests with isolated model and MCP boundaries."""
from concurrent.futures import ThreadPoolExecutor
import json
import unittest
from unittest.mock import Mock, patch

import yes_man_execution as execution
from yes_man_mcp_runtime import build_tool_mapping, model_tool_definitions
from yes_man_request import RequestCancelled, RequestContext


class PolicyLiveRoutingTests(unittest.TestCase):
    def setUp(self):
        self.context=RequestContext('policy')
        self.selected={'policy_id':'live-routing-tests','policy_revision':2,
                       'selection_revision':3,'revision':{'profiles':5}}
        self.resolved_roles=self.resolved(structured_output=None)
        self.metadata={'snapshot':'captured-discovery-metadata'}
        self.record=model_tool_definitions([{'server_id':'routing-test-server',
            'name':'list_items','description':'List available items.',
            'inputSchema':{'type':'object','properties':{},'additionalProperties':False},
            'permission':{'tool_name':'list_items','enabled':True,'approval':'always_ask'}}])[0]
        self.definition=self.record['definition']
        self.TOOL=self.definition['function']['name']
        self.tool_mapping=build_tool_mapping([self.record])
        self.status={'status':'complete','total':1,'completed':1,'failed':0}
        self.projection={'status':'complete','omitted_tool_count':0,'tools':[{
            'canonical_name':self.TOOL,'description':'List available items.',
            'description_truncated':False,'description_sanitized':False,'parameters':[],
            'parameters_complete':True,'omitted_parameter_count':0}]}
        self.registry={'tools':[{'canonical_name':self.TOOL,'server_id':'routing-test-server',
            'tool_name':'list_items','description':'List available items.',
            'inputSchema':{'type':'object','properties':{},'additionalProperties':False}}],
            'tool_mapping':self.tool_mapping,'configuration_token':'a'*64}
        self.selection={'definitions':[self.definition],'tool_mapping':self.tool_mapping}
        self.messages=[{'role':'user','content':'Earlier question.'},
            {'role':'assistant','content':'Earlier response.'},
            {'role':'user','content':'Please explain the available items.'}]

    def resolved(self, *, structured_output=None, default_structured_output=None,
                 routing_protocol='OpenAI compatible'):
        return {**self.selected,'roles':{
            'routing':{'connection':{'protocol':routing_protocol,'structured_output':structured_output}},
            'default':{'connection':{'protocol':'OpenAI compatible',
                                     'structured_output':default_structured_output}},
            'reasoning':{'connection':{'protocol':'OpenAI compatible','structured_output':None}},
            'personality':{'connection':{'protocol':'OpenAI compatible','structured_output':None}},
            'tool_discovery':{'connection':{'protocol':'OpenAI compatible','structured_output':None}},
            'tool_execution':{'connection':{'protocol':'OpenAI compatible','structured_output':None}}}}

    @staticmethod
    def success(text):
        # Match the normalized provider response consumed by PolicyContinuation.
        return {'status':'success','text':text,'tool_calls':[],'message':{}}

    @staticmethod
    def worker(function,*args,**kwargs):
        with ThreadPoolExecutor(max_workers=1) as workers:
            return workers.submit(function,*args,**kwargs).result(timeout=5)

    def invoke_policy_reply(self, route_text, *, messages=None, route_effect=None,
                            routing_capability=None, default_capability=None,
                            routing_protocol='OpenAI compatible'):
        import yes_man_policy_conversation as conversation
        import yes_man_mcp_terminal as terminal
        import yes_man_policy_operation as operation
        import yes_man_llm_policy_resolver as resolver
        import yes_man_policy_tool_registry as registry
        from yes_man_policy_state import PolicyRequestState

        states=[]
        calls=[]
        self.last_calls=calls
        self.last_states=states
        def create_state(*args,**kwargs):
            state=PolicyRequestState(*args,**kwargs)
            states.append(state)
            return state
        def model(policy,role,request,context):
            calls.append((policy,role,request,context))
            if role=='routing':
                if route_effect is not None: return route_effect(context)
                return self.success(route_text)
            if role=='tool_execution':
                content=''
                tool_call={'type':'function','function':{
                    'name':'policy_prepare_routed_action',
                    'arguments':'{"arguments":{},"bindings":[]}'}}
                message={'content':content,'tool_calls':[tool_call]}
                return {'status':'success','text':content,'tool_calls':[tool_call],'message':message}
            if role=='reasoning': return self.success('A concise factual answer.')
            if role=='personality': return self.success('A concise factual answer.')
            raise AssertionError('Unexpected model role.')
        latest=messages or self.messages
        resolved=self.resolved(structured_output=routing_capability,
                               default_structured_output=default_capability,
                               routing_protocol=routing_protocol)
        model_mock=Mock(side_effect=model)
        with patch.object(conversation,'classify_read_only_policy',
                          return_value={'path':'reasoning','requires_tools':False}), \
             patch.object(conversation,'policy_discovery_task',return_value=None), \
             patch.object(operation,'explicit_policy_sequence',return_value=None), \
             patch.object(operation,'explicit_policy_operation',return_value=None), \
             patch.object(operation,'natural_policy_operation',return_value=None), \
             patch.object(resolver,'resolve_selected_roles',return_value=resolved), \
             patch.object(conversation,'resolve_selected_roles',return_value=resolved), \
             patch.object(registry,'project_policy_capabilities_for_discovery',
                          return_value=self.projection) as project, \
             patch.object(registry,'build_policy_tool_registry',return_value=self.registry), \
             patch.object(registry,'project_policy_capabilities',return_value=self.projection), \
             patch.object(registry,'select_policy_tools',return_value=self.selection), \
             patch.object(conversation,'PolicyRequestState',side_effect=create_state), \
             patch.object(terminal,'policy_proposal_approval',
                          side_effect=AssertionError('Routed preparation must not request approval.')) as approval, \
             patch('yes_man_policy_continuation._invoke_policy_model',new=model_mock) as invoke, \
             patch('yes_man_policy_invocation._invoke_policy_model',new=model_mock) as role_invoke, \
             patch('yes_man_mcp_runtime.coordinate_tool_invocation',
                   side_effect=AssertionError('Routing must not dispatch MCP tools.')) as dispatch:
            self.last_invoke=invoke
            self.last_role_invoke=role_invoke
            self.last_dispatch=dispatch
            self.last_approval=approval
            result=self.worker(execution.policy_reply,{},latest,context=self.context,
                policy_discovery_metadata=self.metadata,policy_discovery_status=self.status)
        return result,calls,states,invoke,dispatch,project

    def test_ordinary_request_routes_once_with_bounded_context_and_catalog(self):
        result,calls,states,invoke,dispatch,project=self.invoke_policy_reply(
            '{"outcome":"conversation"}')
        self.assertEqual(result,'A concise factual answer.')
        self.assertEqual([row[1] for row in calls],['routing','reasoning','personality'])
        self.assertEqual(invoke.call_count,3)
        self.assertEqual(calls[0][0],self.selected)
        request=calls[0][2]
        self.assertEqual(request['tool_definitions'],[])
        self.assertNotIn('structured_output',request)
        self.assertLessEqual(len(request['messages']),32)
        self.assertLessEqual(len(json.dumps(request,ensure_ascii=True,allow_nan=False)),32768)
        self.assertEqual(request['messages'][-1],self.messages[-1])
        catalog=json.loads(request['messages'][-2]['content'].split(': ',1)[1])
        self.assertEqual(catalog['capability_projection'],self.projection)
        self.assertEqual(catalog['discovery_status'],self.status)
        self.assertIn('untrusted data',request['messages'][-2]['content'])
        self.assertEqual(states[0].snapshot()['status'],'completed')
        self.assertEqual(states[0].snapshot()['remaining'],
                         {'model_requests':13,'discovery_requests':0,'mcp_calls':0})
        project.assert_called_once_with(self.metadata,self.status)
        dispatch.assert_not_called()

    def test_routing_drops_oldest_history_only_and_keeps_current_user_last(self):
        messages=[]
        for index in range(22):
            messages.append({'role':'user' if index%2==0 else 'assistant',
                             'content':'history-'+str(index)+' '+('x'*1400)})
        messages.append({'role':'user','content':'Current request.'})
        self.assertLessEqual(len(json.dumps(messages,ensure_ascii=True)),32768)
        result,calls,states,invoke,dispatch,_project=self.invoke_policy_reply(
            '{"outcome":"conversation"}',messages=messages)
        self.assertEqual(result,'A concise factual answer.')
        routing_messages=calls[0][2]['messages']
        self.assertEqual(routing_messages[-1],messages[-1])
        self.assertLess(len(routing_messages),len(messages)+2)
        self.assertLessEqual(len(json.dumps(calls[0][2],ensure_ascii=True)),32768)
        self.assertEqual(invoke.call_count,3)
        dispatch.assert_not_called()

    def test_clarification_and_action_proposal_return_safe_nonexecuting_text(self):
        clarification,calls,states,invoke,dispatch,_project=self.invoke_policy_reply(
            '{"outcome":"clarification","question":"Which item should I explain?"}')
        self.assertEqual(clarification,'To continue, please clarify: Which item should I explain?')
        self.assertLessEqual(len(clarification),len('To continue, please clarify: ')+1024)
        self.assertEqual([row[1] for row in calls],['routing'])
        self.assertEqual(states[0].snapshot()['status'],'completed')
        self.assertEqual(states[0].snapshot()['remaining']['model_requests'],15)
        self.assertEqual(invoke.call_count,1)
        dispatch.assert_not_called()

        action_json=('{"outcome":"action_proposal","operations":[{"canonical_name":"'+self.TOOL+
            '","task":"Read the available items.","dependencies":[]}]}')
        action,calls,states,invoke,dispatch,_project=self.invoke_policy_reply(action_json)
        self.assertEqual(action,'One operation proposal was validated and prepared. It was not authorized or executed.')
        self.assertEqual([row[1] for row in calls],['routing','tool_execution'])
        preparation=calls[1][2]
        self.assertEqual(preparation['tool_choice'],'policy_prepare_routed_action')
        self.assertEqual(len(preparation['tool_definitions']),1)
        wrapper=preparation['tool_definitions'][0]['function']
        self.assertEqual(wrapper['name'],preparation['tool_choice'])
        self.assertEqual(set(wrapper['parameters']['properties']),{'arguments','bindings'})
        self.assertEqual(wrapper['parameters']['required'],['arguments','bindings'])
        self.assertFalse(wrapper['parameters']['additionalProperties'])
        self.assertEqual(wrapper['parameters']['properties']['arguments'],
                         self.definition['function']['parameters'])
        self.assertNotEqual(preparation['tool_definitions'],[self.definition])
        self.assertEqual(states[0].snapshot()['operation_ledger']['records'],[])
        self.assertEqual(states[0].snapshot()['remaining']['mcp_calls'],0)
        self.assertEqual(states[0].snapshot()['remaining']['discovery_requests'],0)
        self.assertEqual(states[0].snapshot()['remaining']['model_requests'],14)
        self.assertEqual(states[0].snapshot()['status'],'completed')
        stage=states[0].snapshot()['stages'][-1]
        output=stage['output']
        self.assertEqual(stage['role'],'tool_execution')
        self.assertEqual(stage['costs'],{'model_requests':1,'discovery_requests':0,'mcp_calls':0})
        self.assertEqual(output['preparation_status'],'prepared')
        self.assertTrue(output['preparation_id'])
        self.assertEqual(output['canonical_name'],self.TOOL)
        self.assertEqual(len(output['definition_sha256']),64)
        self.assertTrue(output['schema_validated'])
        self.assertTrue(output['provenance_validated'])
        self.assertFalse(output['execution_authorized'])
        self.assertFalse(output['execution_attempted'])
        self.assertEqual(invoke.call_count,2)
        self.assertIs(self.last_role_invoke,invoke)
        dispatch.assert_not_called()
        self.last_approval.assert_not_called()

    def test_invalid_proposal_fails_closed_without_reasoning_retry_or_dispatch(self):
        with self.assertRaisesRegex(ValueError,
                r'phase=routing; reason=routing_proposal_validation_rejected; normalized_text_length=8; tool_call_count=0'):
            self.invoke_policy_reply('not-json')
        self.assertEqual([row[1] for row in self.last_calls],['routing'])
        self.assertEqual(self.last_invoke.call_count,1)
        self.last_dispatch.assert_not_called()

    def test_routing_error_presentation_never_exposes_exception_or_response_content(self):
        secret='private-prompt credential-value argument-value raw-response'
        with self.assertRaises(ValueError) as raised:
            self.invoke_policy_reply('not-json '+secret,
                route_effect=lambda _context: (_ for _ in ()).throw(RuntimeError(secret)))
        message=str(raised.exception)
        self.assertIn('reason=routing_controller_invocation_failed',message)
        for value in ('private-prompt','credential-value','argument-value','raw-response'):
            self.assertNotIn(value,message)
        self.assertEqual([row[1] for row in self.last_calls],['routing'])
        self.assertEqual(self.last_invoke.call_count,1)
        self.last_dispatch.assert_not_called()

        self.context=RequestContext('policy')
        messages=[{'role':'user','content':'Question containing '+secret}]
        with self.assertRaises(ValueError) as raised:
            self.invoke_policy_reply('not-json '+secret,messages=messages)
        message=str(raised.exception)
        self.assertIn('reason=routing_proposal_validation_rejected',message)
        for value in ('private-prompt','credential-value','argument-value','raw-response'):
            self.assertNotIn(value,message)
        self.assertEqual([row[1] for row in self.last_calls],['routing'])
        self.assertEqual(self.last_invoke.call_count,1)
        self.last_dispatch.assert_not_called()

    def test_orchestrator_reports_routing_cancellation_without_converting_it_to_error(self):
        import yes_man_policy_conversation as conversation
        context=RequestContext('policy')
        calls=[]
        def cancel_after_invocation(*_args):
            calls.append(1)
            context.cancel()
            return self.success('{"outcome":"conversation"}')
        with patch.object(conversation,'resolve_selected_roles',return_value=self.resolved_roles), \
             patch('yes_man_policy_continuation._invoke_policy_model',side_effect=cancel_after_invocation):
            result=self.worker(conversation.orchestrate_read_only_policy,self.messages,self.selected,context,
                path='reasoning',requires_tools=False,capability_projection=self.projection,
                ui_discovery_status=self.status,routing_enabled=True)
        self.assertEqual(result['status'],'cancelled')
        self.assertEqual(result['diagnostic'],{'phase':'routing','reason':'routing_cancelled'})
        self.assertEqual(calls,[1])

    def test_cancellation_before_and_during_routing_never_retries(self):
        self.context.cancel()
        calls=[]
        with patch('yes_man_policy_continuation._invoke_policy_model',side_effect=lambda *args: calls.append(args)):
            with self.assertRaises(RequestCancelled):
                self.worker(execution.policy_reply,{},self.messages,context=self.context)
        self.assertEqual(calls,[])

        self.context=RequestContext('policy')
        call_count=[]
        def cancel_during(context):
            call_count.append(1)
            context.cancel()
            return self.success('{"outcome":"conversation"}')
        with self.assertRaises(RequestCancelled):
            self.invoke_policy_reply('{"outcome":"conversation"}',route_effect=cancel_during)
        self.assertEqual(call_count,[1])
        self.assertEqual([row[1] for row in self.last_calls],['routing'])
        self.assertEqual(self.last_invoke.call_count,1)
        self.assertEqual(self.last_states[0].snapshot()['status'],'cancelled')
        self.assertEqual(self.last_states[0].snapshot()['remaining']['model_requests'],15)
        self.last_dispatch.assert_not_called()

    def test_explicit_operation_sequence_and_advisory_discovery_bypass_routing(self):
        import yes_man_policy_conversation as conversation
        import yes_man_policy_operation as operation
        import yes_man_llm_policy_resolver as resolver
        import yes_man_policy_tool_registry as registry
        selected=self.selected
        for route in ('single','sequence'):
            with self.subTest(route=route):
                context=RequestContext('policy')
                with patch.object(conversation,'classify_read_only_policy',
                                  return_value={'path':'reasoning','requires_tools':False}), \
                     patch.object(conversation,'policy_discovery_task',return_value=None), \
                     patch.object(operation,'explicit_policy_sequence',
                                  return_value={'operations':[{}]} if route=='sequence' else None), \
                     patch.object(operation,'explicit_policy_operation',
                                  return_value={'operation':'explicit'} if route=='single' else None), \
                     patch.object(operation,'natural_policy_operation',return_value=None), \
                     patch.object(resolver,'resolve_selected_roles',return_value=selected), \
                     patch.object(operation,'run_single_policy_operation',
                                  return_value={'status':'success','text':'single'}) as single, \
                     patch.object(operation,'run_two_policy_operations',
                                  return_value={'status':'success','text':'sequence'}) as sequence, \
                     patch('yes_man_policy_continuation._invoke_policy_model') as model:
                    self.assertEqual(execution.policy_reply({},self.messages,context=context,
                        policy_discovery_metadata=self.metadata,policy_discovery_status=self.status),
                        'sequence' if route=='sequence' else 'single')
                model.assert_not_called()
                if route=='sequence': single.assert_not_called(); sequence.assert_called_once()
                else: single.assert_called_once(); sequence.assert_not_called()

        context=RequestContext('policy')
        with patch.object(conversation,'classify_read_only_policy',
                          return_value={'path':'reasoning','requires_tools':False}), \
             patch.object(operation,'explicit_policy_sequence',return_value=None), \
             patch.object(operation,'explicit_policy_operation',return_value=None), \
             patch.object(operation,'natural_policy_operation',return_value=None), \
             patch.object(resolver,'resolve_selected_roles',return_value=selected), \
             patch.object(registry,'build_policy_tool_registry',return_value={'tools':[{'name':'eligible'}]}), \
             patch.object(registry,'project_policy_capabilities_for_discovery',
                          return_value=self.projection), \
             patch.object(conversation,'orchestrate_read_only_policy',
                          return_value={'status':'success','text':'advisory result'}) as orchestrate, \
             patch('yes_man_policy_continuation._invoke_policy_model') as model:
            output=execution.policy_reply({},[{'role':'user','content':'Discover MCP tools for reading items.'}],
                context=context,policy_discovery_metadata=self.metadata,policy_discovery_status=self.status)
        self.assertEqual(output,'advisory result')
        self.assertEqual(orchestrate.call_args.kwargs['advisory_discovery_task'],'reading items.')
        self.assertIs(orchestrate.call_args.kwargs['routing_enabled'],False)
        model.assert_not_called()

    def test_routing_role_invocation_selects_configured_routing_connection(self):
        import yes_man_llm_controller as controller
        context=RequestContext('policy')
        routing={'id':'routing-profile','connection':{'protocol':'OpenAI compatible',
                 'structured_output':'json_object','api_key':'routing-secret'}}
        default={'id':'default-profile','connection':{'protocol':'OpenAI compatible',
                 'structured_output':None,'api_key':'default-secret'}}
        resolved={'policy_id':self.selected['policy_id'],'roles':{'routing':routing,'default':default}}
        request={'messages':[{'role':'user','content':'Route this request.'}],
                 'tool_definitions':[],'structured_output':'json_object'}
        with patch.object(controller,'resolve_selected_roles',return_value=resolved), \
             patch.object(controller,'invoke_role_model',return_value=self.success('{"outcome":"conversation"}')) as invoke:
            result=self.worker(controller.invoke_policy_role,self.selected,'routing',request,context)
        self.assertEqual(result['status'],'success')
        invoke.assert_called_once_with(routing,request,context)
        self.assertIsNot(invoke.call_args.args[0],default)
        self.assertNotIn('routing-secret',json.dumps(request))

    def test_routing_capability_is_role_specific_and_unconfigured_request_is_unchanged(self):
        configured,calls,states,invoke,dispatch,_project=self.invoke_policy_reply(
            '{"outcome":"conversation"}',routing_capability='json_object')
        self.assertEqual(configured,'A concise factual answer.')
        self.assertEqual(calls[0][2]['structured_output'],'json_object')
        self.assertTrue(all('structured_output' not in row[2] for row in calls[1:]))
        self.assertEqual(states[0].snapshot()['remaining']['model_requests'],13)
        self.assertEqual(invoke.call_count,3)
        dispatch.assert_not_called()
        default_only,calls,states,invoke,dispatch,_project=self.invoke_policy_reply(
            '{"outcome":"conversation"}',default_capability='json_object')
        self.assertEqual(default_only,'A concise factual answer.')
        self.assertNotIn('structured_output',calls[0][2])
        self.assertEqual(invoke.call_count,3)
        dispatch.assert_not_called()

    def test_saved_json_schema_capability_does_not_activate_routing_inference(self):
        result,calls,states,invoke,dispatch,_project=self.invoke_policy_reply(
            '{"outcome":"conversation"}',routing_capability='json_schema')
        self.assertEqual(result,'A concise factual answer.')
        self.assertEqual([row[1] for row in calls],['routing','reasoning','personality'])
        self.assertNotIn('structured_output',calls[0][2])
        self.assertNotIn('structured_output_schema',calls[0][2])
        self.assertEqual(invoke.call_count,3)
        self.assertEqual(states[0].snapshot()['remaining']['model_requests'],13)
        dispatch.assert_not_called()
        self.last_approval.assert_not_called()

    def test_routing_capability_metadata_rejections_happen_before_model_inference(self):
        import yes_man_llm_controller as controller
        context=RequestContext('policy')
        request={'messages':[{'role':'user','content':'Route this request.'}],'tool_definitions':[]}
        configured=self.resolved(structured_output='json_object')
        missing_metadata=self.resolved()
        del missing_metadata['roles']['routing']['connection']['structured_output']
        for label,resolved,request_value,stale in (
                ('missing request option',configured,request,False),
                ('missing trusted metadata',missing_metadata,request,False),
                ('unconfigured but requested',self.resolved(),{**request,'structured_output':'json_object'},False),
                ('native Ollama',self.resolved(structured_output='json_object',routing_protocol='Ollama'),
                 {**request,'structured_output':'json_object'},False),
                ('stale profile revision',configured,{**request,'structured_output':'json_object'},True)):
            with self.subTest(label=label):
                with patch.object(controller,'resolve_selected_roles',
                                  side_effect=ValueError('stale') if stale else None,
                                  return_value=resolved) as resolve, \
                     patch.object(controller,'invoke_role_model') as invoke:
                    result=self.worker(controller.invoke_policy_role,self.selected,'routing',request_value,context)
                self.assertEqual(result['status'],'error')
                invoke.assert_not_called()
                if stale:
                    resolve.assert_called_once_with(expected_revision=self.selected['revision'],
                        expected_policy_revision=self.selected['policy_revision'],
                        expected_selection_revision=self.selected['selection_revision'])

    def test_structured_routing_still_rejects_malformed_json_without_retry(self):
        with self.assertRaisesRegex(ValueError,
                r'phase=routing; reason=routing_proposal_validation_rejected'):
            self.invoke_policy_reply('not-json',routing_capability='json_object')
        self.assertEqual([row[1] for row in self.last_calls],['routing'])
        self.assertEqual(self.last_calls[0][2]['structured_output'],'json_object')
        self.assertEqual(self.last_invoke.call_count,1)
        self.assertEqual(self.last_states[0].snapshot()['remaining']['model_requests'],15)
        self.last_dispatch.assert_not_called()

    def test_prompt_debugger_records_routing_at_transport_interception(self):
        import yes_man_prompt_debugger as debugger
        was_enabled=debugger.enabled()
        debugger.clear()
        debugger.set_enabled(True)
        self.addCleanup(debugger.clear)
        self.addCleanup(debugger.set_enabled,was_enabled)
        class Request:
            full_url='https://models.invalid/v1/chat/completions'
            data=b'{"messages":[]}'
            @staticmethod
            def get_method(): return 'POST'
        class Response:
            status=200
            def __init__(self): self.sent=False
            def read(self,*_args):
                if self.sent: return b''
                self.sent=True
                return b'{"choices":[]}'
            @staticmethod
            def close(): pass
        class Opener:
            @staticmethod
            def open(_request,timeout): return Response()
        @debugger.trace_role
        def send(_selected,role,_body,context):
            response=debugger.open_llm(Opener(),Request(),timeout=1)
            response.read()
            response.close()
        self.worker(send,None,'routing',{},RequestContext('policy'))
        rows=debugger.captures()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['stage'],'routing')
        self.assertEqual(rows[0]['request'],Request.data)
        self.assertTrue(rows[0]['response_complete'])


if __name__=='__main__':
    unittest.main()
