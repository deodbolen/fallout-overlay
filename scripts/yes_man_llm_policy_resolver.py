"""Trusted read-only policy-to-connection resolution, never model execution.

Results contain credentials at the final internal boundary. Never log/display
them or pass them as model messages. Catalogs remain secret-free metadata.
"""
import yes_man_llm_identity as identities
import yes_man_llm_policy as schema
import yes_man_llm_policy_store as store


def _resolve(policy, role, document, registry, revision):
    available = [row['id'] for row in identities._catalog_records(document, registry)]
    normalized = schema.validate_policy(policy, available)
    selected = schema.resolve_role(normalized, role)
    result = identities._resolve(document, registry, revision, selected)
    return dict(result, policy_id=normalized['id'], role=role)


def resolve_role(policy, role, *, expected_revision=None):
    """Resolve a caller-owned policy snapshot against ONE current protected view.

    Return {id, record_id, display_name, connection, revision, policy_id, role}.
    Validate every reference before resolving; invalid explicit roles never
    inherit the default. No policy loading, mutation, or request execution.
    """
    with identities._snapshot(expected_revision) as (_, document, registry, revision):
        return _resolve(policy, role, document, registry, revision)


def resolve_saved_role(policy_id, role, *, expected_revision=None, expected_policy_revision=None):
    """Resolve a stored policy and role without changing any persisted record.

    Lock order is profiles -> registry -> policies. Return the same structure as
    resolve_role plus policy_revision. Optional revisions reject stale choices;
    absent preconditions mean a fresh lookup, never cached credentials/fallback.
    """
    if type(policy_id) is not str or not policy_id:
        raise ValueError('LLM policy is unavailable.')
    if expected_policy_revision is not None and (type(expected_policy_revision) is not int or expected_policy_revision < 0):
        raise ValueError('Invalid LLM policy snapshot.')
    with identities._snapshot(expected_revision) as (directory, document, registry, revision):
        with store._exclusive(directory):
            available = [row['id'] for row in identities._catalog_records(document, registry)]
            policies = store._read(directory, available)
            if expected_policy_revision is not None and policies['revision'] != expected_policy_revision:
                raise ValueError('LLM policy changed; reload before resolving.')
            policy = next((row for row in policies['policies'] if row['id'] == policy_id), None)
            if policy is None: raise ValueError('LLM policy is unavailable.')
            result = _resolve(policy, role, document, registry, revision)
            return dict(result, policy_revision=policies['revision'])


def resolve_selected_roles(*, expected_revision=None, expected_policy_revision=None,
                           expected_selection_revision=None):
    """Resolve the selected policy's default and four roles in ONE locked view.

    Return {policy_id, policy_revision, selection_revision, revision, roles}.
    roles maps default/reasoning/personality/tool_discovery/tool_execution to
    independently owned {id, record_id, display_name, connection, revision,
    inherited} records. Connection includes secrets: INTERNAL USE ONLY; never
    log, display, persist or send the returned configuration as model content.

    Optional expected revisions reject stale request preparation. Missing
    assignments inherit only the validated policy default; missing selection,
    unavailable identities and invalid explicit references never fall back.
    No recovery, configuration mutation, network request or mode activation.
    Lock files use existing conventions; locks cover profiles -> registry ->
    policies, including selection reads protected by that same policy lock.
    """
    from yes_man_llm_policy_management import _selection
    try:
        for value in (expected_policy_revision,expected_selection_revision):
            if value is not None and (type(value) is not int or value<0):
                raise ValueError
        with identities._snapshot(expected_revision) as (directory,document,registry,revision):
            with store._exclusive(directory):
                selection=_selection(directory)
                if selection['policy_id'] is None: raise ValueError
                if (expected_selection_revision is not None and
                        selection['revision']!=expected_selection_revision):
                    raise ValueError
                available=[row['id'] for row in identities._catalog_records(document,registry)]
                policies=store._read(directory,available,allow_unavailable=True)
                if expected_policy_revision is not None and policies['revision']!=expected_policy_revision:
                    raise ValueError
                policy=next((row for row in policies['policies'] if row['id']==selection['policy_id']),None)
                normalized=schema.validate_policy(policy,available)
                roles={}
                for role in ('default',*schema.ROLES):
                    reference=(normalized['default_llm'] if role=='default'
                               else schema.resolve_role(normalized,role))
                    # Reuse final trusted configuration validation/credential
                    # projection only after current reciprocal binding checks.
                    resolved=identities._resolve(document,registry,revision,reference)
                    roles[role]=dict(resolved,inherited=role!='default' and role not in normalized['roles'])
                return {'policy_id':normalized['id'],'policy_revision':policies['revision'],
                        'selection_revision':selection['revision'],'revision':dict(revision),'roles':roles}
    except Exception:
        # Do not expose parser, connection, path or credential-bearing details.
        raise ValueError('Selected LLM policy configuration is unavailable, invalid, or changed.') from None
