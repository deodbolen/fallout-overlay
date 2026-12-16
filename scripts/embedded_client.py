"""Curses navigator bridge to the native embedded terminal host."""
import json
import os
import socket
import time
import uuid
from mcp_delivery import MCP_FRAME_LIMIT, read_response
from terminal_text import PROMPT_DEBUGGER_CLIPBOARD_MAX


def request(command,*,socket_path=None,timeout=None,**details):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(socket_path if socket_path is not None else os.environ['FALLOUT_EMBEDDED_SOCKET'])
        connection.sendall(json.dumps({'command':command,**details}).encode()+b'\n')
        stream=connection.makefile('rb')
        limit=MCP_FRAME_LIMIT if command=='mcp_response_poll' else 65536
        response=read_response(stream,limit)
        if 'error' in response: raise ValueError(response['error'])
        return response


def clipboard_write(data,*,socket_path=None,timeout=15):
    """Send bounded UTF-8 text to the native host's desktop clipboard."""
    if type(data) is not bytes or len(data)>PROMPT_DEBUGGER_CLIPBOARD_MAX:
        raise ValueError('Clipboard payload is invalid or too large.')
    header=json.dumps({'command':'clipboard_write','size':len(data)}).encode()+b'\n'
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(socket_path if socket_path is not None else os.environ['FALLOUT_EMBEDDED_SOCKET'])
        connection.sendall(header)
        connection.sendall(data)
        connection.shutdown(socket.SHUT_WR)
        stream=connection.makefile('rb')
        response=read_response(stream,65536)
        if 'error' in response: raise ValueError(response['error'])
        return response

def mcp_tool_response(message, tool_mapping, protocol, context=None, *, on_approval=None):
    """Worker-only navigator bridge to host-owned MCP authorization/execution.

    Returns handle_mcp_tool_response()'s {ok, tool_message/error} outcome. Polling
    never blocks GTK. Cancellation is forwarded to the host, with a five-minute
    bound including user approval; blocking transport calls remain cooperative.
    This bridge does not advertise tools or modify the live conversation loop.
    on_approval(proposal, resolve) queues sanitized display data to the curses
    input thread and must return immediately. resolve(True) explicitly allows
    once; every other decision denies. Polling continues while it is pending.
    """
    from yes_man_request import RequestContext, RequestCancelled
    import queue
    import threading

    context=context if context is not None else RequestContext()
    request_id=uuid.uuid4().hex
    submitted=False; finished=False
    decisions=queue.SimpleQueue(); presented=None
    decision_lock=threading.Lock()
    try:
        context.raise_if_cancelled()
        # Mark ownership before sending: a lost acknowledgment must not cause
        # an automatic retry of a potentially modifying invocation.
        submitted=True
        request('mcp_response_start',request_id=request_id,message=message,
                tool_mapping=tool_mapping,protocol=protocol,approval_ui='terminal',timeout=5)
        deadline=time.monotonic()+300
        while True:
            context.raise_if_cancelled()
            if time.monotonic()>=deadline: raise TimeoutError
            try: invocation_id,approved=decisions.get_nowait()
            except queue.Empty: pass
            else:
                context.raise_if_cancelled()
                request('mcp_response_decide',request_id=request_id,invocation_id=invocation_id,
                        approved=approved,timeout=5)
            response=request('mcp_response_poll',request_id=request_id,timeout=5)
            context.raise_if_cancelled()
            if response.get('done') is True:
                outcome=response.get('outcome')
                if not isinstance(outcome,dict) or type(outcome.get('ok')) is not bool: raise ValueError
                finished=True
                return outcome
            proposal=response.get('approval')
            if proposal is not None:
                if (not isinstance(proposal,dict) or set(proposal)!={'invocation_id','server_name','tool_name','arguments'} or
                        any(not isinstance(value,str) for value in proposal.values()) or
                        len(proposal['invocation_id'])!=32 or any(c not in '0123456789abcdef' for c in proposal['invocation_id']) or
                        len(proposal['arguments'])>8300 or len(proposal['server_name'])>300 or len(proposal['tool_name'])>300):
                    raise ValueError
                if presented is None:
                    presented=proposal['invocation_id']
                    answered=[False]
                    def resolve(approved, invocation_id=presented):
                        with decision_lock:
                            if answered[0]: return
                            answered[0]=True
                        decisions.put((invocation_id,approved is True and not context.is_cancelled()))
                    if callable(on_approval): on_approval(dict(proposal),resolve)
                    else: resolve(False)
                elif presented!=proposal['invocation_id']:
                    raise ValueError
            time.sleep(.1)
    except RequestCancelled:
        raise
    except Exception:
        raise ValueError('MCP desktop bridge failed; execution outcome may be unknown. No retry was attempted.') from None
    finally:
        if submitted and not finished:
            try: request('mcp_response_cancel',request_id=request_id,timeout=5)
            except Exception: pass


class Process:
    def __init__(self,session): self.session=session
    def poll(self): return 0 if self.session.status=='closed' else None

class Session:
    def __init__(self,record):
        self.id=record['id']; self.label=record['label']; self.process=Process(self)
    @property
    def status(self): return request('status',id=self.id)['status']
    def close(self): request('close',id=self.id)

class Sessions:
    def __init__(self): self.items=[]
    def prune(self):
        for session in list(self.items):
            if session.status=='closed':
                session.close(); self.items.remove(session)
    def launch(self,action,label,**details):
        session=Session(request('launch',action=action,label=label,details=details))
        self.items.append(session); return session
    def attach(self,screen,session,on_switch=lambda session: None):
        on_switch(session)
        result=request('attach',id=session.id)
        current=next((s for s in self.items if s.id==result.get('id')),session)
        on_switch(current)
        screen.clear(); screen.refresh()
    def close(self):
        for session in self.items: session.close()
