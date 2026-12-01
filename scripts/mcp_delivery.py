"""Bounded JSON framing for MCP outcomes crossing the navigator socket."""
import json

# Match format_mcp_tool_result()'s UTF-8 content limit. JSON escaping on the
# socket can expand a byte (e.g. DEL) to six bytes, with further envelope and
# correlation overhead. Eight MiB covers that expansion without unbounded I/O.
MCP_CONTENT_LIMIT = 1024 * 1024
MCP_FRAME_LIMIT = 8 * 1024 * 1024
DELIVERY_ERROR = 'MCP result exceeds the navigator bridge limit or could not be returned.'


def _invalid_constant(_):
    raise ValueError('Non-finite JSON number.')


def encode_poll_response(response):
    """Encode a complete poll envelope; limit JSON bytes excluding its newline."""
    try:
        if not isinstance(response, dict):
            raise ValueError
        chunks = []
        size = 0
        encoder = json.JSONEncoder(ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        for chunk in encoder.iterencode(response):
            encoded = chunk.encode('utf-8')
            size += len(encoded)
            if size > MCP_FRAME_LIMIT:
                raise ValueError
            chunks.append(encoded)
        return b''.join(chunks) + b'\n'
    except Exception:
        raise ValueError('Invalid or oversized MCP polling response.') from None


def checked_outcome(outcome):
    """Keep valid outcomes unchanged, or return the existing sanitized failure.

    Validate both formatted content and the exact poll-frame serialization used
    by the host. Never truncate a result or change invocation correlation.
    """
    try:
        if not isinstance(outcome, dict) or type(outcome.get('ok')) is not bool:
            raise ValueError
        if outcome['ok']:
            if set(outcome) != {'ok', 'tool_message'}:
                raise ValueError
            message = outcome['tool_message']
            if not isinstance(message, dict) or message.get('role') != 'tool':
                raise ValueError
            keys = set(message)
            if keys not in ({'role', 'content', 'tool_call_id'}, {'role', 'content', 'tool_name'}):
                raise ValueError
            identity = message.get('tool_call_id', message.get('tool_name'))
            if not isinstance(identity, str) or not identity.strip() or len(identity) > 1024:
                raise ValueError
            content = message.get('content')
            if not isinstance(content, str) or len(content.encode('utf-8')) > MCP_CONTENT_LIMIT:
                raise ValueError
            parsed = json.loads(content, parse_constant=_invalid_constant)
            if not isinstance(parsed, dict):
                raise ValueError
            json.dumps(parsed, allow_nan=False)
        elif set(outcome) != {'ok', 'error'} or not isinstance(outcome['error'], str):
            raise ValueError
        encode_poll_response({'done': True, 'outcome': outcome})
        return outcome
    except Exception:
        return {'ok': False, 'error': DELIVERY_ERROR}


def read_response(stream, limit):
    """Read a bounded complete JSON line, rejecting overflow and partial frames."""
    line = stream.readline(limit + 2)
    if not line:
        raise OSError('Embedded terminal host disconnected.')
    if len(line) > limit + 1:
        raise ValueError('Embedded terminal host response exceeds the byte limit.')
    if not line.endswith(b'\n'):
        raise ValueError('Embedded terminal host response is incomplete or oversized.')
    response = json.loads(line)
    if not isinstance(response, dict):
        raise ValueError('Invalid embedded terminal host response.')
    return response
