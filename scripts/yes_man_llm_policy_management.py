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
_SELECTION_FILE = 'yes-man-llm-policy-selection.json'


def _selection(directory):
    try:
        document=identities._read_json(directory/_SELECTION_FILE)
        if document is None: return {'schema_version':1,'revision':0,'policy_id':None}
        if (set(document)!={'schema_version','revision','policy_id'} or
                type(document['schema_version']) is not int or document['schema_version']!=1 or
                type(document['revision']) is not int or document['revision']<0 or
                type(document['policy_id']) is not str or schema._ID.fullmatch(document['policy_id']) is None):
            raise ValueError
        return document
    except (OSError,ValueError,TypeError,RecursionError):
        raise ValueError('Invalid or unreadable saved policy selection.') from None


def _selection_status(document,selection,identifiers):
    policy=next((row for row in document['policies'] if row['id']==selection['policy_id']),None)
    status='none' if selection['policy_id'] is None else 'unavailable'
    if policy is not None:
        try: schema.validate_policy(policy,identifiers)
        except ValueError: pass
        else: status='available'
    return dict(selection,status=status,name=policy['name'] if policy is not None else None)


def select_policy(policy_id, *, expected_revision, expected_catalog_revision, expected_selection_revision):
    """Save only a policy reference under profiles -> registry -> policy locks.

    Selection never activates execution or changes the Standard connection.
    All three displayed revisions are mandatory; no automatic stale retries.
    Deleted/unavailable selections remain stored and explicitly unavailable.
    """
    with _context(expected_catalog_revision) as (directory,identifiers,connections,revision):
        with store._exclusive(directory):
            document=store._read(directory,identifiers,allow_unavailable=True)
            store._check_revision(document,expected_revision)
            selected=schema.validate_policy(document['policies'][_index(document['policies'],policy_id)],identifiers)
            current=_selection(directory)
            if type(expected_selection_revision) is not int or current['revision']!=expected_selection_revision:
                raise ValueError('Saved policy selection changed; reload before selecting.')
            saved={'schema_version':1,'revision':current['revision']+1,'policy_id':selected['id']}
            try: identities.atomic_json(directory/_SELECTION_FILE,saved)
            except Exception: raise ValueError('Could not save policy selection.') from None
            return _selection_status(document,saved,identifiers)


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
            document=store._read(directory, identifiers, allow_unavailable=True)
            return dict(_result(document, connections, revision),
                        selection=_selection_status(document,_selection(directory),identifiers))


def _recoverable_binding(record, reservations):
    """Only a reciprocal durable record-ID/nonce pair can finish an intent."""
    if len(reservations)!=1: return False
    row=reservations[0]
    return (row['state']=='preparing' and
            row.get('record_id')==record.get(identities.profile_store.IDENTITY_FIELD) and
            record.get(identities.profile_store.BINDING_FIELD)==
            {'identity_id':row['id'],'nonce':row['nonce']})


def _legacy_identifiable(name,record,registry):
    # A current user-selected legacy record may acquire a NEW identity. Never
    # attach proof to a historical reservation selected by its display label.
    return (identities.profile_store.IDENTITY_FIELD not in record and
            identities.profile_store.BINDING_FIELD not in record and
            not any(row['display_name']==name for row in registry['identities']))


def binding_candidates():
    """Saved profile choices; only immutable record evidence permits binding."""
    with identities._snapshot() as (_, source, registry, revision):
        rows=[]
        verified={row['record_id']:row for row in identities._catalog_records(source,registry)}
        for name, record in sorted(source.get('profiles', {}).items()):
            if type(record) is not dict: continue
            try: identities._name(name)
            except ValueError: continue
            record_id=record.get(identities.profile_store.IDENTITY_FIELD)
            reservations=[row for row in registry['identities'] if
                          record_id is not None and row.get('record_id')==record_id]
            marker=record.get(identities.profile_store.BINDING_FIELD)
            reason=None
            if record_id is None:
                if not _legacy_identifiable(name,record,registry):
                    reason='Legacy profile has conflicting identity evidence; unavailable for policy assignment'
            elif record_id in verified: pass
            elif _recoverable_binding(record,reservations): pass
            elif marker is not None: reason='Unresolved binding; explicit recovery required'
            elif reservations and not (len(reservations)==1 and reservations[0]['state']=='pending'):
                reason='Unavailable identity; binding recovery required'
            rows.append({'display_name':name,'record_id':record_id,'unavailable':reason})
        return {'revision':dict(revision),'connections':rows}


