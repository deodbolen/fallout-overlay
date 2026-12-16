"""Pure trusted transition planning and bookkeeping-only role dispatch."""
from yes_man_policy_state import PolicyRequestState


def plan_next_stage(snapshot, outcome):
    """Plan from a state.snapshot() and an APPLICATION-CLASSIFIED stage outcome.

    outcome is {request_id, stage_id, decision, mcp_calls?}. stage_id is None
    initially, otherwise the latest completed stage token. Decisions are trusted
    application facts, NEVER raw model routing suggestions or output fields:
    initial routing/simple_chat/reason/explicit_operation; routing
    routing_conversation/routing_action_proposal; reasoning answer/need_tools/need_reasoning;
    discovery tools_selected/propose_tool/no_tools/need_reasoning; execution
    answer/need_reasoning/need_tools; personality final.

    tools_selected requires a positive trusted mcp_calls count. Reserving that
    count is bookkeeping only, not permission, a dispatch command, or approval.
    Future handoff code must validate actual calls and enforce authorization.
    propose_tool reserves only a Tool Execution model request, with zero MCP
    capacity; it cannot authorize or reserve an actual tool operation.
    Initial explicit_operation is application-owned and requires the state's
    exact single-operation target and one remaining MCP call. It starts real
    discovery without manufacturing a completed reasoning stage or evidence.
    natural_operation requires a request-local single_operation_discovery flag,
    one discovery attempt and one MCP allowance; the exact target is bound once
    from a completed single selection before the existing receipt-backed handoff.

    Returns {status: ready, stage, role, costs} or {status: completed}.
    Invalid/stale/terminal outcomes and exhausted budgets raise fixed ValueError.
    No mutation, invocation, inferred routing, retries or tool replay occurs.
    Every non-final model stage reserves room for a personality/final request.
    """
    try:
        if type(snapshot) is not dict or snapshot['status']!='pending': raise ValueError
        if type(outcome) is not dict or set(outcome)-{'request_id','stage_id','decision','mcp_calls','operation_id'}:
            raise ValueError
        if outcome['request_id']!=snapshot['request_id']: raise ValueError
        stages=snapshot['stages']
        last=stages[-1] if stages else None
        if outcome['stage_id']!=(last['id'] if last else None): raise ValueError
        if last is not None and last['status']!='completed': raise ValueError
        decision=outcome['decision']
        if type(decision) is not str: raise ValueError
        previous=last['role'] if last else None
        operation_id=outcome.get('operation_id')
        if decision=='routing':
            if (last is not None or operation_id is not None or 'mcp_calls' in outcome or
                    snapshot.get('execution_target') is not None or
                    snapshot.get('single_operation_discovery') is True or
                    snapshot.get('operation_ledger',{}).get('records')):
                raise ValueError
        if decision=='explicit_operation':
            from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
            import re
            target=snapshot.get('execution_target')
            if (last is not None or type(target) is not str or
                    re.fullmatch(MCP_TOOL_ALIAS_PATTERN,target) is None or
                    type(snapshot['remaining']['mcp_calls']) is not int or
                    snapshot['remaining']['mcp_calls']!=1): raise ValueError
        if decision=='natural_operation':
            if (last is not None or snapshot.get('single_operation_discovery') is not True or
                    snapshot.get('execution_target') is not None or
                    type(snapshot['remaining']['mcp_calls']) is not int or snapshot['remaining']['mcp_calls']!=1 or
                    snapshot['remaining']['discovery_requests']!=1): raise ValueError
        if decision=='routing_conversation':
            if (previous!='routing' or operation_id is not None or 'mcp_calls' in outcome or
                    snapshot.get('execution_target') is not None or
                    snapshot.get('single_operation_discovery') is True or
                    snapshot.get('operation_ledger',{}).get('records') or
                    snapshot.get('continuation_contract') is not None or
                    last.get('output')!={'proposal':{'outcome':'conversation'}} or
                    last.get('model_invocation_claimed') is not True or
                    last.get('costs')!={'model_requests':1,'discovery_requests':0,'mcp_calls':0}):
                raise ValueError
        if decision=='routing_action_proposal':
            proposal=last.get('output',{}).get('proposal') if last is not None else None
            if (previous!='routing' or operation_id is not None or 'mcp_calls' in outcome or
                    snapshot.get('execution_target') is not None or
                    snapshot.get('single_operation_discovery') is True or
                    snapshot.get('operation_ledger',{}).get('records') or
                    snapshot.get('continuation_contract') is not None or
                    type(proposal) is not dict or proposal.get('outcome')!='action_proposal' or
                    last.get('model_invocation_claimed') is not True or
                    last.get('costs')!={'model_requests':1,'discovery_requests':0,'mcp_calls':0}):
                raise ValueError
        transitions={None:{'routing':'routing','simple_chat':'personality','reason':'reasoning',
                           'explicit_operation':'tool_discovery','natural_operation':'tool_discovery'},
                     'routing':{'routing_conversation':'reasoning',
                                'routing_action_proposal':'tool_execution'},
                     'reasoning':{'answer':'personality','need_tools':'tool_discovery','need_reasoning':'reasoning'},
                     'tool_discovery':{'tools_selected':'tool_execution','propose_tool':'tool_execution',
                                       'no_tools':'personality','need_reasoning':'reasoning'},
                     'tool_execution':{'answer':'personality','need_reasoning':'reasoning','need_tools':'tool_discovery'},
                     'personality':{'final':None}}
        if previous not in transitions or decision not in transitions[previous]: raise ValueError
        role=transitions[previous][decision]
        if role is None:
            if 'mcp_calls' in outcome: raise ValueError
            return {'status':'completed'}
        calls=outcome.get('mcp_calls',0)
        if type(calls) is not int or calls<0: raise ValueError
        if (decision=='tools_selected' and calls<1) or (decision!='tools_selected' and calls!=0):
            raise ValueError
        costs={'model_requests':1,'discovery_requests':int(role=='tool_discovery'),
               'mcp_calls':calls}
        remaining=snapshot['remaining']
        model_headroom=remaining['model_requests']
        if operation_id is not None:
            from yes_man_policy_continuation_gate import operation_heads
            contract=snapshot.get('continuation_contract')
            if type(contract) is not dict or contract.get('execution_enabled') is not True: raise ValueError
            operation=next(row for row in operation_heads(snapshot) if row['operation_id']==operation_id)
            remaining=dict(operation['continuation_reservation']['costs'])
            for prior in stages:
                if prior.get('operation_id')==operation_id:
                    for key,cost in prior['costs'].items(): remaining[key]-=cost
            model_headroom+=remaining['model_requests']
        if any(type(remaining[key]) is not int or remaining[key]<cost for key,cost in costs.items()):
            raise ValueError
        if role!='personality' and model_headroom<2: raise ValueError
        return {'status':'ready','stage':role+'_'+str(len(stages)+1),'role':role,'costs':costs}
    except Exception:
        raise ValueError('Policy transition is invalid, terminal, stale, or exceeds its budget.') from None


def dispatch_next_stage(state, outcome):
    """Reserve a planned stage on the SAME state; never call a model or tool.

    Returns the plan plus stage_id and request_id, or marks a completed final
    response terminal and returns {status: completed, request_id}. The state's
    atomic snapshot precondition rejects races instead of replaying a plan.
    Trusted callers classify outcomes; model-provided suggestions have no
    authority here. Failed stages are terminal and are never rescheduled.
    """
    if not isinstance(state,PolicyRequestState):
        raise ValueError('A request-local Policy state is required.')
    snapshot=state.snapshot()
    plan=plan_next_stage(snapshot,outcome)
    if plan['status']=='completed':
        state.finish(expected_snapshot=snapshot)
        return dict(plan,request_id=snapshot['request_id'])
    options={'operation_id':outcome['operation_id']} if 'operation_id' in outcome else {}
    token=state.begin_stage(plan['stage'],plan['role'],**plan['costs'],expected_snapshot=snapshot,**options)
    return dict(plan,stage_id=token,request_id=snapshot['request_id'])
