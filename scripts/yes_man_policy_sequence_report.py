"""Deterministic sequence reports from retained ledger/stage evidence only."""
from copy import deepcopy
import re

from yes_man_policy_continuation_gate import operation_heads
from yes_man_policy_operation_ledger import _outcome_fields
from yes_man_policy_result_evidence import prepare_result_evidence, checked_result_evidence


def retained_outcome(outcome):
    """Build the one redacted stage record shared by reporting and continuation."""
    fields=('status','execution_certainty','response_kind','application_error','application_status',
            'request_id','stage_id','preparation_id')
    record={key:outcome[key] for key in fields}
    if 'mcp_status' in outcome: record['mcp_status']=deepcopy(outcome['mcp_status'])
    for key in ('definition_verification','operation_classification','cleanup_state','cleanup_confirmed','settlement',
                'invocation_id'):
        if key in outcome: record[key]=deepcopy(outcome[key])
    _outcome_fields(record,record['request_id'],record['stage_id'],record['preparation_id'])
    record['model_evidence']=prepare_result_evidence(outcome)
    record['summary']='Untrusted redacted result evidence is '+record['model_evidence']['completeness']+'. A response is not proof of business success.'
    return record


def sequence_report(snapshot,phase,reason,*,cancelled=False,successful=False):
    """Read-only projection; completed invocation never means business success."""
    phase=phase if type(phase) is str and re.fullmatch(r'[a-z_]{1,64}',phase) else 'reporting'
    reason=reason if type(reason) is str and re.fullmatch(r'[a-z_]{1,64}',reason) else 'report_unavailable'
    heads=operation_heads(snapshot) if snapshot is not None else []
    rows=[]
    for sequence in (1,2):
        operation=next((row for row in heads if row['sequence']==sequence),None)
        row={'sequence':sequence,'operation_id':None,'state':'not_attempted',
             'submitted':False,'execution_certainty':None,'application_status':None,
             'application_error':None,'outcome_ref':None,'evidence_completeness':'unavailable',
             'unresolved_execution':False,'business_success_verified':False,'mcp_status':None,
             'cleanup_state':None,'cleanup_confirmed':False,
             'operation_classification':'unknown','classification_ref':None}
        if operation is not None:
            row.update(operation_id=operation['operation_id'],submitted=operation['submitted'],
                       unresolved_execution=operation['outcome_unresolved'],
                       operation_classification=operation.get('operation_classification','unknown'),
                       classification_ref=deepcopy(operation.get('classification_ref')))
            reference=operation['outcome_ref']
            call=None
            if reference is not None:
                try:
                    stage=next(stage for stage in snapshot['stages'] if stage['id']==reference['stage_id'])
                    call=stage['output']['mcp_outcomes'][reference['outcome_index']]
                    _outcome_fields(call,snapshot['request_id'],operation['stage_id'],operation['preparation_id'])
                    evidence=checked_result_evidence(call['model_evidence'])
                    row.update(execution_certainty=call['execution_certainty'],application_status=call['application_status'],
                               application_error=call['application_error'],outcome_ref=deepcopy(reference),
                               evidence_completeness=evidence['completeness'])
                    row.update(cleanup_state=call.get('cleanup_state'),
                               cleanup_confirmed=call.get('cleanup_confirmed') is True)
                    if 'mcp_status' in call: row['mcp_status']=deepcopy(call['mcp_status'])
                except Exception:
                    call=None
            if call is not None:
                if call['execution_certainty']=='uncertain_send': state='uncertain'
                elif call['status']=='denied': state='denied'
                elif call['status']=='cancelled': state='cancelled'
                elif call['status']=='error' or call['application_status']=='reported_error': state='failed'
                else: state='completed'
            elif operation['submitted']:
                state='uncertain'  # Submission is unresolved; do not invent a send/response.
            elif operation['state'] in ('failed','cancelled'):
                state=operation['state']
            else: state='not_attempted'
            row['state']=state
        rows.append(row)
    counts={state:sum(row['state']==state for row in rows) for state in
            ('completed','failed','denied','uncertain','cancelled','not_attempted')}
    successful=bool(successful and snapshot is not None and snapshot['status']=='completed' and counts['completed']==2)
    report={'status':'completed' if successful else 'cancelled' if cancelled else 'stopped',
            'phase':phase,'reason':reason,'operations':rows,'counts':counts,
            'partial_completion':counts['completed']>0 and not successful,
            'execution_complete':counts['completed']==2,
            'ledger_revision':snapshot['operation_ledger']['revision'] if snapshot is not None else None,
            'request_id':snapshot['request_id'] if snapshot is not None else None}
    title=('Policy sequence completed.' if successful else 'Policy sequence cancelled.' if cancelled else
           'Policy sequence stopped [phase='+phase+'; reason='+reason+'].')
    lines=[title]
    for row in rows:
        label=row['state'].replace('_',' ')
        if row['state']=='completed': label='completed invocation; confirmed response, business success unverified'
        elif row['state']=='uncertain': label='uncertain; submission or execution outcome unresolved'
        elif row['state']=='failed' and not row['submitted']: label='failed before submission'
        elif row['state']=='cancelled' and not row['submitted']: label='cancelled before submission'
        if row['execution_certainty']=='confirmed_response' and row['state']!='completed':
            label+='; confirmed response retained'
        if row['execution_certainty']=='definitely_not_sent':
            label+='; definitely not sent'
            if row['cleanup_confirmed'] and not row['unresolved_execution']:
                label+='; cleanup confirmed'
        if row['evidence_completeness'] in ('omitted','unavailable') and row['outcome_ref'] is not None:
            label+='; result evidence '+row['evidence_completeness']
        if row['unresolved_execution']: label+='; unresolved-execution guard retained'
        if row['state']=='completed' and row['application_status']=='unknown': label+='; application outcome unknown'
        if row['mcp_status'] is not None:
            label+='; MCP tool status '+row['mcp_status']['tool_status'].replace('_',' ')
        label+='; classification '+row['operation_classification']
        lines.append('Operation '+str(row['sequence'])+': '+label+'.')
    lines.append('No automatic retry, rollback or resume was attempted.')
    report['text']='\n'.join(lines)
    return report
