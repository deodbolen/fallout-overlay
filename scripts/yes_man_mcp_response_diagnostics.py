"""Opt-in, content-free MCP classification trace to stderr; never authority.

YES_MAN_MCP_RESPONSE_DIAGNOSTICS=1 enables fixed-shape JSON events. No result
contents, arguments, names, endpoints, headers or credentials are emitted.
"""
import json
import os
import sys
import threading
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from uuid import uuid4
from weakref import WeakKeyDictionary

_scope=ContextVar('mcp_continuity_diagnostic_scope',default={})
_lock=threading.RLock()
_requests=WeakKeyDictionary()
_guards=WeakKeyDictionary()
_PHASES={'policy_preflight','receipt_lookup','runtime_publish','runtime_claim','runtime_connect','runtime_initialize',
         'runtime_scan','runtime_consume','coordinator_outcome','policy_outcome','guard_latch',
         'guard_blocked','guard_settlement','ledger_unresolved','navigator_receipt_sync'}
_REASONS={'entered','complete','receipt_shape','cache_not_complete','receipt_generation',
          'saved_configuration','tool_lookup','saved_configuration_after_copy','claim_binding',
          'claim_refresh','transport_construction','transport_start','initialization',
          'scan_binding','scan_request','scan_envelope','scan_definition','scan_duplicate_or_count',
          'scan_size','scan_cursor','scan_page_limit','scan_tool_missing','scan_digest',
          'scan_snapshot','scan_publish','verification_deadline','cancellation',
          'consume_spent','consume_binding_or_deadline','consume_receipt','consume_digest',
          'consume_classification','preflight_selection','preflight_receipt','preflight_schema',
          'outcome_received','settled_error','settled_cancelled','settled_uncertain',
          'settled_unconfirmed','worker_cleanup_pending','existing_guard','ledger_append',
          'snapshot_invalid','summary_mismatch','publication_generation','cache_memory_limit',
          'sync_verification','sync_source_mismatch','sync_connection_mismatch',
          'sync_current_receipt','sync_definition_mismatch','sync_catalog_mismatch'}


def _enabled(): return os.environ.get('YES_MAN_MCP_RESPONSE_DIAGNOSTICS')=='1'


def _correlation(context=None,**ids):
    fields=dict(_scope.get())
    if context is not None:
        with _lock:
            token=_requests.get(context)
            if token is None: token=uuid4().hex; _requests[context]=token
        fields['request_trace']=token
    for key in ('policy_request_id','stage_id','preparation_id','invocation_id','operation_id','guard_trace'):
        value=ids.get(key)
        pattern=r'op_[0-9a-f]{32}' if key=='operation_id' else r'[0-9a-f]{32}'
        if type(value) is str and re.fullmatch(pattern,value): fields[key]=value
    return fields


@contextmanager
def continuity_scope(context=None,**ids):
    token=None
    try:
        if _enabled(): token=_scope.set(_correlation(context,**ids))
    except Exception: pass
    try: yield
    finally:
        if token is not None:
            try: _scope.reset(token)
            except Exception: pass


def trace_runtime(function):
    @wraps(function)
    def wrapped(*args,**kwargs):
        if not _enabled(): return function(*args,**kwargs)
        context=kwargs.get('context',args[3] if len(args)>3 else None)
        with continuity_scope(context,invocation_id=kwargs.get('invocation_id')):
            return function(*args,**kwargs)
    return wrapped


def continuity_event(subphase,result,reason,*,context=None,outcome=None,**fields):
    """Only fixed categories, Boolean observations and application IDs escape."""
    try:
        if not _enabled() or subphase not in _PHASES or reason not in _REASONS: return
        if result not in ('entered','passed','rejected','observed','latched','retained','blocked'): return
        data=_correlation(context,**fields)
        if context is not None: data['cancellation_requested']=context.is_cancelled() is True
        if type(outcome) is dict:
            data.update(_correlation(context,invocation_id=outcome.get('invocation_id')))
            for key,allowed in (('status',('success','error','denied','cancelled')),
                                ('execution_certainty',('definitely_not_sent','confirmed_response','uncertain_send')),
                                ('cleanup_state',('not_started','pending','complete'))):
                value=outcome.get(key)
                data[key]=value if type(value) is str and value in allowed else None
            if type(outcome.get('cleanup_confirmed')) is bool:
                data['cleanup_confirmed']=outcome['cleanup_confirmed']
        for key in ('receipt_present','cache_available','generation_match','capture_match','connection_match',
                    'server_match','tool_present','schema_match','description_match','digest_match',
                    'already_latched','cleanup_pending','outcome_unresolved','deadline_valid',
                    'transport_match','verification_available','protocol_supported','owner_spent'):
            if type(fields.get(key)) is bool: data[key]=fields[key]
        state=fields.get('cache_state')
        if state in ('missing','pending','complete','unavailable','invalid'): data['cache_state']=state
        state=fields.get('ledger_state')
        if state in ('submitted','completed','denied','failed','cancelled','uncertain'): data['ledger_state']=state
        data['invocation_available']='invocation_id' in data
        _emit('mcp_continuity',subphase=subphase,result=result,reason=reason,**data)
    except Exception: pass


