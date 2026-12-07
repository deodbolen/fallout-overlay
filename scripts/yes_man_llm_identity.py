"""Pending stable-ID reservations, NOT production connection bindings.

Saved records now have guarded identity metadata, but verified registry binding
and interruption recovery are not implemented. Every reservation remains
unavailable for resolution and the usable policy catalog is empty. Labels alone
cannot prove the historical record selected for an old pending reservation.
No Standard profile is written; no credentials or connection hashes are stored.
"""
from contextlib import contextmanager
import fcntl
import json
import os
import re
import stat
import uuid

from ssh_manager import config_dir, atomic_json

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
    for record in document['identities']:
        if (type(record) is not dict or set(record) != {'id', 'display_name', 'state'} or
                type(record['state']) is not str or record['state'] != 'pending'):
            raise ValueError(_INVALID)
        identifier = _identity(record['id'])
        name = _name(record['display_name'])
        if identifier in seen_ids or name in seen_names: raise ValueError(_INVALID)
        seen_ids.add(identifier)
        seen_names.add(name)
        identities.append({'id': identifier, 'display_name': name, 'state': 'pending'})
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
    """Return an independently owned, ID-sorted registry of pending reservations."""
    return _load(config_dir())


def reserve(profile_name, *, expected_revision):
    """Reserve a random ID for an explicitly selected saved-profile label.

    Return the committed registry envelope. This records intent only, NOT a
    verified binding: Standard writers do not participate in this registry lock.
    A repeated label is rejected, never assumed to represent the same record.
    No automatic selection of an active/unnamed connection or ID reuse occurs.
    """
    name = _name(profile_name)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('A valid expected LLM identity revision is required.')
    directory = config_dir()
    with _exclusive(directory):
        current = _load(directory)
        if current['revision'] != expected_revision:
            raise ValueError('LLM identity configuration changed; reload before saving.')
        try:
            saved = _read_json(directory/'yes-man.json')
            if saved is None or type(saved.get('profiles')) is not dict: raise ValueError
            if name not in saved['profiles'] or type(saved['profiles'][name]) is not dict: raise ValueError
        except (OSError, ValueError):
            raise ValueError('Selected saved LLM profile is unavailable or ambiguous.') from None
        if any(row['display_name'] == name for row in current['identities']):
            raise ValueError('An LLM identity reservation already exists for this label.')
        identifier = 'llm_'+uuid.uuid4().hex
        if any(row['id'] == identifier for row in current['identities']):
            raise ValueError('Duplicate LLM identity; reservation was not saved.')
        current['identities'].append({'id': identifier, 'display_name': name, 'state': 'pending'})
        current['revision'] += 1
        normalized = _document(current)
        try:
            if len(json.dumps(normalized, indent=2).encode('utf-8')) > MAX_FILE_BYTES: raise ValueError
            atomic_json(directory/FILENAME, normalized)
        except Exception:
            raise ValueError('Could not save LLM identity reservation.') from None
        return normalized


def resolve(identity_id):
    """Fail closed for all IDs; no record/name/endpoint lookup is permitted yet.

    Lifecycle integration must cover all profile mutations before ANY pending
    reservation can become usable. Never return an original or replacement
    connection based on its descriptive name, even when that name still exists.
    """
    _identity(identity_id)
    document = load()
    if not any(row['id'] == identity_id for row in document['identities']):
        raise ValueError('LLM identity is unavailable.')
    raise ValueError(_UNAVAILABLE)


def available_ids():
    """Return the usable policy catalog (empty until lifecycle integration).

    Read/validate the registry so corruption cannot be interpreted as an empty
    catalog. Pending reservation IDs must never be supplied as usable bindings.
    """
    load()
    return []
