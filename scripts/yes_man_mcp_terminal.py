"""Worker-only MCP response bridge for standalone curses/SSH; no GTK dependency."""
from copy import deepcopy
import json
import threading
import time

from yes_man_request import RequestContext, RequestCancelled
from yes_man_mcp_authorization import InvocationApproval
from yes_man_mcp_display import approval_display
from yes_man_mcp_runtime import coordinate_tool_invocation


def mcp_tool_response(message, tool_mapping, protocol, context=None, *, on_approval=None,
                      _approval_only_request=None, _policy_dispatch_request=None):
    """Handle one MCP-only model response using the existing trusted coordinator.

    Matches embedded_client.mcp_tool_response's outcome and prompt contract.
    on_approval(proposal, resolve) queues display-only data to the curses input
    thread and must return immediately. Only resolve(True) allows once. The
    coordinator still revalidates permissions; its dispatcher consumes approval.
    Blocking work stays off curses. Cancellation cannot interrupt in-flight I/O.
    Private _approval_only_request reuses this exact terminal adapter for a
    trusted stored Policy proposal; that branch never invokes the dispatcher
    or formats an approval decision as an executed tool result.
    _policy_dispatch_request is an internal bridge for already verified
    executable preparations only, not proposal/approval-only receipts. It
    returns the guarded owner's certainty-bearing outcome without formatting.
    """
    from yes_man import identify_mcp_tool_calls, format_mcp_tool_result

    context=context if context is not None else RequestContext()
    done=threading.Event(); outcome=[]; pending=[]
    lock=threading.Lock()
    finished=False
    policy_submitted=False
    try:
        context.raise_if_cancelled()
        if _approval_only_request is not None and not callable(_approval_only_request): raise ValueError
        if _policy_dispatch_request is not None and not callable(_policy_dispatch_request): raise ValueError
        if _approval_only_request is not None and _policy_dispatch_request is not None: raise ValueError
        if protocol not in ('OpenAI compatible','Ollama'): raise ValueError
        snapshot=deepcopy(message); mapping=deepcopy(tool_mapping)
        calls=identify_mcp_tool_calls(snapshot,mapping)
        if len(calls)!=1 or len(snapshot.get('tool_calls',[]))!=1: raise ValueError
        identified=calls[0]
        if (protocol=='OpenAI compatible' and 'tool_call_id' not in identified and
                _approval_only_request is None and _policy_dispatch_request is None): raise ValueError
        if 'tool_call_id' in identified and len(identified['tool_call_id'])>1024: raise ValueError
        deadline=time.monotonic()+300

        def request_approval(_dialog, approval, *, display_name, server_name, on_complete, context=None):
            if not isinstance(approval,InvocationApproval): raise ValueError
            with approval._lock:
                if approval._state!='pending' or getattr(approval,'_dialog_bridge_claimed',False): raise ValueError
                approval._dialog_bridge_claimed=True
                invocation_id,_,_,tool_name=approval._identity
                original_arguments=approval._arguments
            decision_lock=threading.Lock(); resolved=False
            def resolve(allowed):
                nonlocal resolved
                with decision_lock:
                    if resolved: return
                    resolved=True
                try:
                    approved=(allowed is True and not done.is_set() and time.monotonic()<deadline and
                              (context is None or not context.is_cancelled()))
                    approval.record_decision(approved)
                    if context is not None and context.is_cancelled():
                        approval.cancel(); approved=False
                except Exception:
                    approval.cancel(); approved=False
                on_complete(approval,approved and approval.state=='approved')
            with lock:
                pending.append(resolve)
            try:
                proposal=dict(approval_display(server_name,tool_name,json.loads(original_arguments)),
                              invocation_id=invocation_id)
                if _approval_only_request is not None or _policy_dispatch_request is not None:
                    # UI-only lifetime signal; no model/IPC serialization.
                    proposal['_approval_done']=done
                    proposal['_approval_only']=_approval_only_request is not None
                if done.is_set() or (context is not None and context.is_cancelled()) or time.monotonic()>=deadline:
                    resolve(False)
                elif callable(on_approval): on_approval(proposal,resolve)
                else: resolve(False)
            except Exception:
                resolve(False)

        def completed(result):
            with lock:
                if done.is_set(): return
                outcome.append(result)
                done.set()

        if _approval_only_request is not None:
            _approval_only_request(completed,request_approval)
        elif _policy_dispatch_request is not None:
            policy_submitted=True
            _policy_dispatch_request(completed,request_approval)
        else:
            coordinate_tool_invocation(identified['model_tool_name'],identified['arguments'],mapping,None,
                                       context,completed,schedule=lambda callback:callback(),
                                       request_approval=request_approval)
        while not done.wait(.1):
            context.raise_if_cancelled()
            if time.monotonic()>=deadline: raise TimeoutError
        context.raise_if_cancelled()
        result=deepcopy(outcome[0])
        from yes_man_mcp_response_diagnostics import result_boundary
        result_boundary('terminal_delivery',result.get('result'),result)
        if _policy_dispatch_request is not None:
            if result.get('status') not in ('success','denied','cancelled','error'): raise ValueError
            if result.get('execution_certainty') not in ('definitely_not_sent','confirmed_response','uncertain_send'):
                raise ValueError
            finished=True
            return {'ok':True,'execution_outcome':result}
        if _approval_only_request is not None:
            if result.get('status') not in ('approved','denied','cancelled','error'): raise ValueError
            if result.get('execution_certainty')!='definitely_not_sent': raise ValueError
            if result['status']=='error': result['status']='unavailable'
            finished=True
            return {'ok':True,'approval_outcome':result}
        result.update(call_index=identified['call_index'],model_tool_name=identified['model_tool_name'])
        if 'tool_call_id' in identified: result['tool_call_id']=identified['tool_call_id']
        response={'ok':True,'tool_message':format_mcp_tool_result(result,protocol)}
        finished=True
        return response
    except RequestCancelled as error:
        if _policy_dispatch_request is not None:
            with lock: known=deepcopy(outcome[0]) if outcome else None
            error.execution_evidence=({key:known.get(key) for key in
                ('execution_certainty','response_kind','application_error')} if known is not None else
                {'execution_certainty':'uncertain_send' if policy_submitted else 'definitely_not_sent',
                 'response_kind':None,'application_error':None})
        raise
    except Exception:
        if _policy_dispatch_request is not None:
            with lock: known=deepcopy(outcome[0]) if outcome else None
            error=RuntimeError('Policy MCP terminal delivery failed. No retry was attempted.')
            error.execution_evidence=({key:known.get(key) for key in
                ('execution_certainty','response_kind','application_error')} if known is not None else
                {'execution_certainty':'uncertain_send' if policy_submitted else 'definitely_not_sent',
                 'response_kind':None,'application_error':None})
            # finally cancels the original context and denies pending prompts.
            # A launched coordinator retains owner/stage until its late callback;
            # absence of completion can never prove the operation was not sent.
            raise error from None
        if _approval_only_request is not None:
            # There is no execution path in this mode. Resolve/dismiss pending
            # prompts, then report unavailable without cancelling ordinary chat.
            with lock: callbacks=list(pending)
            for resolve in callbacks:
                try: resolve(False)
                except Exception: pass
            done.set(); finished=True
            return {'ok':True,'approval_outcome':{'status':'unavailable',
                    'execution_certainty':'definitely_not_sent','execution_attempted':False,
                    'execution_authorized':False,'execution_enabled':False}}
        raise ValueError('MCP terminal bridge failed; execution outcome may be unknown. No retry was attempted.') from None
    finally:
        if not finished:
            context.cancel()
            with lock:
                callbacks=list(pending)
            for resolve in callbacks:
                if _policy_dispatch_request is not None:
                    try: resolve(False)
                    except Exception: pass
                else: resolve(False)


