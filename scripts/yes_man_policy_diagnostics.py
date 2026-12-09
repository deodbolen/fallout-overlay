"""Opt-in content-free read-only Policy trace; no requests or routing changes.

Set YES_MAN_POLICY_DIAGNOSTICS=1 before launching the navigator. JSON events go
to stderr. Only this decorator's caller-worker context is traced; Standard and
MCP operation orchestration never establish this scope. Digests stay internal;
events contain equality booleans, counts, fixed role/category strings only.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
import sys
from uuid import uuid4

_trace=ContextVar('policy_read_only_trace',default=None)
_role=ContextVar('policy_trace_role',default=None)
_ROLES={'system','developer','user','assistant','tool'}


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).digest() if type(text) is str else None


def _emit(event,**fields):
    state=_trace.get()
    if state is None: return
    try:
        print(json.dumps(dict(event=event,trace=state['id'],**fields),ensure_ascii=True),file=sys.stderr,flush=True)
    except Exception:
        pass  # Diagnostics must never fail a conversation.


def trace_messages(event,messages):
    state=_trace.get()
    if state is None: return
    try:
        roles=[]; preserved=False
        for message in messages:
            role=message.get('role')
            roles.append(role if type(role) is str and role in _ROLES else 'other')
            if role=='user' and state['latest'] is not None:
                preserved=preserved or _digest(message.get('content'))==state['latest']
        _emit(event,message_count=len(roles),roles=roles,original_latest_user_preserved=preserved)
    except Exception:
        _emit(event,category='diagnostic_shape_unavailable')


def trace_provider_request(serialized_body):
    """Inspect the final serialized request bytes, never headers/configuration."""
    if _trace.get() is None or _role.get()!='reasoning': return
    try:
        payload=json.loads(serialized_body)
        messages=payload.get('input') if 'input' in payload else payload.get('messages')
        trace_messages('reasoning_provider_serialized',messages)
    except Exception:
        _emit('reasoning_provider_serialized',category='diagnostic_shape_unavailable')


@contextmanager
def model_role(role):
    token=_role.set(role)
    try: yield
    finally: _role.reset(token)


def trace_personality(*,request_succeeded,validation_accepted,presentation,category,text):
    state=_trace.get()
    if state is None: return
    # Only application-owned values, never provider fields, reach _emit.
    try:
        state['presentation']=_digest(text)
        _emit('personality_presentation',request_succeeded=request_succeeded is True,
              validation_accepted=validation_accepted is True,
              presentation='rewrite' if presentation=='checked_personality' else 'factual_answer_fallback',
              category=category if category in ('accepted','model_request_failed','provider_response_rejected',
                                                'presentation_validation_rejected') else 'unavailable')
    except Exception:
        pass


def trace_conversation(function):
    @wraps(function)
    def wrapped(conversation,*args,**kwargs):
        if os.environ.get('YES_MAN_POLICY_DIAGNOSTICS')!='1':
            return function(conversation,*args,**kwargs)
        latest=None
        if type(conversation) is list:
            for message in conversation:
                if type(message) is dict and message.get('role')=='user':
                    latest=_digest(message.get('content'))
        state={'id':uuid4().hex,'latest':latest,'presentation':None}
        token=_trace.set(state)
        try:
            trace_messages('conversation_entry',conversation)
            result=function(conversation,*args,**kwargs)
            success=type(result) is dict and result.get('status')=='success'
            _emit('conversation_return',success=success,
                  selected_presentation_preserved=(success and state['presentation'] is not None and
                                                   _digest(result.get('text'))==state['presentation']))
            return result
        finally:
            _trace.reset(token)
    return wrapped
