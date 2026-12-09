"""Internal Policy model boundary; not connected to live request routing.

Future trusted Policy orchestration must explicitly import this boundary and
provide its original Policy-bound context. Neither the Standard reply pipeline
nor the deliberately unavailable policy_reply entry point imports it. Importing
this module performs no resolution, model requests or tool execution.
"""
from yes_man_execution_mode import POLICY
from yes_man_request import RequestContext, RequestCancelled
from yes_man_prompt_debugger import trace_role


@trace_role
def _invoke_policy_model(selected_policy, role, request, context):
    """Invoke one role on a future orchestrator's worker, with no replay/fallback.

    Arguments follow invoke_policy_role: selected_policy is the trusted selected
    policy snapshot (policy_id, policy_revision, selection_revision, revision),
    role is default or a supported schema role, and request contains messages
    and optional tool_definitions. The existing controller revalidates the
    snapshot and resolves connection settings; supplied connection data is never
    used as routing authority. No new context is created or rebound here.

    Return the controller's structured success/error outcome. Invalid contexts
    and non-Policy modes fail before importing the controller or initiating I/O.
    RequestCancelled propagates before/after invocation, including failures;
    late results are discarded, not presented as interrupted network operations.
    Worker-only execution and the existing 90-second socket timeout are retained.

    This internal API does not enable user-facing Policy execution, orchestrate
    roles, execute advertised tools, retry, switch modes or persist selection.
    """
    def failure():
        return {'status':'error','text':'','tool_calls':[],
                'error':'An explicit Policy-bound worker request is required.'}

    if not isinstance(context,RequestContext): return failure()
    context.raise_if_cancelled()
    if context.execution_mode!=POLICY: return failure()
    try:
        from yes_man_llm_controller import invoke_policy_role
        context.raise_if_cancelled()
        outcome=invoke_policy_role(selected_policy,role,request,context)
        context.raise_if_cancelled()
        return outcome
    except RequestCancelled:
        raise
    except Exception:
        context.raise_if_cancelled()
        return {'status':'error','text':'','tool_calls':[],
                'error':'Policy invocation could not be completed. No retry was attempted.'}
