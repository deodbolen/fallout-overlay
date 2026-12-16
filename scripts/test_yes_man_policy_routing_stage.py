"""Isolated tests for request-local Policy Routing stage accounting."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest import TestCase
from unittest.mock import patch

from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_state import MAX_MODEL_REQUESTS, PolicyRequestState
from yes_man_policy_continuation_gate import SEQUENTIAL_LIMITS
from yes_man_policy_budget import MODEL_REQUEST_BUDGET
from yes_man_request import RequestCancelled, RequestContext


class PolicyRoutingStageTests(TestCase):
    TOOL='mcp_service_read_items__abcdefghijklmnopqrst'

    def setUp(self):
        self.context=RequestContext('policy')
        self.policy={'policy_id':'routing-stage-tests','policy_revision':1,
                     'selection_revision':1,'revision':{}}
        self.projection={'status':'complete','omitted_tool_count':0,'tools':[{
            'canonical_name':self.TOOL,'description':'Read available items.',
            'description_truncated':False,'description_sanitized':False,
            'parameters':[],'parameters_complete':True,'omitted_parameter_count':0}]}
        self.ui_status={'status':'complete','total':1,'completed':1,'failed':0}
        self.request={'messages':[{'role':'system','content':'Return a Routing proposal.'},
                                  {'role':'user','content':'List available items.'}],
                      'tool_definitions':[]}
        self.model=patch('yes_man_policy_continuation._invoke_policy_model',
                         return_value=self.success('{"outcome":"conversation"}'))
        self.invoke=self.model.start()
        self.addCleanup(self.model.stop)
        self.dispatch=patch('yes_man_mcp_runtime.coordinate_tool_invocation',
                            side_effect=AssertionError('Routing must never dispatch MCP tools.'))
        self.dispatch_mock=self.dispatch.start()
        self.addCleanup(self.dispatch.stop)

    @staticmethod
    def success(text):
        return {'status':'success','text':text,'tool_calls':[],'message':{}}

    def state(self,models=None,discovery=3,mcp=0):
        budgets={'discovery_requests':discovery,'mcp_calls':mcp}
        if models is not None: budgets['model_requests']=models
        return PolicyRequestState(self.policy['policy_id'],self.context,**budgets)

    def continuation(self,state,projection=None):
        return PolicyModelContinuation(state,self.policy,self.context,read_only=True,
            capability_projection=self.projection if projection is None else projection,
            ui_discovery_status=self.ui_status)

    def reserve_routing(self,continuation,state):
        snapshot=state.snapshot()
        return continuation.reserve({'request_id':snapshot['request_id'],'stage_id':None,
                                     'decision':'routing'})

    @staticmethod
    def worker(function,*args):
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(function,*args).result(timeout=5)

    def test_routing_burns_one_model_credit_and_no_other_budget(self):
        state=self.state(models=6,discovery=2,mcp=1)
        continuation=self.continuation(state)
        before=state.snapshot()['remaining']
        plan=self.reserve_routing(continuation,state)
        after=state.snapshot()
        self.assertEqual(plan['role'],'routing')
        self.assertEqual(after['stages'][-1]['costs'],
                         {'model_requests':1,'discovery_requests':0,'mcp_calls':0})
        self.assertEqual(after['remaining']['model_requests'],before['model_requests']-1)
        self.assertEqual(after['remaining']['discovery_requests'],before['discovery_requests'])
        self.assertEqual(after['remaining']['mcp_calls'],before['mcp_calls'])
        self.assertEqual(self.invoke.call_count,0)
        self.dispatch_mock.assert_not_called()

    def test_routing_reservation_is_single_use_and_initial_only(self):
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        with self.assertRaises(ValueError):
            continuation.reserve({'request_id':plan['request_id'],'stage_id':plan['stage_id'],
                                  'decision':'routing'})
        other=self.state()
        existing=other.begin_stage('prior_reasoning','reasoning',model_requests=1)
        other.complete_stage(existing,{'text':'Prior.'})
        with self.assertRaises(ValueError): self.reserve_routing(self.continuation(other),other)
        self.assertEqual(self.invoke.call_count,0)
        self.dispatch_mock.assert_not_called()

    def test_operation_bound_and_executable_routing_reservations_reject(self):
        state=PolicyRequestState.for_bounded_continuation(
            self.policy['policy_id'],self.context,workflow_timeout_seconds=60,enable_execution=True)
        operation=state.create_operation(expected_snapshot=state.snapshot())
        with self.assertRaises(ValueError):
            state.begin_stage('bound_routing','routing',model_requests=1,
                expected_snapshot=state.snapshot(),operation_id=operation['operation_id'])
        executable=self.state(mcp=1)
        with self.assertRaises(ValueError):
            executable.begin_stage('executable_routing','routing',model_requests=1,mcp_calls=1)
        with self.assertRaises(ValueError): self.reserve_routing(self.continuation(state),state)
        self.assertEqual(state.snapshot()['stages'],[])
        self.assertEqual(state.snapshot()['remaining']['model_requests'],
                         SEQUENTIAL_LIMITS['model_requests'])
        self.dispatch_mock.assert_not_called()

    def test_routing_invocation_is_worker_only_and_single_use(self):
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        main_result=continuation.invoke_routing(plan['stage_id'],self.request)
        self.assertEqual(main_result['status'],'error')
        self.assertEqual(self.invoke.call_count,0)
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-1)

        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        result=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(result['status'],'success')
        self.assertEqual(result['proposal'],{'outcome':'conversation'})
        self.assertEqual(self.invoke.call_count,1)
        replay=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(replay['status'],'error')
        self.assertEqual(replay['reason'],'routing_stale_request_state')
        self.assertEqual(self.invoke.call_count,1)
        self.dispatch_mock.assert_not_called()

    def test_routing_rejection_codes_are_fixed_and_single_use(self):
        cases=(
            ('precondition', 'routing_request_or_stage_precondition_rejected'),
            ('stale', 'routing_stale_request_state'),
            ('controller', 'routing_controller_invocation_failed'),
            ('status', 'routing_normalized_result_status_rejected'),
            ('calls', 'routing_unexpected_native_tool_calls'),
            ('text_type', 'routing_normalized_text_type_rejected'),
            ('text_size', 'routing_normalized_text_too_long'),
            ('proposal', 'routing_proposal_validation_rejected'),
            ('completion', 'routing_stage_completion_rejected'))
        for case,expected in cases:
            with self.subTest(case=case):
                self.context=RequestContext('policy')
                state=self.state()
                continuation=self.continuation(state)
                plan=self.reserve_routing(continuation,state)
                request=self.request
                if case=='precondition':
                    request={'messages':[],'tool_definitions':[]}
                elif case=='stale':
                    state.fail_stage(plan['stage_id'])
                elif case=='controller':
                    self.invoke.side_effect=RuntimeError('secret prompt credential argument response')
                elif case=='status':
                    self.invoke.return_value={'status':'error','reason':'secret provider body'}
                elif case=='calls':
                    self.invoke.return_value={
                        'status':'success','text':'{}','tool_calls':[{'secret':'argument'}]}
                elif case=='text_type':
                    self.invoke.return_value={'status':'success','text':{'secret':'response'},'tool_calls':[]}
                elif case=='text_size':
                    self.invoke.return_value=self.success('x'*16385)
                elif case=='proposal':
                    self.invoke.return_value=self.success('INVALID PRIVATE RESPONSE')
                elif case=='completion':
                    self.invoke.return_value=self.success('{"outcome":"conversation"}')
                if case=='completion':
                    with patch.object(state,'complete_stage',side_effect=ValueError(
                            'private completion exception with credentials')):
                        result=self.worker(continuation.invoke_routing,plan['stage_id'],request)
                else:
                    result=self.worker(continuation.invoke_routing,plan['stage_id'],request)
                self.assertEqual(result['status'],'error')
                self.assertEqual(result['reason'],expected)
                self.assertNotIn('secret',str(result).lower())
                self.assertNotIn('private',str(result).lower())
                self.assertEqual(self.invoke.call_count,0 if case=='precondition' or case=='stale' else 1)
                self.assertEqual(state.snapshot()['status'],'failed')
                self.dispatch_mock.assert_not_called()
                self.invoke.reset_mock()
                self.invoke.side_effect=None
                self.invoke.return_value=self.success('{"outcome":"conversation"}')

    def test_routing_rejection_metrics_are_bounded_and_only_from_normalized_fields(self):
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        self.invoke.return_value={'status':'success','text':'safe response',
                                  'tool_calls':[{'type':'function','function':{}}]}
        result=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(result['reason'],'routing_unexpected_native_tool_calls')
        self.assertEqual(result['tool_call_count'],1)
        self.assertEqual(self.invoke.call_count,1)
        self.dispatch_mock.assert_not_called()

        self.context=RequestContext('policy')
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        self.invoke.return_value=self.success('x'*16385)
        result=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(result['reason'],'routing_normalized_text_too_long')
        self.assertEqual(result['normalized_text_length'],16385)
        self.assertEqual(result['tool_call_count'],0)
        self.dispatch_mock.assert_not_called()

    def test_cancellation_before_and_during_invocation_keeps_credit_burned(self):
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        self.context.cancel()
        with self.assertRaises(RequestCancelled):
            continuation.invoke_routing(plan['stage_id'],self.request)
        self.assertEqual(state.snapshot()['status'],'cancelled')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-1)
        self.assertEqual(self.invoke.call_count,0)

        self.context=RequestContext('policy')
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        before=state.snapshot()['remaining'].copy()
        def cancel_after_send(*_args):
            self.context.cancel()
            return self.success('{"outcome":"conversation"}')
        self.invoke.side_effect=cancel_after_send
        with self.assertRaises(RequestCancelled):
            self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(state.snapshot()['status'],'cancelled')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],before['model_requests'])
        self.dispatch_mock.assert_not_called()

    def test_failed_invocation_does_not_refund_or_retry(self):
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        before=state.snapshot()['remaining'].copy()
        self.invoke.return_value={'status':'error','reason':'provider_response_error','tool_calls':[]}
        result=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(result['status'],'error')
        self.assertEqual(state.snapshot()['status'],'failed')
        self.assertEqual(state.snapshot()['remaining'],before)
        again=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(again['status'],'error')
        self.assertEqual(self.invoke.call_count,1)
        self.dispatch_mock.assert_not_called()

    def test_model_budget_cannot_exceed_existing_absolute_limit(self):
        state=self.state(models=MAX_MODEL_REQUESTS)
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MAX_MODEL_REQUESTS)
        self.assertEqual(MAX_MODEL_REQUESTS,MODEL_REQUEST_BUDGET)
        with self.assertRaises(ValueError): self.state(models=MAX_MODEL_REQUESTS+1)
        self.assertEqual(self.state(models=3).snapshot()['remaining']['model_requests'],3)
        self.dispatch_mock.assert_not_called()

    def test_sequential_workflow_deadline_rejects_routing_before_invocation(self):
        state=PolicyRequestState.for_bounded_continuation(
            self.policy['policy_id'],self.context,workflow_timeout_seconds=60,enable_execution=True)
        continuation=self.continuation(state)
        deadline=state.snapshot()['continuation_contract']['deadline_monotonic']
        before=state.snapshot()
        with patch('yes_man_policy_state.time.monotonic',return_value=deadline):
            with self.assertRaises(ValueError): self.reserve_routing(continuation,state)
        self.assertEqual(state.snapshot(),before)
        self.assertEqual(self.invoke.call_count,0)
        self.dispatch_mock.assert_not_called()

    def test_projection_and_proposal_validation_fail_closed(self):
        malformed={'status':'complete','omitted_tool_count':0,'tools':[{
            'canonical_name':self.TOOL,'description':'Read available items.',
            'description_truncated':False,'description_sanitized':False,
            'parameters':[],'parameters_complete':True,'omitted_parameter_count':0}],
            'unexpected':'field'}
        with self.assertRaises(ValueError): self.continuation(self.state(),malformed)

        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        self.invoke.return_value=self.success('{"outcome":"action_proposal","operations":[]}')
        result=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(result['status'],'error')
        self.assertEqual(state.snapshot()['status'],'failed')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-1)
        self.assertEqual(self.invoke.call_count,1)
        self.dispatch_mock.assert_not_called()

    def test_routing_proposal_cannot_schedule_or_dispatch(self):
        state=self.state()
        continuation=self.continuation(state)
        plan=self.reserve_routing(continuation,state)
        self.invoke.return_value=self.success(
            '{"outcome":"action_proposal","operations":[{"canonical_name":"'+self.TOOL+
            '","task":"Read items.","dependencies":[]}]}')
        result=self.worker(continuation.invoke_routing,plan['stage_id'],self.request)
        self.assertEqual(result['status'],'success')
        self.assertEqual(result['proposal']['outcome'],'action_proposal')
        self.assertEqual(state.snapshot()['operation_ledger']['records'],[])
        with self.assertRaises(ValueError):
            continuation.reserve({'request_id':plan['request_id'],'stage_id':plan['stage_id'],
                                  'decision':'need_tools'})
        self.assertEqual(self.invoke.call_count,1)
        self.dispatch_mock.assert_not_called()


if __name__=='__main__':
    unittest.main()
