"""One-use same-runtime-transport definition verification, never authorization."""
from copy import deepcopy
import time

from yes_man_mcp_definitions import (claim_runtime_definition, connection_identity,
    retained_definition, definition_snapshot, publish, require_definition, reject_refresh,
    MAX_SERVER_BYTES, MAX_TOOLS)
from yes_man_mcp_status import SUPPORTED_VERSIONS

MAX_PAGES=10
VERIFICATION_SECONDS=20
_ERROR='MCP runtime definition continuity could not be verified.'


class RuntimeDefinitionContinuity:
    """Private runtime owner; no raw schema, credentials or execution grant.

    Construct only inside the authorized dispatcher, before its reconnect.
    Verification uses that dispatcher's initialized transport; no second client
    or session is substituted. All failed/consumed owners are permanently spent.
    """
    def __init__(self,server,tool_name,model_tool_name,receipt):
        self._claim=claim_runtime_definition(server,tool_name,receipt)
        self._server_id=server['id']
        self._connection=connection_identity(server)
        self._tool_name=tool_name
        self._model_tool_name=model_tool_name
        self._attempted=False; self._consumed=False
        self._transport=None; self._verified=None
        self._deadline=None

    def verify(self,server,transport,protocol_version,context):
        if self._attempted: raise ValueError(_ERROR)
        self._attempted=True
        deadline=time.monotonic()+VERIFICATION_SECONDS
        self._deadline=deadline
        def checkpoint():
            if context is not None: context.raise_if_cancelled()
            if time.monotonic()>=deadline: raise ValueError(_ERROR)
        try:
            if (server['id']!=self._server_id or connection_identity(server)!=self._connection or
                    protocol_version not in SUPPORTED_VERSIONS): raise ValueError
            records=[]; names=set(); cursors=set(); cursor=None; size=0
            for _ in range(MAX_PAGES):
                checkpoint()
                listed=transport.request('tools/list',{'cursor':cursor} if cursor is not None else None,
                                         timeout=min(10,max(.001,deadline-time.monotonic())))
                checkpoint()
                if type(listed) is not dict or type(listed.get('tools')) is not list: raise ValueError
                for tool in listed['tools']:
                    record,count=retained_definition(tool)
                    name=record['definition']['name']
                    if name in names or len(records)>=MAX_TOOLS: raise ValueError
                    names.add(name); size+=count
                    if size>MAX_SERVER_BYTES: raise ValueError
                    records.append(record)
                cursor=listed.get('nextCursor')
                if cursor is None: break
                if type(cursor) is not str or not cursor or len(cursor)>4096 or cursor in cursors: raise ValueError
                cursors.add(cursor)
            else: raise ValueError
            checkpoint()
            selected=next(row for row in records if row['definition']['name']==self._tool_name)
            if selected['definition_digest']!=self._claim['definition_digest']: raise ValueError
            snapshot=definition_snapshot(server,records)
            summaries=[{'name':row['definition']['name'],
                        'description':row['definition'].get('description','')[:4000],
                        'inputSchema':row['definition']['inputSchema']} for row in records]
            receipt=publish(server,self._claim['refresh_id'],snapshot,summaries)
            checkpoint()
            self._transport=transport
            self._verified={'server_id':self._server_id,'tool_name':self._tool_name,
                'model_tool_name':self._model_tool_name,'connection_identity':self._connection,
                'definition_digest':self._claim['definition_digest'],'protocol_version':protocol_version,
                'source_receipt':deepcopy(self._claim['source_receipt']),'runtime_receipt':receipt}
        except Exception:
            self._consumed=True
            reject_refresh(self._server_id,self._claim['refresh_id'])
            if context is not None: context.raise_if_cancelled()
            raise ValueError(_ERROR) from None

    def consume(self,server,transport,context):
        """Final generation/digest check immediately before tools/call attempt."""
        if self._consumed: raise ValueError(_ERROR)
        self._consumed=True
        try:
            if context is not None: context.raise_if_cancelled()
            if (self._verified is None or self._transport is not transport or
                    self._deadline is None or time.monotonic()>=self._deadline or
                    server['id']!=self._server_id or connection_identity(server)!=self._connection): raise ValueError
            record=require_definition(self._verified['runtime_receipt'],self._tool_name)
            if record['definition_digest']!=self._claim['definition_digest']: raise ValueError
            return deepcopy(self._verified)
        except Exception:
            reject_refresh(self._server_id,self._claim['refresh_id'])
            if context is not None: context.raise_if_cancelled()
            raise ValueError(_ERROR) from None

    def close(self):
        # Close cannot make a spent owner reusable. Catalog receipts are scan
        # evidence only; a later connection must claim and verify them afresh.
        self._consumed=True
        self._transport=None
        if self._verified is None: reject_refresh(self._server_id,self._claim['refresh_id'])
