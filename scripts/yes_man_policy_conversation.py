"""Isolated read-only Policy conversation orchestration; no live route imports."""
from copy import deepcopy
import json
import threading

from yes_man_execution_mode import POLICY
from yes_man_request import RequestContext, RequestCancelled
from yes_man_policy_state import PolicyRequestState
from yes_man_policy_budget import MODEL_REQUEST_BUDGET
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_llm_policy_resolver import resolve_selected_roles
from yes_man_policy_diagnostics import trace_conversation


_CONTINUATION_REASONS=frozenset({
    'local_stage_validation_failed','malformed_model_response','model_request_failed',
    'invalid_model_request','invalid_model_response','malformed_native_tool_call_envelope',
    'gateway_or_provider_request_rejected','provider_authentication_rejected',
    'provider_response_incomplete','provider_response_error','model_or_policy_request_failed',
    'provider_explicit_refusal'})


def classify_read_only_policy(conversation, *, manual_tool_selected=False):
    """Classify bounded text for conversation, never execution authorization.

    All text-only tasks enter the fixed no-tools reasoning/personality path;
    external-action requests can receive only an explanation of limitations.
    This is a capability restriction, not a claim that arbitrary requests can
    be fulfilled or that intent can be reliably inferred from wording. Model
    output cannot expand this capability. Existing exact social prompts alone
    retain the existing low-risk Personality presentation classification.
    """
    if type(manual_tool_selected) is not bool or manual_tool_selected:
        raise ValueError('Policy read-only chat does not support manual tools or external actions.')
    if type(conversation) is not list or not conversation or len(conversation)>32:
        raise ValueError('Policy read-only chat requires bounded text-only history.')
    greetings={'hi','hello','hey','thanks','thank you','how are you','who are you','what can you do'}
    path='simple_chat'
    for message in conversation:
        if (type(message) is not dict or set(message)!={'role','content'} or
                message['role'] not in ('user','assistant') or type(message['content']) is not str):
            raise ValueError('Policy read-only chat requires text-only history. Start a new conversation.')
        if message['role']!='user': continue
        text=message['content'].strip().casefold()
        if text.rstrip('.!?') in greetings: continue
        path='reasoning'
    # False means this application schedules NO tool work, not that the user's
    # requested task necessarily can be fulfilled without external evidence.
    return {'path':path,'requires_tools':False}


def policy_discovery_task(conversation):
    """Explicit user intent for advisory metadata only; never tool execution.

    No model decides this route. General requests remain on the unchanged
    read-only path; automatic inference of tool requirements is not enabled.
    """
    if type(conversation) is not list or not conversation: raise ValueError
    latest=conversation[-1]
    if type(latest) is not dict or latest.get('role')!='user' or type(latest.get('content')) is not str:
        raise ValueError('Policy discovery requires a current text request.')
    text=latest['content'].strip()
    for prefix in ('discover mcp tools for ','find mcp tools for '):
        if text.casefold().startswith(prefix):
            task=text[len(prefix):].strip()
            if not task or len(task)>16384: raise ValueError('Supply a bounded task for advisory MCP discovery.')
            return task
    return None


