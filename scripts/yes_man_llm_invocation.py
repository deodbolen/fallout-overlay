"""Isolated single-model invocation; no routing, orchestration or tool execution."""
from copy import deepcopy
import json

from yes_man_request import RequestContext, RequestCancelled
from yes_man_tools import NamedToolChoiceError, ModelToolResponseError, StructuredOutputError

ROUTING_COMPLETION_TOKEN_CEILING=512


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
    {"messages": [...], "tool_definitions": [...], "tool_choice": exact_name,
    "structured_output": "json_object"} (all but messages optional). Named
    choice must match one advertised tool. JSON Schema mode is limited to the
    Policy Routing role and requires an application-owned schema and trusted
    connection capability; model output cannot configure either.
    Tools are advertised data only; this function never dispatches them.

    Return {status: 'success', text: str, tool_calls: list, message: dict} or
    {status: 'error', text: '', tool_calls: [], error: fixed sanitized string,
    reason: fixed application category}. Absent/null tool_calls normalize to
    zero calls, matching the existing response recognizer; prose is never parsed
    into tool calls. Explicit malformed call structures remain errors.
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
    reason='invalid_model_request'
    try:
        request_context.raise_if_cancelled()
        if type(resolved_connection) is not dict or type(resolved_connection.get('connection')) is not dict:
            raise ValueError
        if type(request) is not dict or not {'messages'}<=request.keys() or set(request)-{
                'messages','tool_definitions','tool_choice','structured_output','json_schema'}:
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
        choice_options={}
        if 'tool_choice' in snapshot:
            choice=snapshot['tool_choice']
            if type(choice) is not str or choice not in names:
                raise NamedToolChoiceError('named_tool_choice_invalid')
            choice_options['tool_choice']=choice
        if 'structured_output' in snapshot:
            structured_output=snapshot['structured_output']
            if type(structured_output) is not str or structured_output not in ('json_object','json_schema'):
                raise ValueError
            if structured_output=='json_schema':
                if resolved_connection.get('role')!='routing' or type(snapshot.get('json_schema')) is not dict:
                    raise StructuredOutputError('structured_output_invalid')
                encoded=json.dumps(snapshot,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('utf-8')
                if len(encoded)>64*1024:
                    raise StructuredOutputError('structured_output_request_too_large')
                choice_options['json_schema']=snapshot['json_schema']
                choice_options['routing_completion_token_ceiling']=ROUTING_COMPLETION_TOKEN_CEILING
            elif 'json_schema' in snapshot:
                raise ValueError
            choice_options['structured_output']=structured_output
        elif 'json_schema' in snapshot:
            raise ValueError
        import yes_man
        supplied=resolved_connection['connection']
        expected_types={'verify_tls':(bool,), 'structured_output':(type(None),str)}
        if any(key not in supplied or type(supplied[key]) not in expected_types.get(key,(str,))
               for key in yes_man.CONNECTION_FIELDS):
            raise ValueError
        config=yes_man._connection_settings(deepcopy(resolved_connection['connection']))
        if config['protocol']=='Ollama' and config['api_protocol']=='responses': raise ValueError
        if config['protocol']=='Ollama' and choice_options.get('structured_output') is not None:
            raise StructuredOutputError('structured_output_unsupported')
        if (choice_options.get('structured_output')=='json_schema' and
                config.get('structured_output')!='json_schema'):
            raise StructuredOutputError('structured_output_unsupported')
        request_context.raise_if_cancelled()
        reason='model_request_failed'
        response=yes_man._completion(config,messages,tool_definitions=definitions,**choice_options)
        request_context.raise_if_cancelled()
        reason='invalid_model_response'
        message=_json_snapshot(response)
        if type(message) is not dict: raise ValueError
        text=message.get('content')
        if text is not None and type(text) is not str: raise ValueError
        calls=message.get('tool_calls')
        if calls is None: calls=[]
        reason='malformed_native_tool_call_envelope'
        if type(calls) is not list: raise ValueError
        for call in calls:
            if (type(call) is not dict or call.get('type','function')!='function' or
                    type(call.get('function')) is not dict): raise ValueError
            function=call['function']
            if type(function.get('name')) is not str or not function['name'].strip(): raise ValueError
            if type(function.get('arguments')) not in (str,dict): raise ValueError
            if 'id' in call and (type(call['id']) is not str or not call['id'].strip()): raise ValueError
        return {'status':'success','text':text or '', 'tool_calls':deepcopy(calls),'message':message}
    except RequestCancelled:
        raise
    except StructuredOutputError as error:
        request_context.raise_if_cancelled()
        message=('Structured JSON output is unsupported for this connection. No retry was attempted.'
                 if error.reason=='structured_output_unsupported' else
                 'Structured JSON output is invalid, too large, or rejected. No retry was attempted.')
        return {'status':'error','text':'','tool_calls':[],'reason':error.reason,
                'error':message}
    except ModelToolResponseError as error:
        request_context.raise_if_cancelled()
        message=('Provider response was incomplete. No retry was attempted.'
                 if error.reason=='provider_response_incomplete' else
                 'Provider native function-call response was rejected or invalid. No MCP tool was executed.')
        return {'status':'error','text':'','tool_calls':[],'reason':error.reason,
                'error':message}
    except NamedToolChoiceError as error:
        request_context.raise_if_cancelled()
        return {'status':'error','text':'','tool_calls':[],'reason':error.reason,
                'error':'Named structured tool-choice request is invalid, unsupported, or rejected. No MCP tool was executed.'}
    except Exception:
        request_context.raise_if_cancelled()
        return {'status':'error','text':'','tool_calls':[],
                'reason':reason,
                'error':'Role model request failed or timed out. No retry was attempted.'}
