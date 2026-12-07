"""Reference-only policy management, with no UI, credentials, or execution.

All operations hold a current verified connection snapshot. Lock order remains
profiles -> registry -> policies. No resolver credential projection is called.
Every mutation requires the policy revision observed by the management caller;
an optional catalog revision also protects a previously displayed connection
selection. No stale edit is retried and no policy is activated automatically.
"""
from contextlib import contextmanager

import yes_man_llm_identity as identities
import yes_man_llm_policy as schema
import yes_man_llm_policy_store as store

_EDITABLE = frozenset(('name', 'default_llm', 'roles'))


@contextmanager
def _context(expected_catalog_revision):
    with identities._snapshot(expected_catalog_revision) as (directory, source, registry, revision):
        connections = identities._catalog_records(source, registry)
        identifiers = store._catalog([row['id'] for row in connections])
        yield directory, identifiers, connections, revision


def _result(document, connections, revision):
    """Only reference-only policies and whitelisted catalog metadata leave here."""
    return dict(document, connections=[dict(row) for row in connections], catalog_revision=dict(revision))


def _index(policies, policy_id):
    if type(policy_id) is not str or not policy_id:
        raise ValueError('LLM policy is unavailable.')
    index = next((i for i, row in enumerate(policies) if row['id'] == policy_id), None)
    if index is None: raise ValueError('LLM policy is unavailable.')
    return index


def _write(change, *, expected_revision, expected_catalog_revision):
    with _context(expected_catalog_revision) as (directory, identifiers, connections, revision):
        document = store._mutate(directory, identifiers, lambda rows: change(rows, identifiers),
                                 expected_revision=expected_revision)
        return _result(document, connections, revision)


def list_policies():
    """Return {schema_version, revision, policies, connections, catalog_revision}.

    Policies are ordered by immutable policy ID. Connections contain only id,
    record_id and display_name. No source configuration or secrets are returned.
    Structurally valid unavailable references remain visible for read-only
    inspection; compare exact IDs with connections. Corrupt storage still fails
    closed. This does not repair/rebind references or weaken mutation/resolution
    validation, which continues requiring every reference to be available.
    """
    with _context(None) as (directory, identifiers, connections, revision):
        with store._exclusive(directory):
            return _result(store._read(directory, identifiers, allow_unavailable=True), connections, revision)


def create(policy, *, expected_revision, expected_catalog_revision=None):
    """Create one explicit version-1 policy and return the new management view.

    The caller supplies its stable policy ID; duplicate IDs reject. Every model
    reference must be in the current verified catalog, never a display name.
    """
    def change(rows, identifiers):
        normalized = schema.validate_policy(policy, identifiers)
        if any(row['id'] == normalized['id'] for row in rows):
            raise ValueError('LLM policy ID already exists.')
        rows.append(normalized)
    return _write(change, expected_revision=expected_revision,
                  expected_catalog_revision=expected_catalog_revision)


def update(policy_id, changes, *, expected_revision, expected_catalog_revision=None):
    """Patch name/default_llm/roles only; retain immutable ID and schema version.

    A supplied roles object replaces the role assignments; omitted roles remain
    unchanged. Missing assignments inherit the default under the pure schema.
    Invalid explicit assignments never inherit or silently switch connections.
    """
    if type(changes) is not dict or set(changes)-_EDITABLE:
        raise ValueError('Policy edits accept only name, default_llm and roles.')
    patch = dict(changes)
    if type(patch.get('roles')) is dict: patch['roles'] = dict(patch['roles'])
    def change(rows, identifiers):
        index = _index(rows, policy_id)
        merged = dict(rows[index], **patch)
        rows[index] = schema.validate_policy(merged, identifiers)
    return _write(change, expected_revision=expected_revision,
                  expected_catalog_revision=expected_catalog_revision)


def rename(policy_id, name, *, expected_revision, expected_catalog_revision=None):
    """Change only a policy display name through the same guarded update path."""
    return update(policy_id, {'name': name}, expected_revision=expected_revision,
                  expected_catalog_revision=expected_catalog_revision)


def delete(policy_id, *, expected_revision, expected_catalog_revision=None):
    """Delete only the selected exact ID; preserve all other policy records."""
    def change(rows, _identifiers):
        del rows[_index(rows, policy_id)]
    return _write(change, expected_revision=expected_revision,
                  expected_catalog_revision=expected_catalog_revision)
