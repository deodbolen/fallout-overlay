"""Isolated mode persistence only; saving a value never selects a live runner."""
import fcntl
import json
import os
import stat

from ssh_manager import config_dir, atomic_json
from yes_man_execution_mode import validate_config

FILENAME='yes-man-execution-mode.json'
LOCK_FILENAME='yes-man-execution-mode.lock'
MAX_FILE_BYTES=4096
_UNSET=object()


def _load_from(directory):
    try:
        fd=os.open(directory/FILENAME,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    except FileNotFoundError:
        return validate_config({})
    except OSError:
        raise ValueError('Invalid or unreadable execution-mode configuration.') from None
    try:
        with os.fdopen(fd,'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode): raise ValueError
            raw=stream.read(MAX_FILE_BYTES+1)
        if len(raw)>MAX_FILE_BYTES: raise ValueError
        def pairs(items):
            document={}
            for key,value in items:
                if key in document: raise ValueError
                document[key]=value
            return document
        def invalid_constant(_): raise ValueError
        document=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=invalid_constant)
        return validate_config(document)
    except (OSError,ValueError,UnicodeError,RecursionError):
        raise ValueError('Invalid or unreadable execution-mode configuration.') from None


def load():
    """Read a validated mode-only document; only a missing file defaults.

    No directory/lock/file is created by loading. Readers see a complete old or
    new document because writers use atomic replacement. No profile is read.
    """
    return _load_from(config_dir())


def save(document, *, expected=_UNSET):
    """Persist an explicit assignment under the shared exclusive mode-file lock.

    Validate before I/O; reject corrupted existing storage instead of resetting
    it. Optional expected is the caller's previously loaded document: a changed
    value rejects the save. Without expected, serialized explicit assignments
    use last-committed-writer-wins, not a read/modify/write merge. Return a copy.
    This library never activates Policy, routes requests, or accesses credentials.
    """
    normalized=validate_config(document)
    previous=validate_config(expected) if expected is not _UNSET else _UNSET
    try:
        directory=config_dir()
        directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        fd=os.open(directory/LOCK_FILENAME,os.O_RDWR|os.O_CREAT|os.O_NONBLOCK|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'r+') as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode): raise OSError
            os.fchmod(lock.fileno(),0o600)
            fcntl.flock(lock,fcntl.LOCK_EX)
            current=_load_from(directory)
            if previous is not _UNSET and current!=previous:
                raise ValueError('Execution-mode configuration changed; reload before saving.')
            atomic_json(directory/FILENAME,normalized)
    except OSError:
        raise ValueError('Could not save execution-mode configuration.') from None
    return dict(normalized)
