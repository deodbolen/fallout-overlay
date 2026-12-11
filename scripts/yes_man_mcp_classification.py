"""Administrator-owned operation labels; never permissions or continuation.

Callers must supply exact current server records and complete tools/list tool
definitions from trusted application discovery, never model-provided objects.
Sequential runtime verification reads labels as evidence only. No label grants
continuation or authorization; discovery also reuses the pure digest helper.
"""
from copy import deepcopy
import fcntl
import hashlib
import json
import os
import re
import stat

from ssh_manager import atomic_json, config_dir
from mcp_servers import validate_server

FILENAME='yes-man-mcp-classifications.json'
LOCK_FILENAME='yes-man-mcp-classifications.lock'
CLASSIFICATIONS=('read_only','modifying','unknown')
MAX_FILE_BYTES=256*1024
MAX_RECORDS=512
MAX_DEFINITION_BYTES=64*1024
_ERROR='Invalid or unavailable MCP operation classification configuration.'


def _encoded(value):
    nodes=0
    def visit(item,depth):
        nonlocal nodes
        nodes+=1
        if nodes>8192 or depth>32: raise ValueError
        if type(item) is dict:
            if any(type(key) is not str for key in item): raise ValueError
            for child in item.values(): visit(child,depth+1)
        elif type(item) is list:
            for child in item: visit(child,depth+1)
        elif item is not None and type(item) not in (str,int,float,bool): raise ValueError
    visit(value,0)
    return json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('ascii')


def _identity(value):
    if (type(value) is not str or not value.strip() or len(value)>256 or
            not value.isprintable()): raise ValueError
    return value


def _label(value):
    if type(value) is not str or value not in CLASSIFICATIONS: raise ValueError
    return value


def definition_digest(tool):
    """Digest every supplied definition field; do not infer from its contents."""
    try:
        if type(tool) is not dict: raise ValueError
        _identity(tool.get('name'))
        if (type(tool.get('description','')) is not str or type(tool.get('inputSchema')) is not dict or
                tool['inputSchema'].get('type')!='object'): raise ValueError
        encoded=_encoded(tool)
        if len(encoded)>MAX_DEFINITION_BYTES: raise ValueError
        return hashlib.sha256(encoded).hexdigest()
    except (ValueError,TypeError,OverflowError,RecursionError):
        raise ValueError(_ERROR) from None


def _binding(server,tool):
    server=validate_server(server)
    server_id=_identity(server['id']); tool_name=_identity(tool.get('name'))
    # Conservative extra binding to the connection behind the saved identity.
    # Only its digest is retained; no endpoint, credentials or config is copied.
    fields=('id','transport','url','bearer_token','command','args','env','cwd')
    connection={key:server[key] for key in fields if key in server}
    return {'server_id':server_id,'tool_name':tool_name,
            'server_binding':hashlib.sha256(_encoded(connection)).hexdigest(),
            'definition_digest':definition_digest(tool)}


def _document(value):
    if (type(value) is not dict or set(value)!={'schema_version','revision','classifications'} or
            type(value['schema_version']) is not int or value['schema_version']!=1 or
            type(value['revision']) is not int or value['revision']<0 or
            type(value['classifications']) is not list or len(value['classifications'])>MAX_RECORDS): raise ValueError
    records=[]; seen=set()
    for row in value['classifications']:
        if type(row) is not dict or set(row)!={'server_id','tool_name','server_binding','definition_digest','classification'}:
            raise ValueError
        key=(_identity(row['server_id']),_identity(row['tool_name']))
        if key in seen: raise ValueError
        seen.add(key); _label(row['classification'])
        for field in ('server_binding','definition_digest'):
            if type(row[field]) is not str or re.fullmatch(r'[0-9a-f]{64}',row[field]) is None: raise ValueError
        records.append(deepcopy(row))
    return {'schema_version':1,'revision':value['revision'],
            'classifications':sorted(records,key=lambda row:(row['server_id'],row['tool_name']))}


def _read(directory):
    try:
        fd=os.open(directory/FILENAME,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    except FileNotFoundError:
        return {'schema_version':1,'revision':0,'classifications':[]}
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077: raise ValueError
        raw=stream.read(MAX_FILE_BYTES+1)
    if len(raw)>MAX_FILE_BYTES: raise ValueError
    def pairs(items):
        result={}
        for key,value in items:
            if key in result: raise ValueError
            result[key]=value
        return result
    def invalid(_): raise ValueError
    return _document(json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=invalid))


