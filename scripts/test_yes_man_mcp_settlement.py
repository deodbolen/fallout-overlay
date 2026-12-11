"""Isolated R3 settlement regressions; no live model, MCP, or terminal I/O.

Ledger fixtures use real transitions with synthetic trusted stage snapshots.
UI tests reuse the existing deferred-worker chat harness and replace execution
with lifecycle callbacks only. These do not prove real transport cleanup.
"""
from contextlib import ExitStack
from copy import deepcopy
import unittest
from unittest.mock import patch

import yes_man_ui as ui
import test_yes_man_thinking as thinking
from yes_man_mcp_settlement import checked_settlement, make_settlement, settled_without_send
from yes_man_policy_operation_ledger import _OperationLedger
from yes_man_policy_sequence_report import retained_outcome
from yes_man_mcp_runtime import build_tool_mapping, model_tool_definitions


OWNER={'request_id':'1'*32,'stage_id':'2'*32,'preparation_id':'3'*32}
SETTLED_NOTICE={'role':'notice',
                'content':'Policy MCP decision/result received; no business success is inferred.'}


def outcome(*,certainty='definitely_not_sent',cleanup='complete',confirmed=True,
            origin='coordinator',invocation='4'*32,proof=True):
    value=dict(OWNER,status='error',execution_certainty=certainty,
               response_kind='result' if certainty=='confirmed_response' else None,
               application_error=None,application_status='unknown',
               cleanup_state=cleanup,cleanup_confirmed=confirmed)
    if invocation is not None: value['invocation_id']=invocation
    if proof: value['settlement']=make_settlement(value,origin)
    return value


class SettlementEvidenceTests(unittest.TestCase):
    def test_correlated_clean_non_send_is_settled_without_mutation(self):
        for origin,cleanup,invocation in (('coordinator','complete','4'*32),
                                          ('local_preflight','not_started',None)):
            with self.subTest(origin=origin):
                value=outcome(origin=origin,cleanup=cleanup,invocation=invocation)
                before=deepcopy(value)
                self.assertTrue(settled_without_send(value,OWNER))
                proof=checked_settlement(value,OWNER)
                proof['request_id']='9'*32
                self.assertEqual(value,before)
                self.assertEqual(value['status'],'error')

    def test_pending_uncertain_and_missing_proof_do_not_settle(self):
        cases=[outcome(cleanup='pending',confirmed=False,proof=False),
               outcome(certainty='uncertain_send'),outcome(proof=False),
               outcome(confirmed=False,proof=False)]
        for value in cases:
            with self.subTest(value=value):
                self.assertFalse(settled_without_send(value,OWNER))

    def test_missing_and_conflicting_correlation_do_not_settle(self):
        for key in (*OWNER,'invocation_id'):
            for missing in (True,False):
                value=outcome()
                if missing: value.pop(key)
                else: value[key]='9'*32
                with self.subTest(key=key,missing=missing):
                    self.assertFalse(settled_without_send(value,OWNER))
        self.assertFalse(settled_without_send(outcome(),dict(OWNER,stage_id='9'*32)))

    def test_retention_failure_cannot_supply_settlement_authority(self):
        value=outcome()
        value['reporting_error']='sequence_outcome_retention_failed'
        self.assertFalse(settled_without_send(value,OWNER))


class SettlementLedgerTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.dispatch=self.stack.enter_context(patch('yes_man_mcp_runtime.coordinate_tool_invocation'))
        self.transport=self.stack.enter_context(patch('yes_man_mcp_runtime.create_runtime_transport',
            side_effect=AssertionError('Settlement tests cannot open transports.')))
        self.ledger=_OperationLedger(OWNER['request_id'])
        self.operation=self.ledger.create()['operation_id']
        records=model_tool_definitions([{'server_id':'synthetic','name':'read_items',
            'description':'Synthetic fixture','inputSchema':{'type':'object'},
            'permission':{'tool_name':'read_items','enabled':True,'approval':'always_ask'}}])
        self.mapping=build_tool_mapping(records)
        name=next(iter(self.mapping)); receipt='6'*32; discovery='5'*32
        self.snapshot={'request_id':OWNER['request_id'],'current_stage':OWNER['stage_id'],
            'stages':[{'id':discovery,'role':'tool_discovery','status':'completed',
                       'output':{'tool_mapping':self.mapping}},
                      {'id':OWNER['stage_id'],'role':'tool_execution','status':'pending',
                       'costs':{'mcp_calls':1},'model_invocation_claimed':True}]}
        for transition,details in (
            ('reserve',{'stage_id':OWNER['stage_id']}),
            ('bind',{'canonical_name':name,'discovery_stage_id':discovery,'discovery_id':receipt,
                     'schema_ref':{'discovery_id':receipt,'canonical_name':name}}),
            ('prepare',{'preparation_id':OWNER['preparation_id']}),
            ('submit',{'invocation_id':'4'*32})):
            self.ledger.transition(self.snapshot,self.operation,transition,details)

    def observe(self,value):
        self.snapshot['stages'][-1]['output']={'mcp_outcomes':[retained_outcome(value)]}
        return self.ledger.observe_outcome(self.snapshot,self.operation)

    def head(self):
        return self.ledger.snapshot()['records'][-1]

    def tearDown(self):
        self.dispatch.assert_not_called()
        self.transport.assert_not_called()

    def test_clean_failure_settles_and_preserves_append_only_evidence(self):
        history=self.ledger.snapshot()['records']
        observed=self.observe(outcome())
        retained=deepcopy(self.snapshot['stages'][-1]['output'])
        self.assertFalse(observed['outcome_unresolved'])
        self.ledger.terminate('request_failed')
        head=self.head()
        self.assertEqual(head['state'],'failed')
        self.assertEqual(head['observed_status'],'error')
        self.assertEqual(head['execution_certainty'],'definitely_not_sent')
        self.assertFalse(head['outcome_unresolved'])
        self.assertEqual(head['evidence_ref'],observed['evidence_ref'])
        self.assertEqual(head['outcome_ref'],observed['outcome_ref'])
        self.assertEqual(self.snapshot['stages'][-1]['output'],retained)
        self.assertEqual(self.ledger.snapshot()['records'][:len(history)],history)
        with self.assertRaises(ValueError):
            self.ledger.transition(self.snapshot,self.operation,'submit',{'invocation_id':'4'*32})

    def test_pending_uncertain_and_missing_evidence_remain_unresolved(self):
        # Each independent fixture owns one reservation; no second submission.
        for value in (outcome(cleanup='pending',confirmed=False,proof=False),
                      outcome(certainty='uncertain_send'),outcome(proof=False)):
            with self.subTest(value=value):
                ledger=deepcopy(self.ledger.snapshot())
                # observe on an independent copy, preserving production state.
                original=self.ledger
                self.ledger=deepcopy(original)
                try:
                    self.assertTrue(self.observe(value)['outcome_unresolved'])
                    self.ledger.terminate('request_failed')
                    self.assertTrue(self.head()['outcome_unresolved'])
                finally: self.ledger=original
                self.assertEqual(self.ledger.snapshot(),ledger)

    def test_foreign_invocation_cannot_clear_guard(self):
        before=self.ledger.snapshot()
        with self.assertRaises(ValueError): self.observe(outcome(invocation='9'*32))
        self.assertEqual(self.ledger.snapshot(),before)
        self.assertTrue(self.head()['outcome_unresolved'])

    def test_late_unproven_callback_preserves_terminal_guard(self):
        self.ledger.terminate('user_cancelled')
        self.observe(outcome(proof=False))
        self.assertEqual(self.head()['state'],'cancelled')
        self.assertTrue(self.head()['outcome_unresolved'])
        before=self.ledger.snapshot()
        with self.assertRaises(ValueError): self.observe(outcome())
        self.assertEqual(self.ledger.snapshot(),before)


