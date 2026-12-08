"""Fail-closed preparation only: Policy MCP execution is NOT connected.

The current MCP authorization layer validates JSON compatibility, not arbitrary
MCP JSON Schema constraints. No schema-complete argument validator is available
at this boundary. Calling the execution coordinator without that check would
bypass this increment's required safeguard, so this module never dispatches.
See docs/yes-man-policy-mcp-dispatch-readiness.md for the inspected interface
gaps. Generic coordinator errors cannot establish whether tools/call was sent.
"""
from copy import deepcopy
import json
import threading

from yes_man_request import RequestContext, RequestCancelled
from yes_man_policy_state import PolicyRequestState
from yes_man_policy_discovery import PolicyDiscoverySession
from yes_man_mcp_authorization import _arguments_snapshot


def policy_mcp_dispatch_readiness():
    """Fixed capability declaration, not runtime authorization or a live probe.

    No preparation record can enable dispatch. Future integration must satisfy
    all listed interfaces; no caller-supplied validator or approval Boolean can
    bypass the existing permission/approval coordinator.
    """
    return {'dispatch_enabled':False,'blockers':[
        'trusted_schema_argument_validation_missing',
        'request_bound_pre_dispatch_guard_missing',
        'execution_certainty_outcome_missing']}


class PolicyMcpExecutionPreparation:
    """Request-scoped, single-use preparation for a future authorized executor.

    prepare(handoff, canonical_name, arguments, current_discovery_metadata)
    accepts only a session-issued, unchanged, current handoff for this state.
    Existing reserved stage MCP capacity is consumed locally per exact tool;
    repeated preparation of that tool is rejected, even after cancellation or
    failure. No budgets are refunded and no work is automatically retried.

    Returns {status: 'prepared', execution_authorized: False,
    schema_validated: False, arguments, definition, tool_mapping, request_id,
    stage_id}. This is NOT dispatch-ready: full trusted-schema validation and
    existing approval coordinator integration remain mandatory. No approval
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

    def prepare(self, handoff, canonical_name, arguments, current_discovery_metadata):
        context=self._context
        context.raise_if_cancelled()
        with self._lock:
            try:
                proposed=json.loads(_arguments_snapshot(arguments))
                claim=self._session._claim_execution_preparation(self._state,deepcopy(handoff),
                                                                 canonical_name,current_discovery_metadata)
                context.raise_if_cancelled()
                self._outcomes.append({'status':'prepared','execution_attempted':False,
                                       'blocker':'schema_validation_and_authorization_dispatch_not_integrated'})
                return dict(claim,status='prepared',execution_authorized=False,
                            schema_validated=False,arguments=proposed)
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
