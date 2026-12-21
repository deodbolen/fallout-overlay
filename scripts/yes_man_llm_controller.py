"""Worker-only role invocation; deliberately disconnected from live routing."""
from copy import deepcopy
import threading

from yes_man_request import RequestContext, RequestCancelled
from yes_man_llm_policy import ROLES
from yes_man_llm_policy_resolver import resolve_selected_roles
from yes_man_llm_invocation import invoke_role_model


def invoke_policy_role(selected_policy, role, request, context):
    """Resolve and invoke one role exactly once in the caller's worker thread.

    selected_policy supplies policy_id, policy_revision, selection_revision and
    revision from resolve_selected_roles(). Additional fields (including roles)
    are ignored; caller-provided connections never determine the destination.
    role is 'default' or an existing schema role. request uses the adapter's
    {messages, tool_definitions?, tool_choice?, structured_output?, json_schema?} contract.
    Named choice is allowed only for Tool Execution. structured_output is an
    application-owned enum passed unchanged to the provider adapter; no model
    output can select or modify it. context must be a RequestContext.

    Revalidate all snapshot guards and the exact selected immutable policy ID
    before choosing its role. Explicit assignments override the policy default;
    invalid assignments fail rather than inherit. No selection/config mutation,
    orchestration, tool execution, retries, fallback or mode activation occurs.

    Return the adapter's structured success/error result. Resolution and caller
    errors use {status: 'error', text: '', tool_calls: [], error: fixed text}.
    RequestCancelled propagates; a response arriving after cancellation is
    discarded. The existing 90-second socket timeout remains unchanged; network
    I/O is not forcibly interrupted. Main-thread calls are rejected before I/O.
    Never log/display the resolved connection or policy snapshot with secrets.
    """
    def failure(message):
        return {'status':'error','text':'','tool_calls':[],'error':message}

    if not isinstance(context,RequestContext):
        return failure('A valid request cancellation context is required.')
    try:
        context.raise_if_cancelled()
        if threading.current_thread() is threading.main_thread():
            return failure('Role invocation must run in a background worker.')
        if type(role) is not str or role not in ('default',*ROLES):
            return failure('Unsupported model role.')
        if type(request) is dict and 'tool_choice' in request and role!='tool_execution':
            return failure('Named tool choice is reserved for explicit Tool Execution proposals.')
        if (type(request) is dict and
                ('json_schema' in request or request.get('structured_output')=='json_schema') and role!='routing'):
            return failure('JSON Schema output is reserved for the Policy Routing role.')
        fields=('policy_id','policy_revision','selection_revision','revision')
        if type(selected_policy) is not dict or any(key not in selected_policy for key in fields):
            return failure('A selected policy snapshot is required.')
        snapshot={key:deepcopy(selected_policy[key]) for key in fields}
        if type(snapshot['policy_id']) is not str or not snapshot['policy_id']:
            raise ValueError
        for key in ('policy_revision','selection_revision'):
            if type(snapshot[key]) is not int or snapshot[key]<0: raise ValueError
        if type(snapshot['revision']) is not dict: raise ValueError
        request_snapshot=deepcopy(request)
        resolved=resolve_selected_roles(expected_revision=snapshot['revision'],
                                        expected_policy_revision=snapshot['policy_revision'],
                                        expected_selection_revision=snapshot['selection_revision'])
        if resolved['policy_id']!=snapshot['policy_id']: raise ValueError
        if role=='routing':
            routing=resolved['roles']['routing']['connection']
            if type(routing) is not dict or 'structured_output' not in routing:
                raise ValueError
            capability=routing['structured_output']
            if (capability is not None and
                    (type(capability) is not str or capability not in ('json_object','json_schema'))):
                raise ValueError
            if routing.get('protocol')=='Ollama' and capability is not None:
                raise ValueError
            supplied=request_snapshot.get('structured_output') if type(request_snapshot) is dict else None
            if (capability=='json_object' and supplied!='json_object') or (
                    capability is None and type(request_snapshot) is dict and
                    'structured_output' in request_snapshot):
                raise ValueError
            if capability=='json_schema':
                has_schema=type(request_snapshot) is dict and 'json_schema' in request_snapshot
                if (supplied not in (None,'json_schema') or
                        (supplied=='json_schema') != has_schema):
                    raise ValueError
            elif type(request_snapshot) is dict and 'json_schema' in request_snapshot:
                raise ValueError
        context.raise_if_cancelled()
        outcome=invoke_role_model(resolved['roles'][role],request_snapshot,context)
        context.raise_if_cancelled()
        return outcome
    except RequestCancelled:
        raise
    except Exception:
        context.raise_if_cancelled()
        return failure('Policy role invocation is unavailable, invalid, or changed. No retry was attempted.')
