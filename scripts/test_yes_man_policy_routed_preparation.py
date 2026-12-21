"""Tests for non-authorizing, provenance-aware routed argument preparation."""
from concurrent.futures import ThreadPoolExecutor
import json
import unittest
from unittest.mock import patch

from yes_man_mcp_runtime import build_tool_mapping, model_tool_definitions
from yes_man_policy_budget import MODEL_REQUEST_BUDGET
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_state import PolicyRequestState
from yes_man_request import RequestCancelled, RequestContext


class PolicyRoutedPreparationTests(unittest.TestCase):
    SERVER_ID='test-server'
    TOOL_NAME='create_profile'

    def setUp(self):
        self.context=RequestContext('policy')
        self.policy={'policy_id':'routed-preparation-tests','policy_revision':2,
                     'selection_revision':3,'revision':{'profiles':5}}
        self.schema={'type':'object','properties':{'name':{'type':'string'}},
                     'required':['name'],'additionalProperties':False}
        self.record=model_tool_definitions([{'server_id':self.SERVER_ID,
            'name':self.TOOL_NAME,'description':'Create a profile using supplied details.',
            'inputSchema':self.schema,'permission':{'tool_name':self.TOOL_NAME,
                'enabled':True,'approval':'always_ask'}}])[0]
        self.definition=self.record['definition']
        self.tool=self.definition['function']['name']
        self.mapping=build_tool_mapping([self.record])
        self.projection={'status':'complete','omitted_tool_count':0,'tools':[{
            'canonical_name':self.tool,'description':'Create a profile using supplied details.',
            'description_truncated':False,'description_sanitized':False,
            'parameters':[{'name':'name','type':'string','required':True}],
            'parameters_complete':True,'omitted_parameter_count':0}]}
        self.registry={'tools':[{'canonical_name':self.tool,'server_id':self.SERVER_ID,
            'tool_name':self.TOOL_NAME,'description':self.definition['function']['description'],
            'inputSchema':self.schema}], 'tool_mapping':self.mapping,
            'configuration_token':'a'*64}
        self.selection={'definitions':[self.definition],'tool_mapping':self.mapping}
        self.metadata={self.SERVER_ID:{'tools':[],'connection_identity':'captured-test-receipt'}}
        self.history=[{'role':'user','content':'Create a profile named Policy Test.'}]
        self.route_text=json.dumps({'outcome':'action_proposal','operations':[{
            'canonical_name':self.tool,'task':'Create a profile using the supplied name.',
            'dependencies':[]}]},separators=(',',':'))
        self.dispatch=patch('yes_man_mcp_runtime.coordinate_tool_invocation',
            side_effect=AssertionError('Routed preparation must never dispatch MCP tools.'))
        self.dispatch_mock=self.dispatch.start()
        self.addCleanup(self.dispatch.stop)
        self.approval=patch('yes_man_mcp_terminal.policy_proposal_approval',
            side_effect=AssertionError('Routed preparation must never request approval.'))
        self.approval_mock=self.approval.start()
        self.addCleanup(self.approval.stop)

    @staticmethod
    def success(text):
        # This is the production _invoke_policy_model normalized success shape.
        return {'status':'success','text':text,'tool_calls':[],'message':{}}

    @staticmethod
    def worker(function,*args,**kwargs):
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(function,*args,**kwargs).result(timeout=5)

    def state(self,models=MODEL_REQUEST_BUDGET):
        return PolicyRequestState(self.policy['policy_id'],self.context,
            model_requests=models,discovery_requests=0,mcp_calls=0)

    def native_result(self,arguments=None,*,bindings=None,content='',message_calls=None):
        if arguments is None: arguments={'name':'Policy Test'}
        if bindings is None:
            start=self.history[-1]['content'].index('Policy Test')
            bindings=[{'source':'user_span','argument_pointer':'/name',
                       'start':start,'end':start+len('Policy Test')}]
        envelope={'arguments':arguments,'bindings':bindings}
        calls=[{'type':'function','id':'call_prepare','function':{
            'name':'policy_prepare_routed_action',
            'arguments':json.dumps(envelope,separators=(',',':'))}}]
        if message_calls is None: message_calls=calls
        message={'role':'assistant','content':content,'tool_calls':message_calls}
        return {'status':'success','text':content or '','tool_calls':calls,'message':message}

    def prepare(self, *, proposal=None, execution_result=None, models=MODEL_REQUEST_BUDGET,
                registry_results=None, selection_results=None, projection_results=None, context=None):
        from yes_man_policy_routed_preparation import prepare_routed_action
        state=self.state(models)
        continuation=PolicyModelContinuation(state,self.policy,self.context,read_only=True,
            capability_projection=self.projection,
            ui_discovery_status={'status':'complete','total':1,'completed':1,'failed':0})
        routing_request={'messages':[{'role':'system','content':'Return one Routing proposal.'},
            self.history[-1]],'tool_definitions':[]}
        route_result=self.success(proposal or self.route_text)
        build_results=registry_results or [self.registry,self.registry]
        select_results=selection_results or [self.selection,self.selection]
        project_results=projection_results
        execution_result=execution_result or self.native_result()
        with patch('yes_man_policy_continuation._invoke_policy_model',return_value=route_result) as route_model, \
             patch('yes_man_policy_routed_preparation._current_policy',return_value=True) as current_policy, \
             patch('yes_man_policy_tool_registry.build_policy_tool_registry',side_effect=build_results) as build, \
             patch('yes_man_policy_tool_registry.project_policy_capabilities',
                   side_effect=project_results or [self.projection,self.projection]) as project, \
             patch('yes_man_policy_tool_registry.select_policy_tools',side_effect=select_results) as select, \
             patch('yes_man_policy_invocation._invoke_policy_model',return_value=execution_result) as execution_model:
            def work():
                before=state.snapshot()
                plan=continuation.reserve({'request_id':before['request_id'],'stage_id':None,
                    'decision':'routing'})
                routed=continuation.invoke_routing(plan['stage_id'],routing_request)
                if routed.get('status')!='success':
                    return routed,state,None,None,None,None
                handoff=continuation.create_handoff(plan['stage_id'],self.history)
                result=prepare_routed_action(handoff,self.history,self.policy,
                    context or self.context,self.metadata)
                return result,state,execution_model,build,select,current_policy
            result,state,execution_model,build,select,current_policy=self.worker(work)
        self.assertEqual(route_model.call_count,1)
        return result,state,execution_model,build,select,current_policy

    def test_valid_single_routing_proposal_uses_configured_execution_role_and_exact_definition(self):
        result,state,invocation,build,select,resolver=self.prepare(models=5)
        self.assertEqual(result['status'],'prepared')
        self.assertEqual(result['canonical_name'],self.tool)
        self.assertEqual(result['definition_sha256'],self._definition_digest())
        self.assertEqual(result['arguments'],{'name':'Policy Test'})
        self.assertEqual(result['provenance_proof']['bindings'][0]['source'],'user_span')
        self.assertEqual(result['provenance_proof']['request_id'],state.snapshot()['request_id'])
        self.assertEqual(result['provenance_proof']['canonical_name'],self.tool)
        self.assertEqual(result['provenance_proof']['definition_sha256'],result['definition_sha256'])
        self.assertEqual(result['preparation_binding']['arguments_sha256'],
                         result['provenance_proof']['arguments_sha256'])
        self.assertEqual(result['preparation_binding']['provenance_proof_sha256'],
                         self._binding_digest(result['provenance_proof']))
        self.assertEqual(result['preparation_sha256'],self._binding_digest(result['preparation_binding']))
        self.assertFalse(result['execution_authorized'])
        self.assertFalse(result['execution_enabled'])
        self.assertEqual(state.snapshot()['status'],'completed')
        self.assertEqual([stage['role'] for stage in state.snapshot()['stages']],
                         ['routing','tool_execution'])
        self.assertEqual(state.snapshot()['stages'][-1]['costs'],
                         {'model_requests':1,'discovery_requests':0,'mcp_calls':0})
        self.assertEqual(state.snapshot()['remaining'],
                         {'model_requests':3,'discovery_requests':0,'mcp_calls':0})
        invocation.assert_called_once()
        selected_policy,role,request,context=invocation.call_args.args
        self.assertEqual(selected_policy,self.policy)
        self.assertEqual(role,'tool_execution')
        self.assertIs(context,self.context)
        self.assertEqual(len(request['messages']),2)
        self.assertEqual([message['role'] for message in request['messages']],
                         ['system','user'])
        self.assertIn('bindings array',request['messages'][0]['content'])
        self.assertIn('user_span',request['messages'][0]['content'])
        self.assertIn('user_json',request['messages'][0]['content'])
        user_task=json.loads(request['messages'][1]['content'])
        self.assertEqual(user_task,{'request':self.history[-1]['content'],
                                    'operation_task':'Create a profile using the supplied name.'})
        self.assertEqual(request['tool_choice'],'policy_prepare_routed_action')
        self.assertEqual(len(request['tool_definitions']),1)
        wrapper=request['tool_definitions'][0]
        self.assertEqual(wrapper['type'],'function')
        self.assertEqual(wrapper['function']['name'],request['tool_choice'])
        parameters=wrapper['function']['parameters']
        self.assertEqual(set(parameters['properties']),{'arguments','bindings'})
        self.assertEqual(set(parameters['required']),{'arguments','bindings'})
        self.assertFalse(parameters['additionalProperties'])
        self.assertEqual(parameters['properties']['arguments'],self.schema)
        self.assertIsNot(parameters['properties']['arguments'],self.definition['function']['parameters'])
        self.assertEqual(parameters['properties']['bindings']['maxItems'],64)
        self.assertNotIn(request['tool_choice'],self.mapping)
        self.assertNotIn(self.SERVER_ID,json.dumps(request))
        self.assertEqual(build.call_count,2)
        self.assertEqual(select.call_count,2)
        self.assertEqual(resolver.call_count,2)
        self.dispatch_mock.assert_not_called()
        self.approval_mock.assert_not_called()

    def test_missing_value_provenance_returns_clarification_and_consumes_credit(self):
        missing=self.native_result({'name':'Policy Test'},bindings=[])
        result,state,invocation,*_rest=self.prepare(models=4,execution_result=missing)
        self.assertEqual(result['status'],'clarification_needed')
        self.assertEqual(result['reason'],'argument_values_unproven')
        self.assertEqual(result['missing_argument_pointers'],['/name'])
        self.assertEqual(state.snapshot()['remaining'],
                         {'model_requests':2,'discovery_requests':0,'mcp_calls':0})
        self.assertEqual(state.snapshot()['status'],'completed')
        self.assertEqual(invocation.call_count,1)
        self.dispatch_mock.assert_not_called()
        self.approval_mock.assert_not_called()

    def test_missing_required_argument_returns_clarification(self):
        missing_required=self.native_result({},bindings=[])
        result,state,invocation,*_rest=self.prepare(models=4,execution_result=missing_required)
        # This is the public contract of validate_argument_provenance. The
        # routed preparer must allow that validator to classify missing fields.
        self.assertEqual(result['status'],'clarification_needed')
        self.assertIn('/name',result['missing_argument_pointers'])
        self.assertEqual(state.snapshot()['remaining']['model_requests'],2)
        self.assertEqual(invocation.call_count,1)
        self.dispatch_mock.assert_not_called()
        self.approval_mock.assert_not_called()

    def test_fabricated_argument_or_source_binding_fails_without_retry(self):
        fabricated=self.native_result({'name':'Invented Name'},bindings=[{
            'source':'user_span','argument_pointer':'/name','start':0,'end':8}])
        result,state,invocation,*_rest=self.prepare(models=4,execution_result=fabricated)
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['reason'],'routed_argument_preparation_failed')
        self.assertEqual(state.snapshot()['status'],'failed')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],2)
        self.assertEqual(invocation.call_count,1)
        self.dispatch_mock.assert_not_called()
        self.approval_mock.assert_not_called()

    def test_fabricated_source_span_is_rejected_even_when_argument_is_schema_valid(self):
        fabricated_span=self.native_result({'name':'Policy Test'},bindings=[{
            'source':'user_span','argument_pointer':'/name','start':0,'end':999}])
        result,state,invocation,*_rest=self.prepare(execution_result=fabricated_span)
        self.assertEqual(result['status'],'error')
        self.assertEqual(state.snapshot()['status'],'failed')
        self.assertEqual(invocation.call_count,1)
        self.dispatch_mock.assert_not_called()

    def test_non_native_or_malformed_call_envelope_is_rejected(self):
        text=json.dumps({'bindings':[]})
        no_call={'status':'success','text':text,'tool_calls':[],
                 'message':{'content':text,'tool_calls':[]}}
        result,state,invocation,*_rest=self.prepare(execution_result=no_call)
        self.assertEqual(result['status'],'error')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-2)
        self.assertEqual(invocation.call_count,1)

        malformed=self.native_result(message_calls=[])
        result,state,invocation,*_rest=self.prepare(execution_result=malformed)
        self.assertEqual(result['status'],'error')
        self.assertEqual(invocation.call_count,1)

        duplicate_call=self.native_result()
        two_calls=duplicate_call['tool_calls']*2
        duplicate_call['tool_calls']=two_calls
        duplicate_call['message']['tool_calls']=two_calls
        result,state,invocation,*_rest=self.prepare(execution_result=duplicate_call)
        self.assertEqual(result['status'],'error')
        self.assertEqual(invocation.call_count,1)

        wrong_call=self.native_result()
        wrong_call['tool_calls'][0]['function']['name']='mcp_other_tool__abcdefghijklmnopqrst'
        wrong_call['message']['tool_calls']=wrong_call['tool_calls']
        result,state,invocation,*_rest=self.prepare(execution_result=wrong_call)
        self.assertEqual(result['status'],'error')
        self.assertEqual(invocation.call_count,1)
        self.dispatch_mock.assert_not_called()

    def test_responses_native_call_only_uses_offsets_in_original_request(self):
        from yes_man_responses import response_message
        self.history[-1]['content']='I would like a new DailyRoll profile named Validation.'
        start=self.history[-1]['content'].index('Validation')
        envelope={'arguments':{'name':'Validation'},'bindings':[{
            'source':'user_span','argument_pointer':'/name','start':start,'end':start+len('Validation')}]}
        message=response_message({'status':'completed','output':[{
            'type':'function_call','call_id':'call_prepare','status':'completed',
            'name':'policy_prepare_routed_action','arguments':json.dumps(envelope)}]})
        response={'status':'success','text':message['content'],
                  'tool_calls':message['tool_calls'],'message':message}
        with patch('yes_man.identify_mcp_tool_calls') as identify:
            result,state,invocation,*_rest=self.prepare(execution_result=response)
        self.assertEqual(result['status'],'prepared')
        self.assertEqual(result['arguments'],{'name':'Validation'})
        self.assertEqual(result['canonical_name'],self.tool)
        self.assertFalse(result['execution_authorized'])
        self.assertEqual(state.snapshot()['operation_ledger']['records'],[])
        invocation.assert_called_once()
        identify.assert_not_called()
        self.approval_mock.assert_not_called()
        self.dispatch_mock.assert_not_called()

    def test_json_pointer_with_null_content_and_decoded_arguments(self):
        self.history[-1]['content']='{"profile":{"label":"Blue"}}'
        response=self.native_result({'name':'Blue'},bindings=[{
            'source':'user_json','argument_pointer':'/name','source_pointer':'/profile/label'}],
            content=None)
        function=response['tool_calls'][0]['function']
        function['arguments']=json.loads(function['arguments'])
        result,state,invocation,*_rest=self.prepare(execution_result=response)
        self.assertEqual(result['status'],'prepared')
        self.assertEqual(result['arguments'],{'name':'Blue'})
        self.assertEqual(result['provenance_proof']['bindings'][0]['source'],'user_json')
        invocation.assert_called_once()
        self.dispatch_mock.assert_not_called()

    def test_envelope_rejects_duplicates_malformed_values_and_identity_claims(self):
        for raw in ('{','[]','{}','{"arguments":{}}','{"bindings":[]}',
                    '{"arguments":{},"bindings":[],"bindings":[]}',
                    '{"arguments":{"name":"x","name":"y"},"bindings":[]}',
                    '{"arguments":{"name":NaN},"bindings":[]}',
                    '{"arguments":{"name":1e9999},"bindings":[]}',
                    {'arguments':[],'bindings':[]},{'arguments':{},'bindings':{}},
                    {'arguments':{},'bindings':[],'canonical_name':self.tool},
                    {'arguments':{},'bindings':[],'approval':True},
                    {'arguments':{},'bindings':[],'server_id':'other'},
                    {'arguments':{'name':'Policy Test'},'bindings':[{
                        'source':'user_span','argument_pointer':'/name',
                        'start':0,'end':1,'source_pointer':'/name'}]},
                    {'arguments':{},'bindings':[{'source':'other'}]},
                    {'arguments':{},'bindings':[{}]*65},
                    {'arguments':{},'bindings':[{'source':'user_json',
                        'argument_pointer':'/name','source_pointer':'/'+('a'*400)}]*40}):
            with self.subTest(raw=str(raw)[:90]):
                response=self.native_result()
                response['tool_calls'][0]['function']['arguments']=raw
                result,state,invocation,*_rest=self.prepare(execution_result=response)
                self.assertEqual(result['status'],'error')
                self.assertEqual(result['reason'],'routed_argument_preparation_failed')
                self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-2)
                invocation.assert_called_once()
        self.approval_mock.assert_not_called()
        self.dispatch_mock.assert_not_called()

    def test_no_secondary_channel_or_direct_mcp_call(self):
        old=self.native_result(content='{"bindings":[]}')
        old['tool_calls'][0]['function']={'name':self.tool,'arguments':'{"name":"Policy Test"}'}
        direct=self.native_result()
        direct['tool_calls'][0]['function']['name']=self.tool
        for response in (old,direct,self.native_result(content='{"bindings":[]}')):
            result,state,invocation,*_rest=self.prepare(execution_result=response)
            self.assertEqual(result['status'],'error')
            invocation.assert_called_once()
        self.approval_mock.assert_not_called()
        self.dispatch_mock.assert_not_called()

    def test_original_schema_still_rejects_proven_but_disallowed_fields(self):
        self.history[-1]['content']='{"name":"Blue","additional":true}'
        response=self.native_result({'name':'Blue','additional':True},bindings=[
            {'source':'user_json','source_pointer':path,'argument_pointer':path}
            for path in ('/name','/additional')])
        result,state,invocation,*_rest=self.prepare(execution_result=response)
        self.assertEqual(result['status'],'error')
        invocation.assert_called_once()
        self.dispatch_mock.assert_not_called()

    def test_unsupported_schema_rejected_before_tool_inference(self):
        self.definition['function']['parameters']['properties']['name']['pattern']='.+'
        result,state,invocation,*_rest=self.prepare()
        self.assertEqual(result['status'],'error')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-1)
        invocation.assert_not_called()
        self.dispatch_mock.assert_not_called()

    def test_same_tool_name_on_second_server_does_not_change_selected_identity(self):
        other=model_tool_definitions([{'server_id':'second-server','name':self.TOOL_NAME,
            'description':'Another schema.','inputSchema':{'type':'object','properties':{
                'quantity':{'type':'integer'}},'required':['quantity']},
            'permission':{'tool_name':self.TOOL_NAME,'enabled':True,'approval':'always_ask'}}])[0]
        other_name=other['definition']['function']['name']
        self.assertNotEqual(other_name,self.tool)
        self.registry['tool_mapping']=build_tool_mapping([self.record,other])
        self.registry['tools'].append({'canonical_name':other_name,'server_id':'second-server',
            'tool_name':self.TOOL_NAME,'description':'Another schema.',
            'inputSchema':other['definition']['function']['parameters']})
        self.projection['tools'].append(dict(self.projection['tools'][0],
            canonical_name=other_name,description='Another schema.',
            parameters=[{'name':'quantity','type':'integer','required':True}]))
        result,state,invocation,build,select,_resolver=self.prepare()
        self.assertEqual(result['status'],'prepared')
        self.assertEqual(result['canonical_name'],self.tool)
        self.assertEqual(result['definition_sha256'],self._definition_digest())
        self.assertEqual(select.call_args.args[1],[self.tool])
        request=invocation.call_args.args[2]
        self.assertNotIn(other_name,json.dumps(request))
        properties=request['tool_definitions'][0]['function']['parameters']['properties']
        self.assertEqual(properties['arguments'],self.schema)
        swapped={'definitions':[self.definition],'tool_mapping':{
            self.tool:build_tool_mapping([other])[other_name]}}
        rejected,_,invoke,*_rest=self.prepare(selection_results=[swapped,swapped])
        self.assertEqual(rejected['status'],'error')
        invoke.assert_not_called()
        self.dispatch_mock.assert_not_called()
        self.approval_mock.assert_not_called()

    def test_stale_definition_and_wrong_canonical_selection_fail_closed(self):
        changed=dict(self.registry,configuration_token='c'*64)
        result,state,invocation,*_rest=self.prepare(registry_results=[self.registry,changed])
        self.assertEqual(result['status'],'error')
        self.assertEqual(invocation.call_count,1)
        self.assertEqual(state.snapshot()['status'],'failed')

        wrong_definition=json.loads(json.dumps(self.definition))
        wrong_definition['function']['name']='mcp_other_tool__abcdefghijklmnopqrst'
        wrong_selection={'definitions':[wrong_definition],'tool_mapping':self.mapping}
        result,state,invocation,*_rest=self.prepare(selection_results=[wrong_selection])
        self.assertEqual(result['status'],'error')
        self.assertEqual(invocation.call_count,0)
        self.dispatch_mock.assert_not_called()

    def test_definition_change_after_proposal_is_rejected(self):
        changed_projection=json.loads(json.dumps(self.projection))
        changed_projection['tools'][0]['parameters'][0]['type']='integer'
        result,state,invocation,*_rest=self.prepare(
            projection_results=[self.projection,changed_projection])
        self.assertEqual(result['status'],'error')
        self.assertEqual(result['reason'],'routed_argument_preparation_failed')
        self.assertEqual(state.snapshot()['status'],'failed')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-2)
        self.assertEqual(invocation.call_count,1)
        self.dispatch_mock.assert_not_called()

    def test_foreign_request_context_rejects_handoff_before_tool_invocation(self):
        foreign=RequestContext('policy')
        result,state,invocation,*_rest=self.prepare(context=foreign)
        self.assertEqual(result['status'],'error')
        self.assertEqual(invocation.call_count,0)
        self.assertEqual(state.snapshot()['remaining']['model_requests'],MODEL_REQUEST_BUDGET-1)
        self.dispatch_mock.assert_not_called()

    def test_failed_and_cancelled_proposals_burn_credit_without_retry(self):
        failed={'status':'error','text':'','tool_calls':[],'error':'sanitized'}
        result,state,invocation,*_rest=self.prepare(models=4,execution_result=failed)
        self.assertEqual(result['status'],'error')
        self.assertEqual(invocation.call_count,1)
        self.assertEqual(state.snapshot()['remaining']['model_requests'],2)
        self.assertEqual(state.snapshot()['status'],'failed')

        cancelled=self.native_result()
        self.context=RequestContext('policy')
        current_context=self.context
        def cancel_during_call(*_args):
            current_context.cancel()
            return cancelled
        with patch('yes_man_policy_continuation._invoke_policy_model',
                   return_value=self.success(self.route_text)), \
             patch('yes_man_policy_routed_preparation._current_policy',return_value=True), \
             patch('yes_man_policy_tool_registry.build_policy_tool_registry',
                   side_effect=[self.registry]), \
             patch('yes_man_policy_tool_registry.project_policy_capabilities',return_value=self.projection), \
             patch('yes_man_policy_tool_registry.select_policy_tools',return_value=self.selection), \
             patch('yes_man_policy_invocation._invoke_policy_model',side_effect=cancel_during_call) as invocation:
            # Recreate state and worker using the fresh context for this cancelled attempt.
            state=self.state(models=4)
            continuation=PolicyModelContinuation(state,self.policy,self.context,read_only=True,
                capability_projection=self.projection,
                ui_discovery_status={'status':'complete','total':1,'completed':1,'failed':0})
            def work():
                before=state.snapshot()
                plan=continuation.reserve({'request_id':before['request_id'],'stage_id':None,'decision':'routing'})
                self.assertEqual(continuation.invoke_routing(plan['stage_id'],{
                    'messages':[{'role':'system','content':'Routing.'},self.history[-1]],
                    'tool_definitions':[]})['status'],'success')
                handoff=continuation.create_handoff(plan['stage_id'],self.history)
                from yes_man_policy_routed_preparation import prepare_routed_action
                with self.assertRaises(RequestCancelled):
                    prepare_routed_action(handoff,self.history,self.policy,self.context,self.metadata)
            self.worker(work)
        self.assertEqual(invocation.call_count,1)
        self.assertEqual(state.snapshot()['status'],'cancelled')
        self.assertEqual(state.snapshot()['remaining']['model_requests'],2)
        self.dispatch_mock.assert_not_called()
        self.approval_mock.assert_not_called()

    def test_two_operation_and_dependent_plans_remain_unprepared(self):
        second='{"outcome":"action_proposal","operations":['+json.dumps({
            'canonical_name':self.tool,'task':'Create a profile.','dependencies':[]})+','+json.dumps({
            'canonical_name':self.tool,'task':'Use the prior profile.','dependencies':[{
                'source_operation':0,'result_json_pointer':'/id','argument_pointer':'/profileId'}]})+']}'
        result,state,invocation,*_rest=self.prepare(proposal=second)
        self.assertEqual(result['status'],'clarification_needed')
        self.assertEqual(result['reason'],'multi_operation_preparation_unavailable')
        self.assertEqual(invocation.call_count,0)
        self.assertEqual(state.snapshot()['remaining'],
                         {'model_requests':MODEL_REQUEST_BUDGET-1,
                          'discovery_requests':0,'mcp_calls':0})
        self.dispatch_mock.assert_not_called()
        self.approval_mock.assert_not_called()

    def _definition_digest(self):
        from yes_man_policy_dependencies import _digest
        return _digest(self.definition)

    @staticmethod
    def _binding_digest(binding):
        from yes_man_policy_dependencies import _digest
        return _digest(binding)


if __name__=='__main__':
    unittest.main()
