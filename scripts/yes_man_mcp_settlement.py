"""Correlated cleanup evidence; never authorization, retry or business success."""
from copy import deepcopy
import re

_ERROR='MCP settlement evidence is missing, invalid, or conflicts with its owner.'
_OWNER=('request_id','stage_id','preparation_id')


def execution_owner(value):
    if type(value) is not dict: raise ValueError(_ERROR)
    owner={key:value.get(key) for key in _OWNER}
    if any(type(item) is not str or re.fullmatch(r'[0-9a-f]{32}',item) is None for item in owner.values()):
        raise ValueError(_ERROR)
    return owner


def make_settlement(outcome,origin):
    """Called by the preparation owner only after trusted cleanup reporting."""
    proof=dict(execution_owner(outcome),origin=origin,invocation_id=outcome.get('invocation_id'),
               execution_certainty=outcome['execution_certainty'],cleanup_state=outcome.get('cleanup_state'),
               cleanup_confirmed=outcome.get('cleanup_confirmed'))
    return checked_settlement(dict(outcome,settlement=proof))


def checked_settlement(outcome,expected_owner=None):
    if type(outcome) is not dict or outcome.get('reporting_error') is not None: raise ValueError(_ERROR)
    owner=execution_owner(outcome)
    if expected_owner is not None and owner!=execution_owner(expected_owner): raise ValueError(_ERROR)
    proof=outcome.get('settlement')
    if (type(proof) is not dict or set(proof)!=set(_OWNER)|{
            'origin','invocation_id','execution_certainty','cleanup_state','cleanup_confirmed'} or
            execution_owner(proof)!=owner or proof['origin'] not in ('local_preflight','coordinator') or
            proof['cleanup_confirmed'] is not True or outcome.get('cleanup_confirmed') is not True or
            proof['cleanup_state'] not in ('not_started','complete') or
            outcome.get('cleanup_state')!=proof['cleanup_state'] or
            proof['execution_certainty']!=outcome.get('execution_certainty') or
            proof['execution_certainty'] not in ('definitely_not_sent','confirmed_response','uncertain_send') or
            proof['invocation_id']!=outcome.get('invocation_id')): raise ValueError(_ERROR)
    if proof['origin']=='local_preflight':
        if (proof['invocation_id'] is not None or proof['cleanup_state']!='not_started' or
                proof['execution_certainty']!='definitely_not_sent'): raise ValueError(_ERROR)
    elif (type(proof['invocation_id']) is not str or
          re.fullmatch(r'[0-9a-f]{32}',proof['invocation_id']) is None): raise ValueError(_ERROR)
    if outcome.get('status') not in ('success','denied','cancelled','error'): raise ValueError(_ERROR)
    if outcome['status']=='success' and (proof['execution_certainty']!='confirmed_response' or
                                         outcome.get('response_kind')!='result'): raise ValueError(_ERROR)
    if outcome['status']=='denied' and proof['execution_certainty']!='definitely_not_sent': raise ValueError(_ERROR)
    if proof['execution_certainty']=='definitely_not_sent':
        if outcome.get('response_kind') is not None or outcome.get('application_error') is not None: raise ValueError(_ERROR)
    return deepcopy(proof)


def settled_without_send(outcome,expected_owner=None):
    try:
        return checked_settlement(outcome,expected_owner)['execution_certainty']=='definitely_not_sent'
    except Exception:
        return False
