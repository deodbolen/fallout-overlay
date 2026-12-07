"""Verified binding metadata and fail-closed reconciliation, no Policy routing.

Legacy name-only reservations remain unproven. Proven reservations capture an
immutable record ID under the profile lock. Binding uses an intent/marker/final
protocol, not a cross-file atomicity claim. Connection resolution/catalog remain
gated for Task 4. Registry metadata never contains credentials or configurations.
"""
from contextlib import contextmanager
import fcntl
import json
import os
import re
import stat
import uuid

from ssh_manager import config_dir, atomic_json
import yes_man_profile_store as profile_store

FILENAME = 'yes-man-llm-identities.json'
LOCK_FILENAME = 'yes-man-llm-identities.lock'
MAX_FILE_BYTES = 1024*1024
_ID = re.compile(r'llm_[0-9a-f]{32}')
_INVALID = 'Invalid or unreadable LLM identity configuration.'
_UNAVAILABLE = 'LLM identity is unavailable; profile lifecycle integration is required.'


def _name(value):
    if (type(value) is not str or not 1 <= len(value) <= 64 or
            value != value.strip() or not value.isprintable()):
        raise ValueError('An explicit saved LLM profile name is required.')
    return value


def _identity(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError('Invalid LLM identity.')
    return value


def _read_json(path):
    try:
        fd = os.open(path, os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode): raise ValueError
            raw = stream.read(MAX_FILE_BYTES+1)
        if len(raw) > MAX_FILE_BYTES: raise ValueError
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result: raise ValueError
                result[key] = value
            return result
        def invalid_constant(_): raise ValueError
        document = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=invalid_constant)
        # JSON null must not be interpreted as a missing file.
        if type(document) is not dict: raise ValueError
        return document
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise ValueError(_INVALID) from None


def _document(document):
    if (type(document) is not dict or set(document) != {'schema_version', 'revision', 'identities'} or
            type(document['schema_version']) is not int or document['schema_version'] != 1 or
            type(document['revision']) is not int or document['revision'] < 0 or
            type(document['identities']) is not list):
        raise ValueError(_INVALID)
    identities = []
    seen_ids = set()
    seen_names = set()
    seen_records = set()
    seen_nonces = set()
    for record in document['identities']:
        if type(record) is not dict or not {'id', 'display_name', 'state'} <= record.keys():
            raise ValueError(_INVALID)
        state = record['state']
        if type(state) is not str or state not in ('pending', 'preparing', 'bound', 'unavailable'):
            raise ValueError(_INVALID)
        fields = {'id', 'display_name', 'state'}
        if 'record_id' in record: fields.add('record_id')
        if state in ('preparing', 'bound'): fields.add('nonce')
        if set(record) != fields or (state != 'pending' and 'record_id' not in record):
            raise ValueError(_INVALID)
        identifier = _identity(record['id'])
        name = _name(record['display_name'])
        if identifier in seen_ids: raise ValueError(_INVALID)
        seen_ids.add(identifier)
        normalized = {'id': identifier, 'display_name': name, 'state': state}
        if 'record_id' in record:
            record_id = _identity(record['record_id'])
            if record_id == identifier or record_id in seen_records: raise ValueError(_INVALID)
            seen_records.add(record_id)
            normalized['record_id'] = record_id
        else:
            if name in seen_names: raise ValueError(_INVALID)
            seen_names.add(name)
        if 'nonce' in fields:
            if type(record['nonce']) is not str or re.fullmatch(r'[0-9a-f]{32}', record['nonce']) is None:
                raise ValueError(_INVALID)
            if record['nonce'] in seen_nonces: raise ValueError(_INVALID)
            seen_nonces.add(record['nonce'])
            normalized['nonce'] = record['nonce']
        identities.append(normalized)
    if seen_ids & seen_records: raise ValueError(_INVALID)
    return {'schema_version': 1, 'revision': document['revision'],
            'identities': sorted(identities, key=lambda record: record['id'])}


