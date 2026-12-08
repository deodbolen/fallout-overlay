"""Isolated read-only Policy conversation orchestration; no live route imports."""
from copy import deepcopy
import json
import threading

from yes_man_execution_mode import POLICY
from yes_man_request import RequestContext, RequestCancelled
from yes_man_policy_state import PolicyRequestState
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_llm_policy_resolver import resolve_selected_roles


def classify_read_only_policy(conversation, *, manual_tool_selected=False):
    """Conservative application allowlist, never model-produced routing.

    Only greetings/self-description and explicit supplied-text transformations
    are accepted. Every user turn must fit; ambiguous history requires a new
    conversation. No keyword blacklist or claim that arbitrary chat is safe.
    """
    if type(manual_tool_selected) is not bool or manual_tool_selected:
        raise ValueError('Policy read-only chat does not support manual tools or external actions.')
    if type(conversation) is not list or not conversation or len(conversation)>32:
        raise ValueError('Policy read-only chat requires bounded text-only history.')
    greetings={'hi','hello','hey','thanks','thank you','how are you','who are you','what can you do'}
    transforms=('summarize this text:','rewrite this text:','translate this text to english:')
    path='simple_chat'
    for message in conversation:
        if (type(message) is not dict or set(message)!={'role','content'} or
                message['role'] not in ('user','assistant') or type(message['content']) is not str):
            raise ValueError('Policy read-only chat requires text-only history. Start a new conversation.')
        if message['role']!='user': continue
        text=message['content'].strip().casefold()
        if text.rstrip('.!?') in greetings: continue
        if any(text.startswith(prefix) and text[len(prefix):].strip() for prefix in transforms):
            path='reasoning'; continue
        raise ValueError('Unsupported read-only Policy request. Use a greeting, or Summarize this text:, '
                         'Rewrite this text:, or Translate this text to English: followed by supplied text. '
                         'Tools, searches and live application actions are unavailable. Start a new conversation if needed.')
    return {'path':path,'requires_tools':False}


def orchestrate_read_only_policy(conversation, selected_policy, context, *, path, requires_tools):
    """Run a trusted simple_chat or reasoning path in the caller's worker.

    path is exactly 'simple_chat' or 'reasoning'; both now produce a completed
    reasoning answer followed by constrained personality decoration. The
    classifier remains unchanged. requires_tools is an APPLICATION classification:
    True rejects before any model call. Do not derive either argument from raw
    model routing suggestions. This boundary cannot determine task requirements
    from natural-language text or provide evidence for external actions.

    conversation is an owned copy of at most 32 credential-free user/assistant
    text messages, 16 KiB each and 32 KiB serialized total. selected_policy is a
    trusted revision snapshot with policy_id, policy_revision,
    selection_revision, revision; supplied connection objects are ignored.
    One state uses the original Policy context, six model requests maximum,
    zero discovery requests and zero MCP calls. Each path is a fixed sequence,
    never a retry/continuation loop or model-selected workflow.

    Return {status: success, text, request_id}, {status: error, error,
    request_id?}, or {status: cancelled, request_id?}. No intermediate model
    text, connection settings, history or raw exception is returned on failure.
    A final personality answer is model text, not proof of tool authorization
    or domain success. No discovery, tools, searches or other actions execute.
    This helper is not connected to execute_request()/policy_reply().
    """
    state=None
    def outcome(status, **fields):
        if state is not None: fields['request_id']=state.snapshot()['request_id']
        return dict(fields,status=status)

    if not isinstance(context,RequestContext):
        return outcome('error',error='A Policy request context is required.')
    try:
        context.raise_if_cancelled()
        if context.execution_mode!=POLICY or threading.current_thread() is threading.main_thread():
            return outcome('error',error='Read-only Policy conversations require a Policy-bound background worker.')
        if type(path) is not str or path not in ('simple_chat','reasoning') or type(requires_tools) is not bool:
            return outcome('error',error='A trusted read-only conversation classification is required.')
        if requires_tools:
            return outcome('error',error='This read-only Policy conversation cannot perform tool operations or external actions.')
        if type(conversation) is not list or not conversation or len(conversation)>32: raise ValueError
        history=[]
        for message in conversation:
            if (type(message) is not dict or set(message)!={'role','content'} or
                    message['role'] not in ('user','assistant') or type(message['content']) is not str or
                    len(message['content'])>16384): raise ValueError
            history.append(dict(message))
        if len(json.dumps(history,ensure_ascii=True,allow_nan=False))>32768: raise ValueError
        if history[-1]['role']!='user': raise ValueError
        if type(selected_policy) is not dict: raise ValueError
        policy={key:deepcopy(selected_policy[key]) for key in
                ('policy_id','policy_revision','selection_revision','revision')}
        if type(policy['policy_id']) is not str or not policy['policy_id']: raise ValueError
        for key in ('policy_revision','selection_revision'):
            if type(policy[key]) is not int or policy[key]<0: raise ValueError
        if type(policy['revision']) is not dict: raise ValueError
        current=resolve_selected_roles(expected_revision=policy['revision'],
                                       expected_policy_revision=policy['policy_revision'],
                                       expected_selection_revision=policy['selection_revision'])
        if current['policy_id']!=policy['policy_id']: raise ValueError
        del current  # Never copy resolved credentials into request state.
        context.raise_if_cancelled()
        state=PolicyRequestState(policy['policy_id'],context,model_requests=6,
                                 discovery_requests=0,mcp_calls=0)
        continuation=PolicyModelContinuation(state,policy,context,read_only=True,
                                             low_risk_personality=path=='simple_chat')
        snapshot=state.snapshot()
        classified={'request_id':snapshot['request_id'],'stage_id':None,
                    'decision':'reason'}
        plan=continuation.reserve(classified)
        result=continuation.invoke(plan['stage_id'],history)
        context.raise_if_cancelled()
        if result.get('status')!='success': raise ValueError
        if result['role']=='reasoning':
            # Fixed APPLICATION transition: never inspect model text for routing.
            plan=continuation.reserve({'request_id':snapshot['request_id'],
                                       'stage_id':plan['stage_id'],'decision':'answer'})
            result=continuation.invoke(plan['stage_id'],history)
            context.raise_if_cancelled()
            if result.get('status')!='success': raise ValueError
        final=state.snapshot()
        if final['status']!='completed' or result.get('role')!='personality': raise ValueError
        context.raise_if_cancelled()
        return outcome('success',text=result['text'],factual_answer=deepcopy(result['factual_answer']))
    except RequestCancelled:
        if state is not None: state.cancel()
        return outcome('cancelled')
    except Exception:
        if context.is_cancelled():
            if state is not None: state.cancel()
            return outcome('cancelled')
        if state is not None:
            snapshot=state.snapshot()
            if snapshot['status']=='pending' and snapshot['current_stage'] is not None:
                try: state.fail_stage(snapshot['current_stage'])
                except (ValueError,RequestCancelled): pass
        return outcome('error',error='Read-only Policy conversation is invalid, unavailable, or failed. No retry was attempted.')
