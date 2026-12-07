"""Explicit request routing only; no storage, fallback, retries, or Policy engine."""
from yes_man_execution_mode import STANDARD, POLICY, validate_mode
from yes_man_request import RequestContext

POLICY_UNAVAILABLE = 'Policy Mode is not yet available for execution.'


def policy_reply(config, messages, *, context, **capabilities):
    """Reserved, unavailable Policy entry point. Never starts model/tool work."""
    context.raise_if_cancelled()
    raise ValueError(POLICY_UNAVAILABLE)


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
