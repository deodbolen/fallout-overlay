"""One-use same-runtime-transport definition verification, never authorization."""
from copy import deepcopy
import re
import time

from yes_man_mcp_definitions import (claim_runtime_definition, connection_identity,
    retained_definition, definition_snapshot, publish, require_definition, reject_refresh,
    MAX_SERVER_BYTES, MAX_TOOLS)
from yes_man_mcp_status import SUPPORTED_VERSIONS
from yes_man_mcp_response_diagnostics import continuity_event

MAX_PAGES=10
VERIFICATION_SECONDS=20
_ERROR='MCP runtime definition continuity could not be verified.'


def checked_runtime_verification(value):
    """Historical receipt validation; no need to reopen invalidated snapshots."""
    keys={'server_id','tool_name','model_tool_name','connection_identity','definition_digest',
          'protocol_version','source_receipt','runtime_receipt','classification'}
    if type(value) is not dict or set(value)!=keys: raise ValueError(_ERROR)
    for key in ('server_id','tool_name','model_tool_name'):
        if type(value[key]) is not str or not value[key] or len(value[key])>256 or not value[key].isprintable():
            raise ValueError(_ERROR)
    for key in ('connection_identity','definition_digest'):
        if type(value[key]) is not str or re.fullmatch(r'[0-9a-f]{64}',value[key]) is None: raise ValueError(_ERROR)
    if value['protocol_version'] not in SUPPORTED_VERSIONS: raise ValueError(_ERROR)
    for key in ('source_receipt','runtime_receipt'):
        receipt=value[key]
        if (type(receipt) is not dict or
                set(receipt)!={'server_id','connection_identity','refresh_id','capture_id'} or
                receipt['server_id']!=value['server_id'] or receipt['connection_identity']!=value['connection_identity']):
            raise ValueError(_ERROR)
        for field in ('refresh_id','capture_id'):
            if type(receipt[field]) is not str or re.fullmatch(r'[0-9a-f]{32}',receipt[field]) is None: raise ValueError(_ERROR)
    if value['source_receipt']['refresh_id']==value['runtime_receipt']['refresh_id']: raise ValueError(_ERROR)
    from yes_man_mcp_classification import checked_classification_evidence
    classification=checked_classification_evidence(value['classification'])
    binding=classification['binding']
    if binding is not None and (binding['server_id']!=value['server_id'] or binding['tool_name']!=value['tool_name'] or
            binding['server_binding']!=value['connection_identity'] or binding['definition_digest']!=value['definition_digest']):
        raise ValueError(_ERROR)
    return deepcopy(value)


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
        branch='scan_binding'
        continuity_event('runtime_scan','entered','entered')
        def checkpoint():
            if context is not None: context.raise_if_cancelled()
            if time.monotonic()>=deadline:
                continuity_event('runtime_scan','rejected','verification_deadline')
                raise ValueError(_ERROR)
        try:
            continuity_event('runtime_scan','observed',branch,
                server_match=server['id']==self._server_id,
                connection_match=connection_identity(server)==self._connection,
                protocol_supported=protocol_version in SUPPORTED_VERSIONS)
            if (server['id']!=self._server_id or connection_identity(server)!=self._connection or
                    protocol_version not in SUPPORTED_VERSIONS): raise ValueError
            records=[]; names=set(); cursors=set(); cursor=None; size=0
            for _ in range(MAX_PAGES):
                checkpoint()
                branch='scan_request'
                listed=transport.request('tools/list',{'cursor':cursor} if cursor is not None else None,
                                         timeout=min(10,max(.001,deadline-time.monotonic())))
                checkpoint()
                branch='scan_envelope'
                if type(listed) is not dict or type(listed.get('tools')) is not list: raise ValueError
                for tool in listed['tools']:
                    branch='scan_definition'
                    record,count=retained_definition(tool)
                    name=record['definition']['name']
                    branch='scan_duplicate_or_count'
                    if name in names or len(records)>=MAX_TOOLS: raise ValueError
                    names.add(name); size+=count
                    branch='scan_size'
                    if size>MAX_SERVER_BYTES: raise ValueError
                    records.append(record)
                cursor=listed.get('nextCursor')
                if cursor is None: break
                branch='scan_cursor'
                if type(cursor) is not str or not cursor or len(cursor)>4096 or cursor in cursors: raise ValueError
                cursors.add(cursor)
            else:
                branch='scan_page_limit'
                raise ValueError
            checkpoint()
            branch='scan_tool_missing'
            selected=next(row for row in records if row['definition']['name']==self._tool_name)
            branch='scan_digest'
            continuity_event('runtime_scan','observed',branch,
                             digest_match=selected['definition_digest']==self._claim['definition_digest'])
            if selected['definition_digest']!=self._claim['definition_digest']: raise ValueError
            branch='scan_snapshot'
            snapshot=definition_snapshot(server,records)
            summaries=[{'name':row['definition']['name'],
                        'description':row['definition'].get('description','')[:4000],
                        'inputSchema':row['definition']['inputSchema']} for row in records]
            branch='scan_publish'
            receipt=publish(server,self._claim['refresh_id'],snapshot,summaries)
            checkpoint()
            self._transport=transport
            self._verified={'server_id':self._server_id,'tool_name':self._tool_name,
                'model_tool_name':self._model_tool_name,'connection_identity':self._connection,
                'definition_digest':self._claim['definition_digest'],'protocol_version':protocol_version,
                'source_receipt':deepcopy(self._claim['source_receipt']),'runtime_receipt':receipt}
            continuity_event('runtime_scan','passed','complete')
        except Exception:
            continuity_event('runtime_scan','rejected',branch,context=context)
            self._consumed=True
            reject_refresh(self._server_id,self._claim['refresh_id'])
            if context is not None: context.raise_if_cancelled()
            raise ValueError(_ERROR) from None

    def consume(self,server,transport,context):
        """Final generation/digest check immediately before tools/call attempt."""
        if self._consumed:
            continuity_event('runtime_consume','rejected','consume_spent',owner_spent=True)
            raise ValueError(_ERROR)
        self._consumed=True
        branch='consume_binding_or_deadline'
        try:
            if context is not None: context.raise_if_cancelled()
            continuity_event('runtime_consume','observed',branch,
                verification_available=self._verified is not None,transport_match=self._transport is transport,
                deadline_valid=self._deadline is not None and time.monotonic()<self._deadline,
                server_match=server['id']==self._server_id,
                connection_match=connection_identity(server)==self._connection)
            if (self._verified is None or self._transport is not transport or
                    self._deadline is None or time.monotonic()>=self._deadline or
                    server['id']!=self._server_id or connection_identity(server)!=self._connection): raise ValueError
            branch='consume_receipt'
            record=require_definition(self._verified['runtime_receipt'],self._tool_name)
            branch='consume_digest'
            continuity_event('runtime_consume','observed',branch,
                             digest_match=record['definition_digest']==self._claim['definition_digest'])
            if record['definition_digest']!=self._claim['definition_digest']: raise ValueError
            from yes_man_mcp_classification import classification_evidence
            branch='consume_classification'
            self._verified['classification']=classification_evidence(server,record['definition'])
            result=checked_runtime_verification(self._verified)
            continuity_event('runtime_consume','passed','complete')
            return result
        except Exception:
            continuity_event('runtime_consume','rejected',branch,context=context)
            reject_refresh(self._server_id,self._claim['refresh_id'])
            if context is not None: context.raise_if_cancelled()
            raise ValueError(_ERROR) from None

    def close(self):
        # Close cannot make a spent owner reusable. Catalog receipts are scan
        # evidence only; a later connection must claim and verify them afresh.
        self._consumed=True
        self._transport=None
        if self._verified is None: reject_refresh(self._server_id,self._claim['refresh_id'])