def bind_saved_connection(candidate, *, expected_revision):
    """Reuse or bind the exact selected immutable record; never guess continuity.

    A matching durable preparing marker may finish registry recovery under both
    locks. Recovery never replays a profile write or invents record evidence.
    Verified identities are connection-owned and reusable, independent of policy
    save/cancel. Historical name-only reservations are never promoted.
    """
    if type(candidate) is dict and candidate.get('record_id') is None:
        # The exact displayed file revision protects the explicit selection;
        # names locate that snapshot's record, never infer historical identity.
        with identities._snapshot(expected_revision) as (_, source, registry, revision):
            name=identities._name(candidate.get('display_name'))
            record=source.get('profiles',{}).get(name)
            if (candidate.get('unavailable') is not None or type(record) is not dict or
                    not _legacy_identifiable(name,record,registry)):
                raise ValueError('Legacy saved connection is unavailable or ambiguous.')
        import yes_man
        record_id=yes_man.identify_profile(name,expected=revision['profiles'])
        with identities._snapshot() as (_, source, registry, identified_revision):
            if registry['revision']!=revision['registry']:
                raise ValueError('Connection identities changed; reopen selection.')
            current_name,_=identities._record(source,record_id)
            if current_name!=name:
                raise ValueError('Selected connection changed; reopen selection.')
        return bind_saved_connection({'display_name':name,'record_id':record_id,'unavailable':None},
                                     expected_revision=identified_revision)
    with identities._snapshot(expected_revision) as (directory, source, registry, revision):
        if type(candidate) is not dict or candidate.get('unavailable') is not None:
            raise ValueError('Saved connection cannot be bound.')
        name=identities._name(candidate.get('display_name'))
        record=source.get('profiles',{}).get(name)
        if type(record) is not dict or record.get(identities.profile_store.IDENTITY_FIELD)!=candidate.get('record_id'):
            raise ValueError('Saved connection changed; reopen binding selection.')
        record_id=candidate.get('record_id')
        identities._identity(record_id)
        current_name,_=identities._record(source,record_id)
        if current_name!=name: raise ValueError('Saved connection changed; reopen selection.')
        catalog=identities._catalog_records(source,registry)
        existing=next((row for row in catalog if row['record_id']==record_id),None)
        if existing is not None:
            return {'id':existing['id'],'connections':catalog,'revision':dict(revision)}
        reservations=[row for row in registry['identities'] if row.get('record_id')==record_id]
        if _recoverable_binding(record,reservations):
            # Same proof and transition as lifecycle recover(), scoped to this
            # selected record. No other connection or source data is changed.
            reservations[0]['state']='bound'
            registry['revision']+=1
            registry=identities._persist(directory,registry)
            metadata,_=identities._verified_record(source,registry,reservations[0]['id'])
            catalog=identities._catalog_records(source,registry)
            revision=dict(revision,registry=registry['revision'])
            return {'id':metadata['id'],'connections':catalog,'revision':revision}
    with identities._snapshot(revision) as (_, source, registry, revision):
        current_name,_=identities._record(source,record_id)
        if current_name!=name: raise ValueError('Saved connection changed; reopen binding selection.')
        pending=[row for row in registry['identities'] if row.get('record_id')==record_id]
    if not pending:
        reserved=identities.reserve(name,expected_revision=revision['registry'],
                                    expected_profile_revision=revision['profiles'])
        pending=[row for row in reserved['identities'] if row.get('record_id')==record_id]
        registry_revision=reserved['revision']
    else: registry_revision=revision['registry']
    if len(pending)!=1 or pending[0]['state']!='pending':
        raise ValueError('Saved connection requires binding recovery.')
    identities.bind(pending[0]['id'],expected_revision=registry_revision,
                    expected_profile_revision=revision['profiles'])
    catalog=identities.catalog()
    matches=[row for row in catalog['connections'] if row['record_id']==record_id]
    if len(matches)!=1 or matches[0]['id']!=pending[0]['id']:
        raise ValueError('Selected connection binding is unavailable.')
    return dict(catalog,id=matches[0]['id'])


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
