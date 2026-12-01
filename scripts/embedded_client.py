"""Curses navigator bridge to the native embedded terminal host."""
import json
import os
import socket
import time
import uuid
from mcp_delivery import MCP_FRAME_LIMIT, read_response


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

def mcp_tool_response(message, tool_mapping, protocol, context=None):
    """Worker-only navigator bridge to GTK MCP approval/execution.

    Returns handle_mcp_tool_response()'s {ok, tool_message/error} outcome. Polling
    never blocks GTK. Cancellation is forwarded to the host, with a five-minute
    bound including user approval; blocking transport calls remain cooperative.
    This bridge does not advertise tools or modify the live conversation loop.
    """
    from yes_man_request import RequestContext, RequestCancelled

    context=context if context is not None else RequestContext()
    request_id=uuid.uuid4().hex
    submitted=False; finished=False
    try:
        context.raise_if_cancelled()
        # Mark ownership before sending: a lost acknowledgment must not cause
        # an automatic retry of a potentially modifying invocation.
        submitted=True
        request('mcp_response_start',request_id=request_id,message=message,
                tool_mapping=tool_mapping,protocol=protocol,timeout=5)
        deadline=time.monotonic()+300
        while True:
            context.raise_if_cancelled()
            if time.monotonic()>=deadline: raise TimeoutError
            response=request('mcp_response_poll',request_id=request_id,timeout=5)
            context.raise_if_cancelled()
            if response.get('done') is True:
                outcome=response.get('outcome')
                if not isinstance(outcome,dict) or type(outcome.get('ok')) is not bool: raise ValueError
                finished=True
                return outcome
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
