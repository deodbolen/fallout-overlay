"""Opt-in process-local LLM body capture. Never stores transport headers.

Bodies are exact bytes and may contain sensitive user/model data. Nothing is
persisted or logged. Failed capture operations must not change inference.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from threading import RLock
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4
from weakref import WeakKeyDictionary

_lock=RLock()
_enabled=False
_records=[]
_sequence={}
_groups=WeakKeyDictionary()
_interaction=ContextVar('yes_man_prompt_debug_interaction',default=None)
_stage=ContextVar('yes_man_prompt_debug_stage',default=None)


def enabled():
    with _lock: return _enabled


def set_enabled(value):
    global _enabled
    with _lock: _enabled=value is True


def clear():
    with _lock:
        for record in _records:
            record['discarded']=True
            record['request']=b''
            record['response'].clear()
        _records.clear()
        _sequence.clear()


def captures():
    """Owned metadata and immutable byte snapshots, not mutable live records."""
    with _lock:
        return [dict(record,response=bytes(record['response'])) for record in _records]


@contextmanager
def interaction(context=None):
    # Nested role invocations retain their parent user-interaction identity.
    if _interaction.get() is not None:
        yield
        return
    group=None
    if context is not None:
        try:
            with _lock:
                group=_groups.get(context)
                if group is None:
                    group=uuid4().hex
                    _groups[context]=group
        except Exception: pass
    token=_interaction.set(group or uuid4().hex)
    try: yield
    finally: _interaction.reset(token)


def trace_reply(function):
    @wraps(function)
    def wrapped(*args,**kwargs):
        context=kwargs.get('context',args[2] if len(args)>2 else None)
        with interaction(context): return function(*args,**kwargs)
    return wrapped


def trace_role(function):
    @wraps(function)
    def wrapped(selected_policy,role,request,context):
        # Explicit role identity only; never inspect prompts for stage names.
        token=_stage.set(role if role in ('default','routing','reasoning','personality',
                                          'tool_discovery','tool_execution') else None)
        try:
            with interaction(context): return function(selected_policy,role,request,context)
        finally: _stage.reset(token)
    return wrapped


def _begin(request):
    try:
        with _lock:
            if not _enabled: return None
            group=_interaction.get() or uuid4().hex
            number=_sequence.get(group,0)+1
            _sequence[group]=number
            parsed=urlsplit(request.full_url)
            # Endpoint metadata deliberately excludes userinfo/query/fragment.
            host=parsed.hostname or ''
            if ':' in host: host='['+host+']'
            if parsed.port is not None: host+=':'+str(parsed.port)
            endpoint=urlunsplit((parsed.scheme,host,parsed.path,'',''))
            body=request.data
            if body is None: body=b''
            if not isinstance(body,bytes): return None
            record={'id':uuid4().hex,'interaction_id':group,'number':number,
                    'timestamp':datetime.now(timezone.utc).isoformat(),
                    'stage':_stage.get(),'method':request.get_method(),'endpoint':endpoint,
                    'http_status':None,'duration_seconds':None,'state':'pending',
                    'request':body,'response':bytearray(),'response_complete':False}
            _records.append(record)
            return record
    except Exception:
        return None


def _update(record,**fields):
    if record is None: return
    try:
        with _lock: record.update(fields)
    except Exception: pass


class _CapturedResponse:
    """Tee bytes as read; drain unread remainder only when closing a capture.

    Existing callers retain their bounded read/parse decisions. A complete
    capture also retains unread error/oversize tails rather than truncating.
    Transport read failures are marked partial, never silently called complete.
    """
    def __init__(self,response,record,started):
        self._response=response; self._record=record; self._started=started
        self._closed=False; self._read_failed=False; self._capture_failed=False

    def __getattr__(self,name): return getattr(self._response,name)

    def _save(self,data):
        try:
            with _lock:
                if not self._record.get('discarded'): self._record['response'].extend(data)
        except Exception:
            self._capture_failed=True
        return data

    def _read(self,method,*args,**kwargs):
        try: data=getattr(self._response,method)(*args,**kwargs)
        except BaseException as error:
            self._read_failed=True
            partial=getattr(error,'partial',None)
            if isinstance(partial,bytes): self._save(partial)
            raise
        return self._save(data)

    def read(self,*args,**kwargs): return self._read('read',*args,**kwargs)
    def readline(self,*args,**kwargs): return self._read('readline',*args,**kwargs)
    def read1(self,*args,**kwargs): return self._read('read1',*args,**kwargs)
    def readinto(self,buffer):
        data=self.read(len(buffer)); buffer[:len(data)]=data
        return len(data)
    def readlines(self,hint=-1):
        lines=[]; size=0
        for line in self:
            lines.append(line); size+=len(line)
            if hint>0 and size>=hint: break
        return lines
    def __iter__(self): return self
    def __next__(self):
        line=self.readline()
        if not line: raise StopIteration
        return line
    def __enter__(self): return self
    def __exit__(self,*args): self.close()

    def close(self):
        if self._closed: return
        self._closed=True
        complete=False
        try:
            if not self._read_failed and not self._record.get('discarded'):
                while True:
                    data=self._response.read(65536)
                    if not data:
                        complete=True
                        break
                    self._save(data)
        except BaseException:
            # Debug-only draining failure must not mask an inference outcome.
            complete=False
        finally:
            _update(self._record,duration_seconds=time.monotonic()-self._started,
                    state='captured' if complete and not self._capture_failed else 'partial',
                    response_complete=complete and not self._capture_failed)
            self._response.close()


def open_llm(opener,request,*,timeout):
    """Shared interception after final JSON serialization, before HTTP I/O.

    Disabled calls use the original opener directly. Enabled calls never read
    headers or authentication metadata. HTTP errors keep the existing exception
    contract and body-read semantics. No retries, persistence or extra requests.
    """
    record=_begin(request)
    if record is None: return opener.open(request,timeout=timeout)
    started=time.monotonic()
    try: response=opener.open(request,timeout=timeout)
    except HTTPError as error:
        _update(record,http_status=error.code)
        wrapped=_CapturedResponse(error,record,started)
        # Re-raise the same HTTP error contract, teeing its body. No headers
        # from this exception are copied into capture state.
        raise HTTPError(error.url,error.code,error.msg,error.headers,wrapped) from None
    except BaseException:
        _update(record,state='transport_error',duration_seconds=time.monotonic()-started)
        raise
    _update(record,http_status=getattr(response,'status',None))
    return _CapturedResponse(response,record,started)
