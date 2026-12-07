"""Shared single-file profile transactions; no identity or Policy activation."""
from contextlib import contextmanager
import fcntl
import json
import os
import stat

UNSET = object()
MISSING = ('missing',)
CONFLICT = 'LLM profiles changed; reload before saving.'
REVISION_FIELD = '_profile_revision'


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
            document = json.loads(stream.read().decode('utf-8'))
        if type(document) is not dict or type(document.get('profiles', {})) is not dict:
            raise ValueError
        counter = document.get(REVISION_FIELD, 0)
        if type(counter) is not int or counter < 0: raise ValueError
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
        document[REVISION_FIELD] = document.get(REVISION_FIELD, 0)+1
        writer(directory/'yes-man.json', document)
        _, committed_revision = read(directory)
        return document, committed_revision
