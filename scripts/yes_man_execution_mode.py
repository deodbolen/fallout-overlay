"""Pure execution-mode configuration contract; no persistence or live routing.

Accepting the reserved policy value does not activate an experimental runner.
Future callers must bind a resolved value to one request before starting work.
"""

STANDARD='standard'
POLICY='policy'
EXECUTION_MODES=(STANDARD,POLICY)
DEFAULT_MODE=STANDARD


def validate_mode(value):
    """Return an exact supported string; never coerce, trim, or default errors."""
    if type(value) is not str or value not in EXECUTION_MODES:
        raise ValueError('Execution mode must be exactly standard or policy.')
    return value


def resolve_mode(configuration):
    """Resolve execution_mode from a dict; only an absent field defaults.

    Legacy dictionaries may contain unrelated settings; none affect resolution
    or appear in the return value. Null/non-object documents fail closed.
    """
    if not isinstance(configuration,dict):
        raise ValueError('Execution-mode configuration must be an object.')
    if 'execution_mode' not in configuration:
        return DEFAULT_MODE
    return validate_mode(configuration['execution_mode'])


def validate_config(document):
    """Return a new minimal mode-only document for future isolated persistence.

    Unknown fields are rejected, including LLM credentials and profiles. No
    file is read/written and no request or mode transition is initiated.
    """
    if not isinstance(document,dict) or set(document)-{'execution_mode'}:
        raise ValueError('Execution-mode document accepts only execution_mode.')
    return {'execution_mode':resolve_mode(document)}
