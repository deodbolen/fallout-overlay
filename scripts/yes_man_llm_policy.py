"""Pure versioned LLM policies: references only, never connection configuration.

No imports from the application, persistence, UI, model clients, or MCP. Adding
a future supported role requires an explicit vocabulary/schema change; accepting
a role never enables orchestration or grants tool execution permissions.
"""
import re

SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = frozenset((1, 2))
_V1_ROLES = ('reasoning', 'personality', 'tool_discovery', 'tool_execution')
ROLES = (*_V1_ROLES, 'routing')
_FIELDS = frozenset(('schema_version', 'id', 'name', 'default_llm', 'roles'))
_REQUIRED = _FIELDS - {'roles'}
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')


def _text(value, limit):
    return (type(value) is str and 1 <= len(value) <= limit and
            value == value.strip() and value.isprintable())


def _reference(value):
    # Existing saved connection identities are exact, case-sensitive profile
    # names (1–64 printable characters), not provider model IDs or endpoints.
    if not _text(value, 64):
        raise ValueError('Invalid LLM configuration reference.')
    return value


def _identifiers(llm_ids):
    if type(llm_ids) not in (list, tuple, set, frozenset):
        raise ValueError('Supply only saved LLM configuration identifiers.')
    identifiers = set()
    for value in llm_ids:
        reference = _reference(value)
        if reference in identifiers:
            raise ValueError('Duplicate LLM configuration identifiers.')
        identifiers.add(reference)
    return identifiers


def _validated(policy, identifiers=None):
    if type(policy) is not dict or not _REQUIRED <= policy.keys() or set(policy)-_FIELDS:
        raise ValueError('Invalid LLM policy fields.')
    version = policy['schema_version']
    if type(version) is not int or version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError('Unsupported LLM policy schema version.')
    if type(policy['id']) is not str or _ID.fullmatch(policy['id']) is None:
        raise ValueError('Invalid LLM policy ID.')
    if not _text(policy['name'], 128):
        raise ValueError('Invalid LLM policy name.')
    default = _reference(policy['default_llm'])
    roles = policy.get('roles', {})
    if type(roles) is not dict:
        raise ValueError('LLM policy roles must be an object.')
    supported_roles = _V1_ROLES if version == 1 else ROLES
    if any(type(role) is not str or role not in supported_roles for role in roles):
        raise ValueError('Unsupported LLM policy role.')
    normalized_roles = {role: _reference(roles[role]) for role in ROLES if role in roles}
    if identifiers is not None and any(reference not in identifiers
                                      for reference in (default, *normalized_roles.values())):
        raise ValueError('LLM policy references an unavailable saved configuration.')
    # Version-1 input is accepted as a compatibility format, then normalized
    # in memory to the current shape. Reads do not persist this normalization;
    # an explicit store save writes the normalized version-2 record.
    return {'schema_version': SCHEMA_VERSION, 'id': policy['id'], 'name': policy['name'],
            'default_llm': default, 'roles': normalized_roles}


def validate_policy(policy, llm_ids):
    """Return an independent policy, checking all references against llm_ids.

    llm_ids is a list/tuple/set/frozenset of saved configuration identifiers only,
    never profile dictionaries. No coercion, model inference, or fallback occurs.
    """
    return _validated(policy, _identifiers(llm_ids))


def validate_policies(policies, llm_ids):
    """Validate a list of policies and reject duplicate exact policy IDs."""
    if type(policies) is not list:
        raise ValueError('LLM policies must be an array.')
    identifiers = _identifiers(llm_ids)
    result = []
    seen = set()
    for policy in policies:
        normalized = _validated(policy, identifiers)
        if normalized['id'] in seen:
            raise ValueError('Duplicate LLM policy IDs.')
        seen.add(normalized['id'])
        result.append(normalized)
    return result


def resolve_role(policy, role):
    """Return an exact LLM reference: explicit assignment or required default.

    Recheck the policy structure, but perform no catalog lookup. The caller must
    first validate against its current saved identifiers using validate_policy().
    A resolved reference is not credentials, availability proof, or execution
    authority. Unknown roles and malformed explicit assignments always fail.
    """
    if type(role) is not str or role not in ROLES:
        raise ValueError('Unsupported LLM policy role.')
    normalized = _validated(policy)
    return normalized['roles'].get(role, normalized['default_llm'])


def implicit_policy(llm_id, llm_ids):
    """Represent an identified legacy single connection without migration/I/O.

    The caller supplies its trusted connection identity and identifier catalog;
    no selected profile/model is read, guessed, created, or changed. The fixed
    policy ID describes an ephemeral compatibility view, not a persisted entry.
    """
    return validate_policy({'schema_version': SCHEMA_VERSION, 'id': 'legacy-single-model',
                            'name': 'Legacy single model', 'default_llm': llm_id}, llm_ids)
