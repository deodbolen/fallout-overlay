"""Protocol tool status, separate from raw flags and verified domain effects.

Only the two versions currently enforced by the transports have default-false
semantics here. Nothing in this module authorizes execution or continuation.
"""
from copy import deepcopy

SUPPORTED_VERSIONS=('2024-11-05','2025-03-26')


def classify_mcp_result(result,protocol_version,*,remote_error=False,result_available=True):
    version=protocol_version if protocol_version in SUPPORTED_VERSIONS else None
    field='unavailable'
    status='unavailable'
    if remote_error:
        status='protocol_error'
    elif result_available:
        if type(result) is dict:
            if 'isError' not in result: field='omitted'
            elif type(result['isError']) is not bool: field='malformed'
            else: field='true' if result['isError'] else 'false'
        valid=(type(result) is dict and type(result.get('content')) is list and
               all(type(item) is dict and type(item.get('type')) is str for item in result['content']))
        if not valid or field=='malformed': status='malformed_result'
        elif version is not None:
            status='tool_error_reported' if field=='true' else 'no_tool_error_reported'
    return {'protocol_version':version,'is_error_field':field,'tool_status':status,
            'business_outcome':'unverified'}


def checked_mcp_status(value):
    """Validate bounded application metadata, never raw server fields."""
    keys={'protocol_version','is_error_field','tool_status','business_outcome'}
    if type(value) is not dict or set(value)!=keys: raise ValueError('Invalid MCP status metadata.')
    version=value['protocol_version']; field=value['is_error_field']; status=value['tool_status']
    if (version is not None and (type(version) is not str or version not in SUPPORTED_VERSIONS) or
            type(field) is not str or field not in ('unavailable','omitted','false','true','malformed') or
            type(status) is not str or status not in ('unavailable','protocol_error','malformed_result',
                                                    'no_tool_error_reported','tool_error_reported') or
            value['business_outcome']!='unverified'):
        raise ValueError('Invalid MCP status metadata.')
    if (status=='no_tool_error_reported' and (version is None or field not in ('omitted','false')) or
            status=='tool_error_reported' and (version is None or field!='true') or
            status=='protocol_error' and field!='unavailable' or
            field=='malformed' and status!='malformed_result'):
        raise ValueError('Inconsistent MCP status metadata.')
    return deepcopy(value)
