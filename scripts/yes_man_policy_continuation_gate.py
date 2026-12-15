"""Pure application-owned sequential continuation decisions; no work or I/O."""
import math
from yes_man_policy_budget import MODEL_REQUEST_BUDGET

SEQUENTIAL_LIMITS={'mcp_calls':2,'discovery_requests':2,'model_requests':MODEL_REQUEST_BUDGET,
                   'pending_operations':1,'native_calls_per_proposal':1,'automatic_retries':0,
                   'parallel_execution':False}
OPERATION_COST={'mcp_calls':1,'discovery_requests':1,'model_requests':3}
MAX_WORKFLOW_SECONDS=1800


def deadline_at(now,timeout):
    if (type(timeout) not in (int,float) or not math.isfinite(timeout) or
            timeout<=0 or timeout>MAX_WORKFLOW_SECONDS):
        raise ValueError('Workflow timeout must be positive and at most 1800 seconds.')
    return now+timeout


def operation_heads(snapshot):
    heads={}
    for record in snapshot['operation_ledger']['records']: heads[record['operation_id']]=record
    return sorted(heads.values(),key=lambda record:record['sequence'])


def decide_continuation(snapshot,operation_id,*,now):
    """Evaluate an owned snapshot and monotonic time, never model decisions.

    Only PolicyRequestState commits reservations. This pure result grants no
    authorization, schema provenance, dependency validation or dispatch right.
    """
    def decision(value,reason): return {'decision':value,'reason':reason}
    try:
        contract=snapshot.get('continuation_contract')
        if type(contract) is not dict or contract['limits']!=SEQUENTIAL_LIMITS:
            return decision('stop_invalid','sequential_contract_unavailable')
        if snapshot['status']=='cancelled': return decision('stop_cancelled','request_cancelled')
        heads=operation_heads(snapshot)
        if any(head['state']=='uncertain' or head['outcome_unresolved'] for head in heads):
            return decision('stop_uncertain','unresolved_execution')
        if any(head['state']=='denied' for head in heads): return decision('stop_denied','authorization_denied')
        if snapshot['status']=='failed' or any(head['state']=='failed' or
                head['application_status']=='reported_error' or head['application_error'] is True for head in heads):
            return decision('stop_failed','execution_or_request_failed')
        if any(head['state']=='cancelled' for head in heads): return decision('stop_cancelled','operation_cancelled')
        if contract['terminal_decision'] is not None: return decision('stop_invalid','continuation_already_stopped')
        if snapshot['status']!='pending': return decision('stop_invalid','request_terminal')
        if now>=contract['deadline_monotonic']: return decision('stop_deadline_expired','workflow_deadline_expired')
        if any(stage['status']=='pending' for stage in snapshot['stages']):
            return decision('stop_invalid','stage_pending')
        open_heads=[head for head in heads if head['state'] in
                    ('workflow_reserved','reserved','bound','prepared','submitted')]
        if open_heads: return decision('stop_invalid','operation_pending')
        planned=[head for head in heads if head['state']=='planned']
        if operation_id is None:
            if planned: return decision('stop_invalid','operations_not_resolved')
            return decision('complete','no_operations_remaining')
        if type(operation_id) is not str: return decision('stop_invalid','invalid_operation_identity')
        proposed=next((head for head in planned if head['operation_id']==operation_id),None)
        if proposed is None: return decision('stop_invalid','operation_unknown_or_already_reserved')
        if proposed['request_id']!=snapshot['request_id']: return decision('stop_invalid','operation_owner_mismatch')
        if planned[0]['operation_id']!=operation_id: return decision('stop_invalid','operation_out_of_order')
        preceding=[head for head in heads if head['sequence']<proposed['sequence']]
        for previous in preceding:
            if previous['state']!='completed': return decision('stop_invalid','preceding_operation_not_completed')
            if previous['execution_certainty']!='confirmed_response':
                return decision('stop_uncertain','preceding_response_unconfirmed')
            if previous['evidence_state']!='complete' or previous['evidence_ref'] is None:
                return decision('stop_evidence_unavailable','preceding_evidence_incomplete')
            # Recheck the referenced retained stage rather than trusting only
            # the copied ledger completeness label.
            ref=previous['evidence_ref']
            stage=next(stage for stage in snapshot['stages'] if stage['id']==ref['stage_id'])
            if stage['status']!='completed': return decision('stop_invalid','outcome_stage_unresolved')
            call=stage['output']['mcp_outcomes'][ref['outcome_index']]
            if (call['request_id']!=snapshot['request_id'] or call['stage_id']!=previous['stage_id'] or
                    call['preparation_id']!=previous['preparation_id'] or
                    any(call[key]!=previous[key] for key in
                        ('execution_certainty','response_kind','application_error','application_status'))):
                return decision('stop_invalid','outcome_reference_mismatch')
            from yes_man_policy_result_evidence import checked_result_evidence
            if checked_result_evidence(call[ref['field']])['completeness']!='complete':
                return decision('stop_evidence_unavailable','preceding_evidence_incomplete')
            from yes_man_policy_source_eligibility import source_eligibility
            eligibility=source_eligibility(snapshot,previous)
            if not eligibility['eligible']:
                return decision('stop_evidence_unavailable',eligibility['reason'])
        dependencies=proposed['dependencies']
        if preceding and not dependencies:
            # A fresh ID alone cannot justify repeating a completed operation.
            return decision('stop_invalid','continuation_scope_unproven')
        preflight=(contract.get('execution_enabled') is True and dependencies and
                   proposed['dependency_validation']=='unvalidated')
        if dependencies and proposed['dependency_validation']!='validated' and not preflight:
            return decision('stop_evidence_unavailable','dependencies_not_validated')
        if dependencies and not preflight:
            from yes_man_policy_dependencies import checked_dependency_receipt
            if not checked_dependency_receipt(snapshot,proposed):
                return decision('stop_evidence_unavailable','dependency_validation_provenance_invalid')
        if not dependencies and proposed['dependency_validation']!='not_required':
            return decision('stop_invalid','dependency_state_invalid')
        preceding_ids={head['operation_id'] for head in preceding}
        if any(dependency['operation_id'] not in preceding_ids for dependency in dependencies):
            return decision('stop_invalid','dependency_owner_or_order_invalid')
        remaining=snapshot['remaining']
        if any(type(remaining[key]) is not int or remaining[key]<cost for key,cost in OPERATION_COST.items()):
            return decision('stop_budget_exhausted','operation_budget_exhausted')
        # Preserve at least one final personality request. No tool stage may
        # spend the last model request under this preparatory contract.
        if remaining['model_requests']<OPERATION_COST['model_requests']+1:
            return decision('stop_budget_exhausted','final_response_budget_reserved')
        result=decision('continue','proposal_only_dependencies_pending' if preflight else 'operation_reservation_permitted')
        result['execution_authorized']=False
        return result
    except Exception:
        return decision('stop_invalid','invalid_continuation_snapshot')
