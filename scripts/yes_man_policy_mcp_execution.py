"""Fail-closed preparation only: Policy MCP execution is NOT connected.

Policy preparation validates a strict, bounded JSON Schema subset and rejects
all unsupported schema features. This never grants authorization. Required
the existing guarded authorization coordinator is not wired here, so this
module never dispatches.
See docs/yes-man-policy-mcp-dispatch-readiness.md for the inspected interface
contracts. Future Policy integration must request execution-certainty metadata.
"""
from copy import deepcopy
import json
import threading
from uuid import uuid4

from yes_man_request import RequestContext, RequestCancelled
from yes_man_policy_state import PolicyRequestState
from yes_man_policy_discovery import PolicyDiscoverySession
from yes_man_mcp_authorization import _arguments_snapshot
from yes_man_policy_mcp_schema import validate_policy_mcp_arguments


def policy_mcp_dispatch_readiness():
    """Fixed capability declaration, not runtime authorization or a live probe.

    No preparation record can enable dispatch. Future integration must satisfy
    all listed interfaces; no caller-supplied validator or approval Boolean can
    bypass the existing permission/approval coordinator.
    """
    return {'dispatch_enabled':False,'blockers':[
        'policy_authorization_coordination_not_integrated']}


class PolicyMcpExecutionPreparation:
    """Request-scoped, single-use preparation for a future authorized executor.

    prepare(handoff, canonical_name, arguments, current_discovery_metadata)
    accepts only a session-issued, unchanged, current handoff for this state.
    Existing reserved stage MCP capacity is consumed locally per exact tool;
    repeated preparation of that tool is rejected, even after cancellation or
    failure. No budgets are refunded and no work is automatically retried.

    Returns {status: 'prepared', execution_authorized: False,
    schema_validated: True, arguments, definition, tool_mapping, request_id,
    stage_id}. The exact claimed definition is validated; unsupported schemas
    reject rather than bypass checks. This is NOT dispatch-ready: the guarded
    existing approval coordinator integration remains mandatory. No approval
    prompt, tool/model request, subprocess or network operation is performed.

    snapshot() returns fixed structured summaries only, without arguments,
    schemas, results, credentials or connection configuration. Arguments in a
    prepared return are sensitive application data: never log/display them.
    """
    def __init__(self, session, state, context):
        if (not isinstance(session,PolicyDiscoverySession) or not isinstance(state,PolicyRequestState) or
                not isinstance(context,RequestContext) or not state.uses_context(context)):
            raise ValueError('A request-bound Policy discovery session and state are required.')
        context.raise_if_cancelled()
        self._session=session
        self._state=state
        self._context=context
        self._lock=threading.Lock()
        self._outcomes=[]
        self._prepared={}

    def prepare(self, handoff, canonical_name, arguments, current_discovery_metadata):
        context=self._context
        context.raise_if_cancelled()
        with self._lock:
            try:
                proposed=json.loads(_arguments_snapshot(arguments))
                claim=self._session._claim_execution_preparation(self._state,deepcopy(handoff),
                                                                 canonical_name,current_discovery_metadata)
                definition=claim['definition']
                if definition['function']['name']!=canonical_name: raise ValueError
                proposed=validate_policy_mcp_arguments(proposed,definition['function']['parameters'])
                context.raise_if_cancelled()
                self._outcomes.append({'status':'prepared','execution_attempted':False,
                                       'schema_validated':True,
                                       'blocker':'guarded_authorization_dispatch_not_integrated'})
                prepared=dict(claim,status='prepared',execution_authorized=False,
                              schema_validated=True,arguments=proposed,preparation_id=uuid4().hex)
                self._prepared[prepared['preparation_id']]={'prepared':deepcopy(prepared),
                    'handoff':deepcopy(handoff),'canonical_name':canonical_name,
                    'guard_issued':False,'guard_used':False}
                return prepared
            except RequestCancelled:
                self._outcomes.append({'status':'cancelled','execution_attempted':False})
                raise
            except Exception:
                context.raise_if_cancelled()
                self._outcomes.append({'status':'error','execution_attempted':False})
                raise ValueError('Policy MCP preparation is invalid, stale, already claimed, or exceeds its reserved budget.') from None

    def snapshot(self):
        with self._lock:
            return deepcopy(self._outcomes)

    def make_pre_dispatch_guard(self, prepared, current_discovery_metadata):
        """Issue one restricting guard for the EXISTING authorized dispatcher.

        current_discovery_metadata is a trusted zero-argument cache reader, called
        at guard time after approval/initialization, never a model-supplied value.
        The coordinator must still obtain/consume existing user approval and
        enforce permissions. This guard cannot authorize, dispatch, retry, or
        enable Policy execution. A used/rejected guard is never reusable.
        """
        context=self._context
        context.raise_if_cancelled()
        with self._lock:
            if type(prepared) is not dict or not callable(current_discovery_metadata):
                raise ValueError('A current prepared call and trusted discovery reader are required.')
            record=self._prepared.get(prepared.get('preparation_id'))
            if record is None or record['guard_issued'] or record['prepared']!=prepared:
                raise ValueError('Policy preparation is stale, unknown, or already guarded.')
            record['guard_issued']=True

        def guard(canonical_name, arguments, mapping, supplied_context, authorization):
            with self._lock:
                if record['guard_used']: raise ValueError('Policy dispatch guard is already consumed.')
                # Burn before any recheck, including cancellation or uncertainty.
                record['guard_used']=True
                try:
                    context.raise_if_cancelled()
                    stored=record['prepared']
                    if (supplied_context is not context or canonical_name!=record['canonical_name'] or
                            mapping!=stored['tool_mapping'] or
                            _arguments_snapshot(arguments)!=_arguments_snapshot(stored['arguments'])):
                        raise ValueError
                    binding=stored['tool_mapping'][canonical_name]
                    if authorization!=binding: raise ValueError
                    claim=self._session._claim_execution_preparation(self._state,record['handoff'],
                        canonical_name,current_discovery_metadata(),_recheck=True)
                    if any(claim[key]!=stored[key] for key in ('definition','tool_mapping','request_id','stage_id')):
                        raise ValueError
                    validate_policy_mcp_arguments(arguments,claim['definition']['function']['parameters'])
                    context.raise_if_cancelled()
                    self._outcomes.append({'status':'guard_passed','execution_attempted':False})
                    return True
                except RequestCancelled:
                    raise
                except Exception:
                    context.raise_if_cancelled()
                    raise ValueError('Policy pre-dispatch continuity could not be confirmed.') from None
        return guard
