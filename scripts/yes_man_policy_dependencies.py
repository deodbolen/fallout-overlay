"""Bounded deterministic evidence observations; no authorization or execution."""
from copy import deepcopy
import hashlib
import json
import re

from yes_man_policy_continuation_gate import operation_heads
from yes_man_policy_operation_ledger import _dependency_reference, _pointer, MAX_DEPENDENCIES
from yes_man_policy_result_evidence import (checked_result_evidence, _parse, _SENSITIVE,
    MODEL_EVIDENCE_LIMIT, REDACTION_NODE_LIMIT, REDACTION_DEPTH_LIMIT)
from yes_man_policy_mcp_schema import validate_policy_mcp_arguments

SOURCE_EVIDENCE_LIMIT=65536
DEPENDENCY_PROJECTION_LIMIT=MODEL_EVIDENCE_LIMIT


class _Rejected(ValueError):
    def __init__(self,reason): self.reason=reason


def _reject(reason): raise _Rejected(reason)


def _encoded(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=True,allow_nan=False).encode('ascii')


def _digest(value): return hashlib.sha256(_encoded(value)).hexdigest()


def _tokens(pointer):
    _pointer(pointer)
    return [] if pointer=='' else [part.replace('~1','/').replace('~0','~') for part in pointer[1:].split('/')]


def _field(value,pointer):
    for token in _tokens(pointer):
        if '[redacted]' in token: _reject('redacted_dependency')
        if type(value) is dict:
            if token not in value: _reject('dependency_field_missing')
            value=value[token]
        elif type(value) is list:
            if re.fullmatch(r'0|[1-9][0-9]*',token) is None: _reject('invalid_array_reference')
            index=int(token)
            if index>=len(value): _reject('dependency_field_missing')
            value=value[index]
        else: _reject('dependency_not_structured')
    return value


def _has_redaction(value):
    if type(value) is str: return '[redacted]' in value
    if type(value) is dict:
        return any('[redacted]' in key or _SENSITIVE.search(key) or _has_redaction(item) for key,item in value.items())
    if type(value) is list: return any(_has_redaction(item) for item in value)
    return False


def _exact(left,right):
    if type(left) is not type(right): return False
    if type(left) is dict:
        return left.keys()==right.keys() and all(_exact(left[key],right[key]) for key in left)
    if type(left) is list:
        return len(left)==len(right) and all(_exact(a,b) for a,b in zip(left,right))
    if type(left) is float: return left.hex()==right.hex()
    return left==right


def _source(snapshot,dependent,source_id):
    source=next((head for head in operation_heads(snapshot) if head['operation_id']==source_id),None)
    if (source is None or source['request_id']!=snapshot['request_id'] or
            source['sequence']>=dependent['sequence']): _reject('source_owner_or_order_invalid')
    if (source['state']!='completed' or source['completion_state']!='success' or source['outcome_unresolved'] or
            source['execution_certainty']!='confirmed_response' or source['response_kind']!='result'):
        _reject('source_observation_not_established')
    ref=source['evidence_ref']; outcome_ref=source['outcome_ref']
    if (source['evidence_state']!='complete' or type(ref) is not dict or
            set(ref)!={'stage_id','outcome_index','field'} or ref['field']!='model_evidence' or
            outcome_ref!={'stage_id':ref['stage_id'],'outcome_index':ref['outcome_index']}):
        _reject('source_evidence_unavailable')
    stage=next((row for row in snapshot['stages'] if row['id']==ref['stage_id']),None)
    position=ref['outcome_index']
    if (stage is None or stage['status']!='completed' or stage['role']!='tool_execution' or
            stage['id']!=source['stage_id'] or type(position) is not int or position<0):
        _reject('source_evidence_provenance_invalid')
    calls=stage.get('output',{}).get('mcp_outcomes')
    if type(calls) is not list or position>=len(calls): _reject('source_evidence_provenance_invalid')
    call=calls[position]
    if (type(call) is not dict or call.get('request_id')!=snapshot['request_id'] or
            call.get('stage_id')!=source['stage_id'] or call.get('preparation_id')!=source['preparation_id'] or
            call.get('status')!='success' or any(call.get(key)!=source[key] for key in
                ('execution_certainty','response_kind','application_error','application_status'))):
        _reject('source_evidence_provenance_invalid')
    if source['invocation_id'] is not None and 'invocation_id' in call and call['invocation_id']!=source['invocation_id']:
        _reject('source_evidence_provenance_invalid')
    evidence=checked_result_evidence(call['model_evidence'])
    if evidence['completeness']!='complete' or not evidence['result_present'] or evidence['result_json'] is None:
        _reject('source_evidence_unavailable')
    from yes_man_policy_source_eligibility import source_eligibility
    eligibility=source_eligibility(snapshot,source)
    if not eligibility['eligible']: _reject(eligibility['reason'])
    return source,evidence


