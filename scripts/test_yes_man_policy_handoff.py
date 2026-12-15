"""Focused tests for shared request-local Policy Routing handoffs."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import unittest
from unittest.mock import patch

from yes_man_policy_budget import MODEL_REQUEST_BUDGET
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_handoff import PolicyRequestHandoff
from yes_man_policy_state import PolicyRequestState
from yes_man_request import RequestContext


class PolicyHandoffTests(unittest.TestCase):
    TOOL='mcp_service_read_items__abcdefghijklmnopqrst'

    def setUp(self):
        self.context=RequestContext('policy')
        self.policy={'policy_id':'policy-handoff-tests','policy_revision':4,
                     'selection_revision':7,'revision':{'policies':3}}
        self.projection={'status':'complete','omitted_tool_count':0,'tools':[{
            'canonical_name':self.TOOL,'description':'Read available items.',
            'description_truncated':False,'description_sanitized':False,
            'parameters':[],'parameters_complete':True,'omitted_parameter_count':0}]}
        self.ui_status={'status':'complete','total':1,'completed':1,'failed':0}
        self.history=[{'role':'user','content':'Please explain available items.'}]
        self.routing_request={'messages':[{'role':'system','content':'Return a Routing proposal.'},
            {'role':'user','content':'Please explain available items.'}],'tool_definitions':[]}
        self.dispatch=patch('yes_man_mcp_runtime.coordinate_tool_invocation',
                            side_effect=AssertionError('Handoff tests must never dispatch MCP tools.'))
        self.dispatch_mock=self.dispatch.start()
        self.addCleanup(self.dispatch.stop)

    @staticmethod
    def success(text):
        # Matches _invoke_policy_model's normalized success response contract.
        return {'status':'success','text':text,'tool_calls':[],'message':{}}

    @staticmethod
    def worker(function,*args,**kwargs):
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(function,*args,**kwargs).result(timeout=5)

    def state(self,*,models=6,discovery=0,mcp=0):
        return PolicyRequestState(self.policy['policy_id'],self.context,
            model_requests=models,discovery_requests=discovery,mcp_calls=mcp)

    def continuation(self,state):
        return PolicyModelContinuation(state,self.policy,self.context,read_only=True,
            capability_projection=self.projection,ui_discovery_status=self.ui_status)

    def route_and_handoff(self,continuation,state,history=None):
        snapshot=state.snapshot()
        plan=continuation.reserve({'request_id':snapshot['request_id'],'stage_id':None,
                                   'decision':'routing'})
        result=continuation.invoke_routing(plan['stage_id'],self.routing_request)
        if result['status']!='success': raise AssertionError('Expected the valid Routing response to succeed.')
        handoff=continuation.create_handoff(plan['stage_id'],history or self.history)
        return plan,result,handoff

    def test_conversation_handoff_reuses_state_credits_policy_and_capability(self):
        import yes_man_policy_conversation as conversation
        state=self.state()
        continuation=self.continuation(state)
        calls=[]
        def model(policy,role,request,context):
            calls.append((role,request))
            if role=='routing': return self.success('{"outcome":"conversation"}')
            if role=='reasoning': return self.success('A concise factual answer.')
            if role=='personality': return self.success('A concise factual answer.')
            raise AssertionError('Unexpected model role.')
        result_box={}

        def route_then_continue():
            before=state.snapshot()
            routing_plan,_,handoff=self.route_and_handoff(continuation,state)
            self.assertEqual(state.snapshot()['remaining']['model_requests'],
                             before['remaining']['model_requests']-1)
            consume=handoff.consume_for_read_only
            def capture_handoff(**kwargs):
                consumed=consume(**kwargs)
                result_box['inherited']=consumed
                return consumed
            handoff.consume_for_read_only=capture_handoff
            result=conversation.orchestrate_read_only_policy(self.history,self.policy,self.context,
                path='reasoning',requires_tools=False,routing_handoff=handoff)
            result_box['routing_stage_id']=routing_plan['stage_id']
            return result

        with patch('yes_man_policy_continuation._invoke_policy_model',side_effect=model), \
             patch.object(conversation,'resolve_selected_roles',return_value=self.policy) as resolver:
            result=self.worker(route_then_continue)
        self.assertEqual(result['status'],'success')
        final=state.snapshot()
        self.assertEqual(result['request_id'],final['request_id'])
        self.assertEqual(final['status'],'completed')
        self.assertEqual([stage['role'] for stage in final['stages']],
                         ['routing','reasoning','personality'])
        self.assertEqual(final['remaining']['model_requests'],3)
        inherited=result_box['inherited']
        self.assertIs(inherited['state'],state)
        self.assertEqual(inherited['request_id'],final['request_id'])
        self.assertEqual(inherited['capability_projection'],self.projection)
        self.assertEqual(inherited['ui_discovery_status'],self.ui_status)
        self.assertEqual([role for role,_request in calls],['routing','reasoning','personality'])
        resolver.assert_called_once_with(expected_revision=self.policy['revision'],
            expected_policy_revision=self.policy['policy_revision'],
            expected_selection_revision=self.policy['selection_revision'])
        reasoning_request=calls[1][1]
        catalog=json.loads(reasoning_request['messages'][-2]['content'].split(': ',1)[1])
        self.assertEqual(catalog['capability_projection'],self.projection)
        self.assertEqual(catalog['ui_discovery_status'],self.ui_status)
        self.assertEqual(reasoning_request['messages'][-1],self.history[-1])
        self.assertEqual(reasoning_request['tool_definitions'],[])
        self.dispatch_mock.assert_not_called()

    def test_foreign_worker_and_repeated_handoff_consumption_reject(self):
        state=self.state()
        continuation=self.continuation(state)
        ready=threading.Event()
        release=threading.Event()
        holder={}
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            with ThreadPoolExecutor(max_workers=1) as pool:
                def create_and_wait():
                    holder['handoff']=self.route_and_handoff(continuation,state)[2]
                    ready.set()
                    release.wait(timeout=5)
                future=pool.submit(create_and_wait)
                self.assertTrue(ready.wait(timeout=5))
                handoff=holder['handoff']
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=self.history,
                        selected_policy=self.policy,context=self.context)
                release.set()
                future.result(timeout=5)
        # A rejected cross-worker attempt consumes the one-use token.
        with self.assertRaises(ValueError):
            handoff.consume_for_read_only(conversation=self.history,
                selected_policy=self.policy,context=self.context)
        self.dispatch_mock.assert_not_called()

    def test_successful_handoff_consumption_is_single_use(self):
        state=self.state()
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def consume_twice():
                _,_,handoff=self.route_and_handoff(continuation,state)
                values={'conversation':self.history,'selected_policy':self.policy,
                        'context':self.context}
                inherited=handoff.consume(**values)
                self.assertIs(inherited['state'],state)
                self.assertEqual(inherited['request_id'],state.snapshot()['request_id'])
                with self.assertRaises(ValueError): handoff.consume(**values)
            self.worker(consume_twice)
        self.dispatch_mock.assert_not_called()

    def test_modified_state_policy_and_foreign_context_reject(self):
        foreign_context=RequestContext('policy')
        foreign_state=PolicyRequestState(self.policy['policy_id'],foreign_context,
            model_requests=6,discovery_requests=0,mcp_calls=0)
        with self.assertRaises(ValueError):
            PolicyRequestHandoff(state=foreign_state,context=self.context,policy=self.policy,
                capability_projection=self.projection,ui_discovery_status=self.ui_status,
                routing_stage_id='foreign-stage',proposal={'outcome':'conversation'},
                conversation=self.history)

        state=self.state()
        continuation=self.continuation(state)
        other_context=RequestContext('policy')
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def foreign_context_attempt():
                plan,_,handoff=self.route_and_handoff(continuation,state)
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=self.history,
                        selected_policy=self.policy,context=other_context)
                return handoff
            handoff=self.worker(foreign_context_attempt)
        # The failed foreign request cannot retry the same handoff.
        with self.assertRaises(ValueError):
            self.worker(handoff.consume_for_read_only,conversation=self.history,
                selected_policy=self.policy,context=self.context)

        state=self.state()
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def stale_policy_attempt():
                _,_,handoff=self.route_and_handoff(continuation,state)
                changed=dict(self.policy,policy_revision=self.policy['policy_revision']+1)
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=self.history,
                        selected_policy=changed,context=self.context)
            self.worker(stale_policy_attempt)

        state=self.state()
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def stale_attempt():
                plan,_,handoff=self.route_and_handoff(continuation,state)
                continuation.reserve({'request_id':plan['request_id'],'stage_id':plan['stage_id'],
                                      'decision':'routing_conversation'})
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=self.history,
                        selected_policy=self.policy,context=self.context)
            self.worker(stale_attempt)
        self.dispatch_mock.assert_not_called()

    def test_cancelled_request_cannot_consume_handoff(self):
        state=self.state()
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def cancel_attempt():
                _,_,handoff=self.route_and_handoff(continuation,state)
                self.context.cancel()
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=self.history,
                        selected_policy=self.policy,context=self.context)
            self.worker(cancel_attempt)
        self.assertEqual(state.snapshot()['status'],'cancelled')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],5)
        self.dispatch_mock.assert_not_called()

    def test_deadline_is_preserved_and_expired_handoff_rejects(self):
        import yes_man_policy_handoff as handoff_module
        state=PolicyRequestState.for_bounded_continuation(self.policy['policy_id'],self.context,
            workflow_timeout_seconds=60,enable_execution=False)
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def unexpired_attempt():
                _,_,handoff=self.route_and_handoff(continuation,state)
                before=state.snapshot()
                inherited=handoff.consume(conversation=self.history,
                    selected_policy=self.policy,context=self.context)
                after=state.snapshot()
                self.assertIs(inherited['state'],state)
                self.assertEqual(after['continuation_contract'],before['continuation_contract'])
                self.assertEqual(after['remaining'],before['remaining'])
            self.worker(unexpired_attempt)

        self.context=RequestContext('policy')
        state=PolicyRequestState.for_bounded_continuation(self.policy['policy_id'],self.context,
            workflow_timeout_seconds=60,enable_execution=False)
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def deadline_attempt():
                _,_,handoff=self.route_and_handoff(continuation,state)
                deadline=state.snapshot()['continuation_contract']['deadline_monotonic']
                with patch.object(handoff_module.time,'monotonic',return_value=deadline):
                    with self.assertRaises(ValueError):
                        handoff.consume(conversation=self.history,selected_policy=self.policy,
                                        context=self.context)
            self.worker(deadline_attempt)
        self.assertEqual(state.snapshot()['remaining']['model_requests'],
                         MODEL_REQUEST_BUDGET-1)
        self.assertEqual(state.snapshot()['operation_ledger']['records'],[])
        self.dispatch_mock.assert_not_called()

    def test_changed_conversation_cannot_consume_handoff(self):
        state=self.state()
        continuation=self.continuation(state)
        changed=[{'role':'user','content':'A different request.'}]
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"conversation"}')):
            def changed_history_attempt():
                _,_,handoff=self.route_and_handoff(continuation,state)
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=changed,
                        selected_policy=self.policy,context=self.context)
            self.worker(changed_history_attempt)
        self.dispatch_mock.assert_not_called()

    def test_action_proposal_remains_advisory_and_cannot_enter_read_only_path(self):
        state=self.state(mcp=0)
        continuation=self.continuation(state)
        text=('{"outcome":"action_proposal","operations":[{"canonical_name":"'+self.TOOL+
            '","task":"Read available items.","dependencies":[]}]}')
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success(text)):
            def action_attempt():
                plan,proposal_result,handoff=self.route_and_handoff(continuation,state)
                self.assertEqual(proposal_result['proposal']['outcome'],'action_proposal')
                consumed=handoff.consume(conversation=self.history,
                    selected_policy=self.policy,context=self.context)
                self.assertEqual(consumed['proposal']['outcome'],'action_proposal')
                self.assertIs(consumed['state'],state)
                self.assertEqual(state.snapshot()['operation_ledger']['records'],[])
                with self.assertRaises(ValueError):
                    continuation.reserve({'request_id':plan['request_id'],'stage_id':plan['stage_id'],
                                          'decision':'tool_execution'})
            self.worker(action_attempt)
        self.assertEqual(state.snapshot()['remaining']['mcp_calls'],0)
        self.dispatch_mock.assert_not_called()

        state=self.state()
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success(text)):
            def action_read_only_attempt():
                _,_,handoff=self.route_and_handoff(continuation,state)
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=self.history,
                        selected_policy=self.policy,context=self.context)
            self.worker(action_read_only_attempt)
        self.dispatch_mock.assert_not_called()

    def test_clarification_proposal_cannot_enter_read_only_conversation(self):
        state=self.state()
        continuation=self.continuation(state)
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success('{"outcome":"clarification","question":"Which item?"}')):
            def clarification_attempt():
                _,proposal_result,handoff=self.route_and_handoff(continuation,state)
                self.assertEqual(proposal_result['proposal']['outcome'],'clarification')
                with self.assertRaises(ValueError):
                    handoff.consume_for_read_only(conversation=self.history,
                        selected_policy=self.policy,context=self.context)
            self.worker(clarification_attempt)
        self.dispatch_mock.assert_not_called()

    def test_standalone_read_only_conversation_keeps_its_existing_path(self):
        import yes_man_policy_conversation as conversation
        state_holder={}
        calls=[]
        def model(policy,role,request,context):
            calls.append(role)
            if role=='reasoning': return self.success('A concise factual answer.')
            if role=='personality': return self.success('A concise factual answer.')
            raise AssertionError('Standalone conversation must not add a Routing request.')
        def create_state(*args,**kwargs):
            state=PolicyRequestState(*args,**kwargs)
            state_holder['state']=state
            return state
        with patch.object(conversation,'resolve_selected_roles',return_value=self.policy), \
             patch.object(conversation,'PolicyRequestState',side_effect=create_state), \
             patch('yes_man_policy_continuation._invoke_policy_model',side_effect=model):
            result=self.worker(conversation.orchestrate_read_only_policy,self.history,self.policy,
                self.context,path='reasoning',requires_tools=False)
        self.assertEqual(result['status'],'success')
        self.assertEqual(state_holder['state'].snapshot()['remaining'],
                         {'model_requests':MODEL_REQUEST_BUDGET-2,'discovery_requests':0,'mcp_calls':0})
        self.assertEqual(calls,['reasoning','personality'])
        self.dispatch_mock.assert_not_called()


if __name__=='__main__':
    unittest.main()
