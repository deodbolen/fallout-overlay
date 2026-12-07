"""Isolated single-model invocation; no routing, orchestration or tool execution."""
from copy import deepcopy
import json

from yes_man_request import RequestContext, RequestCancelled


def _json_snapshot(value):
    def check(item):
        if type(item) is dict:
            if any(type(key) is not str for key in item): raise ValueError
            for child in item.values(): check(child)
        elif type(item) is list:
            for child in item: check(child)
        elif item is not None and type(item) not in (str, bool, int, float):
            raise ValueError
    check(value)
    encoded=json.dumps(value,ensure_ascii=True,allow_nan=False)
    if len(encoded)>4*1024*1024: raise ValueError
    return json.loads(encoded)


def invoke_role_model(resolved_connection, request, context=None):
    """Make exactly one synchronous request using an explicitly resolved record.

    resolved_connection is one roles entry from resolve_selected_roles(), with
    its internally validated `connection` settings. request is
    {"messages": [...], "tool_definitions": [...]} (definitions optional).
    Tools are advertised data only; this function never dispatches them.

    Return {status: 'success', text: str, tool_calls: list, message: dict} or
    {status: 'error', text: '', tool_calls: [], error: fixed sanitized string}.
    message retains normalized protocol metadata needed for later continuation.
    RequestCancelled propagates before/after I/O, including after a failed I/O.
    No configs, credentials, raw exceptions or request bodies enter errors.

    Uses the existing Chat Completions/Responses/Ollama transport, bearer/TLS
    handling, 90-second socket timeout and 4-MiB response limit. Cancellation
    cannot interrupt blocking I/O. Run on a worker, never the GTK main thread.
    No retries, fallback, configuration loading or Policy activation occurs.
    """
    request_context=context if context is not None else RequestContext()
    if not isinstance(request_context,RequestContext):
        return {'status':'error','text':'','tool_calls':[],
                'error':'Invalid model invocation cancellation context.'}
    try:
        request_context.raise_if_cancelled()
        if type(resolved_connection) is not dict or type(resolved_connection.get('connection')) is not dict:
            raise ValueError
        if type(request) is not dict or not {'messages'}<=request.keys() or set(request)-{'messages','tool_definitions'}:
            raise ValueError
        snapshot=_json_snapshot(request)
        messages=snapshot['messages']
        definitions=snapshot.get('tool_definitions',[])
        if type(messages) is not list or not messages or type(definitions) is not list: raise ValueError
        for message in messages:
            if type(message) is not dict or message.get('role') not in ('system','user','assistant','tool'):
                raise ValueError
        names=set()
        for definition in definitions:
            if type(definition) is not dict or definition.get('type')!='function': raise ValueError
            function=definition.get('function')
            if type(function) is not dict: raise ValueError
            name=function.get('name')
            if type(name) is not str or not name.strip() or name in names: raise ValueError
            if type(function.get('description')) is not str: raise ValueError
            parameters=function.get('parameters')
            if type(parameters) is not dict or parameters.get('type')!='object': raise ValueError
            names.add(name)
        import yes_man
        supplied=resolved_connection['connection']
        if any(key not in supplied or type(supplied[key]) is not (bool if key=='verify_tls' else str)
               for key in yes_man.CONNECTION_FIELDS):
            raise ValueError
        config=yes_man._connection_settings(deepcopy(resolved_connection['connection']))
        if config['protocol']=='Ollama' and config['api_protocol']=='responses': raise ValueError
        request_context.raise_if_cancelled()
        response=yes_man._completion(config,messages,tool_definitions=definitions)
        request_context.raise_if_cancelled()
        message=_json_snapshot(response)
        if type(message) is not dict: raise ValueError
        text=message.get('content')
        calls=message.get('tool_calls',[])
        if text is not None and type(text) is not str: raise ValueError
        if type(calls) is not list: raise ValueError
        for call in calls:
            if type(call) is not dict or type(call.get('function')) is not dict: raise ValueError
            if type(call['function'].get('name')) is not str: raise ValueError
        return {'status':'success','text':text or '', 'tool_calls':deepcopy(calls),'message':message}
    except RequestCancelled:
        raise
    except Exception:
        request_context.raise_if_cancelled()
        return {'status':'error','text':'','tool_calls':[],
                'error':'Role model request failed or timed out. No retry was attempted.'}