def receipt_state(receipt,entry,tool_name):
    try:
        if not _enabled(): return
        valid=type(receipt) is dict
        available=type(entry) is dict
        snapshot=entry.get('snapshot') if available else None
        complete=type(snapshot) is dict
        definitions=snapshot.get('definitions',[]) if complete else []
        continuity_event('receipt_lookup','observed','receipt_generation',
            receipt_present=valid,cache_available=available,
            cache_state=entry.get('status','invalid') if available else 'missing',
            generation_match=valid and available and receipt.get('refresh_id')==entry.get('refresh_id'),
            capture_match=valid and complete and receipt.get('capture_id')==snapshot.get('capture_id'),
            connection_match=valid and available and receipt.get('connection_identity')==entry.get('connection_identity'),
            server_match=valid and complete and receipt.get('server_id')==snapshot.get('server_id'),
            tool_present=any(row.get('definition',{}).get('name')==tool_name for row in definitions))
    except Exception: pass


def guard_event(nav,context,reason,outcome,already_latched):
    try:
        if not _enabled() or reason not in _REASONS: return
        with _lock:
            guard=_guards.get(nav)
            if guard is None:
                guard={'guard_trace':uuid4().hex,'owner':{}}
                _guards[nav]=guard
            if not already_latched:
                guard['owner']=_correlation(context,invocation_id=outcome.get('invocation_id') if type(outcome) is dict else None)
            data=dict(guard['owner'])
            guard_id=guard['guard_trace']
        continuity_event('guard_blocked' if reason=='existing_guard' else 'guard_latch',
            'blocked' if reason=='existing_guard' else 'retained' if already_latched else 'latched',
            reason,context=context,outcome=outcome,already_latched=already_latched,
            cleanup_pending=True,guard_trace=guard_id)
        # The original latch owner stays separate from the currently blocked request.
        _emit('mcp_guard_owner',guard_trace=guard_id,reason=reason,owner=data,
              owner_known=bool(data),current=_correlation(context))
    except Exception: pass


def _type(value):
    return {bool:'boolean',str:'string',int:'integer',float:'number',
            dict:'object',list:'array',type(None):'null'}.get(type(value),'unsupported')


def _field(value,key):
    present=type(value) is dict and key in value
    item=value[key] if present else None
    return {'present':present,'type':_type(item) if present else 'absent',
            'value':item if type(item) is bool else None}


def _emit(event,**fields):
    try:
        if os.environ.get('YES_MAN_MCP_RESPONSE_DIAGNOSTICS')!='1': return
        metadata=dict(_scope.get()); metadata.update(fields)
        print(json.dumps(dict(event=event,pid=os.getpid(),timestamp=datetime.now(timezone.utc).isoformat(),
                              thread=threading.get_ident(),**metadata),
                         ensure_ascii=True),file=sys.stderr,flush=True)
    except Exception: pass


def transport_response(method,response):
    """Inspect ID-matched decoded JSON-RPC before result extraction."""
    try:
        if os.environ.get('YES_MAN_MCP_RESPONSE_DIAGNOSTICS')!='1': return
        if method=='tools/call':
            result=response.get('result')
            _emit('mcp_raw_response',rpc_id=response.get('id') if type(response.get('id')) is int else None,
                  response_kind='error' if 'error' in response else 'result',
                  result_type=_type(result),isError=_field(result,'isError'))
        elif method=='tools/list':
            result=response.get('result')
            tools=result.get('tools') if type(result) is dict else None
            if type(tools) is not list: return
            for index,tool in enumerate(tools[:256]):
                annotations=tool.get('annotations') if type(tool) is dict else None
                known=('readOnlyHint','destructiveHint','idempotentHint','openWorldHint')
                _emit('mcp_raw_tool_annotations',tool_index=index,
                      annotations_present=type(tool) is dict and 'annotations' in tool,
                      annotations_type=_type(annotations),
                      hints={key:_field(annotations,key) for key in known},
                      title_present=type(annotations) is dict and 'title' in annotations,
                      other_field_count=(sum(key not in (*known,'title') for key in annotations)
                                         if type(annotations) is dict else 0))
    except Exception: pass


def result_boundary(boundary,result,outcome=None):
    try:
        if boundary not in ('runtime_result','policy_coordinator_input','policy_normalized','terminal_delivery'): return
        fields={'isError':_field(result,'isError'),'result_type':_type(result)}
        if type(outcome) is dict:
            for key,allowed in (
                ('status',('success','error','denied','cancelled')),
                ('execution_certainty',('definitely_not_sent','confirmed_response','uncertain_send')),
                ('cleanup_state',('not_started','pending','complete')),
                ('response_kind',('result','jsonrpc_error')),
                ('application_status',('unknown','reported_error','no_mcp_error_reported'))):
                value=outcome.get(key)
                fields[key]=value if type(value) is str and value in allowed else None
            fields['application_error']=_field(outcome,'application_error')
            if type(outcome.get('cleanup_confirmed')) is bool:
                fields['cleanup_confirmed']=outcome['cleanup_confirmed']
            if 'mcp_status' in outcome:
                from yes_man_mcp_status import checked_mcp_status
                fields['mcp_status']=checked_mcp_status(outcome['mcp_status'])
        _emit('mcp_'+boundary,**fields)
    except Exception: pass