@trace_conversation
def orchestrate_read_only_policy(conversation, selected_policy, context, *, path, requires_tools,
                                  advisory_discovery_task=None, discovery_metadata=None, approval_handler=None,
                                  capability_projection=None, ui_discovery_status=None,
                                  routing_handoff=None):
    """Run a trusted simple_chat or reasoning path in the caller's worker.

    path is exactly 'simple_chat' or 'reasoning'; both now produce a completed
    reasoning answer followed by constrained personality decoration. The
    classifier selects only text processing. requires_tools is an APPLICATION capability restriction:
    True rejects before any model call. Do not derive either argument from raw
    model routing suggestions. This boundary cannot determine task requirements
    from natural-language text or provide evidence for external actions.

    conversation is an owned copy of at most 32 credential-free user/assistant
    text messages, 16 KiB each and 32 KiB serialized total. selected_policy is a
    trusted revision snapshot with policy_id, policy_revision,
    selection_revision, revision; supplied connection objects are ignored.
    One state uses the original Policy context, six model requests maximum,
    zero MCP calls. Explicit advisory discovery has three discovery requests
    available and performs one budgeted metadata selection; normal chat keeps
    zero discovery budget and its original sequence. Each path is fixed,
    never a retry/continuation loop or model-selected workflow. An optional
    one-use Routing handoff is accepted only for a validated conversation
    proposal, and continues on the exact existing request state and worker.

    Return {status: success, text, request_id}, {status: error, error,
    request_id?}, or {status: cancelled, request_id?}. No intermediate model
    text, connection settings, history or raw exception is returned on failure.
    A final personality answer is model text, not proof of tool authorization
    or domain success. No live server discovery, tools, searches or other
    external actions execute; the explicit advisory path selects cached metadata.
    The existing Policy reply route uses this read-only helper; Standard does not.
    """
    state=None
    phase='request_validation'
    reason='local_stage_validation_failed'
    def continuation_failed(result):
        nonlocal reason
        category=result.get('reason')
        reason=category if type(category) is str and category in _CONTINUATION_REASONS else 'model_or_policy_request_failed'
        raise ValueError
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
        if advisory_discovery_task is not None:
            if (type(advisory_discovery_task) is not str or not advisory_discovery_task.strip() or
                    len(advisory_discovery_task)>16384): raise ValueError
            if type(discovery_metadata) is not dict or not discovery_metadata:
                return outcome('error',code='discovery_unavailable',error='No cached MCP discovery metadata is available.')
            from yes_man_policy_tool_registry import build_policy_tool_registry
            if not build_policy_tool_registry(discovery_metadata)['tools']:
                return outcome('error',code='no_eligible_tools',error='No currently eligible tools are available in the trusted discovery cache.')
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
        routing_stage_id=None
        if routing_handoff is None:
            state=PolicyRequestState(policy['policy_id'],context,model_requests=MODEL_REQUEST_BUDGET,
                                     discovery_requests=3 if advisory_discovery_task is not None else 0,mcp_calls=0)
            projection=capability_projection
            discovery_status=ui_discovery_status or {'status':'unavailable'}
        else:
            from yes_man_policy_handoff import PolicyRequestHandoff
            if (not isinstance(routing_handoff,PolicyRequestHandoff) or
                    advisory_discovery_task is not None or capability_projection is not None or
                    ui_discovery_status is not None):
                raise ValueError
            inherited=routing_handoff.consume_for_read_only(conversation=history,
                selected_policy=policy,context=context)
            state=inherited['state']
            if (inherited['context'] is not context or inherited['policy']!=policy or
                    inherited['request_id']!=state.snapshot()['request_id']): raise ValueError
            projection=inherited['capability_projection']
            discovery_status=inherited['ui_discovery_status']
            routing_stage_id=inherited['routing_stage_id']
        continuation=PolicyModelContinuation(state,policy,context,read_only=True,
            low_risk_personality=path=='simple_chat',capability_projection=projection,
            ui_discovery_status=discovery_status)
        snapshot=state.snapshot()
        classified={'request_id':snapshot['request_id'],'stage_id':routing_stage_id,
                    'decision':'routing_conversation' if routing_stage_id is not None else 'reason'}
        plan=continuation.reserve(classified)
        phase='initial_reasoning'
        result=continuation.invoke(plan['stage_id'],history)
        context.raise_if_cancelled()
        if result.get('status')!='success': continuation_failed(result)
        phase='stage_transition'
        if advisory_discovery_task is not None:
            phase='advisory_discovery'
            from yes_man_policy_discovery import PolicyDiscoverySession
            from yes_man_policy_planner import dispatch_next_stage
            session=PolicyDiscoverySession(context,discovery_metadata,limit=5,max_requests=3,selected_policy=policy)
            discovery_plan=dispatch_next_stage(state,{'request_id':snapshot['request_id'],
                'stage_id':plan['stage_id'],'decision':'need_tools'})
            discovered=session.discover(advisory_discovery_task,discovery_metadata,state=state)
            context.raise_if_cancelled()
            if discovered.get('status')!='success': raise ValueError
            # Keep only advisory identity metadata in stage history. Do not
            # store a dispatch-ready handoff or pass schema/configuration data
            # to reasoning. Zero MCP budget independently forbids execution.
            state.complete_stage(discovery_plan['stage_id'],{'tool_mapping':deepcopy(discovered['tool_mapping']),
                'execution_authorized':False,'advisory_only':True})
            preceding_stage=discovery_plan['stage_id']
            if discovered['tool_mapping']:
                from yes_man_policy_mcp_execution import PolicyMcpExecutionPreparation
                from yes_man_mcp_terminal import policy_proposal_approval
                handoff=session.handoff(state,discovered,discovery_metadata,proposal_only=True)
                # Retain this exact owner and leave the stage pending throughout
                # the worker-only approval wait. The UI loop continues reading.
                owner=PolicyMcpExecutionPreparation(session,state,context)
                proposal=owner.propose(handoff,advisory_discovery_task,discovery_metadata)
                decision=policy_proposal_approval(owner,proposal,lambda:discovery_metadata,context,
                                                  on_approval=approval_handler)
                context.raise_if_cancelled()
                if decision.get('status')=='cancelled':
                    context.cancel(); raise RequestCancelled('Request cancelled.')
                if decision.get('status') not in ('approved','denied','unavailable'): raise ValueError
                if decision.get('execution_certainty')!='definitely_not_sent': raise ValueError
                preceding_stage=handoff['stage']['stage_id']
                # No dispatchable preparation, arguments or schema is retained
                # in conversation state. No approval/coordinator is invoked.
                state.complete_stage(preceding_stage,{'proposal_only':True,
                    'tool_mapping':deepcopy(proposal['tool_mapping']),
                    'schema_validated':True,'execution_authorized':False,'execution_enabled':False,
                    'approval_status':decision['status'],'execution_certainty':'definitely_not_sent'})
            plan=continuation.reserve({'request_id':snapshot['request_id'],
                'stage_id':preceding_stage,'decision':'need_reasoning'})
            phase='answer_reasoning'
            result=continuation.invoke(plan['stage_id'],history)
            context.raise_if_cancelled()
            if result.get('status')!='success': continuation_failed(result)
        if result['role']=='reasoning':
            phase='stage_transition'
            # Fixed APPLICATION transition: never inspect model text for routing.
            plan=continuation.reserve({'request_id':snapshot['request_id'],
                                       'stage_id':plan['stage_id'],'decision':'answer'})
            phase='personality'
            result=continuation.invoke(plan['stage_id'],history)
            context.raise_if_cancelled()
            if result.get('status')!='success': continuation_failed(result)
        phase='final_completion'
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
        return outcome('error',code='read_only_stage_failed',diagnostic={'phase':phase,'reason':reason},
                       error='Read-only Policy conversation is invalid, unavailable, or failed. No retry was attempted.')