def validate_dependencies(snapshot,operation_id,bindings,arguments,definition,configuration_token):
    """Return (ledger verdict, private result). Never mutate caller data.

    The owning state supplies a currently verified session definition. Only
    returned_value observations are supported; domain-success predicates are
    deliberately unsupported. Private result values/proposals must not be logged.
    """
    try:
        dependent=next(row for row in operation_heads(snapshot) if row['operation_id']==operation_id)
        if (dependent['request_id']!=snapshot['request_id'] or dependent['state'] not in ('planned','bound') or
                dependent['dependency_validation']!='unvalidated' or dependent['dependency_check'] is not None):
            _reject('dependent_operation_invalid')
        dependencies=dependent['dependencies']
        if (type(bindings) is not list or len(bindings)!=len(dependencies) or
                not 0<len(bindings)<=MAX_DEPENDENCIES): _reject('dependency_bindings_invalid')
        try: proposed=validate_policy_mcp_arguments(arguments,definition['function']['parameters'])
        except ValueError: _reject('dependency_arguments_schema_invalid')
        sources={}; embedded={}; source_bytes=0; visited=0
        def bounded(value,depth=0):
            nonlocal visited
            visited+=1
            if visited>REDACTION_NODE_LIMIT or depth>REDACTION_DEPTH_LIMIT: _reject('dependency_parsing_limit')
            if type(value) is dict:
                for item in value.values(): bounded(item,depth+1)
            elif type(value) is list:
                for item in value: bounded(item,depth+1)
        seen=set(); argument_paths=[]; provenance=[]; projection=[]
        for binding in bindings:
            if type(binding) is not dict or set(binding)!={'dependency_index','argument_pointer','observation'}:
                _reject('dependency_bindings_invalid')
            index=binding['dependency_index']
            if type(index) is not int or index<0 or index>=len(dependencies) or index in seen:
                _reject('dependency_bindings_ambiguous')
            seen.add(index)
            if binding['observation']!='returned_value': _reject('unsupported_required_observation')
            path=_tokens(binding['argument_pointer'])
            if any(path[:len(other)]==other or other[:len(path)]==path for other in argument_paths):
                _reject('dependency_bindings_ambiguous')
            argument_paths.append(path)
            dependency=dependencies[index]
            _dependency_reference(dependency)
            source_id=dependency['operation_id']
            if source_id not in sources:
                source,evidence=_source(snapshot,dependent,source_id)
                source_bytes+=len(_encoded(evidence))
                if source_bytes>SOURCE_EVIDENCE_LIMIT: _reject('dependency_source_budget_exceeded')
                document=_parse(evidence['result_json']); bounded(document)
                sources[source_id]=(source,evidence,document)
            source,evidence,document=sources[source_id]
            value=_field(document,dependency['result_json_pointer'])
            if 'embedded_json_pointer' in dependency:
                base=_tokens(dependency['result_json_pointer'])
                if (len(base)!=3 or base[0]!='content' or base[2]!='text' or
                        re.fullmatch(r'0|[1-9][0-9]*',base[1]) is None or
                        document['content'][int(base[1])].get('type')!='text' or
                        type(value) is not str or not value.lstrip().startswith(('{','['))):
                    _reject('embedded_json_not_supported')
                key=(source_id,dependency['result_json_pointer'])
                if key not in embedded:
                    source_bytes+=len(value.encode('utf-8'))
                    if source_bytes>SOURCE_EVIDENCE_LIMIT: _reject('dependency_source_budget_exceeded')
                    try: parsed=_parse(value)
                    except (ValueError,RecursionError): _reject('embedded_json_invalid')
                    if type(parsed) not in (dict,list): _reject('embedded_json_not_supported')
                    bounded(parsed,len(base)+1)
                    embedded[key]=parsed
                value=_field(embedded[key],dependency['embedded_json_pointer'])
            if _has_redaction(value): _reject('redacted_dependency')
            if not _exact(value,_field(proposed,binding['argument_pointer'])):
                _reject('dependency_argument_mismatch')
            reference={'dependency_index':index,'source_operation_id':source_id,
                'source_revision':source['revision'],'source_evidence_ref':deepcopy(source['evidence_ref']),
                'source_evidence_sha256':_digest(evidence),'reference':deepcopy(dependency),
                'argument_pointer':binding['argument_pointer'],'value_sha256':_digest(value),
                'observation':'returned_value','domain_success_verified':False}
            from yes_man_policy_source_eligibility import source_eligibility
            eligibility=source_eligibility(snapshot,source)
            if not eligibility['eligible']: _reject(eligibility['reason'])
            reference['source_eligibility_sha256']=eligibility['eligibility_sha256']
            provenance.append(reference)
            projection.append({'source_operation_id':source_id,'reference':deepcopy(dependency),
                               'argument_pointer':binding['argument_pointer'],'value':deepcopy(value),
                               'observation':'returned_value','domain_success_verified':False})
        if len(_encoded(projection))>DEPENDENCY_PROJECTION_LIMIT: _reject('dependency_projection_budget_exceeded')
        proof={'request_id':snapshot['request_id'],'operation_id':operation_id,
               'target':{'canonical_name':definition['function']['name'],
                         'definition_sha256':_digest(definition),'configuration_token':configuration_token},
               'arguments_sha256':_digest(proposed),'bindings':sorted(provenance,key=lambda item:item['dependency_index']),
               'projection_bytes':len(_encoded(projection)),'domain_success_verified':False}
        return ({'status':'validated','reason':'returned_values_validated','proof':proof},
                {'status':'validated','arguments':proposed,'projection':projection})
    except _Rejected as error:
        return ({'status':'rejected','reason':error.reason,'proof':None},
                {'status':'rejected','reason':error.reason})
    except Exception:
        return ({'status':'rejected','reason':'dependency_reference_or_evidence_invalid','proof':None},
                {'status':'rejected','reason':'dependency_reference_or_evidence_invalid'})


