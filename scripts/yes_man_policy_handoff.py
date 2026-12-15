"""One-use, request-local handoff from Routing to a downstream Policy path."""
from copy import deepcopy
import hashlib
import json
import threading
import time

from yes_man_policy_budget import MODEL_REQUEST_BUDGET


def _conversation_digest(conversation):
    if type(conversation) is not list or not conversation or len(conversation)>32:
        raise ValueError('Policy handoff conversation is invalid.')
    rows=[]
    for message in conversation:
        if (type(message) is not dict or set(message)!={'role','content'} or
                message['role'] not in ('user','assistant') or type(message['content']) is not str or
                len(message['content'])>16384):
            raise ValueError('Policy handoff conversation is invalid.')
        rows.append({'role':message['role'],'content':message['content']})
    if rows[-1]['role']!='user': raise ValueError('Policy handoff conversation is invalid.')
    encoded=json.dumps(rows,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('utf-8')
    if len(encoded)>32768: raise ValueError('Policy handoff conversation is invalid.')
    return hashlib.sha256(encoded).hexdigest()


class PolicyRequestHandoff:
    """Transfer a completed conversation-routing stage without cloning its state.

    The contract is deliberately one-use and worker-thread bound. It carries no
    connection configuration, credentials, approval, or dispatch capability.
    A validated Routing proposal can be transferred to application-owned
    downstream orchestration. The current read-only consumer accepts only the
    ``conversation`` outcome.
    """
    def __init__(self, *, state, context, policy, capability_projection,
                 ui_discovery_status, routing_stage_id, proposal, conversation):
        from yes_man_request import RequestContext
        from yes_man_policy_state import PolicyRequestState
        from yes_man_policy_tool_registry import checked_policy_capability_projection
        if (not isinstance(state,PolicyRequestState) or not isinstance(context,RequestContext) or
                not state.uses_context(context)):
            raise ValueError('A request-owned Policy state is required for handoff.')
        context.raise_if_cancelled()
        if type(policy) is not dict or set(policy)!={'policy_id','policy_revision','selection_revision','revision'}:
            raise ValueError('A selected-policy revision snapshot is required for handoff.')
        if (type(policy['policy_id']) is not str or type(policy['policy_revision']) is not int or
                type(policy['selection_revision']) is not int or type(policy['revision']) is not dict):
            raise ValueError('A selected-policy revision snapshot is required for handoff.')
        snapshot=state.snapshot()
        if (snapshot['status']!='pending' or snapshot['policy_id']!=policy['policy_id'] or
                snapshot['execution_target'] is not None or snapshot['single_operation_discovery'] or
                snapshot['operation_ledger']['records']):
            raise ValueError('Policy state is incompatible with handoff.')
        if (type(snapshot['remaining']) is not dict or
                type(snapshot['remaining'].get('model_requests')) is not int or
                not 0<=snapshot['remaining']['model_requests']<=MODEL_REQUEST_BUDGET):
            raise ValueError('Policy model budget is incompatible with handoff.')
        if type(proposal) is not dict:
            raise ValueError('A validated Routing proposal is required for handoff.')
        if type(routing_stage_id) is not str or not snapshot['stages']:
            raise ValueError('A completed Routing stage is required for handoff.')
        stage=snapshot['stages'][-1]
        if (stage['id']!=routing_stage_id or stage['role']!='routing' or stage['status']!='completed' or
                stage.get('model_invocation_claimed') is not True or
                stage['costs']!={'model_requests':1,'discovery_requests':0,'mcp_calls':0} or
                stage.get('output')!={'proposal':proposal}):
            raise ValueError('The Routing stage is stale or incompatible with handoff.')
        projection=checked_policy_capability_projection(capability_projection)
        from yes_man_policy_routing import parse_routing_proposal
        if parse_routing_proposal(json.dumps(proposal,ensure_ascii=True,separators=(',',':')),
                                  projection)!=proposal:
            raise ValueError('Routing proposal does not match the captured capability snapshot.')
        if (type(ui_discovery_status) is not dict or
                ui_discovery_status.get('status') not in
                ('complete','empty','in_progress','failed','cancelled','unavailable') or
                set(ui_discovery_status)-{'status','total','completed','failed'} or
                any(type(ui_discovery_status.get(key)) is not int or ui_discovery_status[key]<0
                    for key in ('total','completed','failed') if key in ui_discovery_status)):
            raise ValueError('Policy discovery status is invalid for handoff.')
        contract=snapshot.get('continuation_contract')
        if contract is not None:
            if (type(contract) is not dict or type(contract.get('deadline_monotonic')) not in (int,float) or
                    time.monotonic()>=contract['deadline_monotonic']):
                raise ValueError('Policy workflow deadline is expired or incompatible with handoff.')
        self._state=state
        self._context=context
        self._policy=deepcopy(policy)
        self._projection=projection
        self._discovery_status=deepcopy(ui_discovery_status)
        self._routing_stage_id=routing_stage_id
        self._proposal=deepcopy(proposal)
        self._request_id=snapshot['request_id']
        self._snapshot=snapshot
        self._conversation_digest=_conversation_digest(conversation)
        self._worker=threading.get_ident()
        self._used=False
        self._lock=threading.Lock()

    def _consume(self, *, conversation, selected_policy, context, read_only):
        """Return the original state once, only to its original worker and request."""
        with self._lock:
            if self._used: raise ValueError('Policy handoff is stale or already consumed.')
            self._used=True
        context_check=context is self._context and self._state.uses_context(context)
        policy_check=(type(selected_policy) is dict and
            all(selected_policy.get(key)==self._policy[key] for key in self._policy))
        try:
            digest=_conversation_digest(conversation)
            context.raise_if_cancelled()
            current=self._state.snapshot()
            contract=current.get('continuation_contract')
            deadline_ok=(contract is None or
                         (type(contract) is dict and type(contract.get('deadline_monotonic')) in (int,float) and
                          time.monotonic()<contract['deadline_monotonic']))
            valid=(threading.get_ident()==self._worker and context_check and policy_check and
                   digest==self._conversation_digest and current==self._snapshot and
                   current['request_id']==self._request_id and current['status']=='pending' and
                   deadline_ok and (not read_only or (self._proposal.get('outcome')=='conversation' and
                       contract is None)))
            if not valid: raise ValueError
            return {'state':self._state,'context':self._context,'policy':deepcopy(self._policy),
                    'capability_projection':deepcopy(self._projection),
                    'ui_discovery_status':deepcopy(self._discovery_status),
                    'routing_stage_id':self._routing_stage_id,'request_id':self._request_id,
                    'proposal':deepcopy(self._proposal)}
        except Exception:
            raise ValueError('Policy handoff is stale, foreign, cancelled, or incompatible.') from None

    def consume(self, *, conversation, selected_policy, context):
        """Consume an advisory proposal for an application-owned downstream path."""
        return self._consume(conversation=conversation,selected_policy=selected_policy,
                             context=context,read_only=False)

    def consume_for_read_only(self, *, conversation, selected_policy, context):
        """Consume only a conversation proposal into the read-only orchestrator."""
        return self._consume(conversation=conversation,selected_policy=selected_policy,
                             context=context,read_only=True)
