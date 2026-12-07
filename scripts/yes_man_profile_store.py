"""Shared profile transactions and record IDs; no policy binding/activation."""
from contextlib import contextmanager
import fcntl
import json
import os
import re
import stat
import uuid

UNSET = object()
MISSING = ('missing',)
CONFLICT = 'LLM profiles changed; reload before saving.'
REVISION_FIELD = '_profile_revision'
IDENTITY_FIELD = '_llm_id'
RETIRED_FIELD = '_retired_llm_ids'
BINDING_FIELD = '_llm_binding'
RETIRED_BINDINGS_FIELD = '_retired_llm_binding_ids'
_IDENTITY = re.compile(r'llm_[0-9a-f]{32}')


def _identity(value):
    if type(value) is not str or _IDENTITY.fullmatch(value) is None:
        raise ValueError('Invalid LLM profile identity metadata.')
    return value


def validate_identities(document):
    """Reject malformed, duplicate, or retired live IDs; legacy absence is valid."""
    retired = document.get(RETIRED_FIELD, [])
    if type(retired) is not list: raise ValueError('Invalid retired LLM profile identities.')
    seen = set()
    for value in retired:
        identifier = _identity(value)
        if identifier in seen: raise ValueError('Duplicate retired LLM profile identity.')
        seen.add(identifier)
    for record in document.get('profiles', {}).values():
        if type(record) is dict and IDENTITY_FIELD in record:
            identifier = _identity(record[IDENTITY_FIELD])
            if identifier in seen: raise ValueError('Duplicate or retired LLM profile identity.')
            seen.add(identifier)
    retired_bindings = document.get(RETIRED_BINDINGS_FIELD, [])
    if type(retired_bindings) is not list: raise ValueError('Invalid retired LLM bindings.')
    for value in retired_bindings:
        identifier = _identity(value)
        if identifier in seen: raise ValueError('Duplicate or retired LLM binding identity.')
        seen.add(identifier)
    nonces = set()
    for record in document.get('profiles', {}).values():
        if type(record) is dict and BINDING_FIELD in record:
            binding = record[BINDING_FIELD]
            if (IDENTITY_FIELD not in record or type(binding) is not dict or
                    set(binding) != {'identity_id', 'nonce'} or type(binding['nonce']) is not str or
                    re.fullmatch(r'[0-9a-f]{32}', binding['nonce']) is None):
                raise ValueError('Invalid LLM binding metadata.')
            identifier = _identity(binding['identity_id'])
            if identifier in seen or binding['nonce'] in nonces:
                raise ValueError('Duplicate or retired LLM binding identity.')
            seen.add(identifier)
            nonces.add(binding['nonce'])
    return seen


def new_identity(document):
    """Allocate only within the guarded create/identify transaction; never retry."""
    used = validate_identities(document)
    identifier = _identity('llm_'+uuid.uuid4().hex)
    if identifier in used: raise ValueError('LLM profile identity collision; no change was saved.')
    return identifier


class ProfileConfig(dict):
    """Legacy dictionary interface with a nonserialized source revision."""
    def __init__(self, values, revision):
        super().__init__(values)
        self.revision = revision

    def copy(self):
        return ProfileConfig(self, self.revision)


def read(directory):
    """Read one atomic snapshot and its file revision; do not create storage.

    The optional revision counter defaults to zero for legacy documents. File
    metadata additionally detects external replacement. No content hashes or
    connection identities are generated here.
    """
    try:
        # Preserve legacy profile-file symlink reads. Atomic replacement still
        # targets this configured pathname, as the existing writer always did.
        fd = os.open(directory/'yes-man.json', os.O_RDONLY|os.O_NONBLOCK)
    except FileNotFoundError:
        return {}, MISSING
    try:
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode): raise ValueError
            def pairs(items):
                result = {}
                for key, value in items:
                    if key in result: raise ValueError
                    result[key] = value
                return result
            document = json.loads(stream.read().decode('utf-8'), object_pairs_hook=pairs)
        if type(document) is not dict or type(document.get('profiles', {})) is not dict:
            raise ValueError
        counter = document.get(REVISION_FIELD, 0)
        if type(counter) is not int or counter < 0: raise ValueError
        validate_identities(document)
        revision = (counter, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
        return document, revision
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError('Invalid Yes Man configuration file.') from None


@contextmanager
def _exclusive(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(directory/'yes-man-profiles.lock', os.O_RDWR|os.O_CREAT|os.O_NONBLOCK|os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+') as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode): raise ValueError('Invalid LLM profile lock.')
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def mutate(directory, change, *, expected=UNSET, require_expected=False, writer):
    """Check the precondition and mutate ONLY a fresh document under flock.

    Explicit commands such as create/select can operate on latest state without
    a cached edit; replacement of existing data requires a trustworthy token.
    No automatic retry or stale document replay occurs. The counter is committed
    in the SAME atomic file replacement, never a separate sidecar transaction.
    """
    with _exclusive(directory):
        document, revision = read(directory)
        if ((require_expected and expected is UNSET and document) or
                (expected is not UNSET and expected != revision)):
            raise ValueError(CONFLICT)
        change(document)
        validate_identities(document)
        document[REVISION_FIELD] = document.get(REVISION_FIELD, 0)+1
        writer(directory/'yes-man.json', document)
        _, committed_revision = read(directory)
        return document, committed_revision
