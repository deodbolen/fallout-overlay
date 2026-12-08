"""Explicit isolated routing; Standard legacy engine and experimental read-only Policy."""
from yes_man_execution_mode import STANDARD, POLICY, validate_mode
from yes_man_request import RequestContext

POLICY_UNAVAILABLE = 'Policy Mode is experimental and read-only. Tool execution is unavailable.'


def policy_reply(config, messages, *, context, **capabilities):
    """Worker-only read-only Policy entry; never falls back to Standard."""
    if not isinstance(context,RequestContext) or context.execution_mode!=POLICY:
        raise ValueError('A Policy-bound request context is required.')
    context.raise_if_cancelled()
    if set(capabilities)-{'policy_manual_tool_selected','policy_discovery_metadata'}:
        raise ValueError('Policy read-only chat does not support tool capabilities.')
    from yes_man_policy_conversation import classify_read_only_policy, orchestrate_read_only_policy, policy_discovery_task
    from yes_man_llm_policy_resolver import resolve_selected_roles
    from yes_man_request import RequestCancelled
    classification=classify_read_only_policy(messages,
        manual_tool_selected=capabilities.get('policy_manual_tool_selected',False))
    try:
        resolved=resolve_selected_roles()
        selected={key:resolved[key] for key in
                  ('policy_id','policy_revision','selection_revision','revision')}
        del resolved
    except Exception:
        context.raise_if_cancelled()
        raise ValueError('Selected Policy or its verified model connections are unavailable. Configure LLM Policies.') from None
    context.raise_if_cancelled()
    discovery_task=policy_discovery_task(messages)
    discovery_options=({'advisory_discovery_task':discovery_task,
                        'discovery_metadata':capabilities.get('policy_discovery_metadata')}
                       if discovery_task is not None else {})
    outcome=orchestrate_read_only_policy(messages,selected,context,**classification,**discovery_options)
    context.raise_if_cancelled()
    if outcome['status']=='cancelled': raise RequestCancelled('Request cancelled.')
    if outcome['status']!='success':
        if outcome.get('code')=='discovery_unavailable':
            raise ValueError('Advisory MCP discovery needs cached metadata. Discover tools in Settings first. No tool was executed.')
        raise ValueError('Read-only Policy conversation could not be completed. No fallback or retry was attempted.')
    return outcome['text']


def execute_request(config, messages, *, context, **capabilities):
    """Execute one bound request; propagate failures without fallback or replay.

    Standard calls the original reply engine once with the exact supplied
    context and inputs. Mode storage is never consulted during execution.
    """
    if not isinstance(context, RequestContext):
        raise ValueError('A bound Yes Man request context is required.')
    mode = validate_mode(context.execution_mode)
    context.raise_if_cancelled()
    if mode == STANDARD:
        import yes_man
        response = yes_man.reply(config, messages, context=context, **capabilities)
    elif mode == POLICY:
        response = policy_reply(config, messages, context=context, **capabilities)
    context.raise_if_cancelled()
    return response
