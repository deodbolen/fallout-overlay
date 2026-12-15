"""Isolated tests for Policy MCP argument provenance validation.

These tests use synthetic request/tool/evidence records. No provider, MCP
transport, authorization coordinator, or application UI is invoked.
"""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from yes_man_policy_argument_provenance import (
    MAX_PROOF_BYTES, MAX_PROVENANCE_BINDINGS, MAX_USER_INPUT_BYTES,
    validate_argument_provenance,
)
from yes_man_policy_dependencies import _digest
from yes_man_policy_operation_ledger import MAX_POINTER_SEGMENTS


class PolicyArgumentProvenanceTests(unittest.TestCase):
    REQUEST_ID='a'*32
    TOOL='mcp_service_update_record__abcdefghijklmnopqrst'
    CONFIGURATION_TOKEN='b'*64

    def setUp(self):
        self.definition={'type':'function','function':{
            'name':self.TOOL,'description':'Synthetic test tool.',
            'parameters':{'type':'object','properties':{
                'name':{'type':'string'},
                'enabled':{'type':'boolean'},
                'count':{'type':'integer'},
                'settings':{'type':'object','properties':{
                    'mode':{'type':'string'},'flags':{'type':'array','items':{'type':'boolean'}}},
                    'required':['mode','flags'],'additionalProperties':False},
                'optional':{'type':'string','default':'schema-default'}},
                'required':['name'],'additionalProperties':False}}}
        self.definition_digest=_digest(self.definition)
        self.request_snapshot={'request_id':self.REQUEST_ID,'operation_ledger':{'records':[]}}
        self.message=json.dumps({'name':'Policy Test','settings':{
            'mode':'safe','flags':[True,False]}},separators=(',',':'))
        self.arguments={'name':'Policy Test','settings':{'mode':'safe','flags':[True,False]}}

    def validate(self,**overrides):
        values={'request_id':self.REQUEST_ID,'user_input_request_id':self.REQUEST_ID,
            'state_snapshot':deepcopy(self.request_snapshot),'canonical_name':self.TOOL,
            'definition':deepcopy(self.definition),
            'expected_definition_sha256':self.definition_digest,
            'candidate_arguments':deepcopy(self.arguments),
            'original_user_message':self.message,
            'user_bindings':[{'argument_pointer':'/name','source_pointer':'/name'},
                {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'},
                {'argument_pointer':'/settings/flags','source_pointer':'/settings/flags'}]}
        values.update(overrides)
        return validate_argument_provenance(**values)

    def test_valid_explicit_user_json_bindings_are_owned_and_proven(self):
        result=self.validate()
        self.assertEqual(result['status'],'validated')
        self.assertEqual(result['arguments'],self.arguments)
        self.assertEqual(result['proof']['request_id'],self.REQUEST_ID)
        self.assertEqual(result['proof']['canonical_name'],self.TOOL)
        self.assertEqual(result['proof']['definition_sha256'],self.definition_digest)
        self.assertEqual(result['proof']['arguments_sha256'],_digest(self.arguments))
        self.assertFalse(result['execution_authorized'])
        self.assertFalse(result['proof']['execution_authorized'])
        result['arguments']['settings']['flags'][0]=False
        self.assertTrue(self.arguments['settings']['flags'][0])

    def test_nested_values_require_provenance(self):
        bindings=[{'argument_pointer':'/name','source_pointer':'/name'},
            {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'},
            {'argument_pointer':'/settings/flags/0','source_pointer':'/settings/flags/0'}]
        result=self.validate(user_bindings=bindings)
        self.assertEqual(result['status'],'clarification_needed')
        self.assertEqual(result['reason'],'argument_values_unproven')
        self.assertEqual(result['missing_argument_pointers'],['/settings/flags/1'])

    def test_unstructured_user_text_cannot_ground_model_values(self):
        result=self.validate(original_user_message='Create a record called Policy Test.',user_bindings=[])
        self.assertEqual(result['status'],'clarification_needed')
        self.assertEqual(result['reason'],'argument_values_unproven')

    def test_fabricated_value_and_source_mismatch_reject(self):
        result=self.validate(candidate_arguments={'name':'Invented','settings':self.arguments['settings']})
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'user_provenance_value_mismatch')

    def test_boolean_and_integer_values_do_not_compare_as_equal(self):
        args={'name':'Policy Test','count':1}
        message=json.dumps({'name':'Policy Test','count':True})
        result=self.validate(candidate_arguments=args,original_user_message=message,
            user_bindings=[{'argument_pointer':'/name','source_pointer':'/name'},
                           {'argument_pointer':'/count','source_pointer':'/count'}])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'user_provenance_value_mismatch')
        wrong_schema_args={'name':'Policy Test','enabled':1}
        result=self.validate(candidate_arguments=wrong_schema_args,
            original_user_message='{"name":"Policy Test","enabled":1}',
            user_bindings=[{'argument_pointer':'/name','source_pointer':'/name'},
                           {'argument_pointer':'/enabled','source_pointer':'/enabled'}])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'arguments_or_schema_invalid')

    def test_request_foreign_tool_and_definition_digest_mismatches_reject(self):
        self.assertEqual(self.validate(request_id='c'*32)['reason'],'request_identity_invalid')
        self.assertEqual(self.validate(user_input_request_id='c'*32)['reason'],'request_identity_invalid')
        self.assertEqual(self.validate(canonical_name='mcp_other_tool__abcdefghijklmnopqrst')['reason'],
                         'tool_identity_invalid')
        self.assertEqual(self.validate(expected_definition_sha256='d'*64)['reason'],
                         'definition_digest_mismatch')

    def _dependency_fixture(self,*,request_id=None,argument_digest=None,verified=True):
        operation_id='op_'+'e'*32
        evidence_ref={'stage_id':'stage-tool-1','outcome_index':0,'field':'model_evidence'}
        source_ref={'stage_id':'stage-tool-1','outcome_index':0}
        dependency={'operation_id':'op_'+'f'*32,'result_json_pointer':'/content/0/text',
                    'embedded_json_pointer':'/record/id'}
        proof={'request_id':request_id or self.REQUEST_ID,'operation_id':operation_id,
            'target':{'canonical_name':self.TOOL,'definition_sha256':self.definition_digest,
                      'configuration_token':self.CONFIGURATION_TOKEN},
            'arguments_sha256':argument_digest or _digest(self.arguments),
            'bindings':[{'dependency_index':0,'source_operation_id':dependency['operation_id'],
                'source_revision':5,'source_evidence_ref':evidence_ref,
                'source_evidence_sha256':'1'*64,'reference':dependency,
                'argument_pointer':'/name','value_sha256':'2'*64,
                'observation':'returned_value','domain_success_verified':False,
                'source_eligibility_sha256':'3'*64}],
            'projection_bytes':128,'domain_success_verified':False}
        operation={'operation_id':operation_id,'request_id':self.REQUEST_ID,'sequence':2,
            'state':'bound','execution_target':self.TOOL,
            'dependencies':[dependency],
            'dependency_check':{'status':'validated','reason':'returned_values_validated','proof':proof}}
        snapshot={'request_id':self.REQUEST_ID,'operation_ledger':{'records':[operation]}}
        checker_patch=patch('yes_man_policy_dependencies.checked_dependency_receipt',return_value=verified)
        checker=checker_patch.start(); self.addCleanup(checker_patch.stop)
        return snapshot,operation_id,checker

    def test_existing_verified_mcp_evidence_receipt_is_reused(self):
        snapshot,operation_id,checker=self._dependency_fixture()
        result=self.validate(state_snapshot=snapshot,operation_id=operation_id,
            expected_configuration_token=self.CONFIGURATION_TOKEN,user_bindings=[
                {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'},
                {'argument_pointer':'/settings/flags','source_pointer':'/settings/flags'}])
        self.assertEqual(result['status'],'validated')
        evidence=[item for item in result['proof']['bindings']
                  if item['source']=='verified_mcp_evidence']
        self.assertEqual(len(evidence),1)
        self.assertEqual(evidence[0]['source_operation_id'],'op_'+'f'*32)
        self.assertEqual(evidence[0]['source_evidence_ref']['field'],'model_evidence')
        checker.assert_called_once_with(snapshot,snapshot['operation_ledger']['records'][0])

    def test_stale_or_foreign_evidence_receipts_reject(self):
        snapshot,operation_id,_checker=self._dependency_fixture(verified=False)
        result=self.validate(state_snapshot=snapshot,operation_id=operation_id,
            expected_configuration_token=self.CONFIGURATION_TOKEN,user_bindings=[
                {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'},
                {'argument_pointer':'/settings/flags','source_pointer':'/settings/flags'}])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'dependency_receipt_invalid')

        foreign,operation_id,_checker=self._dependency_fixture(request_id='9'*32)
        result=self.validate(state_snapshot=foreign,operation_id=operation_id,
            expected_configuration_token=self.CONFIGURATION_TOKEN,user_bindings=[])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'dependency_proof_mismatch')

    def test_dependency_argument_digest_and_configuration_binding_are_enforced(self):
        snapshot,operation_id,_checker=self._dependency_fixture(argument_digest='8'*64)
        result=self.validate(state_snapshot=snapshot,operation_id=operation_id,
            expected_configuration_token=self.CONFIGURATION_TOKEN,user_bindings=[
                {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'},
                {'argument_pointer':'/settings/flags','source_pointer':'/settings/flags'}])
        self.assertEqual(result['reason'],'dependency_proof_mismatch')
        snapshot,operation_id,_checker=self._dependency_fixture()
        result=self.validate(state_snapshot=snapshot,operation_id=operation_id,
            expected_configuration_token='4'*64,user_bindings=[
                {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'},
                {'argument_pointer':'/settings/flags','source_pointer':'/settings/flags'}])
        self.assertEqual(result['reason'],'dependency_proof_mismatch')

    def test_conflicting_and_overlapping_bindings_reject(self):
        conflicting_message=json.dumps({'name':'Policy Test','settings':{
            'mode':'Policy Test','flags':[True,False]}})
        duplicate=[{'argument_pointer':'/name','source_pointer':'/name'},
            {'argument_pointer':'/name','source_pointer':'/settings/mode'},
            {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'},
            {'argument_pointer':'/settings/flags','source_pointer':'/settings/flags'}]
        result=self.validate(original_user_message=conflicting_message,
            candidate_arguments={'name':'Policy Test','settings':{
                'mode':'Policy Test','flags':[True,False]}},user_bindings=duplicate)
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'provenance_bindings_overlap')
        overlap=[{'argument_pointer':'/name','source_pointer':'/name'},
            {'argument_pointer':'/settings','source_pointer':'/settings'},
            {'argument_pointer':'/settings/mode','source_pointer':'/settings/mode'}]
        result=self.validate(user_bindings=overlap)
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'provenance_bindings_overlap')

    def test_missing_required_arguments_request_clarification(self):
        result=self.validate(candidate_arguments={},user_bindings=[])
        self.assertEqual(result,{'status':'clarification_needed','reason':'required_arguments_missing',
                                 'missing_argument_pointers':['/name']})

    def test_malformed_provenance_and_duplicate_json_keys_are_invalid(self):
        result=self.validate(user_bindings=[{'argument_pointer':'/name','source_pointer':'/name',
                                             'request_id':self.REQUEST_ID}])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'user_provenance_malformed')
        result=self.validate(original_user_message='{"name":"first","name":"second"}')
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'user_provenance_value_mismatch')

    def test_optional_arguments_remain_omitted_and_defaults_are_not_applied(self):
        result=self.validate(candidate_arguments={'name':'Policy Test'},
            original_user_message='{"name":"Policy Test"}',
            user_bindings=[{'argument_pointer':'/name','source_pointer':'/name'}])
        self.assertEqual(result['status'],'validated')
        self.assertEqual(result['arguments'],{'name':'Policy Test'})
        self.assertNotIn('optional',result['arguments'])

    def test_schema_coercion_and_unprovided_values_are_rejected_or_clarified(self):
        result=self.validate(candidate_arguments={'name':'Policy Test','count':'3'},
            original_user_message='{"name":"Policy Test","count":3}',
            user_bindings=[{'argument_pointer':'/name','source_pointer':'/name'},
                           {'argument_pointer':'/count','source_pointer':'/count'}])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'arguments_or_schema_invalid')
        result=self.validate(candidate_arguments={'name':'Policy Test','count':3},
            original_user_message='{"name":"Policy Test"}',
            user_bindings=[{'argument_pointer':'/name','source_pointer':'/name'}])
        self.assertEqual(result['status'],'clarification_needed')
        self.assertEqual(result['missing_argument_pointers'],['/count'])

    def test_input_independence_and_sanitized_errors(self):
        candidate=deepcopy(self.arguments); definition=deepcopy(self.definition)
        result=self.validate(candidate_arguments=candidate,definition=definition)
        candidate['name']='changed'; definition['function']['name']='changed'
        self.assertEqual(result['arguments']['name'],'Policy Test')
        invalid=self.validate(candidate_arguments={'name':'private-value'})
        self.assertEqual(set(invalid),{'status','reason'})
        self.assertNotIn('private-value',json.dumps(invalid))
        self.assertNotIn('Synthetic test tool.',json.dumps(invalid))

    def test_user_input_binding_pointer_and_binding_count_limits(self):
        long_name='x'*513
        result=self.validate(original_user_message=json.dumps({long_name:'v'}),
            candidate_arguments={'name':'Policy Test'},
            user_bindings=[{'argument_pointer':'/'+'x'*513,'source_pointer':'/'+long_name}])
        self.assertEqual(result['status'],'invalid')
        too_deep_pointer='/'+'/'.join('x' for _ in range(MAX_POINTER_SEGMENTS+1))
        result=self.validate(user_bindings=[{'argument_pointer':'/name',
                                             'source_pointer':too_deep_pointer}])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'user_provenance_reference_invalid')
        many={str(i):i for i in range(MAX_PROVENANCE_BINDINGS+1)}
        args={'name':'Policy Test'}
        schema=deepcopy(self.definition)
        schema['function']['parameters']['properties'].update(
            {str(i):{'type':'integer'} for i in many})
        args.update(many)
        result=self.validate(definition=schema,expected_definition_sha256=_digest(schema),
            candidate_arguments=args,original_user_message=json.dumps({'name':'Policy Test',**many}),
            user_bindings=[{'argument_pointer':'/'+str(i),'source_pointer':'/'+str(i)} for i in many])
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'provenance_limit_exceeded')
        result=self.validate(original_user_message='x'*(MAX_USER_INPUT_BYTES+1))
        self.assertEqual(result['reason'],'user_input_invalid')

    def test_proof_size_limit_rejects_large_provenance(self):
        values={'k'+str(i)+'x'*220:i for i in range(60)}
        schema=deepcopy(self.definition)
        schema['function']['parameters']['properties'].update(
            {key:{'type':'integer'} for key in values})
        arguments={'name':'Policy Test',**values}
        user={'name':'Policy Test',**values}
        bindings=[{'argument_pointer':'/name','source_pointer':'/name'}]+[
            {'argument_pointer':'/'+key,'source_pointer':'/'+key} for key in values]
        result=self.validate(definition=schema,expected_definition_sha256=_digest(schema),
            candidate_arguments=arguments,original_user_message=json.dumps(user,separators=(',',':')),
            user_bindings=bindings)
        self.assertLessEqual(len(json.dumps(user,separators=(',',':')).encode('utf-8')),
                             MAX_USER_INPUT_BYTES)
        self.assertEqual(result['status'],'invalid')
        self.assertEqual(result['reason'],'provenance_proof_too_large')
        self.assertGreater(MAX_PROOF_BYTES,0)

    def test_validation_never_authorizes_or_dispatches(self):
        with patch('yes_man_mcp_runtime.coordinate_tool_invocation',
                   side_effect=AssertionError('Provenance validation must not dispatch.')) as dispatch, \
             patch('yes_man_mcp_runtime.revalidate_tool_permission',
                   side_effect=AssertionError('Provenance validation must not authorize.')) as permission:
            result=self.validate()
        self.assertEqual(result['status'],'validated')
        dispatch.assert_not_called()
        permission.assert_not_called()


if __name__=='__main__':
    unittest.main()