class SettlementUITests(unittest.TestCase):
    def run_activity(self,value,*,other_guard=False,late=False,start_owner=OWNER,expected_notices=()):
        captured={}
        original=ui._begin_request
        def begin(nav, *, expected_mode=None):
            captured['nav']=nav
            return original(nav, expected_mode=expected_mode)
        def execute(config,messages,*,context,**capabilities):
            activity=capabilities['policy_execution_activity']
            captured['activity']=activity
            activity('started',deepcopy(start_owner))
            if other_guard:
                guard=ui._execution_state(captured['nav'])
                with guard['lock']: guard['uncertain']=True
            if not late: activity('settled',deepcopy(value))
            raise ValueError('Synthetic operation failed; no retry.')
        with ExitStack() as stack:
            stack.enter_context(patch.dict('os.environ',{'YES_MAN_MCP_RESPONSE_DIAGNOSTICS':'0'}))
            stack.enter_context(patch.object(ui.execution_mode_store,'load',return_value={'execution_mode':'policy'}))
            stack.enter_context(patch.object(ui,'_begin_request',side_effect=begin))
            invoke=stack.enter_context(patch.object(ui,'execute_request',side_effect=execute))
            dispatch=stack.enter_context(patch('yes_man_mcp_runtime.coordinate_tool_invocation'))
            transport=stack.enter_context(patch('yes_man_mcp_runtime.create_runtime_transport',
                side_effect=AssertionError('Settlement tests cannot create transports.')))
            nav,_,_,standard_calls=thinking.ThinkingIndicatorTests().run_chat(
                ['h','i','\n','finish','\x00','\x1b'],expected_notices=expected_notices)
            if late:
                self.assertTrue(ui._execution_state(nav)['uncertain'])
                captured['activity']('settled',deepcopy(value))
            self.assertEqual(invoke.call_count,1)
            self.assertEqual(standard_calls,0)
            dispatch.assert_not_called(); transport.assert_not_called()
        self.assertFalse(ui._execution_state(nav)['active'])
        return ui._execution_state(nav)['uncertain']

    def test_correlated_non_send_error_does_not_latch_guard(self):
        self.assertFalse(self.run_activity(outcome(),expected_notices=[SETTLED_NOTICE]))
        self.assertFalse(self.run_activity(outcome(origin='local_preflight',cleanup='not_started',invocation=None),
                                           expected_notices=[SETTLED_NOTICE]))

    def test_pending_uncertain_missing_or_conflicting_evidence_latches(self):
        conflicting=outcome(); conflicting['settlement']['preparation_id']='9'*32
        foreign=outcome(); foreign['request_id']='9'*32
        for value in (outcome(cleanup='pending',confirmed=False,proof=False),
                      outcome(certainty='uncertain_send'),outcome(proof=False),conflicting,foreign):
            with self.subTest(value=value): self.assertTrue(self.run_activity(value))

    def test_missing_start_correlation_retains_guard(self):
        self.assertTrue(self.run_activity(outcome(),start_owner={}))

    def test_another_invocations_existing_guard_is_never_cleared(self):
        self.assertTrue(self.run_activity(outcome(),other_guard=True,expected_notices=[SETTLED_NOTICE]))

    def test_late_clean_callback_cannot_clear_latched_guard(self):
        self.assertTrue(self.run_activity(outcome(),late=True))


if __name__=='__main__':
    unittest.main()