def load():
    """Missing store is empty; corruption never becomes a trusted default."""
    try: return _read(config_dir())
    except (OSError,ValueError,TypeError,UnicodeError,RecursionError):
        raise ValueError(_ERROR) from None


def resolve_classification(document,server,tool):
    """Pure exact-snapshot lookup. No matching record means unknown, not read."""
    try:
        current=_binding(server,tool)
        records=_document(document)['classifications']
        row=next((row for row in records if row['server_id']==current['server_id'] and
                  row['tool_name']==current['tool_name']),None)
        if row is None: return {'classification':'unknown','reason':'not_configured'}
        if row['server_binding']!=current['server_binding']:
            return {'classification':'unknown','reason':'server_changed'}
        if row['definition_digest']!=current['definition_digest']:
            return {'classification':'unknown','reason':'definition_changed'}
        return {'classification':row['classification'],'reason':'administrator_assignment',
                'binding':deepcopy(current),'revision':document['revision']}
    except (OSError,ValueError,TypeError,AttributeError,RecursionError,OverflowError):
        raise ValueError(_ERROR) from None


def classification_evidence(server,tool):
    """Resolve only an actually verified full definition; failures mean unknown."""
    binding=None
    try:
        binding=_binding(server,tool)
        document=load()
        decision=resolve_classification(document,server,tool)
        return {'classification':decision['classification'],'reason':decision['reason'],
                'revision':document['revision'],'binding':binding}
    except Exception:
        return {'classification':'unknown','reason':'configuration_unavailable',
                'revision':None,'binding':binding}


def checked_classification_evidence(value):
    """Pure validation of retained metadata; never a new classification grant."""
    if type(value) is not dict or set(value)!={'classification','reason','revision','binding'}: raise ValueError(_ERROR)
    _label(value['classification'])
    if value['reason'] not in ('administrator_assignment','not_configured','server_changed',
                               'definition_changed','configuration_unavailable'): raise ValueError(_ERROR)
    revision=value['revision']
    if value['reason']=='configuration_unavailable':
        if revision is not None or value['classification']!='unknown': raise ValueError(_ERROR)
    elif type(revision) is not int or revision<0: raise ValueError(_ERROR)
    if value['classification']!='unknown' and value['reason']!='administrator_assignment': raise ValueError(_ERROR)
    binding=value['binding']
    if binding is None:
        if value['reason']!='configuration_unavailable': raise ValueError(_ERROR)
    else:
        if type(binding) is not dict or set(binding)!={'server_id','tool_name','server_binding','definition_digest'}:
            raise ValueError(_ERROR)
        _identity(binding['server_id']); _identity(binding['tool_name'])
        for field in ('server_binding','definition_digest'):
            if type(binding[field]) is not str or re.fullmatch(r'[0-9a-f]{64}',binding[field]) is None: raise ValueError(_ERROR)
    return deepcopy(value)


def set_classification(server,tool,classification,*,expected_revision):
    """Explicit trusted administrator action; no model/UI/request caller added.

    Receives current application-owned snapshots, not names used to rediscover
    records. Revision is mandatory. Updating the digest requires a new explicit
    administrator decision; resolving never updates stored bindings.
    """
    try:
        if type(expected_revision) is not int or expected_revision<0: raise ValueError
        row=dict(_binding(server,tool),classification=_label(classification))
        directory=config_dir(); directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        fd=os.open(directory/LOCK_FILENAME,os.O_RDWR|os.O_CREAT|os.O_NONBLOCK|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'r+') as lock:
            info=os.fstat(lock.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid(): raise ValueError
            os.fchmod(lock.fileno(),0o600); fcntl.flock(lock,fcntl.LOCK_EX)
            current=_read(directory)
            if current['revision']!=expected_revision:
                raise ValueError('MCP classifications changed; reload before saving.')
            records=[old for old in current['classifications'] if
                     (old['server_id'],old['tool_name'])!=(row['server_id'],row['tool_name'])]
            updated=_document({'schema_version':1,'revision':current['revision']+1,
                               'classifications':records+[row]})
            if len(json.dumps(updated,indent=2).encode('utf-8'))>MAX_FILE_BYTES: raise ValueError
            atomic_json(directory/FILENAME,updated)
            return deepcopy(updated)
    except ValueError as error:
        if str(error)=='MCP classifications changed; reload before saving.': raise
        raise ValueError(_ERROR) from None
    except (OSError,TypeError,AttributeError,RecursionError,OverflowError):
        raise ValueError(_ERROR) from None
