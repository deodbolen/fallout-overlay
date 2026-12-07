"""Independent policy storage; no profile binding, credentials, or live routing.

The trusted caller supplies a current verified catalog of stable llm_<32 hex>
IDs. This low-level store never resolves names, connections, or credentials.
Trusted read-only resolution lives in yes_man_llm_policy_resolver.
"""
from contextlib import contextmanager
import fcntl
import json
import os
import re
import stat

from ssh_manager import config_dir, atomic_json
from yes_man_llm_policy import validate_policy, validate_policies, _validated as _validate_structure

FILENAME = 'yes-man-llm-policies.json'
LOCK_FILENAME = 'yes-man-llm-policies.lock'
MAX_FILE_BYTES = 1024*1024
_STABLE_ID = re.compile(r'llm_[0-9a-f]{32}')
_READ_ERROR = 'Invalid, unreadable, or unavailable LLM policy configuration.'
_WRITE_ERROR = 'Could not save LLM policy configuration.'


def _catalog(llm_ids):
    # Reuse Task 1's exact-type/duplicate/reference checks, then require opaque
    # stable identities for persistence. No guessing from names/models/URLs.
    if type(llm_ids) not in (list, tuple, set, frozenset):
        raise ValueError('Supply only stable LLM connection identifiers.')
    snapshot = tuple(llm_ids)
    validate_policies([], snapshot)
    identifiers = frozenset(snapshot)
    if any(_STABLE_ID.fullmatch(value) is None for value in identifiers):
        raise ValueError('Policy storage requires stable LLM connection IDs, not profile names.')
    return identifiers


def _document(document, identifiers, *, allow_unavailable=False):
    if (type(document) is not dict or set(document) != {'schema_version', 'revision', 'policies'} or
            type(document['schema_version']) is not int or document['schema_version'] != 1 or
            type(document['revision']) is not int or document['revision'] < 0):
        raise ValueError(_READ_ERROR)
    records = document['policies']
    if allow_unavailable:
        # Management display only: validate the complete structure and stable-ID
        # syntax without treating declared references as current authorization.
        # Writes and runtime resolution never enable this path.
        if type(records) is not list: raise ValueError(_READ_ERROR)
        records = [_validate_structure(record) for record in records]
        declared = {record['default_llm'] for record in records}
        declared.update(reference for record in records for reference in record['roles'].values())
        identifiers = _catalog(declared)
    policies = validate_policies(records, identifiers)
    return {'schema_version': 1, 'revision': document['revision'],
            'policies': sorted(policies, key=lambda policy: policy['id'])}


def _read(directory, identifiers, *, allow_unavailable=False):
    try:
        fd = os.open(directory/FILENAME, os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    except FileNotFoundError:
        return {'schema_version': 1, 'revision': 0, 'policies': []}
    except OSError:
        raise ValueError(_READ_ERROR) from None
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
        return _document(document, identifiers, allow_unavailable=allow_unavailable)
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise ValueError(_READ_ERROR) from None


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
        raise ValueError(_WRITE_ERROR) from None


def _persist(directory, document, identifiers):
    normalized = _document(document, identifiers)
    try:
        # Match atomic_json's JSON encoding, so a successful write is readable.
        if len(json.dumps(normalized, indent=2).encode('utf-8')) > MAX_FILE_BYTES:
            raise ValueError
        atomic_json(directory/FILENAME, normalized)
    except Exception:
        raise ValueError(_WRITE_ERROR) from None
    return normalized


def load(llm_ids):
    """Return {schema_version: 1, revision: int, policies: [...]}, ordered by ID.

    Missing storage returns revision zero and creates nothing. Every reference
    must exist in the caller's current stable-ID catalog; corruption or missing
    references fail closed, never resetting the file or rebinding a connection.
    """
    return _read(config_dir(), _catalog(llm_ids))


def save(policy, llm_ids):
    """Create one new policy; duplicate IDs fail. Return the committed document.

    The exclusive lock covers the full read/validate/append/atomic-write cycle.
    Concurrent creates merge rather than overwrite one another.
    """
    identifiers = _catalog(llm_ids)
    normalized = validate_policy(policy, identifiers)
    directory = config_dir()
    with _exclusive(directory):
        current = _read(directory, identifiers)
        if any(row['id'] == normalized['id'] for row in current['policies']):
            raise ValueError('LLM policy ID already exists.')
        current['policies'].append(normalized)
        current['revision'] += 1
        return _persist(directory, current, identifiers)


def _check_revision(current, expected_revision):
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('A valid expected LLM policy revision is required.')
    if current['revision'] != expected_revision:
        raise ValueError('LLM policy configuration changed; reload before saving.')


def _mutate(directory, llm_ids, change, *, expected_revision):
    """Trusted management transaction using the existing store lock/validator.

    The caller holds its verified catalog snapshot. Only the policy array is
    passed to change; persistence revalidates the complete normalized document.
    This helper never resolves connections or retries stale mutations.
    """
    identifiers = _catalog(llm_ids)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('A valid expected LLM policy revision is required.')
    with _exclusive(directory):
        current = _read(directory, identifiers)
        _check_revision(current, expected_revision)
        change(current['policies'])
        current['revision'] += 1
        return _persist(directory, current, identifiers)


def update(policy_id, policy, llm_ids, *, expected_revision):
    """Replace an existing exact ID using a mandatory store-revision guard.

    Return the committed document. An intervening write rejects stale edits,
    even when policy values changed back. No retries or implicit ID changes.
    """
    identifiers = _catalog(llm_ids)
    normalized = validate_policy(policy, identifiers)
    if type(policy_id) is not str or policy_id != normalized['id']:
        raise ValueError('LLM policy identity cannot change during an update.')
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('A valid expected LLM policy revision is required.')
    directory = config_dir()
    with _exclusive(directory):
        current = _read(directory, identifiers)
        _check_revision(current, expected_revision)
        index = next((i for i, row in enumerate(current['policies']) if row['id'] == policy_id), None)
        if index is None: raise ValueError('LLM policy is unavailable.')
        current['policies'][index] = normalized
        current['revision'] += 1
        return _persist(directory, current, identifiers)
