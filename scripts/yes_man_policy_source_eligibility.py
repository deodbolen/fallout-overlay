"""Shared source-result eligibility; returned observations never domain success.

The planner uses the pure predicate. Request owners separately invoke the local
freshness check before reserving/validating/dispatching dependent work. Neither
path authorizes tools, extracts argument values, retries or invokes a model.
Terminal reporting has a separate predicate: it grants no dependency eligibility.
"""
import hashlib
import json

from yes_man_policy_operation_ledger import _outcome_fields, _classification_fields
from yes_man_policy_result_evidence import checked_result_evidence, _parse
from yes_man_mcp_definition_continuity import checked_runtime_verification
from yes_man_mcp_status import checked_mcp_status, classify_mcp_result


class _Ineligible(ValueError):
    pass


def _require(condition,reason):
    if not condition: raise _Ineligible(reason)


def _call(snapshot,source):
    _require(source['request_id']==snapshot['request_id'],'source_owner_invalid')
    _require(source['state']=='completed' and source['completion_state']=='success' and
             not source['outcome_unresolved'] and source['execution_certainty']=='confirmed_response' and
             source['response_kind']=='result','source_response_not_confirmed')
    ref=source['outcome_ref']
    _require(type(ref) is dict and set(ref)=={'stage_id','outcome_index'} and
             ref['stage_id']==source['stage_id'] and type(ref['outcome_index']) is int and
             ref['outcome_index']==0,'source_outcome_reference_invalid')
    stage=next(row for row in snapshot['stages'] if row['id']==ref['stage_id'])
    _require(stage['status']=='completed' and stage['role']=='tool_execution' and
             stage.get('operation_id')==source['operation_id'] and stage['costs']['mcp_calls']==1,
             'source_stage_invalid')
    calls=stage['output']['mcp_outcomes']
    _require(type(calls) is list and len(calls)==1,'source_outcome_reference_invalid')
    call=calls[0]
    fields=_outcome_fields(call,snapshot['request_id'],source['stage_id'],source['preparation_id'])
    _require(call['status']=='success' and all(source[key]==value for key,value in fields.items()),
             'source_outcome_metadata_mismatch')
    if source['invocation_id'] is not None:
        _require(call.get('invocation_id')==source['invocation_id'],'source_invocation_mismatch')
    classifications=_classification_fields(call,ref,source)
    _require(all(source.get(key)==value for key,value in classifications.items()),
             'source_classification_reference_invalid')
    return call


def _content_valid(payload,version):
    for block in payload['content']:
        if type(block) is not dict: return False
        kind=block.get('type')
        if kind=='text':
            if type(block.get('text')) is not str: return False
        elif kind in ('image','audio'):
            if kind=='audio' and version!='2025-03-26': return False
            if type(block.get('data')) is not str or type(block.get('mimeType')) is not str: return False
        elif kind=='resource':
            resource=block.get('resource')
            if type(resource) is not dict or type(resource.get('uri')) is not str: return False
            if 'mimeType' in resource and type(resource['mimeType']) is not str: return False
            if not any(type(resource.get(key)) is str for key in ('text','blob')): return False
            if any(key in resource and type(resource[key]) is not str for key in ('text','blob')): return False
        else: return False
    return True


def terminal_result_reporting(snapshot,operation):
    """Validate completed invocation evidence for presentation, not more work.

    Unknown classification is valid metadata here. Omission semantics describe
    MCP status only, including for a terminal modifying operation; domain effects
    remain unverified. No current classification/discovery lookup is needed to
    report a historically verified, already completed operation.
    """
    try:
        call=_call(snapshot,operation)
        audit=checked_runtime_verification(call['definition_verification'])
        protocol=checked_mcp_status(call['mcp_status'])
        _require(protocol['protocol_version']==audit['protocol_version'] and
                 protocol['tool_status']=='no_tool_error_reported' and
                 protocol['business_outcome']=='unverified','terminal_protocol_status_invalid')
        if protocol['is_error_field']=='omitted':
            _require(call['application_error'] is None and call['application_status']=='unknown',
                     'terminal_protocol_flag_mismatch')
        else:
            _require(protocol['is_error_field']=='false' and call['application_error'] is False and
                     call['application_status']=='no_mcp_error_reported','terminal_protocol_flag_mismatch')
        evidence=checked_result_evidence(call['model_evidence'])
        _require(operation['evidence_ref']==dict(operation['outcome_ref'],field='model_evidence') and
                 operation['evidence_state']==evidence['completeness'] and evidence['result_present'],
                 'terminal_evidence_reference_invalid')
        if evidence['completeness']=='complete':
            payload=_parse(evidence['result_json'])
            _require(_content_valid(payload,protocol['protocol_version']) and
                     classify_mcp_result(payload,protocol['protocol_version'])==protocol,
                     'terminal_protocol_result_mismatch')
        # Omitted/unavailable bounded bodies keep their explicit metadata. They
        # cannot be used for dependencies or described as an empty domain result.
        return {'reportable':True,'reason':'terminal_result_validated',
                'evidence_completeness':evidence['completeness'],'business_success_verified':False}
    except _Ineligible as error:
        reason=str(error)
        return {'reportable':False,'reason':reason if reason.startswith('terminal_') else
                'terminal_outcome_reference_invalid'}
    except Exception:
        return {'reportable':False,'reason':'terminal_outcome_or_protocol_invalid'}


