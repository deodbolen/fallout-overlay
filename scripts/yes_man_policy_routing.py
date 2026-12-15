"""Pure, bounded validation for untrusted Policy Routing proposals."""
import json
import math
import re

from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
from yes_man_policy_operation_ledger import (MAX_DEPENDENCIES, MAX_POINTER_CHARS,
    MAX_POINTER_SEGMENTS, _pointer)
from yes_man_policy_tool_registry import checked_policy_capability_projection

MAX_PROPOSAL_BYTES=16*1024
MAX_OPERATIONS=2
MAX_TASK_CHARS=1024
MAX_CLARIFICATION_CHARS=1024
MAX_MISSING_ITEMS=8
MAX_MISSING_ITEM_CHARS=256

_AUTHORITY_CLAIM=re.compile(
    r'\b(?:authorization\s+(?:was\s+)?granted|permission\s+(?:was\s+)?granted|'
    r'user\s+(?:has\s+)?approved|already\s+approved|execution\s+approved|'
    r'authorized\s+to\s+(?:execute|run|perform))\b',re.I)
_JSON_ARGUMENT_TEXT=re.compile(r'^\s*[\[{]')


def _invalid_constant(_value):
    raise ValueError


def _bounded_int(value):
    if len(value)>128: raise ValueError
    return int(value)


def _bounded_float(value):
    number=float(value)
    if not math.isfinite(number): raise ValueError
    return number


def _unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result: raise ValueError
        result[key]=value
    return result


def _text(value,limit):
    if (type(value) is not str or not value or len(value)>limit or
            any(not character.isprintable() for character in value) or _AUTHORITY_CLAIM.search(value)):
        raise ValueError
    return value


def _pointer_tokens(value):
    _pointer(value)
    if value=='': return []
    return [part.replace('~1','/').replace('~0','~') for part in value[1:].split('/')]


def _checked_catalog(snapshot):
    catalog=checked_policy_capability_projection(snapshot)
    if catalog['status']=='unavailable': raise ValueError
    names=[]
    for tool in catalog['tools']:
        name=tool['canonical_name']
        if re.fullmatch(MCP_TOOL_ALIAS_PATTERN,name) is None or name in names:
            raise ValueError
        names.append(name)
    return catalog,set(names)


def _operation(row,index,allowed_names):
    if type(row) is not dict or set(row)!={'canonical_name','task','dependencies'}:
        raise ValueError
    canonical=row['canonical_name']
    if (type(canonical) is not str or re.fullmatch(MCP_TOOL_ALIAS_PATTERN,canonical) is None or
            canonical not in allowed_names):
        raise ValueError
    task=_text(row['task'],MAX_TASK_CHARS)
    if _JSON_ARGUMENT_TEXT.match(task): raise ValueError
    dependencies=row['dependencies']
    if (type(dependencies) is not list or len(dependencies)>MAX_DEPENDENCIES or
            (index==0 and dependencies) or (index==1 and not dependencies)):
        raise ValueError
    normalized=[]
    source_refs=set()
    argument_paths=[]
    for dependency in dependencies:
        required={'source_operation','result_json_pointer','argument_pointer'}
        if (type(dependency) is not dict or not required<=set(dependency) or
                set(dependency)-required-{'embedded_json_pointer'}):
            raise ValueError
        source=dependency['source_operation']
        if type(source) is not int or source<0 or source>=index:
            raise ValueError
        result_pointer=dependency['result_json_pointer']
        argument_pointer=dependency['argument_pointer']
        _pointer(result_pointer)
        argument_path=_pointer_tokens(argument_pointer)
        has_embedded_pointer='embedded_json_pointer' in dependency
        embedded_pointer=dependency.get('embedded_json_pointer')
        if has_embedded_pointer: _pointer(embedded_pointer)
        if has_embedded_pointer and (
                len(result_pointer)+len(embedded_pointer)>MAX_POINTER_CHARS or
                result_pointer.count('/')+embedded_pointer.count('/')>MAX_POINTER_SEGMENTS):
            raise ValueError
        reference=(source,result_pointer,embedded_pointer)
        if reference in source_refs: raise ValueError
        source_refs.add(reference)
        if any(argument_path[:len(previous)]==previous or previous[:len(argument_path)]==argument_path
               for previous in argument_paths):
            raise ValueError
        argument_paths.append(argument_path)
        item={'source_operation':source,'result_json_pointer':result_pointer,
              'argument_pointer':argument_pointer}
        if has_embedded_pointer: item['embedded_json_pointer']=embedded_pointer
        normalized.append(item)
    return {'canonical_name':canonical,'task':task,'dependencies':normalized}


def parse_routing_proposal(text,capability_snapshot=None):
    """Parse one strict proposal against a trusted capability projection.

    Results are application-owned normalized data only. No request or operation
    identity is accepted or generated. Action proposals contain one operation,
    or two where the second depends on the first. Arguments, authorization,
    approval and dispatch data are deliberately outside this contract.
    """
    try:
        if type(text) is not str or len(text.encode('utf-8'))>MAX_PROPOSAL_BYTES:
            raise ValueError
        proposal=json.loads(text,object_pairs_hook=_unique_object,
                            parse_constant=_invalid_constant,parse_int=_bounded_int,
                            parse_float=_bounded_float)
        if type(proposal) is not dict or type(proposal.get('outcome')) is not str:
            raise ValueError
        outcome=proposal['outcome']
        if outcome=='conversation':
            if set(proposal)!={'outcome'}: raise ValueError
            return {'outcome':'conversation'}
        if outcome=='clarification':
            if set(proposal) not in ({'outcome','question'},
                                     {'outcome','question','missing_information'}):
                raise ValueError
            question=_text(proposal['question'],MAX_CLARIFICATION_CHARS)
            missing=proposal.get('missing_information',[])
            if (type(missing) is not list or len(missing)>MAX_MISSING_ITEMS or
                    any(type(item) is not str for item in missing)):
                raise ValueError
            return {'outcome':'clarification','question':question,
                    'missing_information':[_text(item,MAX_MISSING_ITEM_CHARS) for item in missing]}
        if outcome=='action_proposal':
            if set(proposal)!={'outcome','operations'} or type(proposal['operations']) is not list:
                raise ValueError
            if not 1<=len(proposal['operations'])<=MAX_OPERATIONS: raise ValueError
            _,allowed_names=_checked_catalog(capability_snapshot)
            operations=[_operation(row,index,allowed_names)
                        for index,row in enumerate(proposal['operations'])]
            return {'outcome':'action_proposal','operations':operations}
        raise ValueError
    except Exception:
        raise ValueError('Routing proposal is invalid, unavailable, or out of bounds.') from None
