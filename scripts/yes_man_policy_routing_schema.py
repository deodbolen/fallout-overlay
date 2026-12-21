"""Application-owned, bounded JSON Schema for Policy Routing proposals.

This projects no authority: every generated proposal must still pass
parse_routing_proposal() against the same trusted capability snapshot.
"""
import json
import re

from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
from yes_man_policy_operation_ledger import MAX_DEPENDENCIES, MAX_POINTER_CHARS
from yes_man_policy_routing import (MAX_CLARIFICATION_CHARS, MAX_MISSING_ITEMS,
    MAX_MISSING_ITEM_CHARS, MAX_OPERATIONS, MAX_TASK_CHARS)
from yes_man_policy_tool_registry import checked_policy_capability_projection

MAX_ROUTING_SCHEMA_BYTES=128*1024


def _object(properties, required):
    return {'type':'object','properties':properties,'required':required,
            'additionalProperties':False}


def _canonical_name(names):
    return {'type':'string','enum':list(names)}


def _operation(names, dependencies):
    return _object({
        'canonical_name':_canonical_name(names),
        'task':{'type':'string','minLength':1,'maxLength':MAX_TASK_CHARS},
        'dependencies':dependencies,
    },['canonical_name','task','dependencies'])


def _dependency_schema():
    source={'type':'integer','const':0}
    pointer={'type':'string','maxLength':MAX_POINTER_CHARS}
    common={'source_operation':source,'result_json_pointer':pointer,
            'argument_pointer':pointer}
    without_embedded=_object(common,['source_operation','result_json_pointer','argument_pointer'])
    with_embedded=_object({**common,'embedded_json_pointer':pointer},
                          ['source_operation','result_json_pointer','argument_pointer',
                           'embedded_json_pointer'])
    return {'oneOf':[without_embedded,with_embedded]}


def build_routing_schema(capability_projection):
    """Return an owned deterministic JSON Schema for the strict Routing contract.

    ``capability_projection`` is the already captured model-safe projection.
    Complete and incomplete catalogs permit only exact identities present in
    that projection. Unavailable or empty catalogs have no action branch.
    The returned schema is an output-shape constraint, never an execution grant.
    """
    try:
        catalog=checked_policy_capability_projection(capability_projection)
        names=[]
        for tool in catalog['tools']:
            name=tool['canonical_name']
            if (type(name) is not str or re.fullmatch(MCP_TOOL_ALIAS_PATTERN,name) is None or
                    name in names):
                raise ValueError
            names.append(name)

        conversation=_object({'outcome':{'type':'string','const':'conversation'}},['outcome'])
        question={'type':'string','minLength':1,'maxLength':MAX_CLARIFICATION_CHARS}
        missing={'type':'array','maxItems':MAX_MISSING_ITEMS,
                 'items':{'type':'string','minLength':1,'maxLength':MAX_MISSING_ITEM_CHARS}}
        clarification_without_missing=_object({
            'outcome':{'type':'string','const':'clarification'},'question':question,
        },['outcome','question'])
        clarification_with_missing=_object({
            'outcome':{'type':'string','const':'clarification'},'question':question,
            'missing_information':missing,
        },['outcome','question','missing_information'])
        variants=[conversation,clarification_without_missing,clarification_with_missing]

        # An empty or unavailable catalog cannot establish any eligible action.
        # Never construct an empty enum or truncate an identity list.
        if catalog['status']!='unavailable' and names:
            dependency=_dependency_schema()
            first=_operation(names,{'type':'array','maxItems':0,'items':dependency})
            single_action=_object({
                'outcome':{'type':'string','const':'action_proposal'},
                'operations':{'type':'array','minItems':1,'maxItems':1,'items':first},
            },['outcome','operations'])
            second=_operation(names,{'type':'array','minItems':1,
                                     'maxItems':MAX_DEPENDENCIES,'items':dependency})
            pair_action=_object({
                'outcome':{'type':'string','const':'action_proposal'},
                'operations':{'type':'array','minItems':MAX_OPERATIONS,'maxItems':MAX_OPERATIONS,
                              'prefixItems':[first,second],'items':False},
            },['outcome','operations'])
            variants.extend((single_action,pair_action))

        schema={'oneOf':variants}
        encoded=json.dumps(schema,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('ascii')
        if len(encoded)>MAX_ROUTING_SCHEMA_BYTES: raise ValueError
        return json.loads(encoded)
    except Exception:
        raise ValueError('Routing output schema is invalid, unavailable, or exceeds its limit.') from None