def checked_dependency_receipt(snapshot,operation):
    """Recheck ledger provenance for continuation; no arguments or tools used."""
    try:
        check=operation['dependency_check']
        if check['status']!='validated' or check['reason']!='returned_values_validated': return False
        proof=check['proof']
        if (proof['request_id']!=snapshot['request_id'] or proof['operation_id']!=operation['operation_id'] or
                proof['domain_success_verified'] is not False or type(proof['projection_bytes']) is not int or
                not 0<=proof['projection_bytes']<=DEPENDENCY_PROJECTION_LIMIT): return False
        from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
        target=proof['target']
        if re.fullmatch(MCP_TOOL_ALIAS_PATTERN,target['canonical_name']) is None: return False
        if any(type(value) is not str or re.fullmatch(r'[0-9a-f]{64}',value) is None for value in
               (proof['arguments_sha256'],target['definition_sha256'],target['configuration_token'])): return False
        bindings=proof['bindings']
        if len(bindings)!=len(operation['dependencies']): return False
        for index,binding in enumerate(bindings):
            dependency=operation['dependencies'][index]
            if (binding['dependency_index']!=index or binding['reference']!=dependency or
                    binding['source_operation_id']!=dependency['operation_id'] or
                    binding['observation']!='returned_value' or binding['domain_success_verified'] is not False): return False
            source,evidence=_source(snapshot,operation,dependency['operation_id'])
            if (source['revision']!=binding['source_revision'] or source['evidence_ref']!=binding['source_evidence_ref'] or
                    _digest(evidence)!=binding['source_evidence_sha256']): return False
            from yes_man_policy_source_eligibility import source_eligibility
            eligibility=source_eligibility(snapshot,source)
            if (not eligibility['eligible'] or
                    binding.get('source_eligibility_sha256')!=eligibility['eligibility_sha256']): return False
        return True
    except Exception:
        return False