def policy_proposal_approval(owner, proposal, current_discovery_metadata, context, *, on_approval):
    """Wait only on the caller's worker; retain owner until approval resolves.

    Reuses the existing terminal adapter and owner's approval-only coordinator.
    No tool operation is dispatched. A per-prompt completion Event dismisses
    timed-out/unavailable prompts while the overall chat request can continue.
    """
    if threading.current_thread() is threading.main_thread():
        raise ValueError('Policy proposal approval requires a background worker.')
    stored=deepcopy(proposal)
    if not callable(on_approval):
        context.raise_if_cancelled()
        return {'status':'unavailable','execution_certainty':'definitely_not_sent',
                'execution_attempted':False,'execution_authorized':False,'execution_enabled':False}
    call={'type':'function','function':{'name':stored['canonical_name'],
                                      'arguments':deepcopy(stored['arguments'])}}
    if 'tool_call_id' in stored: call['id']=stored['tool_call_id']
    def approval_only(completed,adapter):
        return owner.request_proposal_approval(stored,current_discovery_metadata,None,completed,
                     schedule=lambda callback:callback(),request_approval=adapter)
    result=mcp_tool_response({'tool_calls':[call]},stored['tool_mapping'],'OpenAI compatible',context,
                             on_approval=on_approval,_approval_only_request=approval_only)
    context.raise_if_cancelled()
    return result['approval_outcome']


def policy_prepared_call(owner, prepared, current_discovery_metadata, context, *, on_approval,
                         _diagnostics=None):
    """Worker bridge prerequisite, deliberately NOT wired to live Policy chat.

    Only owner.dispatch() may accept the stored executable preparation. Proposal
    IDs/approval-only decisions are not accepted or converted. The existing
    coordinator performs independent current authorization and one approval
    prompt when required. No tool is retried. Owner/stage stay alive through
    callback closure even when cancellation/timeout ends this worker's wait.

    Return the original guarded outcome, retaining certainty/application status.
    Cancellation and delivery exceptions carry secret-free execution_evidence;
    lack of a callback after submission is uncertain, never definitely_not_sent.
    Future live callers MUST register unresolved execution with the existing UI
    cleanup guard before submission and keep that guard after uncertainty.
    """
    from yes_man_policy_mcp_execution import PolicyMcpExecutionPreparation
    if threading.current_thread() is threading.main_thread():
        raise ValueError('Policy MCP execution requires a background worker.')
    if not isinstance(owner,PolicyMcpExecutionPreparation) or context is not owner._context:
        raise ValueError('The original Policy preparation owner and context are required.')
    context.raise_if_cancelled()
    stored=deepcopy(prepared)
    if not callable(on_approval): raise ValueError('The existing terminal approval callback is required.')
    # No inference from tool names, descriptions, model claims or approval-only
    # decisions. dispatch() verifies its private stored preparation and guard.
    canonical=stored['definition']['function']['name']
    message={'tool_calls':[{'type':'function','function':{'name':canonical,
                                                'arguments':deepcopy(stored['arguments'])}}]}
    def submit(completed,adapter):
        return owner.dispatch(stored,current_discovery_metadata,None,completed,
                              schedule=lambda callback:callback(),request_approval=adapter,
                              _diagnostics=_diagnostics)
    response=mcp_tool_response(message,stored['tool_mapping'],'OpenAI compatible',context,
                                on_approval=on_approval,_policy_dispatch_request=submit)
    try: context.raise_if_cancelled()
    except RequestCancelled as error:
        error.execution_evidence={key:response['execution_outcome'].get(key) for key in
                                  ('execution_certainty','response_kind','application_error')}
        raise
    return response['execution_outcome']
