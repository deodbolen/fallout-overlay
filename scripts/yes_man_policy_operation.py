"""Explicit, exact-target, one-call Policy workflow; no autonomous chaining."""
from copy import deepcopy
import re
import threading

from yes_man_request import RequestContext, RequestCancelled
from yes_man_execution_mode import POLICY
from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
from yes_man_policy_state import PolicyRequestState
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_planner import dispatch_next_stage
from yes_man_policy_discovery import PolicyDiscoverySession
from yes_man_policy_mcp_execution import PolicyMcpExecutionPreparation
from yes_man_policy_tool_registry import build_policy_tool_registry
from yes_man_mcp_terminal import policy_prepared_call
from yes_man_mcp_display import approval_display, _display_text


def explicit_policy_operation(messages):
    """Application intent: Execute MCP tool <exact canonical name>: <task>.

    A declaration of intent is not saved permission or user approval. Unknown
    or malformed explicit targets reject; ordinary messages return None.
    """
    if type(messages) is not list or not messages: raise ValueError
    latest=messages[-1]
    if type(latest) is not dict or latest.get('role')!='user' or type(latest.get('content')) is not str: raise ValueError
    text=latest['content'].strip()
    prefix='execute mcp tool '
    if not text.casefold().startswith(prefix): return None
    target, separator, task=text[len(prefix):].partition(':')
    target=target.strip(); task=task.strip()
    if not separator or re.fullmatch(MCP_TOOL_ALIAS_PATTERN,target) is None or not task or len(task)>16384:
        raise ValueError('Use Execute MCP tool <exact canonical name>: <single operation>. No tool was executed.')
    return {'canonical_name':target,'task':task}


def run_single_policy_operation(messages, selected_policy, context, intent, discovery_metadata,
                                 approval_handler, execution_activity):
    """Worker-only fixed workflow, one reserved/submitted MCP call maximum.

    UI execution_activity must register unresolved ownership BEFORE submission;
    it receives started/settled events and never derives safety from tool names.
    Only the existing guarded coordinator authorizes and executes. Approval-only
    records are never used. Selected roles/revisions stay bound for this request.
    Raw tool data never goes to Personality: reasoning sees a bounded redacted
    untrusted rendering plus exact certainty/error metadata. Domain success is
    not inferred from transport success. Failed/uncertain operations terminate
    without model fallback, replay, retry or another tool call.
    """
    state=None; started=False; settled=False; observed=None
    def result(status,**fields):
        if state is not None: fields['request_id']=state.snapshot()['request_id']
        return dict(fields,status=status)
    if not isinstance(context,RequestContext): return result('error',error='A Policy request context is required.')
    try:
        context.raise_if_cancelled()
        if context.execution_mode!=POLICY or threading.current_thread() is threading.main_thread(): raise ValueError
        if not callable(approval_handler) or not callable(execution_activity): raise ValueError
        expected=explicit_policy_operation(messages)
        if expected is None or expected!=intent: raise ValueError
        target=expected['canonical_name']
        registry=build_policy_tool_registry(discovery_metadata)
        if target not in registry['tool_mapping']: raise ValueError
        policy={key:deepcopy(selected_policy[key]) for key in
                ('policy_id','policy_revision','selection_revision','revision')}
        state=PolicyRequestState(policy['policy_id'],context,model_requests=6,discovery_requests=1,
                                 mcp_calls=1,execution_target=target)
        continuation=PolicyModelContinuation(state,policy,context,read_only=True)
        initial=state.snapshot()
        plan=continuation.reserve({'request_id':initial['request_id'],'stage_id':None,'decision':'reason'})
        answer=continuation.invoke(plan['stage_id'],messages)
        if answer.get('status')!='success': raise ValueError
        session=PolicyDiscoverySession(context,discovery_metadata,limit=5,max_requests=1,selected_policy=policy)
        discovery_stage=dispatch_next_stage(state,{'request_id':initial['request_id'],
            'stage_id':plan['stage_id'],'decision':'need_tools'})
        discovered=session.discover('Select the exact canonical tool '+target+' for this requested operation: '+
                                     expected['task'],discovery_metadata,state=state)
        context.raise_if_cancelled()
        if discovered.get('status')!='success' or target not in discovered['tool_mapping']: raise ValueError
        state.complete_stage(discovery_stage['stage_id'],{'tool_mapping':deepcopy(discovered['tool_mapping']),
                             'execution_authorized':False,'advisory_only':True})
        handoff=session.handoff(state,discovered,discovery_metadata,mcp_calls=1,execution_target=target)
        owner=PolicyMcpExecutionPreparation(session,state,context)
        prepared=owner.propose(handoff,expected['task'],discovery_metadata,_single_execution=True)
        context.raise_if_cancelled()
        execution_activity('started',None)
        started=True
        execution=policy_prepared_call(owner,prepared,lambda:discovery_metadata,context,on_approval=approval_handler)
        if execution.get('request_id')!=initial['request_id'] or execution.get('stage_id')!=handoff['stage']['stage_id']:
            raise ValueError
        safe={key:execution[key] for key in ('status','execution_certainty','response_kind','application_error',
                'application_status','request_id','stage_id','preparation_id')}
        observed=deepcopy(safe)
        execution_activity('settled',execution)
        settled=True
        context.raise_if_cancelled()
        if execution.get('execution_certainty')=='uncertain_send' or execution.get('status')=='error':
            return result('error',code='execution_uncertain',execution=safe,
                          error='Policy MCP operation failed or its outcome is uncertain. No retry was attempted.')
        if execution.get('status')=='cancelled': context.cancel(); raise RequestCancelled('Request cancelled.')
        if execution.get('status') not in ('success','denied'): raise ValueError
        safe['summary']=('Invocation denied. No tool was executed.' if execution['status']=='denied' else
            'Untrusted, bounded and redacted MCP response (not proof of business success): '+
            _display_text(approval_display('MCP','result',execution['result'])['arguments'],3400))
        execution_stage=handoff['stage']['stage_id']
        state.complete_stage(execution_stage,{'mcp_outcomes':[safe]})
        plan=continuation.reserve({'request_id':initial['request_id'],'stage_id':execution_stage,'decision':'need_reasoning'})
        answer=continuation.invoke(plan['stage_id'],messages)
        if answer.get('status')!='success': raise ValueError
        plan=continuation.reserve({'request_id':initial['request_id'],'stage_id':plan['stage_id'],'decision':'answer'})
        answer=continuation.invoke(plan['stage_id'],messages)
        context.raise_if_cancelled()
        if answer.get('status')!='success' or state.snapshot()['status']!='completed': raise ValueError
        return result('success',text=answer['text'],factual_answer=answer['factual_answer'],execution=safe)
    except RequestCancelled as error:
        if started and not settled:
            execution_activity('settled',dict(getattr(error,'execution_evidence',{}),status='cancelled'))
        if state is not None: state.snapshot()
        return result('cancelled')
    except Exception as error:
        if started and not settled:
            execution_activity('settled',dict(getattr(error,'execution_evidence',{}),status='error'))
        if context.is_cancelled(): return result('cancelled')
        if state is not None:
            snapshot=state.snapshot()
            if snapshot['status']=='pending' and snapshot['current_stage']:
                try: state.fail_stage(snapshot['current_stage'])
                except (ValueError,RequestCancelled): pass
        if observed is not None:
            return result('error',execution=observed,
                error='The MCP invocation produced an outcome, but answer continuation failed. No retry was attempted.')
        return result('error',error='Single Policy MCP operation was rejected or failed. No retry was attempted.')