def project_dependency_observations(snapshot,operation_id,bindings):
    """Bounded proposal input only; actual proposed arguments still need validation."""
    operation=next(row for row in operation_heads(snapshot) if row['operation_id']==operation_id)
    if type(bindings) is not list or len(bindings)!=len(operation['dependencies']):
        raise ValueError('Invalid dependency projection bindings.')
    documents={}; embedded={}; output=[]; size=0; nodes=0; seen=set()
    def bounded(value,depth=0):
        nonlocal nodes
        nodes+=1
        if nodes>REDACTION_NODE_LIMIT or depth>REDACTION_DEPTH_LIMIT: raise ValueError('Dependency parsing limit.')
        if type(value) is dict:
            for item in value.values(): bounded(item,depth+1)
        elif type(value) is list:
            for item in value: bounded(item,depth+1)
    for binding in bindings:
        index=binding['dependency_index']
        if type(index) is not int or not 0<=index<len(operation['dependencies']) or index in seen:
            raise ValueError('Ambiguous dependency projection.')
        seen.add(index)
        _tokens(binding['argument_pointer'])
        if binding['observation']!='returned_value': raise ValueError('Unsupported dependency observation.')
        dependency=operation['dependencies'][index]
        _dependency_reference(dependency)
        source_id=dependency['operation_id']
        if source_id not in documents:
            _,evidence=_source(snapshot,operation,source_id)
            size+=len(_encoded(evidence))
            if size>SOURCE_EVIDENCE_LIMIT: raise ValueError('Dependency source budget.')
            document=_parse(evidence['result_json']); bounded(document)
            documents[source_id]=document
        document=documents[source_id]
        value=_field(document,dependency['result_json_pointer'])
        if 'embedded_json_pointer' in dependency:
            base=_tokens(dependency['result_json_pointer'])
            if (len(base)!=3 or base[0]!='content' or base[2]!='text' or
                    re.fullmatch(r'0|[1-9][0-9]*',base[1]) is None or
                    document['content'][int(base[1])].get('type')!='text' or
                    type(value) is not str or not value.lstrip().startswith(('{','['))):
                raise ValueError('Unsupported embedded dependency document.')
            key=(source_id,dependency['result_json_pointer'])
            if key not in embedded:
                size+=len(value.encode('utf-8'))
                if size>SOURCE_EVIDENCE_LIMIT: raise ValueError('Dependency source budget.')
                parsed=_parse(value)
                if type(parsed) not in (dict,list): raise ValueError('Dependency document is not structured.')
                bounded(parsed,len(base)+1); embedded[key]=parsed
            value=_field(embedded[key],dependency['embedded_json_pointer'])
        if _has_redaction(value): raise ValueError('Dependency is redacted.')
        output.append({'argument_pointer':binding['argument_pointer'],'value':deepcopy(value),
                       'observation':'returned_value','domain_success_verified':False})
    if len(_encoded(output))>DEPENDENCY_PROJECTION_LIMIT: raise ValueError('Dependency projection budget.')
    return output
