"""Explicit isolated routing; Standard legacy engine and experimental read-only Policy."""
from yes_man_execution_mode import STANDARD, POLICY, validate_mode
from yes_man_request import RequestContext
from yes_man_prompt_debugger import trace_reply

POLICY_UNAVAILABLE = 'Policy Mode is experimental. MCP execution requires an explicit single-tool request.'


def policy_reply(config, messages, *, context, **capabilities):
    """Worker-only read-only Policy entry; never falls back to Standard."""
    if not isinstance(context,RequestContext) or context.execution_mode!=POLICY:
        raise ValueError('A Policy-bound request context is required.')
    context.raise_if_cancelled()
    if set(capabilities)-{'policy_manual_tool_selected','policy_discovery_metadata','policy_discovery_status',
                         'policy_approval_handler','policy_execution_activity','policy_presentation_handler',
                         'policy_sequence_report_handler'}:
        raise ValueError('Policy read-only chat does not support tool capabilities.')
    presentation_handler=capabilities.get('policy_presentation_handler')
    if presentation_handler is not None and not callable(presentation_handler):
        raise ValueError('Invalid Policy presentation receiver.')
    sequence_report_handler=capabilities.get('policy_sequence_report_handler')
    if sequence_report_handler is not None and not callable(sequence_report_handler):
        raise ValueError('Invalid Policy sequence report receiver.')
    from yes_man_policy_conversation import classify_read_only_policy, orchestrate_read_only_policy, policy_discovery_task
    from yes_man_llm_policy_resolver import resolve_selected_roles
    from yes_man_request import RequestCancelled
    classification=classify_read_only_policy(messages,
        manual_tool_selected=capabilities.get('policy_manual_tool_selected',False))
    from yes_man_policy_operation import (explicit_policy_operation,natural_policy_operation,run_single_policy_operation,
                                         explicit_policy_sequence,run_two_policy_operations)
    sequence=explicit_policy_sequence(messages)
    operation=None if sequence is not None else explicit_policy_operation(messages)
    if sequence is None and operation is None: operation=natural_policy_operation(messages)
    discovery_task=None if sequence is not None else policy_discovery_task(messages)
    if discovery_task is not None or operation is not None or sequence is not None:
        progress=capabilities.get('policy_discovery_status')
        status=progress.get('status') if type(progress) is dict else 'unavailable'
        if status!='complete':
            descriptions={'in_progress':'MCP metadata discovery is still in progress. Its catalog is not complete; submit a new request after it finishes.',
                'failed':'MCP metadata discovery failed for one or more servers. Partial results are not treated as a complete catalog.',
                'empty':'No enabled MCP servers were found for metadata discovery.',
                'cancelled':'MCP metadata discovery was cancelled. Reopen Yes Man to start a new scan.',
                'unavailable':'MCP metadata discovery completion is unavailable. Reopen Yes Man to start a scan.'}
            raise ValueError(descriptions.get(status,descriptions['unavailable'])+' No tool was executed.')
    try:
        resolved=resolve_selected_roles()
        selected={key:resolved[key] for key in
                  ('policy_id','policy_revision','selection_revision','revision')}
        del resolved
    except Exception:
        context.raise_if_cancelled()
        raise ValueError('Selected Policy or its verified model connections are unavailable. Configure LLM Policies.') from None
    context.raise_if_cancelled()
    if sequence is not None:
        outcome=run_two_policy_operations(messages,selected,context,sequence,
            capabilities.get('policy_discovery_metadata'),capabilities.get('policy_approval_handler'),
            capabilities.get('policy_execution_activity'),enabled=True)
    elif operation is not None:
        outcome=run_single_policy_operation(messages,selected,context,operation,
            capabilities.get('policy_discovery_metadata'),capabilities.get('policy_approval_handler'),
            capabilities.get('policy_execution_activity'))
    else:
        ui_status=capabilities.get('policy_discovery_status')
        if (type(ui_status) is not dict or ui_status.get('status') not in
                ('complete','empty','in_progress','failed','cancelled','unavailable') or
                set(ui_status)-{'status','total','completed','failed'} or
                any(type(ui_status.get(key)) is not int or ui_status[key]<0
                    for key in ('total','completed','failed') if key in ui_status)):
            ui_status={'status':'unavailable'}
        from yes_man_policy_tool_registry import project_policy_capabilities_for_discovery
        projection=project_policy_capabilities_for_discovery(
            capabilities.get('policy_discovery_metadata',{}),ui_status)
        discovery_options={'capability_projection':projection,'ui_discovery_status':ui_status,
                           'discovery_metadata':capabilities.get('policy_discovery_metadata')}
        if discovery_task is not None:
            discovery_options.update({'advisory_discovery_task':discovery_task,
                'approval_handler':capabilities.get('policy_approval_handler')})
        outcome=orchestrate_read_only_policy(messages,selected,context,**classification,
            **discovery_options,routing_enabled=discovery_task is None)
    if (sequence is not None and sequence_report_handler is not None and
            (outcome['status'] in ('success','cancelled') or context.is_cancelled())):
        try: sequence_report_handler(outcome['sequence_report'])
        except Exception: pass  # Display failures cannot affect execution or trigger replay.
    context.raise_if_cancelled()
    if outcome['status']=='cancelled': raise RequestCancelled('Request cancelled.')
    if outcome['status']=='success' and outcome.get('route_response') is True:
        return outcome['text']
    if outcome['status']!='success':
        if operation is not None or sequence is not None:
            raise ValueError(outcome.get('error','Single Policy MCP operation failed. No retry was attempted.'))
        if outcome.get('code')=='discovery_unavailable':
            raise ValueError('Advisory MCP discovery needs cached metadata. Discover tools in Settings first. No tool was executed.')
        if outcome.get('code')=='no_eligible_tools':
            raise ValueError('No currently eligible MCP tools are available in the trusted cache. Disabled, unpermitted or stale entries cannot be advertised. No tool was executed.')
        if outcome.get('code')=='read_only_stage_failed':
            from yes_man_policy_conversation import _CONTINUATION_REASONS
            diagnostic=outcome.get('diagnostic',{})
            phase=diagnostic.get('phase')
            reason=diagnostic.get('reason')
            if (phase in ('request_validation','routing','initial_reasoning','stage_transition','advisory_discovery',
                          'answer_reasoning','personality','final_completion') and
                    type(reason) is str and reason in _CONTINUATION_REASONS):
                detail='Read-only Policy conversation failed [phase='+phase+'; reason='+reason
                for key,maximum in (('normalized_text_length',4*1024*1024),
                                    ('tool_call_count',4*1024*1024)):
                    value=diagnostic.get(key)
                    if type(value) is int and 0<=value<=maximum:
                        detail+='; '+key+'='+str(value)
                raise ValueError(detail+']. No retry was attempted.')
        raise ValueError('Read-only Policy conversation could not be completed. No fallback or retry was attempted.')
    if presentation_handler is not None:
        presentation_handler({'factual_answer':outcome['factual_answer'],'execution':outcome.get('execution')})
    return outcome['text']


@trace_reply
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
