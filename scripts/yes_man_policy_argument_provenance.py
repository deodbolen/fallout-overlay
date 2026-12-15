"""Pure, bounded provenance checks for untrusted Policy MCP arguments.

This module does not authorize, prepare, or dispatch calls. User values can be
bound from a strict JSON object or exact, unique character spans in the original
user message. Span matching proves literal presence only. Sequential MCP values
require the owning state's existing verified dependency receipt. Natural-
language extraction and schema defaults are out of scope.
"""
from copy import deepcopy
import hashlib
import json
import re

from yes_man_policy_mcp_schema import validate_policy_mcp_arguments
from yes_man_policy_operation_ledger import _pointer, MAX_POINTER_CHARS, MAX_POINTER_SEGMENTS

MAX_USER_INPUT_BYTES=16*1024
MAX_PROVENANCE_BINDINGS=64
MAX_PROOF_BYTES=32*1024
_DIGEST=re.compile(r'[0-9a-f]{64}')


def _pairs(items):
    result={}
    for key,value in items:
        if key in result: raise ValueError
        result[key]=value
    return result


def _constant(_value):
    raise ValueError


def _canonical(value):
    # Match the digest encoding already used by sequential dependency receipts.
    return json.dumps(value,sort_keys=True,ensure_ascii=True,allow_nan=False).encode('ascii')


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _exact(left,right):
    if type(left) is not type(right): return False
    if type(left) is dict:
        return left.keys()==right.keys() and all(_exact(left[key],right[key]) for key in left)
    if type(left) is list:
        return len(left)==len(right) and all(_exact(a,b) for a,b in zip(left,right))
    if type(left) is float: return left.hex()==right.hex()
    return left==right


def _tokens(pointer):
    _pointer(pointer)
    if pointer=='': return []
    return [part.replace('~1','/').replace('~0','~') for part in pointer[1:].split('/')]


def _field(value,pointer):
    for token in _tokens(pointer):
        if type(value) is dict:
            if token not in value: raise ValueError
            value=value[token]
        elif type(value) is list:
            if re.fullmatch(r'0|[1-9][0-9]*',token) is None: raise ValueError
            index=int(token)
            if index>=len(value): raise ValueError
            value=value[index]
        else: raise ValueError
    return value


def _span_value(source):
    """Read a JSON literal exactly, or retain an unquoted span as a string."""
    try:
        value=json.loads(source,object_pairs_hook=_pairs,parse_constant=_constant)
    except Exception:
        return source
    if type(value) in (dict,list,str,bool,int,float) or value is None:
        return value
    raise ValueError


def _unique_occurrence(text,source,start,end):
    """Require one complete literal occurrence at the supplied offsets."""
    if text[start:end]!=source: return False
    if source and source[0].isalnum() and start and (text[start-1].isalnum() or text[start-1]=='_'):
        return False
    if source and source[-1].isalnum() and end<len(text) and (text[end].isalnum() or text[end]=='_'):
        return False
    found=text.find(source)
    if found<0: return False
    if text.find(source,found+1)>=0: return False
    return found==start


def _value_paths(value,pointer=''):
    """Paths for every terminal value, including empty containers."""
    if type(value) is dict and value:
        result=[]
        for key,item in value.items():
            escaped=key.replace('~','~0').replace('/','~1')
            result.extend(_value_paths(item,pointer+'/'+escaped))
        return result
    if type(value) is list and value:
        result=[]
        for index,item in enumerate(value): result.extend(_value_paths(item,pointer+'/'+str(index)))
        return result
    return [pointer]


def _missing_required(arguments,schema,pointer=''):
    """Conservative required-field finder for simple object schemas."""
    if type(arguments) is not dict or type(schema) is not dict: return []
    if any(key in schema for key in ('anyOf','oneOf','allOf','not')): return []
    missing=[]
    for name in schema.get('required',[]):
        if name not in arguments:
            missing.append(pointer+'/'+name.replace('~','~0').replace('/','~1'))
    properties=schema.get('properties',{})
    for name,value in arguments.items():
        child=properties.get(name)
        if type(child) is dict and type(value) is dict:
            missing.extend(_missing_required(value,child,pointer+'/'+name.replace('~','~0').replace('/','~1')))
    return missing


def _invalid(reason):
    return {'status':'invalid','reason':reason}


