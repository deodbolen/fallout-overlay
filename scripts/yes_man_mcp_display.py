"""Bounded, redacted MCP approval display data; no GUI or authorization."""
import json
import re


def _display_text(value, limit=256):
    if not isinstance(value, str):
        raise ValueError
    value = ''.join(c if c.isprintable() else ' ' for c in value)
    value = re.sub(r'(?i)bearer\s+\S+', '[redacted]', value)
    return value[:limit] + ('… [truncated]' if len(value) > limit else '')


def approval_display(server_name, tool_name, arguments):
    """Bound/redact display data only; never substitute it for approved arguments."""
    budget = [256]
    def safe(value, depth=0):
        budget[0] -= 1
        if budget[0] < 0 or depth > 8:
            return '[display truncated]'
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if budget[0] <= 0:
                    result['…'] = '[display truncated]'
                    break
                label = _display_text(key)
                sensitive = re.search(r'(?i)token|password|secret|credential|authorization|cookie|api.?key|private.?key', key)
                result[label] = '[redacted]' if sensitive else safe(item, depth + 1)
            return result
        if isinstance(value, list):
            result = []
            for item in value:
                if budget[0] <= 0:
                    result.append('[display truncated]')
                    break
                result.append(safe(item, depth + 1))
            return result
        if isinstance(value, str):
            return _display_text(value, 512)
        if value is None or type(value) in (bool, int, float):
            return value
        raise ValueError
    rendered = json.dumps(safe(arguments), ensure_ascii=True, indent=2, allow_nan=False)
    if len(rendered) > 8192:
        rendered = rendered[:8192] + '\n[display truncated; original arguments unchanged]'
    return {'server_name': _display_text(server_name), 'tool_name': _display_text(tool_name),
            'arguments': rendered}