def _load(directory):
    try:
        document = _read_json(directory/FILENAME)
        if document is None: return {'schema_version': 1, 'revision': 0, 'identities': []}
        return _document(document)
    except (OSError, ValueError):
        raise ValueError(_INVALID) from None


@contextmanager
def _exclusive(directory):
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(directory/LOCK_FILENAME, os.O_RDWR|os.O_CREAT|os.O_NONBLOCK|os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+') as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode): raise OSError
            os.fchmod(lock.fileno(), 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield
    except OSError:
        raise ValueError('Could not save LLM identity reservation.') from None


def load():
    """Return an independently owned registry snapshot, NOT execution authority."""
    return _load(config_dir())


def _persist(directory, document):
    normalized = _document(document)
    try:
        if len(json.dumps(normalized, indent=2).encode('utf-8')) > MAX_FILE_BYTES: raise ValueError
        atomic_json(directory/FILENAME, normalized)
    except Exception:
        raise ValueError('Could not save LLM identity reservation.') from None
    return normalized


def _registry_revision(current, expected):
    if type(expected) is not int or expected < 0:
        raise ValueError('A valid expected LLM identity revision is required.')
    if current['revision'] != expected:
        raise ValueError('LLM identity configuration changed; reload before saving.')


def _record(document, record_id):
    """Resolve ONLY an immutable ID; never consult a registry display label."""
    matches = [(name, record) for name, record in document.get('profiles', {}).items()
               if type(record) is dict and record.get(profile_store.IDENTITY_FIELD) == record_id]
    if len(matches) != 1 or record_id in document.get(profile_store.RETIRED_FIELD, []):
        raise ValueError('LLM binding record is unavailable.')
    return matches[0]


def reserve(profile_name, *, expected_revision, expected_profile_revision=profile_store.UNSET):
    """Reserve a random ID for an explicitly selected saved-profile label.

    Without a profile snapshot, preserve legacy unproven reservations. With an
    exact guarded snapshot, require/capture the existing immutable record ID.
    Never add proof to an older name-only reservation or assign a record ID.
    """
    name = _name(profile_name)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('A valid expected LLM identity revision is required.')
    directory = config_dir()
    with profile_store._exclusive(directory), _exclusive(directory):
        current = _load(directory)
        _registry_revision(current, expected_revision)
        proof = None
        try:
            if expected_profile_revision is profile_store.UNSET:
                saved = _read_json(directory/'yes-man.json')
            else:
                saved, revision = profile_store.read(directory)
                if revision != expected_profile_revision: raise ValueError
            if saved is None or type(saved.get('profiles')) is not dict: raise ValueError
            if name not in saved['profiles'] or type(saved['profiles'][name]) is not dict: raise ValueError
            if expected_profile_revision is not profile_store.UNSET:
                proof = _identity(saved['profiles'][name].get(profile_store.IDENTITY_FIELD))
                if profile_store.BINDING_FIELD in saved['profiles'][name]: raise ValueError
                if any(row.get('record_id') == proof for row in current['identities']): raise ValueError
        except (OSError, ValueError, KeyError):
            raise ValueError('Selected saved LLM profile is unavailable or ambiguous.') from None
        if proof is None and any(row['display_name'] == name for row in current['identities']):
            raise ValueError('An LLM identity reservation already exists for this label.')
        identifier = 'llm_'+uuid.uuid4().hex
        used = {row['id'] for row in current['identities']} | {row['record_id'] for row in current['identities'] if 'record_id' in row}
        if proof is not None: used |= profile_store.validate_identities(saved)
        if identifier in used:
            raise ValueError('Duplicate LLM identity; reservation was not saved.')
        row = {'id': identifier, 'display_name': name, 'state': 'pending'}
        if proof is not None: row['record_id'] = proof
        current['identities'].append(row)
        current['revision'] += 1
        return _persist(directory, current)


def bind(identity_id, *, expected_revision, expected_profile_revision):
    """Bind a proven pending reservation using intent -> profile marker -> final.

    All operations lock profiles before registry. A crash/error leaves a state
    for explicit recover(); no automatic replay of the source write occurs.
    """
    identifier = _identity(identity_id)
    if expected_profile_revision is profile_store.UNSET: raise ValueError(profile_store.CONFLICT)
    directory = config_dir()
    def prepare(document):
        with _exclusive(directory):
            current = _load(directory)
            _registry_revision(current, expected_revision)
            row = next((row for row in current['identities'] if row['id'] == identifier), None)
            if row is None or row['state'] != 'pending' or 'record_id' not in row:
                raise ValueError('LLM reservation lacks verifiable record proof.')
            _, record = _record(document, row['record_id'])
            if profile_store.BINDING_FIELD in record: raise ValueError('LLM record already has a binding.')
            if identifier in profile_store.validate_identities(document): raise ValueError('LLM identity is retired or duplicated.')
            nonce = uuid.uuid4().hex
            row.update(state='preparing', nonce=nonce)
            current['revision'] += 1
            _persist(directory, current)
            record[profile_store.BINDING_FIELD] = {'identity_id': identifier, 'nonce': nonce}
    try:
        profile_store.mutate(directory, prepare, expected=expected_profile_revision, writer=atomic_json)
    except OSError:
        raise ValueError('LLM binding commit failed; recover before retrying.') from None
    return recover()


def recover():
    """Reconcile current ID/nonce pairs only; never write/replay profile data.

    Preparing + no marker returns to pending; matching marker finalizes bound;
    missing/deleted/conflicting proof becomes terminal unavailable. Corruption
    raises without modifying either file. Historical unproven rows stay pending.
    """
    directory = config_dir()
    with profile_store._exclusive(directory), _exclusive(directory):
        document, _ = profile_store.read(directory)
        current = _load(directory)
        changed = False
        for row in current['identities']:
            if 'record_id' not in row or row['state'] == 'unavailable': continue
            state = row['state']
            try:
                _, record = _record(document, row['record_id'])
                marker = record.get(profile_store.BINDING_FIELD)
                if state == 'pending':
                    next_state = 'pending' if marker is None else 'unavailable'
                elif marker == {'identity_id': row['id'], 'nonce': row['nonce']}:
                    next_state = 'bound'
                elif state == 'preparing' and marker is None:
                    next_state = 'pending'
                else: next_state = 'unavailable'
            except ValueError:
                next_state = 'unavailable'
            if next_state != state:
                row['state'] = next_state
                if next_state not in ('preparing', 'bound'): row.pop('nonce', None)
                changed = True
        if changed:
            current['revision'] += 1
            return _persist(directory, current)
        return current


def verify_binding(identity_id):
    """Return ID-only verified metadata; no connection credentials/catalog yet."""
    identifier = _identity(identity_id)
    directory = config_dir()
    with profile_store._exclusive(directory), _exclusive(directory):
        document, _ = profile_store.read(directory)
        current = _load(directory)
        row = next((row for row in current['identities'] if row['id'] == identifier), None)
        if row is None or row['state'] != 'bound': raise ValueError('LLM binding is unavailable.')
        name, record = _record(document, row['record_id'])
        if record.get(profile_store.BINDING_FIELD) != {'identity_id': identifier, 'nonce': row['nonce']}:
            raise ValueError('LLM binding is unavailable.')
        return {'id': identifier, 'record_id': row['record_id'], 'display_name': _name(name)}


def resolve(identity_id):
    """Policy connection resolution stays gated for Task 4, including bound IDs."""
    _identity(identity_id)
    document = load()
    if not any(row['id'] == identity_id for row in document['identities']):
        raise ValueError('LLM identity is unavailable.')
    raise ValueError(_UNAVAILABLE)


def available_ids():
    """Return the usable policy catalog (empty until Task 4 integration).

    Read/validate the registry so corruption cannot be interpreted as an empty
    catalog. Pending reservation IDs must never be supplied as usable bindings.
    """
    load()
    return []
