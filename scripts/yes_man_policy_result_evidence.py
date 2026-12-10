"""Atomic redacted MCP model evidence, independent of approval display limits."""
import json
import re

# ASCII JSON length equals bytes. Count the whole envelope, including escaping
# of result_json, leaving room in the existing 64-KiB aggregate stage evidence.
MODEL_EVIDENCE_LIMIT=32*1024
REDACTION_INPUT_LIMIT=1024*1024
REDACTION_NODE_LIMIT=16384
REDACTION_DEPTH_LIMIT=32
_SENSITIVE=re.compile(r'token|password|secret|credential|authorization|cookie|api.?key|private.?key',re.I)
_BEARER=re.compile(r'bearer\s+\S+',re.I)


def _json(value):
    return json.dumps(value,ensure_ascii=True,allow_nan=False)


def _pairs(items):
    result={}
    for key,value in items:
        if key in result: raise ValueError
        result[key]=value
    return result


def _invalid_constant(_): raise ValueError


def _parse(text):
    return json.loads(text,object_pairs_hook=_pairs,parse_constant=_invalid_constant)


def _redacted_result(result):
    if type(result) is not dict: raise ValueError
    if len(_json(result))>REDACTION_INPUT_LIMIT: raise ValueError
    visits=0
    def safe(value,depth=0):
        nonlocal visits
        visits+=1
        if visits>REDACTION_NODE_LIMIT or depth>REDACTION_DEPTH_LIMIT: raise ValueError
        if type(value) is dict:
            redacted={}
            for key,item in value.items():
                if type(key) is not str: raise ValueError
                label=_BEARER.sub('[redacted]',''.join(c if c.isprintable() else ' ' for c in key))
                if label in redacted: raise ValueError  # Redaction cannot merge fields.
                redacted[label]='[redacted]' if _SENSITIVE.search(key) else safe(item,depth+1)
            return redacted
        if type(value) is list: return [safe(item,depth+1) for item in value]
        if type(value) is str:
            # MCP text often contains a whole JSON document. Redact its fields
            # structurally and serialize the whole document; never slice it.
            if value.lstrip().startswith(('{','[')):
                parsed=_parse(value)
                if type(parsed) not in (dict,list): raise ValueError
                return _json(safe(parsed,depth+1))
            return _BEARER.sub('[redacted]',''.join(c if c.isprintable() else ' ' for c in value))
        if value is None or type(value) in (bool,int,float): return value
        raise ValueError
    return safe(result)


def _unavailable(completeness,reason,result_present):
    return {'version':1,'completeness':completeness,'reason':reason,
            'result_present':result_present,'redaction_applied':False,
            'result_json':None,'content_block_count':None,'structured_content_present':None,
            'budget_bytes':MODEL_EVIDENCE_LIMIT}


def prepare_result_evidence(outcome):
    """Owned complete redacted JSON or explicit whole-result omission.

    Completeness describes available redacted data, never domain success.
    JSON strings keep arbitrary result fields outside state/config namespaces.
    No raw result is retained or persisted by this module. Malformed embedded
    JSON or unsafe redaction fails closed into unavailable evidence, not a
    fabricated empty result. Approval/dispatch decisions are never changed.
    """
    if type(outcome) is not dict: raise ValueError('Invalid MCP evidence outcome.')
    status=outcome.get('status')
    if status=='denied': return _unavailable('unavailable','invocation_denied',False)
    if status in ('error','cancelled'):
        return _unavailable('unavailable','invocation_not_completed',False)
    if status!='success' or 'result' not in outcome:
        return _unavailable('unavailable','result_unavailable',False)
    try:
        redacted=_redacted_result(outcome['result'])
        content=redacted.get('content')
        if type(content) is not list: raise ValueError
        evidence={'version':1,'completeness':'complete','reason':'within_budget',
                  'result_present':True,'redaction_applied':True,'result_json':_json(redacted),
                  'content_block_count':len(content),'structured_content_present':'structuredContent' in redacted,
                  'budget_bytes':MODEL_EVIDENCE_LIMIT}
        if len(_json(evidence))>MODEL_EVIDENCE_LIMIT:
            omitted=_unavailable('omitted','evidence_budget_exceeded',True)
            omitted['redaction_applied']=True
            return omitted
        return evidence
    except (ValueError,TypeError,RecursionError,OverflowError):
        return _unavailable('unavailable','redaction_or_structure_limit',True)


def checked_result_evidence(evidence):
    """Validate prepared envelope without altering or clipping its payload."""
    try:
        keys={'version','completeness','reason','result_present','redaction_applied','result_json',
              'content_block_count','structured_content_present','budget_bytes'}
        if type(evidence) is not dict or set(evidence)!=keys: raise ValueError
        if type(evidence['version']) is not int or evidence['version']!=1: raise ValueError
        if type(evidence['budget_bytes']) is not int or evidence['budget_bytes']!=MODEL_EVIDENCE_LIMIT: raise ValueError
        if type(evidence['result_present']) is not bool or type(evidence['redaction_applied']) is not bool: raise ValueError
        if len(_json(evidence))>MODEL_EVIDENCE_LIMIT: raise ValueError
        if evidence['completeness']=='complete':
            if (evidence['reason']!='within_budget' or not evidence['result_present'] or
                    not evidence['redaction_applied'] or type(evidence['result_json']) is not str): raise ValueError
            result=_parse(evidence['result_json'])
            if type(result) is not dict or type(result.get('content')) is not list: raise ValueError
            if (type(evidence['content_block_count']) is not int or
                    evidence['content_block_count']!=len(result['content']) or
                    type(evidence['structured_content_present']) is not bool or
                    evidence['structured_content_present']!=('structuredContent' in result)): raise ValueError
        else:
            expected={('unavailable','invocation_denied',False),
                      ('unavailable','invocation_not_completed',False),
                      ('unavailable','result_unavailable',False),
                      ('unavailable','redaction_or_structure_limit',True),
                      ('omitted','evidence_budget_exceeded',True)}
            if (evidence['completeness'],evidence['reason'],evidence['result_present']) not in expected: raise ValueError
            if any(evidence[key] is not None for key in ('result_json','content_block_count','structured_content_present')):
                raise ValueError
        return _parse(_json(evidence))
    except Exception:
        raise ValueError('Invalid or oversized prepared MCP result evidence.') from None
