"""Bounded, fail-closed JSON Schema subset for Policy MCP arguments only.

Unsupported keywords reject the entire schema, including unused branches. No
references, formats, regex evaluation, remote resources, defaults or coercion.
This validates data only and never grants execution authorization.
"""
from decimal import Decimal
import json

from yes_man_mcp_authorization import _arguments_snapshot

_TYPES={'object','array','string','integer','number','boolean','null'}
_KEYS={'type','properties','required','additionalProperties','items','enum','const',
       'anyOf','oneOf','allOf','not','minItems','maxItems','uniqueItems',
       'minLength','maxLength','minProperties','maxProperties',
       'minimum','maximum','exclusiveMinimum','exclusiveMaximum',
       'title','description','$comment','default','examples','deprecated','readOnly','writeOnly'}


def _same(left,right):
    if type(left) is bool or type(right) is bool: return type(left) is type(right) and left==right
    if type(left) in (int,float) and type(right) in (int,float): return left==right
    if type(left) is not type(right): return False
    if type(left) is list: return len(left)==len(right) and all(_same(a,b) for a,b in zip(left,right))
    if type(left) is dict: return left.keys()==right.keys() and all(_same(left[key],right[key]) for key in left)
    return left==right


def validate_policy_mcp_arguments(arguments, input_schema):
    """Return an owned unchanged JSON object matching the exact supplied schema.

    Supported assertions: JSON types/type unions, properties/required/additional
    properties, homogeneous items, enum/const, anyOf/oneOf/allOf/not, collection
    and string size limits, uniqueItems, numeric inclusive/exclusive bounds.
    Supported annotations are preserved but never applied. All other keywords
    (including $ref, $schema, format, pattern, tuple items and multipleOf) reject.
    Root must explicitly declare object type, as existing MCP eligibility does.
    Inputs are bounded to 1 MiB each and 4096 nodes/64 nesting levels each.
    Errors are fixed and never contain schema text, arguments or credentials.
    """
    try:
        def snapshot(value):
            nodes=0
            def check(item,depth):
                nonlocal nodes
                nodes+=1
                if nodes>4096 or depth>64: raise ValueError
                if type(item) is dict:
                    for key,child in item.items():
                        if type(key) is not str: raise ValueError
                        check(child,depth+1)
                elif type(item) is list:
                    for child in item: check(child,depth+1)
                elif item is not None and type(item) not in (str,bool,int,float): raise ValueError
            check(value,0)
            encoded=_arguments_snapshot(value)
            if len(encoded)>1024*1024: raise ValueError
            return json.loads(encoded)
        proposed=snapshot(arguments)
        schema=snapshot(input_schema)
        if schema.get('type')!='object': raise ValueError

        def inspect(rule):
            if type(rule) is bool: return
            if type(rule) is not dict or set(rule)-_KEYS: raise ValueError
            if 'type' in rule:
                types=rule['type'] if type(rule['type']) is list else [rule['type']]
                if not types or any(type(kind) is not str or kind not in _TYPES for kind in types): raise ValueError
                if len(set(types))!=len(types): raise ValueError
            if 'properties' in rule:
                if type(rule['properties']) is not dict: raise ValueError
                for child in rule['properties'].values(): inspect(child)
            if 'required' in rule:
                required=rule['required']
                if type(required) is not list or any(type(key) is not str for key in required): raise ValueError
                if len(set(required))!=len(required): raise ValueError
            for key in ('additionalProperties','items','not'):
                if key in rule: inspect(rule[key])
            for key in ('anyOf','oneOf','allOf'):
                if key in rule:
                    if type(rule[key]) is not list or not rule[key]: raise ValueError
                    for child in rule[key]: inspect(child)
            if 'enum' in rule:
                values=rule['enum']
                if type(values) is not list or not values: raise ValueError
                if any(_same(value,other) for i,value in enumerate(values) for other in values[:i]): raise ValueError
            for low,high in (('minItems','maxItems'),('minLength','maxLength'),('minProperties','maxProperties')):
                for key in (low,high):
                    if key in rule and (type(rule[key]) is not int or rule[key]<0): raise ValueError
                if low in rule and high in rule and rule[low]>rule[high]: raise ValueError
            for key in ('minimum','maximum','exclusiveMinimum','exclusiveMaximum'):
                if key in rule and type(rule[key]) not in (int,float): raise ValueError
            for key in ('uniqueItems','deprecated','readOnly','writeOnly'):
                if key in rule and type(rule[key]) is not bool: raise ValueError
            for key in ('title','description','$comment'):
                if key in rule and type(rule[key]) is not str: raise ValueError
            if 'examples' in rule and type(rule['examples']) is not list: raise ValueError

        evaluations=0
        def matches(value,rule):
            nonlocal evaluations
            evaluations+=1
            if evaluations>65536: raise ValueError
            if type(rule) is bool: return rule
            kinds={'object':type(value) is dict,'array':type(value) is list,'string':type(value) is str,
                   'number':type(value) in (int,float),'integer':type(value) is int or
                   (type(value) is float and value.is_integer()),'boolean':type(value) is bool,'null':value is None}
            if 'type' in rule:
                types=rule['type'] if type(rule['type']) is list else [rule['type']]
                if not any(kinds[kind] for kind in types): return False
            if 'enum' in rule and not any(_same(value,item) for item in rule['enum']): return False
            if 'const' in rule and not _same(value,rule['const']): return False
            for key in ('anyOf','oneOf','allOf'):
                if key in rule:
                    results=[matches(value,child) for child in rule[key]]
                    if key=='anyOf' and not any(results): return False
                    if key=='oneOf' and sum(results)!=1: return False
                    if key=='allOf' and not all(results): return False
            if 'not' in rule and matches(value,rule['not']): return False
            if type(value) is dict:
                if any(key not in value for key in rule.get('required',[])): return False
                properties=rule.get('properties',{})
                for key,item in value.items():
                    if not matches(item,properties.get(key,rule.get('additionalProperties',True))): return False
                low,high='minProperties','maxProperties'
            elif type(value) is list:
                if 'items' in rule and not all(matches(item,rule['items']) for item in value): return False
                if rule.get('uniqueItems',False) and any(_same(item,other) for i,item in enumerate(value) for other in value[:i]):
                    return False
                low,high='minItems','maxItems'
            elif type(value) is str: low,high='minLength','maxLength'
            else: low=high=None
            if low and (len(value)<rule.get(low,0) or (high in rule and len(value)>rule[high])): return False
            if type(value) in (int,float):
                number=Decimal(str(value))
                for key in ('minimum','maximum','exclusiveMinimum','exclusiveMaximum'):
                    if key not in rule: continue
                    bound=Decimal(str(rule[key]))
                    if key=='minimum' and number<bound: return False
                    if key=='maximum' and number>bound: return False
                    if key=='exclusiveMinimum' and number<=bound: return False
                    if key=='exclusiveMaximum' and number>=bound: return False
            return True
        inspect(schema)
        if not matches(proposed,schema): raise ValueError
        return proposed
    except Exception:
        raise ValueError('Policy MCP arguments or schema are invalid or unsupported.') from None
