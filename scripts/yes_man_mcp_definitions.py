"""Memory-only complete definitions; receipts never authorize tool execution."""
from copy import deepcopy
import hashlib
import json
import re
import threading
from uuid import uuid4

from mcp_servers import load, validate_server
from yes_man_mcp_classification import definition_digest, _encoded

MAX_SERVER_BYTES=2*1024*1024
MAX_CACHE_BYTES=8*1024*1024
MAX_TOOLS=256
MAX_SERVERS=256
_ERROR='Complete MCP tool definitions are unavailable, incomplete, or stale.'
_lock=threading.RLock()
_entries={}


def connection_identity(server):
    """Use the navigator's existing connection-cache fingerprint encoding."""
    fields=('id','transport','url','bearer_token','command','args','env','cwd')
    encoded=json.dumps({key:server[key] for key in fields if key in server},
                       sort_keys=True,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def retained_definition(tool):
    """Own the complete decoded definition, without clipping or redaction."""
    digest=definition_digest(tool)
    return {'definition':deepcopy(tool),'definition_digest':digest},len(_encoded(tool))


def _size(value):
    return len(json.dumps(value,ensure_ascii=True,sort_keys=True,
                          separators=(',',':'),allow_nan=False).encode('ascii'))


def definition_snapshot(server,records):
    """Called only after all tools/list pages successfully finish."""
    snapshot={'server_id':server['id'],'connection_identity':connection_identity(server),
              'capture_id':uuid4().hex,'definitions':deepcopy(records)}
    return _checked(server,snapshot)


def _checked(server,snapshot):
    if (type(snapshot) is not dict or
            set(snapshot)!={'server_id','connection_identity','capture_id','definitions'} or
            snapshot['server_id']!=server['id'] or snapshot['connection_identity']!=connection_identity(server) or
            type(snapshot['capture_id']) is not str or re.fullmatch(r'[0-9a-f]{32}',snapshot['capture_id']) is None or
            type(snapshot['definitions']) is not list or len(snapshot['definitions'])>MAX_TOOLS): raise ValueError(_ERROR)
    names=set()
    for row in snapshot['definitions']:
        if type(row) is not dict or set(row)!={'definition','definition_digest'}: raise ValueError(_ERROR)
        owned,_=retained_definition(row['definition'])
        if owned!=row or row['definition']['name'] in names: raise ValueError(_ERROR)
        names.add(row['definition']['name'])
    if _size(snapshot)>MAX_SERVER_BYTES: raise ValueError(_ERROR)
    return deepcopy(snapshot)


def invalidate(server_id=None):
    """Invalidate before refresh/reconnect; old receipts cannot resolve again."""
    with _lock:
        if server_id is None: _entries.clear()
        else: _entries.pop(server_id,None)


def begin_refresh(server):
    with _lock:
        _entries.pop(server['id'],None)
        if len(_entries)>=MAX_SERVERS: raise ValueError(_ERROR)
        refresh_id=uuid4().hex
        _entries[server['id']]={'refresh_id':refresh_id,'status':'pending',
            'connection_identity':connection_identity(server),'snapshot':None}
        return refresh_id


def reject_refresh(server_id,refresh_id):
    with _lock:
        entry=_entries.get(server_id)
        if entry is not None and entry['refresh_id']==refresh_id:
            entry.update(status='unavailable',snapshot=None)


def _current(server):
    records=[validate_server(row) for row in load()['servers']]
    ids=[row['id'] for row in records]
    if len(ids)!=len(set(ids)): raise ValueError(_ERROR)
    current=next((row for row in records if row['id']==server['id']),None)
    if current is None or connection_identity(current)!=connection_identity(server): raise ValueError(_ERROR)


def publish(server,refresh_id,snapshot,model_tools):
    """Publish only a complete, matching scan; stale workers cannot replace it."""
    from yes_man_mcp_response_diagnostics import continuity_event
    branch='snapshot_invalid'
    try:
        owned=_checked(server,snapshot)
        summaries=[{'name':row['definition']['name'],
                    'description':row['definition'].get('description','')[:4000],
                    'inputSchema':row['definition']['inputSchema']} for row in owned['definitions']]
        branch='summary_mismatch'
        if summaries!=model_tools: raise ValueError
        with _lock:
            branch='saved_configuration'
            _current(server)
            entry=_entries.get(server['id'])
            branch='publication_generation'
            if (entry is None or entry['refresh_id']!=refresh_id or entry['status']!='pending' or
                    entry['connection_identity']!=owned['connection_identity']): raise ValueError
            size=sum(_size(row['snapshot']) for key,row in _entries.items()
                     if key!=server['id'] and row['snapshot'] is not None)
            branch='cache_memory_limit'
            if size+_size(owned)>MAX_CACHE_BYTES: raise ValueError
            branch='saved_configuration_after_copy'
            _current(server)
            entry.update(status='complete',snapshot=owned)
            continuity_event('runtime_publish','passed','complete')
            return {'server_id':server['id'],'connection_identity':owned['connection_identity'],
                    'refresh_id':refresh_id,'capture_id':owned['capture_id']}
    except Exception:
        continuity_event('runtime_publish','rejected',branch)
        reject_refresh(server['id'],refresh_id)
        raise ValueError(_ERROR) from None


def require_definition(receipt,tool_name):
    """Resolve a current receipt to an owned exact definition, never a summary.

    Recheck saved connection and generation on every use. Consumers must still
    enforce eligibility, permissions and immediate pre-dispatch revalidation.
    """
    from yes_man_mcp_response_diagnostics import continuity_event, receipt_state
    branch='receipt_shape'
    try:
        if (type(receipt) is not dict or
                set(receipt)!={'server_id','connection_identity','refresh_id','capture_id'} or
                any(type(value) is not str for value in receipt.values()) or type(tool_name) is not str): raise ValueError
        with _lock:
            entry=_entries.get(receipt['server_id'])
            receipt_state(receipt,entry,tool_name)
            branch='cache_not_complete'
            if entry is None or entry['status']!='complete': raise ValueError
            snapshot=entry['snapshot']
            expected={'server_id':snapshot['server_id'],'connection_identity':snapshot['connection_identity'],
                      'refresh_id':entry['refresh_id'],'capture_id':snapshot['capture_id']}
            branch='receipt_generation'
            if receipt!=expected: raise ValueError
            branch='saved_configuration'
            try:
                servers=[validate_server(row) for row in load()['servers']]
                if len({row['id'] for row in servers})!=len(servers): raise ValueError
                server=next(row for row in servers if row['id']==receipt['server_id'])
                _current(server)
                if connection_identity(server)!=receipt['connection_identity']: raise ValueError
            except Exception:
                _entries.pop(receipt['server_id'],None)
                raise
            branch='tool_lookup'
            row=next(row for row in snapshot['definitions'] if row['definition']['name']==tool_name)
            result=dict(deepcopy(row),receipt=deepcopy(receipt))
            branch='saved_configuration_after_copy'
            try: _current(server)
            except Exception:
                _entries.pop(receipt['server_id'],None)
                raise
            continuity_event('receipt_lookup','passed','complete')
            return result
    except Exception:
        continuity_event('receipt_lookup','rejected',branch)
        raise ValueError(_ERROR) from None


def claim_runtime_definition(server,tool_name,receipt):
    """Atomically consume a current scan as the baseline for one reconnect.

    Only digest/identity metadata leaves this claim. The new generation stays
    unusable until a complete same-transport scan publishes successfully.
    """
    from yes_man_mcp_response_diagnostics import continuity_event
    branch='receipt_generation'
    try:
        with _lock:
            record=require_definition(receipt,tool_name)
            branch='claim_binding'
            if (receipt['server_id']!=server['id'] or
                    receipt['connection_identity']!=connection_identity(server)): raise ValueError
            _current(server)
            branch='claim_refresh'
            refresh_id=begin_refresh(server)
            continuity_event('runtime_claim','passed','complete')
            return {'source_receipt':deepcopy(receipt),'refresh_id':refresh_id,
                    'definition_digest':record['definition_digest']}
    except Exception:
        continuity_event('runtime_claim','rejected',branch)
        raise ValueError(_ERROR) from None


def current_definition(server_id,tool_name):
    """Trusted local freshness recheck by the exact original identity pair.

    A newer complete scan may reobserve the same digest. Pending/invalidated
    scans do not qualify; this never reconnects or upgrades an old receipt.
    """
    try:
        with _lock:
            entry=_entries.get(server_id)
            if entry is None or entry['status']!='complete': raise ValueError
            snapshot=entry['snapshot']
            receipt={'server_id':snapshot['server_id'],'connection_identity':snapshot['connection_identity'],
                     'refresh_id':entry['refresh_id'],'capture_id':snapshot['capture_id']}
            return require_definition(receipt,tool_name)
    except Exception:
        raise ValueError(_ERROR) from None


def synchronize_navigator_receipt(cache,cache_lock,verification,*,context=None,outcome=None):
    """Atomic metadata-only CAS: navigator lock, then complete-definition lock.

    Called only with the existing coordinator's validated verification outcome.
    Never refreshes, replays, authorizes or changes execution settlement.
    """
    from yes_man_mcp_response_diagnostics import continuity_event, continuity_scope
    branch='sync_verification'
    try:
        from yes_man_mcp_definition_continuity import checked_runtime_verification
        verified=checked_runtime_verification(verification)
        server_id=verified['server_id']
        with cache_lock:
            with _lock:
                branch='sync_source_mismatch'
                entry=cache.get(server_id)
                if type(entry) is not dict or entry.get('complete_definition_receipt')!=verified['source_receipt']:
                    raise ValueError
                branch='sync_connection_mismatch'
                if entry.get('connection_identity')!=verified['connection_identity']: raise ValueError
                branch='sync_current_receipt'
                with continuity_scope(context,invocation_id=outcome.get('invocation_id') if type(outcome) is dict else None):
                    selected=require_definition(verified['runtime_receipt'],verified['tool_name'])
                branch='sync_definition_mismatch'
                if selected['definition_digest']!=verified['definition_digest']: raise ValueError
                snapshot=_entries[server_id]['snapshot']
                summaries=[{'name':row['definition']['name'],
                            'description':row['definition'].get('description','')[:4000],
                            'inputSchema':row['definition']['inputSchema']} for row in snapshot['definitions']]
                branch='sync_catalog_mismatch'
                def catalog(tools):
                    if type(tools) is not list or len(tools)>MAX_TOOLS: raise ValueError
                    result={}
                    for tool in tools:
                        if type(tool) is not dict or set(tool)!={'name','description','inputSchema'}: raise ValueError
                        name=tool['name']
                        if type(name) is not str or name in result: raise ValueError
                        result[name]=_encoded(tool)
                    return result
                if catalog(entry['tools'])!=catalog(summaries): raise ValueError
                # require_definition rechecks saved connection state. Both
                # locks remain held through publication of the owned new entry.
                branch='sync_current_receipt'
                with continuity_scope(context,invocation_id=outcome.get('invocation_id') if type(outcome) is dict else None):
                    require_definition(verified['runtime_receipt'],verified['tool_name'])
                updated=deepcopy(entry)
                updated['complete_definition_receipt']=deepcopy(verified['runtime_receipt'])
                cache[server_id]=updated
        continuity_event('navigator_receipt_sync','passed','complete',context=context,outcome=outcome)
        return deepcopy(verified['runtime_receipt'])
    except Exception:
        continuity_event('navigator_receipt_sync','rejected',branch,context=context,outcome=outcome)
        raise ValueError('Navigator MCP discovery receipt update was stale, conflicting, or unavailable.') from None
