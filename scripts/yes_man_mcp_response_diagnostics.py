"""Opt-in, content-free MCP classification trace to stderr; never authority.

YES_MAN_MCP_RESPONSE_DIAGNOSTICS=1 enables fixed-shape JSON events. No result
contents, arguments, names, endpoints, headers or credentials are emitted.
"""
import json
import os
import sys
import threading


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
        print(json.dumps(dict(event=event,thread=threading.get_ident(),**fields),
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
                ('response_kind',('result','jsonrpc_error')),
                ('application_status',('unknown','reported_error','no_mcp_error_reported'))):
                value=outcome.get(key)
                fields[key]=value if type(value) is str and value in allowed else None
            fields['application_error']=_field(outcome,'application_error')
            if 'mcp_status' in outcome:
                from yes_man_mcp_status import checked_mcp_status
                fields['mcp_status']=checked_mcp_status(outcome['mcp_status'])
        _emit('mcp_'+boundary,**fields)
    except Exception: pass
