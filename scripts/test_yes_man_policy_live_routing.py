"""Live Policy Routing integration tests with isolated model and MCP boundaries."""
from concurrent.futures import ThreadPoolExecutor
import json
import unittest
from unittest.mock import patch

import yes_man_execution as execution
from yes_man_request import RequestCancelled, RequestContext


class PolicyLiveRoutingTests(unittest.TestCase):
    TOOL='mcp_service_read_items__abcdefghijklmnopqrst'

    def setUp(self):
        self.context=RequestContext('policy')
        self.selected={'policy_id':'live-routing-tests','policy_revision':2,
                       'selection_revision':3,'revision':{'profiles':5}}
        self.metadata={'snapshot':'captured-discovery-metadata'}
        self.status={'status':'complete','total':1,'completed':1,'failed':0}
        self.projection={'status':'complete','omitted_tool_count':0,'tools':[{
            'canonical_name':self.TOOL,'description':'Read available items.',
            'description_truncated':False,'description_sanitized':False,'parameters':[],
            'parameters_complete':True,'omitted_parameter_count':0}]}
        self.messages=[{'role':'user','content':'Earlier question.'},
            {'role':'assistant','content':'Earlier response.'},
            {'role':'user','content':'Please explain the available items.'}]

    @staticmethod
    def success(text):
        # Match the normalized provider response consumed by PolicyContinuation.
        return {'status':'success','text':text,'tool_calls':[],'message':{}}

    @staticmethod
    def worker(function,*args,**kwargs):
        with ThreadPoolExecutor(max_workers=1) as workers:
            return workers.submit(function,*args,**kwargs).result(timeout=5)

    def invoke_policy_reply(self, route_text, *, messages=None, route_effect=None):
        import yes_man_policy_conversation as conversation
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
            if role=='reasoning': return self.success('A concise factual answer.')
            if role=='personality': return self.success('A concise factual answer.')
            raise AssertionError('Unexpected model role.')
        latest=messages or self.messages
        with patch.object(conversation,'classify_read_only_policy',
                          return_value={'path':'reasoning','requires_tools':False}), \
             patch.object(conversation,'policy_discovery_task',return_value=None), \
             patch.object(operation,'explicit_policy_sequence',return_value=None), \
             patch.object(operation,'explicit_policy_operation',return_value=None), \
             patch.object(operation,'natural_policy_operation',return_value=None), \
             patch.object(resolver,'resolve_selected_roles',return_value=self.selected), \
             patch.object(conversation,'resolve_selected_roles',return_value=self.selected), \
             patch.object(registry,'project_policy_capabilities_for_discovery',
                          return_value=self.projection) as project, \
             patch.object(conversation,'PolicyRequestState',side_effect=create_state), \
             patch('yes_man_policy_continuation._invoke_policy_model',side_effect=model) as invoke, \
             patch('yes_man_mcp_runtime.coordinate_tool_invocation',
                   side_effect=AssertionError('Routing must not dispatch MCP tools.')) as dispatch:
            self.last_invoke=invoke
            self.last_dispatch=dispatch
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
        self.assertEqual(action,('I identified a possible operation plan, but model-proposed operations are not '
                                 'enabled. No tool was executed.'))
        self.assertEqual([row[1] for row in calls],['routing'])
        self.assertEqual(states[0].snapshot()['operation_ledger']['records'],[])
        self.assertEqual(states[0].snapshot()['remaining']['mcp_calls'],0)
        self.assertEqual(invoke.call_count,1)
        dispatch.assert_not_called()

    def test_invalid_proposal_fails_closed_without_reasoning_retry_or_dispatch(self):
        with self.assertRaisesRegex(ValueError,'phase=routing; reason=routing_invocation_or_proposal_rejected'):
            self.invoke_policy_reply('not-json')
        self.assertEqual([row[1] for row in self.last_calls],['routing'])
        self.assertEqual(self.last_invoke.call_count,1)
        self.last_dispatch.assert_not_called()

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
        routing={'id':'routing-profile','api_key':'routing-secret'}
        default={'id':'default-profile','api_key':'default-secret'}
        resolved={'policy_id':self.selected['policy_id'],'roles':{'routing':routing,'default':default}}
        request={'messages':[{'role':'user','content':'Route this request.'}],'tool_definitions':[]}
        with patch.object(controller,'resolve_selected_roles',return_value=resolved), \
             patch.object(controller,'invoke_role_model',return_value=self.success('{"outcome":"conversation"}')) as invoke:
            result=self.worker(controller.invoke_policy_role,self.selected,'routing',request,context)
        self.assertEqual(result['status'],'success')
        invoke.assert_called_once_with(routing,request,context)
        self.assertIsNot(invoke.call_args.args[0],default)
        self.assertNotIn('routing-secret',json.dumps(request))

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
