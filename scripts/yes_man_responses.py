"""Stateless Responses API serialization; no tool execution or authorization."""
from copy import deepcopy
import json


def _arguments(value):
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise ValueError('Duplicate function argument key.')
            result[key] = item
        return result
    from yes_man_mcp_authorization import _arguments_snapshot
    parsed = json.loads(value, object_pairs_hook=pairs) if isinstance(value, str) else value
    return _arguments_snapshot(parsed).decode('ascii')


def _calls(calls):
    result = []
    seen = set()
    if not isinstance(calls, list):
        raise ValueError
    for call in calls:
        if not isinstance(call, dict) or call.get('type', 'function') != 'function':
            raise ValueError
        function = call.get('function')
        if not isinstance(function, dict):
            raise ValueError
        name = function.get('name')
        call_id = call.get('id')
        if (not isinstance(name, str) or not name.strip() or
                not isinstance(call_id, str) or not call_id.strip() or call_id in seen):
            raise ValueError
        seen.add(call_id)
        result.append({'type': 'function_call', 'call_id': call_id,
                       'name': name, 'arguments': _arguments(function.get('arguments'))})
    return result


def validate_history_output(output, calls):
    """Validate native replay items against the normalized, correlated calls."""
    if not isinstance(output, list):
        raise ValueError
    actual = []
    for item in output:
        if not isinstance(item, dict):
            raise ValueError
        kind = item.get('type')
        if kind == 'function_call':
            if item.get('status', 'completed') not in (None, 'completed'):
                raise ValueError
            actual.append({'type': 'function_call', 'call_id': item.get('call_id'),
                           'name': item.get('name'), 'arguments': _arguments(item.get('arguments'))})
        elif kind == 'message':
            if item.get('role') != 'assistant' or not isinstance(item.get('content'), list):
                raise ValueError
            for block in item['content']:
                if not isinstance(block, dict):
                    raise ValueError
                field = {'output_text': 'text', 'refusal': 'refusal'}.get(block.get('type'))
                if field is None or not isinstance(block.get(field), str):
                    raise ValueError
        elif kind == 'reasoning':
            if not isinstance(item.get('summary', []), list):
                raise ValueError
            if item.get('encrypted_content') is not None and not isinstance(item['encrypted_content'], str):
                raise ValueError
        else:
            raise ValueError
    if actual != _calls(calls):
        raise ValueError
    json.dumps(output, allow_nan=False)


def request_payload(config, messages, definitions, *, structured_output=None,json_schema=None,
                    routing_completion_token_ceiling=None):
    """Translate independently owned internal chat history to Responses input."""
    try:
        if structured_output is not None and (
                type(structured_output) is not str or structured_output not in ('json_object','json_schema')):
            raise ValueError
        if structured_output=='json_schema':
            if type(json_schema) is not dict or type(routing_completion_token_ceiling) is not int or routing_completion_token_ceiling<1:
                raise ValueError
            json.dumps(json_schema,ensure_ascii=True,separators=(',',':'),allow_nan=False)
        elif json_schema is not None or routing_completion_token_ceiling is not None:
            raise ValueError
        if not isinstance(messages, list) or not isinstance(definitions, list):
            raise ValueError
        inputs = []
        pending = set()
        seen = set()
        for message in deepcopy(messages):
            if not isinstance(message, dict):
                raise ValueError
            role = message.get('role')
            if role == 'tool':
                call_id = message.get('tool_call_id')
                if not isinstance(call_id, str) or call_id not in pending or not isinstance(message.get('content'), str):
                    raise ValueError
                pending.remove(call_id)
                inputs.append({'type': 'function_call_output', 'call_id': call_id, 'output': message['content']})
                continue
            if pending or role not in ('system', 'developer', 'user', 'assistant'):
                raise ValueError
            content = message.get('content')
            if content is not None and not isinstance(content, str):
                raise ValueError
            calls = _calls(message.get('tool_calls') or [])
            if calls and role != 'assistant':
                raise ValueError
            for call in calls:
                if call['call_id'] in seen:
                    raise ValueError
                seen.add(call['call_id'])
                pending.add(call['call_id'])
            if '_responses_output' in message:
                if role != 'assistant':
                    raise ValueError
                validate_history_output(message['_responses_output'], message.get('tool_calls') or [])
                inputs.extend(deepcopy(message['_responses_output']))
            else:
                if content:
                    inputs.append({'role': role, 'content': content})
                inputs.extend(calls)
        if pending:
            raise ValueError
        tools = []
        for definition in definitions:
            if not isinstance(definition, dict) or definition.get('type') != 'function':
                raise ValueError
            function = definition.get('function')
            if (not isinstance(function, dict) or not isinstance(function.get('name'), str) or
                    not function['name'].strip() or not isinstance(function.get('description'), str) or
                    not isinstance(function.get('parameters'), dict) or function['parameters'].get('type') != 'object'):
                raise ValueError
            tools.append({'type': 'function', 'name': function['name'],
                          'description': function['description'],
                          'parameters': deepcopy(function['parameters']), 'strict': False})
        if len({tool['name'] for tool in tools}) != len(tools):
            raise ValueError
        payload = {'model': config['model'], 'input': inputs, 'stream': False,
                   'store': False, 'include': ['reasoning.encrypted_content']}
        if tools:
            payload['tools'] = tools
        if structured_output=='json_object':
            payload['text']={'format':{'type':'json_object'}}
        elif structured_output=='json_schema':
            payload['text']={'format':{'type':'json_schema','name':'routing_proposal',
                                       'strict':True,'schema':deepcopy(json_schema)}}
            payload['max_output_tokens']=routing_completion_token_ceiling
        json.dumps(payload, allow_nan=False)
        return payload
    except Exception:
        raise ValueError('Invalid conversation or tool definitions for Responses API.') from None


def response_message(data):
    """Normalize Responses output to the assistant format used by Yes Man."""
    try:
        if not isinstance(data, dict) or data.get('status', 'completed') != 'completed' or data.get('error'):
            raise ValueError
        output = data.get('output')
        if not isinstance(output, list):
            raise ValueError
        text = []
        calls = []
        for item in output:
            if not isinstance(item, dict):
                raise ValueError
            if item.get('type') == 'function_call':
                calls.append({'type': 'function', 'id': item.get('call_id'), 'function': {
                    'name': item.get('name'), 'arguments': _arguments(item.get('arguments'))}})
            elif item.get('type') == 'message':
                for block in item.get('content', []):
                    if isinstance(block, dict):
                        field = {'output_text': 'text', 'refusal': 'refusal'}.get(block.get('type'))
                        if field is not None and isinstance(block.get(field), str):
                            text.append(block[field])
        validate_history_output(output, calls)
        if not text and not calls:
            raise ValueError
        message = {'role': 'assistant', 'content': '\n'.join(text), '_responses_output': deepcopy(output)}
        if calls:
            message['tool_calls'] = calls
        return message
    except Exception:
        raise ValueError('Invalid or incomplete Responses API reply.') from None
