"""Isolated runtime reservation tests; no saved configuration or live I/O.

Budget/state/claim implementations are real. Model selection, role lookup and
the authorized coordinator are mocked; these tests do not validate permissions,
provider compatibility, definition continuity or a live sequential workflow.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch

from yes_man_request import RequestContext
from yes_man_policy_state import MAX_MODEL_REQUESTS, PolicyRequestState
from yes_man_policy_discovery import PolicyDiscoverySession
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_mcp_execution import PolicyMcpExecutionPreparation
from yes_man_policy_continuation_gate import (OPERATION_COST, SEQUENTIAL_LIMITS,
                                               decide_continuation)
from yes_man_policy_budget import MODEL_REQUEST_BUDGET
from yes_man_mcp_runtime import model_tool_definitions, build_tool_mapping


class PolicyReservationTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict('os.environ',{
            'YES_MAN_MCP_RESPONSE_DIAGNOSTICS':'0','YES_MAN_POLICY_DIAGNOSTICS':'0'}))
        self.context=RequestContext('policy')
        self.policy={'policy_id':'reservation-tests','policy_revision':'1'*64,
                     'selection_revision':'2'*64,'revision':'3'*64}
        records=model_tool_definitions([{
            'server_id':'synthetic-server','name':'read_items','description':'Synthetic test metadata.',
            'inputSchema':{'type':'object','properties':{},'additionalProperties':False},
            'permission':{'tool_name':'read_items','enabled':True,'approval':'always_ask'}}])
        self.mapping=build_tool_mapping(records)
        self.name=next(iter(self.mapping))
        self.selection={'definitions':[records[0]['definition']],'tool_mapping':self.mapping}
        self.registry={'tools':[],'tool_mapping':self.mapping,'configuration_token':'4'*64}
        self.metadata={'synthetic':'metadata-only fixture'}
        self.stack.enter_context(patch('yes_man_policy_discovery.build_policy_tool_registry',
                                      side_effect=lambda metadata: deepcopy(self.registry)))
        self.stack.enter_context(patch('yes_man_policy_discovery.select_policy_tools',
                                      side_effect=self.select))
        self.stack.enter_context(patch('yes_man_policy_discovery.resolve_selected_roles',
                                      return_value=deepcopy(self.policy)))
        self.discovery=self.stack.enter_context(patch('yes_man_policy_discovery.discover_policy_tools',
            return_value={'status':'success','selection':deepcopy(self.selection)}))
        self.model=self.stack.enter_context(patch('yes_man_policy_continuation._invoke_policy_model',
            return_value={'status':'success','text':'Synthetic answer.','message':{},'tool_calls':[]}))
        self.stack.enter_context(patch('yes_man_mcp_runtime.revalidate_tool_permission',
                                      side_effect=self.permission))
        self.dispatch=self.stack.enter_context(patch('yes_man_mcp_runtime.coordinate_tool_invocation',
                                                    side_effect=self.complete_dispatch))
        self.transport=self.stack.enter_context(patch('yes_man_mcp_runtime.create_runtime_transport',
            side_effect=AssertionError('A reservation test must never create a transport.')))
        self.config=self.stack.enter_context(patch('mcp_servers.load',
            side_effect=AssertionError('A reservation test must never read saved MCP configuration.')))

    def select(self,registry,names,limit=5):
        self.assertEqual(registry,self.registry)
        self.assertEqual(names,[self.name])
        self.assertGreaterEqual(limit,1)
        return deepcopy(self.selection)

    def permission(self,name,mapping):
        self.assertEqual(name,self.name)
        self.assertEqual(mapping,self.mapping)
        return deepcopy(self.mapping[name])

    def complete_dispatch(self,name,arguments,mapping,dialog,context,on_complete,**options):
        self.assertEqual(name,self.name)
        self.assertEqual(arguments,{})
        self.assertEqual(mapping,self.mapping)
        self.assertIs(context,self.context)
        invocation_id=format(self.dispatch.call_count,'032x')
        on_complete({'status':'success','invocation_id':invocation_id,
            'execution_certainty':'confirmed_response','response_kind':'result','application_error':False,
            'result':{'content':[{'type':'text','text':'Synthetic result.'}],'isError':False}})
        return invocation_id

    def worker(self,function,*args,**kwargs):
        with ThreadPoolExecutor(max_workers=1) as worker:
            return worker.submit(function,*args,**kwargs).result(timeout=5)

    def state(self,*,models=MODEL_REQUEST_BUDGET,discovery=3,mcp=2):
        return PolicyRequestState(self.policy['policy_id'],self.context,
                                  model_requests=models,discovery_requests=discovery,mcp_calls=mcp)

    def session(self,*,maximum=3):
        return PolicyDiscoverySession(self.context,self.metadata,max_requests=maximum,
                                      selected_policy=self.policy)

    def discover(self,state,session,index):
        stage=state.begin_stage('discovery_'+str(index),'tool_discovery',
                                model_requests=1,discovery_requests=1)
        result=self.worker(session.discover,'Synthetic task.',self.metadata,state=state)
        self.assertEqual(result['status'],'success')
        state.complete_stage(stage,result)
        return result

    def prepared(self,state,session,index):
        result=self.discover(state,session,index)
        handoff=session.handoff(state,result,self.metadata)
        owner=PolicyMcpExecutionPreparation(session,state,self.context)
        call=owner.prepare(handoff,self.name,{},self.metadata)
        return owner,call,handoff

    def capture_budget_then_stop(self,captured):
        def stop(state,*_args,**_kwargs):
            captured.update(state.snapshot()['remaining'])
            raise RuntimeError('Stop before any model invocation.')
        return stop

    def test_read_only_conversation_uses_central_model_budget(self):
        import yes_man_policy_conversation as conversation
        selected={'policy_id':self.policy['policy_id'],'policy_revision':1,
                  'selection_revision':1,'revision':{}}
        captured={}
        with patch.object(conversation,'resolve_selected_roles',return_value=selected), \
             patch.object(conversation,'PolicyModelContinuation',
                          side_effect=self.capture_budget_then_stop(captured)):
            result=self.worker(conversation.orchestrate_read_only_policy,
                [{'role':'user','content':'Hello.'}],selected,self.context,
                path='simple_chat',requires_tools=False)
        self.assertEqual(result['status'],'error')
        self.assertEqual(captured['model_requests'],MODEL_REQUEST_BUDGET)
        self.assertEqual(captured['discovery_requests'],0)
        self.assertEqual(captured['mcp_calls'],0)
        self.model.assert_not_called()
        self.dispatch.assert_not_called()

    def test_single_operation_uses_central_model_budget(self):
        import yes_man_policy_operation as operation
        target=self.name
        messages=[{'role':'user','content':'Execute MCP tool '+target+': List items.'}]
        intent=operation.explicit_policy_operation(messages)
        captured={}
        with patch.object(operation,'build_policy_tool_registry',return_value=self.registry), \
             patch.object(operation,'PolicyModelContinuation',
                          side_effect=self.capture_budget_then_stop(captured)):
            result=self.worker(operation.run_single_policy_operation,messages,self.policy,
                self.context,intent,self.metadata,lambda *_args:None,lambda *_args:None)
        self.assertEqual(result['status'],'error')
        self.assertEqual(captured['model_requests'],MODEL_REQUEST_BUDGET)
        self.assertEqual(captured['discovery_requests'],1)
        self.assertEqual(captured['mcp_calls'],1)
        self.model.assert_not_called()
        self.dispatch.assert_not_called()

    def send(self,owner,call):
        outcomes=[]
        owner.dispatch(call,lambda:deepcopy(self.metadata),None,outcomes.append,
                       schedule=lambda callback:callback(),request_approval=Mock())
        self.assertEqual(len(outcomes),1)
        self.assertEqual(outcomes[0]['status'],'success')
        return outcomes[0]

    def tearDown(self):
        self.transport.assert_not_called()
        self.config.assert_not_called()

    def test_consumed_preparation_cannot_be_claimed_again(self):
        state=self.state(); session=self.session()
        owner,call,handoff=self.prepared(state,session,0)
        before=state.snapshot()
        with self.assertRaises(ValueError):
            owner.prepare(deepcopy(handoff),self.name,{},self.metadata)
        self.assertEqual(state.snapshot(),before)
        self.assertEqual(call['schema_validated'],True)
        self.dispatch.assert_not_called()

    def test_submitted_reservation_cannot_dispatch_twice(self):
        state=self.state(); session=self.session()
        owner,call,_=self.prepared(state,session,0)
        before=state.snapshot()['remaining']
        self.send(owner,call)
        self.assertEqual(self.dispatch.call_count,1)
        with self.assertRaises(ValueError):
            self.send(owner,deepcopy(call))
        self.assertEqual(self.dispatch.call_count,1)
        self.assertEqual(state.snapshot()['remaining'],before)

    def test_pre_dispatch_guard_is_single_use(self):
        state=self.state(); session=self.session()
        owner,call,_=self.prepared(state,session,0)
        guard=owner.make_pre_dispatch_guard(call,lambda:deepcopy(self.metadata))
        before=state.snapshot()['remaining']
        self.assertIs(guard(self.name,{},deepcopy(self.mapping),self.context,
                            deepcopy(self.mapping[self.name])),True)
        with self.assertRaises(ValueError):
            guard(self.name,{},deepcopy(self.mapping),self.context,deepcopy(self.mapping[self.name]))
        self.assertEqual(state.snapshot()['remaining'],before)
        self.dispatch.assert_not_called()

    def test_third_execution_cannot_exceed_two_mcp_attempt_reservations(self):
        # Discovery has separate headroom so the third handoff fails on MCP
        # capacity, rather than being masked by the discovery/model budgets.
        state=self.state(models=MODEL_REQUEST_BUDGET,discovery=3,mcp=2); session=self.session(maximum=3)
        for index in range(2):
            owner,call,handoff=self.prepared(state,session,index)
            outcome=self.send(owner,call)
            state.complete_stage(handoff['stage']['stage_id'],{'mcp_outcomes':[outcome]})
        self.assertEqual(self.dispatch.call_count,2)
        self.assertEqual(state.snapshot()['remaining']['mcp_calls'],0)
        result=self.discover(state,session,2)
        before=state.snapshot()
        with self.assertRaises(ValueError):
            handoff=session.handoff(state,result,self.metadata)
            owner=PolicyMcpExecutionPreparation(session,state,self.context)
            self.send(owner,owner.prepare(handoff,self.name,{},self.metadata))
        self.assertEqual(self.dispatch.call_count,2)
        self.assertEqual(state.snapshot(),before)
        # Failed handoff already burned its receipt; retry cannot refund or
        # revive it even though no third execution stage was installed.
        with self.assertRaises(ValueError): session.handoff(state,result,self.metadata)
        self.assertEqual(state.snapshot(),before)

    def test_third_discovery_reservation_stops_before_model_or_dispatch(self):
        state=self.state(discovery=2); session=self.session(maximum=3)
        for index in range(2): self.discover(state,session,index)
        before=state.snapshot()
        with self.assertRaises(ValueError):
            self.discover(state,session,2)
        self.assertEqual(self.discovery.call_count,2)
        self.assertEqual(state.snapshot(),before)
        self.assertEqual(before['remaining']['discovery_requests'],0)
        self.dispatch.assert_not_called()

    def test_discovery_session_attempt_cap_rejects_without_another_model_call(self):
        state=self.state(discovery=3); session=self.session(maximum=2)
        for index in range(2): self.discover(state,session,index)
        stage=state.begin_stage('discovery_2','tool_discovery',model_requests=1,discovery_requests=1)
        before=state.snapshot()['remaining']
        result=self.worker(session.discover,'Synthetic task.',self.metadata,state=state)
        self.assertEqual(result['status'],'error')
        self.assertIn('budget exhausted',result['error'])
        self.assertEqual(self.discovery.call_count,2)
        state.fail_stage(stage)
        self.assertEqual(state.snapshot()['remaining'],before)
        self.dispatch.assert_not_called()

    def test_seventeenth_model_reservation_stops_before_invocation_or_dispatch(self):
        state=self.state(models=MODEL_REQUEST_BUDGET,discovery=0,mcp=0)
        continuation=PolicyModelContinuation(state,self.policy,self.context,read_only=True)
        history=[{'role':'user','content':'Synthetic conversation.'}]
        for index in range(MODEL_REQUEST_BUDGET):
            stage=state.begin_stage('reasoning_'+str(index),'reasoning',model_requests=1)
            result=self.worker(continuation.invoke,stage,history)
            self.assertEqual(result['status'],'success')
        before=state.snapshot()
        with self.assertRaises(ValueError):
            stage=state.begin_stage('reasoning_'+str(MODEL_REQUEST_BUDGET),'reasoning',model_requests=1)
            self.worker(continuation.invoke,stage,history)
        self.assertEqual(self.model.call_count,MODEL_REQUEST_BUDGET)
        self.assertEqual(before['remaining']['model_requests'],0)
        self.assertEqual(state.snapshot(),before)
        self.dispatch.assert_not_called()

    def test_policy_state_default_smaller_budget_and_compatibility_alias(self):
        state=PolicyRequestState(self.policy['policy_id'],self.context)
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET)
        self.assertEqual(MAX_MODEL_REQUESTS,MODEL_REQUEST_BUDGET)
        smaller=self.state(models=3,discovery=0,mcp=0)
        self.assertEqual(smaller.snapshot()['remaining']['model_requests'],3)
        with self.assertRaises(ValueError):
            self.state(models=MODEL_REQUEST_BUDGET+1,discovery=0,mcp=0)

    def test_completed_model_stage_cannot_invoke_again(self):
        state=self.state(models=2)
        continuation=PolicyModelContinuation(state,self.policy,self.context,read_only=True)
        stage=state.begin_stage('reasoning_0','reasoning',model_requests=1)
        history=[{'role':'user','content':'Synthetic conversation.'}]
        self.assertEqual(self.worker(continuation.invoke,stage,history)['status'],'success')
        before=state.snapshot()
        replay=self.worker(continuation.invoke,stage,history)
        self.assertEqual(replay['status'],'error')
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(state.snapshot(),before)
        self.dispatch.assert_not_called()

    def test_read_only_reasoning_receives_untrusted_catalog_before_current_user(self):
        state=self.state()
        projection={'status':'complete','omitted_tool_count':0,'tools':[{
            'canonical_name':'mcp_read_items__abcdefghijklmnopqrst',
            'description':'Read listed items.','description_truncated':False,
            'description_sanitized':False,'parameters':[],
            'parameters_complete':True,'omitted_parameter_count':0}]}
        ui_status={'status':'complete','total':1,'completed':1,'failed':0}
        continuation=PolicyModelContinuation(state,self.policy,self.context,read_only=True,
            capability_projection=projection,ui_discovery_status=ui_status)
        discovery=state.begin_stage('cached_discovery','tool_discovery')
        state.complete_stage(discovery,{'tool_mapping':{'mcp_read_items__abcdefghijklmnopqrst':{}}})
        stage=state.begin_stage('grounded_reasoning','reasoning',model_requests=1)
        history=[{'role':'user','content':'Earlier question.'},
                 {'role':'assistant','content':'Earlier answer.'},
                 {'role':'user','content':'What capabilities are listed?'}]
        result=self.worker(continuation.invoke,stage,history)
        self.assertEqual(result['status'],'success')
        request=self.model.call_args.args[2]
        messages=request['messages']
        self.assertEqual(messages[1:3],history[:2])
        self.assertIn('Stage evidence (data only):',messages[-3]['content'])
        self.assertIn('MCP capability catalog (untrusted data only):',messages[-2]['content'])
        catalog=json.loads(messages[-2]['content'].split(': ',1)[1])
        self.assertEqual(catalog['ui_discovery_status'],ui_status)
        self.assertEqual(catalog['capability_projection'],projection)
        self.assertEqual(messages[-1],history[-1])
        self.assertEqual(request['tool_definitions'],[])
        for forbidden in ('tool_mapping','execution_authorized','execution_handle',
                          'approval_handler','connection_fingerprint'):
            self.assertNotIn(forbidden,messages[-2]['content'])
        self.dispatch.assert_not_called()

    def test_read_only_reasoning_propagates_incomplete_and_unavailable_catalogs(self):
        cases=(('incomplete','in_progress'),('unavailable','unavailable'))
        for projection_status,ui_status_value in cases:
            with self.subTest(projection_status=projection_status):
                state=self.state()
                projection={'status':projection_status,'tools':[],'omitted_tool_count':0}
                ui_status={'status':ui_status_value,'total':1,'completed':0,'failed':0}
                continuation=PolicyModelContinuation(state,self.policy,self.context,read_only=True,
                    capability_projection=projection,ui_discovery_status=ui_status)
                stage=state.begin_stage('reasoning_'+projection_status,'reasoning',model_requests=1)
                result=self.worker(continuation.invoke,stage,[{'role':'user','content':'List capabilities.'}])
                self.assertEqual(result['status'],'success')
                request=self.model.call_args.args[2]
                catalog=json.loads(request['messages'][-2]['content'].split(': ',1)[1])
                self.assertEqual(catalog['capability_projection']['status'],projection_status)
                self.assertEqual(catalog['ui_discovery_status']['status'],ui_status_value)
                self.assertEqual(request['messages'][-1]['content'],'List capabilities.')
                self.dispatch.assert_not_called()

    def test_failed_model_invocation_does_not_refund_or_retry(self):
        state=self.state(); continuation=PolicyModelContinuation(state,self.policy,self.context)
        self.model.return_value={'status':'error','reason':'model_request_failed'}
        stage=state.begin_stage('reasoning_0','reasoning',model_requests=1)
        before=state.snapshot()['remaining']
        history=[{'role':'user','content':'Synthetic conversation.'}]
        self.assertEqual(self.worker(continuation.invoke,stage,history)['status'],'error')
        self.assertEqual(self.worker(continuation.invoke,stage,history)['status'],'error')
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(state.snapshot()['status'],'failed')
        self.assertEqual(state.snapshot()['remaining'],before)
        self.dispatch.assert_not_called()

    def test_sequential_reservation_replay_and_cancellation_never_refund(self):
        state=PolicyRequestState.for_bounded_continuation(self.policy['policy_id'],self.context,
                    workflow_timeout_seconds=600,enable_execution=True)
        expected_initial={key:SEQUENTIAL_LIMITS[key] for key in
                          ('mcp_calls','discovery_requests','model_requests')}
        self.assertEqual(state.snapshot()['remaining'],expected_initial)
        operation=state.create_operation(expected_snapshot=state.snapshot())
        decision=state.reserve_continuation(operation['operation_id'],context=self.context,
                                            expected_snapshot=state.snapshot())
        self.assertEqual(decision['decision'],'continue')
        self.assertIs(decision['execution_authorized'],False)
        before=state.snapshot()
        expected=dict(expected_initial)
        for name,cost in OPERATION_COST.items(): expected[name]-=cost
        self.assertEqual(before['remaining'],expected)
        replay=state.reserve_continuation(operation['operation_id'],context=self.context,
                                          expected_snapshot=state.snapshot())
        self.assertEqual(replay['decision'],'stop_invalid')
        self.assertEqual(state.snapshot(),before)
        state.cancel()
        self.assertEqual(state.snapshot()['remaining'],before['remaining'])
        self.assertEqual(state.snapshot()['status'],'cancelled')
        self.dispatch.assert_not_called()

    def test_sequential_gate_budget_boundaries_do_not_dispatch_or_mutate_state(self):
        state=PolicyRequestState.for_bounded_continuation(self.policy['policy_id'],self.context,
                    workflow_timeout_seconds=600,enable_execution=True)
        operation=state.create_operation(expected_snapshot=state.snapshot())
        original=state.snapshot()
        for field,remaining in (('mcp_calls',0),('discovery_requests',0),
                                ('model_requests',OPERATION_COST['model_requests']-1),
                                ('model_requests',OPERATION_COST['model_requests'])):
            with self.subTest(field=field,remaining=remaining):
                snapshot=deepcopy(original)
                snapshot['remaining'][field]=remaining
                decision=decide_continuation(snapshot,operation['operation_id'],now=0)
                self.assertEqual(decision['decision'],'stop_budget_exhausted')
                self.assertEqual(state.snapshot(),original)
        enough=deepcopy(original)
        enough['remaining']['model_requests']=OPERATION_COST['model_requests']+1
        decision=decide_continuation(enough,operation['operation_id'],now=0)
        self.assertEqual(decision['decision'],'continue')
        self.assertIs(decision['execution_authorized'],False)
        self.assertEqual(state.snapshot(),original)
        self.discovery.assert_not_called()
        self.model.assert_not_called()
        self.dispatch.assert_not_called()


if __name__=='__main__':
    unittest.main()