def validate_argument_provenance(*,request_id,user_input_request_id,state_snapshot,canonical_name,definition,
                                 expected_definition_sha256,candidate_arguments,
                                 original_user_message,user_bindings=(),span_bindings=(),operation_id=None,
                                 expected_configuration_token=None):
    """Validate argument schema and exact application-verifiable provenance.

    ``user_bindings`` is an application-owned list of exact
    ``{argument_pointer, source_pointer}`` records into a strict JSON object
    supplied as the complete original user message. ``span_bindings`` contains
    exact ``{argument_pointer, start, end}`` records, where offsets are
    zero-based Python character offsets and ``end`` is exclusive. Both lists
    are untrusted inputs and are independently checked against the original
    message and candidate values. Neither is accepted from model output without
    these checks.
    For prior MCP values, pass the owning request snapshot and operation ID
    whose dependency receipt was created by PolicyRequestState. The existing
    receipt proves the exact candidate arguments and its source pointers.

    Returns ``validated`` with an owned argument object and non-authorizing
    proof, ``clarification_needed`` when values are absent/unproven, or
    ``invalid`` for malformed, conflicting, stale, foreign, or inconsistent
    evidence. Errors contain fixed categories only.
    """
    try:
        if (type(request_id) is not str or not request_id or user_input_request_id!=request_id or
                type(state_snapshot) is not dict or
                state_snapshot.get('request_id')!=request_id):
            return _invalid('request_identity_invalid')
        from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
        if (type(canonical_name) is not str or re.fullmatch(MCP_TOOL_ALIAS_PATTERN,canonical_name) is None or
                type(definition) is not dict or definition.get('type')!='function' or
                type(definition.get('function')) is not dict or
                definition['function'].get('name')!=canonical_name):
            return _invalid('tool_identity_invalid')
        if (type(expected_definition_sha256) is not str or
                _DIGEST.fullmatch(expected_definition_sha256) is None or
                _digest(definition)!=expected_definition_sha256):
            return _invalid('definition_digest_mismatch')
        if type(original_user_message) is not str or len(original_user_message.encode('utf-8'))>MAX_USER_INPUT_BYTES:
            return _invalid('user_input_invalid')
        if (type(user_bindings) not in (list,tuple) or type(span_bindings) not in (list,tuple) or
                len(user_bindings)+len(span_bindings)>MAX_PROVENANCE_BINDINGS):
            return _invalid('provenance_limit_exceeded')
        try:
            user_object=json.loads(original_user_message,object_pairs_hook=_pairs,
                                   parse_constant=_constant)
            if type(user_object) is not dict: user_object=None
        except Exception:
            user_object=None
        try:
            arguments=validate_policy_mcp_arguments(candidate_arguments,
                                                    definition['function']['parameters'])
        except ValueError:
            missing=_missing_required(candidate_arguments,definition['function']['parameters'])
            try:
                diagnostic_schema=deepcopy(definition['function']['parameters'])
                def remove_required(rule):
                    if type(rule) is dict:
                        rule.pop('required',None)
                        for child in rule.values(): remove_required(child)
                    elif type(rule) is list:
                        for child in rule: remove_required(child)
                remove_required(diagnostic_schema)
                otherwise_valid=validate_policy_mcp_arguments(candidate_arguments,diagnostic_schema)
            except Exception:
                otherwise_valid=None
            if missing and otherwise_valid is not None:
                return {'status':'clarification_needed','reason':'required_arguments_missing',
                        'missing_argument_pointers':missing[:MAX_PROVENANCE_BINDINGS]}
            return _invalid('arguments_or_schema_invalid')

        argument_paths=[] if arguments=={} else _value_paths(arguments)
        binding_paths=[]
        records=[]
        span_ranges=[]
        user_digest=hashlib.sha256(original_user_message.encode('utf-8')).hexdigest()
        for binding in user_bindings:
            if type(binding) is not dict or set(binding)!={'argument_pointer','source_pointer'}:
                return _invalid('user_provenance_malformed')
            argument_pointer=binding['argument_pointer']; source_pointer=binding['source_pointer']
            try:
                destination=_tokens(argument_pointer); _tokens(source_pointer)
                value=_field(arguments,argument_pointer)
                source_value=_field(user_object,source_pointer) if user_object is not None else object()
            except Exception:
                return _invalid('user_provenance_reference_invalid')
            if not _exact(value,source_value):
                return _invalid('user_provenance_value_mismatch')
            binding_paths.append(destination)
            records.append({'source':'user_json','argument_pointer':argument_pointer,
                            'source_pointer':source_pointer,'user_message_sha256':user_digest,
                            'value_sha256':_digest(value)})

        for binding in span_bindings:
            if type(binding) is not dict or set(binding)!={'argument_pointer','start','end'}:
                return _invalid('span_provenance_malformed')
            argument_pointer=binding['argument_pointer']
            start=binding['start']; end=binding['end']
            if type(start) is not int or type(end) is not int or start<0 or end<=start or end>len(original_user_message):
                return _invalid('span_provenance_bounds_invalid')
            try:
                destination=_tokens(argument_pointer)
                value=_field(arguments,argument_pointer)
                source=original_user_message[start:end]
                source_value=_span_value(source)
            except Exception:
                return _invalid('span_provenance_reference_invalid')
            if not _unique_occurrence(original_user_message,source,start,end):
                return _invalid('span_provenance_ambiguous')
            if not _exact(value,source_value):
                return _invalid('span_provenance_value_mismatch')
            if any(start<other_end and other_start<end for other_start,other_end in span_ranges):
                return _invalid('span_provenance_overlap')
            span_ranges.append((start,end))
            binding_paths.append(destination)
            records.append({'source':'user_span','argument_pointer':argument_pointer,
                'start':start,'end':end,'user_message_sha256':user_digest,
                'source_sha256':hashlib.sha256(source.encode('utf-8')).hexdigest(),
                'value_sha256':_digest(value)})

        dependency_records=[]
        if operation_id is not None:
            if (type(operation_id) is not str or type(expected_configuration_token) is not str or
                    _DIGEST.fullmatch(expected_configuration_token) is None):
                return _invalid('dependency_reference_invalid')
            from yes_man_policy_continuation_gate import operation_heads
            from yes_man_policy_dependencies import checked_dependency_receipt
            operation=next((row for row in operation_heads(state_snapshot)
                            if row.get('operation_id')==operation_id),None)
            if (operation is None or operation.get('request_id')!=request_id or
                    operation.get('execution_target')!=canonical_name):
                return _invalid('dependency_owner_or_target_invalid')
            check=operation.get('dependency_check')
            proof=check.get('proof') if type(check) is dict else None
            if (not operation.get('dependencies') or check.get('status')!='validated' or
                    not checked_dependency_receipt(state_snapshot,operation) or type(proof) is not dict):
                return _invalid('dependency_receipt_invalid')
            target=proof.get('target',{})
            if (proof.get('request_id')!=request_id or proof.get('operation_id')!=operation_id or
                    target.get('canonical_name')!=canonical_name or
                    target.get('definition_sha256')!=expected_definition_sha256 or
                    target.get('configuration_token')!=expected_configuration_token or
                    proof.get('arguments_sha256')!=_digest(arguments)):
                return _invalid('dependency_proof_mismatch')
            for item in proof.get('bindings',[]):
                pointer=item.get('argument_pointer')
                try:
                    destination=_tokens(pointer)
                    value=_field(arguments,pointer)
                except Exception:
                    return _invalid('dependency_argument_reference_invalid')
                binding_paths.append(destination)
                dependency_records.append({'source':'verified_mcp_evidence',
                    'argument_pointer':pointer,'source_operation_id':item['source_operation_id'],
                    'source_evidence_ref':deepcopy(item['source_evidence_ref']),
                    'source_evidence_sha256':item['source_evidence_sha256'],
                    'result_reference':deepcopy(item['reference']),
                    'value_sha256':_digest(value)})
        elif operation_id is not None:
            return _invalid('dependency_reference_invalid')

        for index,path in enumerate(binding_paths):
            if any(path[:len(other)]==other or other[:len(path)]==path
                   for other in binding_paths[:index]):
                return _invalid('provenance_bindings_overlap')
        def covered(value_path):
            return sum(1 for binding in binding_paths
                       if value_path[:len(binding)]==binding)==1
        missing=[path for path in argument_paths if not covered(_tokens(path))]
        if missing:
            return {'status':'clarification_needed','reason':'argument_values_unproven',
                    'missing_argument_pointers':missing[:MAX_PROVENANCE_BINDINGS]}
        if len(records)+len(dependency_records)>MAX_PROVENANCE_BINDINGS:
            return _invalid('provenance_limit_exceeded')
        proof={'version':1,'request_id':request_id,'canonical_name':canonical_name,
               'definition_sha256':expected_definition_sha256,'arguments_sha256':_digest(arguments),
               'bindings':records+dependency_records,'execution_authorized':False}
        if len(_canonical(proof))>MAX_PROOF_BYTES:
            return _invalid('provenance_proof_too_large')
        return {'status':'validated','arguments':deepcopy(arguments),'proof':proof,
                'execution_authorized':False}
    except Exception:
        return _invalid('provenance_validation_failed')
