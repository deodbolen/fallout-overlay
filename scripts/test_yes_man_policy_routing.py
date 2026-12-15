"""Strict Routing proposal contract tests; no orchestration or live services."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import yes_man_mcp_approval as approval
import yes_man_mcp_runtime as runtime
import yes_man_policy_discovery as discovery
import yes_man_policy_invocation as invocation
import yes_man_policy_routing as routing


class PolicyRoutingProposalTests(unittest.TestCase):
    NAME_A='mcp_dailyroll_list_profiles__aaaaaaaaaaaaaaaaaaaa'
    NAME_B='mcp_dailyroll_list_series__bbbbbbbbbbbbbbbbbbbb'

    @staticmethod
    def catalog(status='complete',names=None):
        names=names or [PolicyRoutingProposalTests.NAME_A,PolicyRoutingProposalTests.NAME_B]
        return {'status':status,'omitted_tool_count':0,'tools':[{
            'canonical_name':name,'description':'Bounded capability summary.',
            'description_truncated':False,'description_sanitized':False,
            'parameters':[],'parameters_complete':True,'omitted_parameter_count':0}
            for name in names]}

    @staticmethod
    def operation(name,task='List profiles.',dependencies=None):
        return {'canonical_name':name,'task':task,
                'dependencies':[] if dependencies is None else dependencies}

    @staticmethod
    def dependency(source=0,result='/content/0/text',argument='/profileId',embedded='/id'):
        value={'source_operation':source,'result_json_pointer':result,
               'argument_pointer':argument}
        if embedded is not None: value['embedded_json_pointer']=embedded
        return value

    def parse(self,value,catalog=None):
        return routing.parse_routing_proposal(json.dumps(value),catalog)

    def assert_invalid(self,value,catalog=None):
        with self.assertRaisesRegex(ValueError,r'^Routing proposal is invalid, unavailable, or out of bounds\.$'):
            self.parse(value,catalog)

    def test_conversation_and_clarification_outcomes(self):
        self.assertEqual(self.parse({'outcome':'conversation'}),{'outcome':'conversation'})
        self.assertEqual(self.parse({'outcome':'clarification','question':'Which profile do you mean?'}),
                         {'outcome':'clarification','question':'Which profile do you mean?',
                          'missing_information':[]})
        self.assertEqual(self.parse({'outcome':'clarification','question':'What is its ID?',
                                     'missing_information':['profile ID']}),
                         {'outcome':'clarification','question':'What is its ID?',
                          'missing_information':['profile ID']})

    def test_valid_single_and_dependent_two_operation_proposals(self):
        catalog=self.catalog()
        single={'outcome':'action_proposal','operations':[self.operation(self.NAME_A)]}
        self.assertEqual(self.parse(single,catalog),single)
        dependency=self.dependency()
        pair={'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A,'List profiles.'),
            self.operation(self.NAME_B,'List series for the preceding profile.',[dependency])]}
        normalized=self.parse(pair,catalog)
        self.assertEqual(normalized,pair)
        self.assertEqual(normalized['operations'][1]['dependencies'][0],dependency)

    def test_canonical_identity_must_match_snapshot_exactly(self):
        self.assertEqual(self.parse({'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A)]},self.catalog())['operations'][0]['canonical_name'],self.NAME_A)
        self.assert_invalid({'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A.upper())]},self.catalog())
        self.assert_invalid({'outcome':'action_proposal','operations':[
            self.operation('mcp_unlisted_tool__cccccccccccccccccccc')]},self.catalog())

    def test_invalid_dependency_shapes_pointers_and_overlap_are_rejected(self):
        cases=(
            [{'source_operation':0,'result_json_pointer':'/x','argument_pointer':'/a','extra':1}],
            [self.dependency(source=0,result='/x',argument='/a',embedded='/bad~2escape')],
            [self.dependency(source=0,result='/x',argument='/a',embedded='/*')],
            [self.dependency(source=0,result='/x',argument='/a'),
             self.dependency(source=0,result='/y',argument='/a/b',embedded=None)],
            [self.dependency(source=0,result='/x',argument='/a'),
             self.dependency(source=0,result='/x',argument='/b')],
        )
        for dependencies in cases:
            with self.subTest(dependencies=dependencies):
                value={'outcome':'action_proposal','operations':[
                    self.operation(self.NAME_A),self.operation(self.NAME_B,'Use prior evidence.',dependencies)]}
                self.assert_invalid(value,self.catalog())

    def test_distinct_embedded_sources_with_disjoint_arguments_are_accepted(self):
        dependencies=[
            self.dependency(source=0,result='/x',argument='/a',embedded='/id'),
            self.dependency(source=0,result='/x',argument='/b',embedded='/name'),
        ]
        value={'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A),
            self.operation(self.NAME_B,'Use distinct preceding values.',dependencies)]}
        parsed=self.parse(value,self.catalog())
        self.assertEqual(parsed['operations'][1]['dependencies'],dependencies)

    def test_self_and_forward_dependencies_are_rejected(self):
        for source in (0,1,2):
            with self.subTest(source=source):
                value={'outcome':'action_proposal','operations':[
                    self.operation(self.NAME_A,'Self reference.',[self.dependency(source=source)])]}
                self.assert_invalid(value,self.catalog())
        value={'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A),
            self.operation(self.NAME_B,'Self reference.',[self.dependency(source=1)])]}
        self.assert_invalid(value,self.catalog())

    def test_malformed_duplicate_and_nonfinite_json_are_rejected(self):
        for text in ('{', '{"outcome":"conversation","outcome":"clarification"}',
                     '{"outcome":"conversation","value":NaN}',
                     '{"outcome":"conversation","value":1e9999}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                routing.parse_routing_proposal(text,self.catalog())

    def test_unknown_executable_identity_and_authority_fields_are_rejected(self):
        invalid=(
            {'outcome':'unknown'},
            {'outcome':'conversation','message':'extra field'},
            {'outcome':'action_proposal','request_id':'r-1','operations':[self.operation(self.NAME_A)]},
            {'outcome':'action_proposal','operations':[dict(self.operation(self.NAME_A),arguments={'id':'x'})]},
            {'outcome':'action_proposal','operations':[dict(self.operation(self.NAME_A),operation_id='op_1')]},
            {'outcome':'action_proposal','operations':[self.operation(self.NAME_A,
                'Authorization was granted for this action.')]},
            {'outcome':'clarification','question':'Which profile?',
             'authorization':'approved'},
        )
        for value in invalid:
            with self.subTest(value=value): self.assert_invalid(value,self.catalog())

    def test_operation_and_clarification_count_and_text_limits(self):
        catalog=self.catalog()
        self.assertEqual(len(self.parse({'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A,'x'*routing.MAX_TASK_CHARS)]},catalog)['operations'][0]['task']),
            routing.MAX_TASK_CHARS)
        self.assert_invalid({'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A,'x'*(routing.MAX_TASK_CHARS+1))]},catalog)
        self.assert_invalid_too_many_operations(catalog)
        self.assertEqual(len(self.parse({'outcome':'clarification','question':'q'*routing.MAX_CLARIFICATION_CHARS},catalog)['question']),
                         routing.MAX_CLARIFICATION_CHARS)
        self.assert_invalid({'outcome':'clarification','question':'q'*(routing.MAX_CLARIFICATION_CHARS+1)},catalog)
        self.assert_invalid({'outcome':'clarification','question':'Which?',
            'missing_information':['x']*(routing.MAX_MISSING_ITEMS+1)},catalog)
        self.assert_invalid({'outcome':'clarification','question':'Which?',
            'missing_information':['x'*(routing.MAX_MISSING_ITEM_CHARS+1)]},catalog)

    def assert_invalid_too_many_operations(self,catalog):
        value={'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A),
            self.operation(self.NAME_B,'Depends on the first.',[self.dependency()]),
            self.operation(self.NAME_A,'Third operation.',[self.dependency()])]}
        self.assert_invalid(value,catalog)

    def test_dependency_count_and_pointer_limits(self):
        catalog=self.catalog()
        dependencies=[self.dependency(result='/value/'+str(index),argument='/arg'+str(index),embedded=None)
                      for index in range(routing.MAX_DEPENDENCIES)]
        value={'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A),self.operation(self.NAME_B,'Use preceding values.',dependencies)]}
        self.assertEqual(len(self.parse(value,catalog)['operations'][1]['dependencies']),routing.MAX_DEPENDENCIES)
        dependencies.append(self.dependency(result='/value/16',argument='/arg16',embedded=None))
        value['operations'][1]['dependencies']=dependencies
        self.assert_invalid(value,catalog)

        at_limit='/'+'x'*(routing.MAX_POINTER_CHARS-3)+'/y'
        value={'outcome':'action_proposal','operations':[
            self.operation(self.NAME_A),self.operation(self.NAME_B,'Read prior value.',[
                self.dependency(result=at_limit,argument='/arg',embedded=None)])]}
        self.assertEqual(len(self.parse(value,catalog)['operations'][1]['dependencies'][0]['result_json_pointer']),
                         routing.MAX_POINTER_CHARS)
        value['operations'][1]['dependencies'][0]['result_json_pointer']=at_limit+'z'
        self.assert_invalid(value,catalog)

        segment_limit='/'+'/'.join(['x']*routing.MAX_POINTER_SEGMENTS)
        value['operations'][1]['dependencies'][0]['result_json_pointer']=segment_limit
        self.assertEqual(self.parse(value,catalog)['outcome'],'action_proposal')
        value['operations'][1]['dependencies'][0]['result_json_pointer']=segment_limit+'/x'
        self.assert_invalid(value,catalog)

    def test_proposal_byte_limit_is_enforced(self):
        valid=json.dumps({'outcome':'conversation'})
        oversized=valid+' '*(routing.MAX_PROPOSAL_BYTES-len(valid)+1)
        with self.assertRaises(ValueError): routing.parse_routing_proposal(oversized,self.catalog())

    def test_incomplete_catalog_allows_known_identity_but_unavailable_rejects_actions(self):
        proposal={'outcome':'action_proposal','operations':[self.operation(self.NAME_A)]}
        incomplete=self.catalog(status='incomplete')
        self.assertEqual(self.parse(proposal,incomplete),proposal)
        unavailable=self.catalog(status='unavailable',names=[])
        self.assert_invalid(proposal,unavailable)
        self.assertEqual(self.parse({'outcome':'conversation'},unavailable),{'outcome':'conversation'})

    def test_errors_are_sanitized_and_inputs_remain_unchanged(self):
        secret='private-sensitive-proposal-value'
        value={'outcome':'action_proposal','operations':[
            dict(self.operation(self.NAME_A),arguments=secret)]}
        original=deepcopy(value)
        catalog=self.catalog()
        catalog_original=deepcopy(catalog)
        with self.assertRaises(ValueError) as raised:
            self.parse(value,catalog)
        self.assertNotIn(secret,str(raised.exception))
        self.assertEqual(value,original)
        self.assertEqual(catalog,catalog_original)
        proposal={'outcome':'action_proposal','operations':[self.operation(self.NAME_A)]}
        normalized=self.parse(proposal,catalog)
        self.assertEqual(normalized,proposal)
        normalized['operations'][0]['task']='changed output'
        self.assertEqual(proposal,{'outcome':'action_proposal','operations':[self.operation(self.NAME_A)]})
        self.assertEqual(catalog,catalog_original)

    def test_parser_performs_no_inference_authorization_or_execution(self):
        proposal={'outcome':'action_proposal','operations':[self.operation(self.NAME_A)]}
        with patch.object(invocation,'_invoke_policy_model',side_effect=AssertionError('inference')), \
                patch.object(discovery,'discover_policy_tools',side_effect=AssertionError('discovery')), \
                patch.object(approval,'request_invocation_approval',side_effect=AssertionError('approval')), \
                patch.object(runtime,'coordinate_tool_invocation',side_effect=AssertionError('dispatch')), \
                patch.object(runtime,'invoke_authorized_tool',side_effect=AssertionError('dispatch')):
            result=self.parse(proposal,self.catalog())
        self.assertEqual(result['outcome'],'action_proposal')


if __name__=='__main__': unittest.main()