def source_eligibility(snapshot,source):
    """Pure deterministic check over immutable application-retained evidence."""
    try:
        call=_call(snapshot,source)
        label=call.get('operation_classification','unknown')
        _require(label in ('read_only','modifying'),'source_classification_unknown')
        audit=checked_runtime_verification(call['definition_verification'])
        assignment=audit['classification']
        _require(assignment['classification']==label and assignment['reason']=='administrator_assignment' and
                 assignment['binding'] is not None,'source_classification_unverified')
        protocol=checked_mcp_status(call['mcp_status'])
        _require(protocol['protocol_version']==audit['protocol_version'] and
                 protocol['tool_status']=='no_tool_error_reported' and
                 protocol['business_outcome']=='unverified','source_protocol_status_invalid')
        ref=source['outcome_ref']
        _require(source['evidence_state']=='complete' and
                 source['evidence_ref']==dict(ref,field='model_evidence'),'source_evidence_incomplete')
        evidence=checked_result_evidence(call['model_evidence'])
        _require(evidence['completeness']=='complete' and evidence['result_present'] and
                 evidence['result_json'] is not None,'source_evidence_incomplete')
        payload=_parse(evidence['result_json'])
        _require(_content_valid(payload,protocol['protocol_version']) and
                 classify_mcp_result(payload,protocol['protocol_version'])==protocol,'source_protocol_result_mismatch')
        if protocol['is_error_field']=='omitted':
            _require(label=='read_only' and 'isError' not in payload and
                     call['application_error'] is None and call['application_status']=='unknown',
                     'source_explicit_error_status_required')
        else:
            _require(protocol['is_error_field']=='false' and payload.get('isError') is False and
                     call['application_error'] is False and call['application_status']=='no_mcp_error_reported',
                     'source_explicit_error_status_required')
        encoded=json.dumps({'verification':audit,'protocol':protocol,'classification':label},
                           sort_keys=True,ensure_ascii=True,allow_nan=False).encode('ascii')
        return {'eligible':True,'reason':'verified_read_result' if label=='read_only' else 'explicit_modifying_result',
                'eligibility_sha256':hashlib.sha256(encoded).hexdigest(),'business_success_verified':False}
    except _Ineligible as error:
        return {'eligible':False,'reason':str(error)}
    except Exception:
        return {'eligible':False,'reason':'source_eligibility_evidence_invalid'}


def current_source_eligibility(snapshot,source):
    """Application-only local revalidation; no network, mutation or model calls."""
    decision=source_eligibility(snapshot,source)
    if not decision['eligible']: return decision
    try:
        call=_call(snapshot,source)
        audit=checked_runtime_verification(call['definition_verification'])
        from yes_man_mcp_definitions import current_definition, connection_identity
        full=current_definition(audit['server_id'],audit['tool_name'])
        _require(full['definition_digest']==audit['definition_digest'] and
                 full['receipt']['connection_identity']==audit['connection_identity'],'source_definition_stale')
        from mcp_servers import load, validate_server
        servers=[validate_server(row) for row in load()['servers']]
        _require(len({row['id'] for row in servers})==len(servers),'source_definition_stale')
        server=next(row for row in servers if row['id']==audit['server_id'])
        _require(connection_identity(server)==audit['connection_identity'],'source_definition_stale')
        from yes_man_mcp_classification import classification_evidence
        current=classification_evidence(server,full['definition'])
        _require(current['reason']=='administrator_assignment' and
                 current['classification']==audit['classification']['classification'] and
                 current['binding']==audit['classification']['binding'],'source_classification_changed')
        return decision
    except _Ineligible as error:
        return {'eligible':False,'reason':str(error)}
    except Exception:
        return {'eligible':False,'reason':'source_definition_or_classification_unavailable'}
