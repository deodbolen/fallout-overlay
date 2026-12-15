"""Request-local Policy discovery metadata; no connections or execution."""
from copy import deepcopy
import hashlib
import json
import re
from urllib.parse import urlsplit

import mcp_servers
from yes_man_mcp_runtime import eligible_tools, model_tool_definitions, build_tool_mapping
from yes_man_policy_result_evidence import _redacted_result

MAX_CAPABILITY_TOOLS = 64
MAX_CAPABILITY_PARAMETERS_PER_TOOL = 24
MAX_CAPABILITY_PARAMETER_NAME_CHARS = 128
MAX_CAPABILITY_DESCRIPTION_CHARS = 512
MAX_CAPABILITY_BYTES = 32 * 1024
MAX_CAPABILITY_SOURCE_DESCRIPTION_CHARS = 1024 * 1024
_SENSITIVE_PARAMETER = re.compile(
    r'token|password|secret|credential|authorization|cookie|api.?key|private.?key|'
    r'endpoint|url|host|hostname|port|address|connection|server', re.I)


def _configuration_token(document):
    return hashlib.sha256(json.dumps(document,sort_keys=True,ensure_ascii=True,
                                     separators=(',',':'),allow_nan=False).encode('ascii')).hexdigest()


def _connection_identity(server):
    fields=('id','transport','url','bearer_token','command','args','env','cwd')
    encoded=json.dumps({key:server[key] for key in fields if key in server},
                       sort_keys=True,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def build_policy_tool_registry(discovery_by_server):
    """Build owned {tools, tool_mapping, configuration_token} discovery metadata.

    Input follows existing application discovery state: exact saved server IDs
    map to {tools: tools/list metadata list, connection_identity: fingerprint}.
    Only previously discovered, currently enabled servers with matching current
    connection fingerprints and explicitly enabled tools are included. Missing
    or stale discovery is unavailable, never a reason to discover/connect here.

    tools records contain canonical_name, server_id, tool_name, description and
    inputSchema. tool_mapping separately preserves exact original identities and
    saved approval policies. Always Ask remains approval-required; metadata
    eligibility is NOT execution authority. Future execution must revalidate.
    configuration_token is local stale-snapshot evidence, never model metadata.

    Canonical names use the existing immutable server/tool identity adapter;
    no aliases, approximate-name resolution, handlers or shared registry state.
    Arbitrary discovery fields and connection settings are never returned.
    Descriptions/schemas remain untrusted data, not executable instructions.
    """
    try:
        if type(discovery_by_server) is not dict: raise ValueError
        discovery=deepcopy(discovery_by_server)
        if any(type(key) is not str or not key.strip() for key in discovery): raise ValueError
        document=mcp_servers.load()
        servers={}
        for record in document['servers']:
            server=mcp_servers.validate_server(record)
            if server['id'] in servers: raise ValueError
            servers[server['id']]=server
        records=[]
        for server_id in sorted(discovery):
            server=servers.get(server_id)
            if server is None or not server['enabled']: continue
            cached=discovery[server_id]
            if (type(cached) is not dict or type(cached.get('tools')) is not list or
                    type(cached.get('connection_identity')) is not str):
                raise ValueError
            # Match the existing discovery-cache identity convention. The digest
            # and its credential-bearing source never leave this local check.
            if _connection_identity(server)!=cached['connection_identity']: continue
            eligible=eligible_tools(server,cached['tools'])
            records.extend(model_tool_definitions(sorted(eligible,key=lambda tool:tool['name'])))
        mapping=build_tool_mapping(records)
        tools=[]
        for record in records:
            function=record['definition']['function']
            # Strict JSON copying rejects non-finite/unsupported schema data.
            def check(value):
                if type(value) is dict:
                    if any(type(key) is not str for key in value): raise ValueError
                    for child in value.values(): check(child)
                elif type(value) is list:
                    for child in value: check(child)
                elif value is not None and type(value) not in (str,bool,int,float): raise ValueError
            check(function['parameters'])
            schema=json.loads(json.dumps(function['parameters'],allow_nan=False))
            tools.append({'canonical_name':function['name'],'server_id':record['server_id'],
                          'tool_name':record['tool_name'],'description':function['description'],
                          'inputSchema':schema})
        # Detect intervening configuration edits before returning metadata. This
        # is a request snapshot, never a lock or permission grant for execution.
        if mcp_servers.load()!=document: raise ValueError
        return {'tools':tools,'tool_mapping':mapping,'configuration_token':_configuration_token(document)}
    except Exception:
        raise ValueError('Policy MCP metadata is unavailable, invalid, or changed.') from None


def _connection_redactions(server,local_tokens=(),*,include_display_name=True):
    """Collect local text redactions, optionally excluding the public server label."""
    values={}
    def add(value,case_insensitive=False):
        if type(value) is str and value:
            values[value]=values.get(value,False) or case_insensitive
    for key in ('id','transport','url','bearer_token','command','cwd'):
        add(server.get(key))
    if include_display_name:
        add(server.get('name'),True)
    for value in server.get('args',[]): add(value)
    for key,value in server.get('env',{}).items():
        add(key); add(value)
    # validate_server preserves unknown fields for forward compatibility. Keep
    # their scalar values private too; malformed/deep metadata fails closed.
    visited=0
    def collect(value,depth=0):
        nonlocal visited
        visited+=1
        if visited>4096 or depth>16: raise ValueError
        if type(value) is str: add(value)
        elif type(value) is dict:
            for key,item in value.items():
                if type(key) is not str: raise ValueError
                add(key)
                if key!='tool_permissions': collect(item,depth+1)
        elif type(value) is list:
            for item in value: collect(item,depth+1)
    for key,value in server.items():
        if key not in ('tool_permissions','id','name','transport','url','bearer_token',
                       'command','cwd','args','env'):
            add(key); collect(value)
    fields=('id','transport','url','bearer_token','command','args','env','cwd')
    encoded=json.dumps({key:server[key] for key in fields if key in server},
                       sort_keys=True,separators=(',',':')).encode('utf-8')
    add(hashlib.sha256(encoded).hexdigest())
    for token in local_tokens: add(token)
    url=server.get('url')
    if type(url) is str and url:
        try:
            parsed=urlsplit(url)
            add(parsed.netloc,True); add(parsed.hostname,True)
            add(parsed.path); add(parsed.query)
        except ValueError:
            raise ValueError from None
    return values


def _contains_connection_value(value,redactions):
    folded=value.casefold()
    return any((candidate.casefold() in folded if insensitive else candidate in value)
               for candidate,insensitive in redactions.items())


def _safe_description(description,redactions):
    """Redact structured secrets and exact configured connection values first."""
    if len(description)>MAX_CAPABILITY_SOURCE_DESCRIPTION_CHARS: raise ValueError
    wrapped=_redacted_result({'content':[{'type':'text','text':description}]})
    sanitized=wrapped['content'][0]['text']
    for candidate,insensitive in sorted(redactions.items(),key=lambda item:len(item[0]),reverse=True):
        if insensitive:
            sanitized=re.sub(re.escape(candidate),'[redacted]',sanitized,flags=re.I)
        else:
            sanitized=sanitized.replace(candidate,'[redacted]')
    return sanitized,sanitized!=description


def _parameter_summary(schema,redactions):
    """Project only bounded top-level names/types/required bits from JSON Schema."""
    properties=schema.get('properties',{})
    required=schema.get('required',[])
    if type(properties) is not dict or type(required) is not list or any(type(key) is not str for key in properties):
        raise ValueError
    if any(type(name) is not str for name in required) or len(set(required))!=len(required): raise ValueError
    required_names=set(required)
    type_names={'null','boolean','object','array','number','integer','string'}
    summaries=[]
    names=sorted(set(properties)|required_names)
    omitted=max(0,len(names)-MAX_CAPABILITY_PARAMETERS_PER_TOOL)
    for name in names[:MAX_CAPABILITY_PARAMETERS_PER_TOOL]:
        definition=properties.get(name,{})
        if type(definition) is not dict: raise ValueError
        value=definition.get('type')
        if value is None:
            parameter_type='unspecified'
        elif type(value) is str and value in type_names:
            parameter_type=value
        elif (type(value) is list and value and
              all(type(item) is str and item in type_names for item in value)):
            parameter_type=' | '.join(value)
        else:
            raise ValueError
        if (len(name)>MAX_CAPABILITY_PARAMETER_NAME_CHARS or
                _SENSITIVE_PARAMETER.search(name) or _contains_connection_value(name,redactions)):
            omitted+=1
            continue
        summaries.append({'name':name,'type':parameter_type,'required':name in required_names})
    summary_complete=not any(key in schema for key in
        ('$ref','allOf','anyOf','oneOf','not','patternProperties'))
    if schema.get('additionalProperties',True) is not False: summary_complete=False
    return summaries,omitted,summary_complete


def project_policy_capabilities(registry_snapshot, *, discovery_status='complete'):
    """Return a bounded model-safe projection without local dispatch metadata.

    discovery_status must be the UI-owned completeness state. A complete empty
    registry means there are no currently eligible tools; incomplete metadata
    remains explicitly incomplete. Unavailable discovery is represented only
    by passing None. Snapshot tokens/mappings are revalidated locally and never
    appear in the returned projection. Descriptions and names remain untrusted
    data; this projection grants no permission, approval, or dispatch capability.
    """
    if discovery_status not in ('complete','incomplete','unavailable'):
        raise ValueError('Policy capability catalog is invalid or unavailable.')
    if discovery_status=='unavailable':
        if registry_snapshot is not None:
            raise ValueError('Policy capability catalog is invalid or unavailable.')
        return {'status':'unavailable','tools':[],'omitted_tool_count':0}
    try:
        if (type(registry_snapshot) is not dict or
                set(registry_snapshot)!={'tools','tool_mapping','configuration_token'} or
                type(registry_snapshot['tools']) is not list):
            raise ValueError
        snapshot=deepcopy(registry_snapshot)
        document=mcp_servers.load()
        if snapshot['configuration_token']!=_configuration_token(document): raise ValueError
        servers={}
        for record in document['servers']:
            server=mcp_servers.validate_server(record)
            if server['id'] in servers: raise ValueError
            servers[server['id']]=server
        names=[tool['canonical_name'] for tool in snapshot['tools']]
        # Empty selection still revalidates the entire snapshot, including exact
        # identity mapping, current enabled permissions and configuration token.
        select_policy_tools(snapshot,[],limit=max(1,len(names)))
        projection=[]
        omitted_tools=max(0,len(snapshot['tools'])-MAX_CAPABILITY_TOOLS)
        incomplete=discovery_status=='incomplete' or omitted_tools>0
        for tool in snapshot['tools'][:MAX_CAPABILITY_TOOLS]:
            if (type(tool) is not dict or type(tool.get('canonical_name')) is not str or
                    not tool['canonical_name'] or type(tool.get('description')) is not str or
                    type(tool.get('inputSchema')) is not dict):
                raise ValueError
            server=servers.get(tool.get('server_id'))
            if server is None: raise ValueError
            redactions=_connection_redactions(server,(snapshot['configuration_token'],))
            identity_sensitive_values=_connection_redactions(
                server,(snapshot['configuration_token'],),include_display_name=False)
            canonical=tool['canonical_name']
            if _contains_connection_value(canonical,identity_sensitive_values): raise ValueError
            description,description_sanitized=_safe_description(tool['description'],redactions)
            parameters,omitted_parameters,summary_complete=_parameter_summary(tool['inputSchema'],redactions)
            item={'canonical_name':tool['canonical_name'],
                  'description':description[:MAX_CAPABILITY_DESCRIPTION_CHARS],
                  'description_truncated':len(description)>MAX_CAPABILITY_DESCRIPTION_CHARS,
                  'description_sanitized':description_sanitized,
                  'parameters':parameters,
                  'parameters_complete':omitted_parameters==0 and summary_complete,
                  'omitted_parameter_count':omitted_parameters}
            if (omitted_parameters or not summary_complete or item['description_truncated'] or
                    description_sanitized):
                incomplete=True
            candidate=projection+[item]
            encoded=json.dumps({'status':'incomplete' if incomplete else 'complete',
                                'tools':candidate,'omitted_tool_count':omitted_tools},
                               ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('utf-8')
            if len(encoded)>MAX_CAPABILITY_BYTES:
                omitted_tools=len(snapshot['tools'])-len(projection)
                incomplete=True
                break
            projection.append(item)
        if mcp_servers.load()!=document: raise ValueError
        result={'status':'incomplete' if incomplete else 'complete',
                'tools':projection,'omitted_tool_count':omitted_tools}
        if len(json.dumps(result,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('utf-8'))>MAX_CAPABILITY_BYTES:
            raise ValueError
        return result
    except Exception:
        raise ValueError('Policy capability catalog is invalid, unavailable, stale, or exceeds its limit.') from None


def checked_policy_capability_projection(value):
    """Copy and strictly bound a previously produced model-safe projection."""
    try:
        if (type(value) is not dict or set(value)!={'status','tools','omitted_tool_count'} or
                value['status'] not in ('complete','incomplete','unavailable') or
                type(value['tools']) is not list or len(value['tools'])>MAX_CAPABILITY_TOOLS or
                type(value['omitted_tool_count']) is not int or value['omitted_tool_count']<0):
            raise ValueError
        projection=deepcopy(value)
        for tool in projection['tools']:
            if (type(tool) is not dict or set(tool)!={'canonical_name','description',
                    'description_truncated','description_sanitized','parameters',
                    'parameters_complete','omitted_parameter_count'} or
                    type(tool['canonical_name']) is not str or not tool['canonical_name'] or
                    len(tool['canonical_name'])>2048 or not tool['canonical_name'].isprintable() or
                    type(tool['description']) is not str or
                    len(tool['description'])>MAX_CAPABILITY_DESCRIPTION_CHARS or
                    type(tool['description_truncated']) is not bool or
                    type(tool['description_sanitized']) is not bool or
                    type(tool['parameters_complete']) is not bool or
                    type(tool['omitted_parameter_count']) is not int or
                    tool['omitted_parameter_count']<0 or type(tool['parameters']) is not list or
                    len(tool['parameters'])>MAX_CAPABILITY_PARAMETERS_PER_TOOL):
                raise ValueError
            for parameter in tool['parameters']:
                if (type(parameter) is not dict or set(parameter)!={'name','type','required'} or
                        type(parameter['name']) is not str or not parameter['name'] or
                        len(parameter['name'])>MAX_CAPABILITY_PARAMETER_NAME_CHARS or
                        type(parameter['type']) is not str or len(parameter['type'])>64 or
                        type(parameter['required']) is not bool):
                    raise ValueError
        encoded=json.dumps(projection,ensure_ascii=True,separators=(',',':'),allow_nan=False).encode('utf-8')
        if len(encoded)>MAX_CAPABILITY_BYTES: raise ValueError
        if projection['status']=='unavailable' and (projection['tools'] or projection['omitted_tool_count']):
            raise ValueError
        if projection['status']=='complete' and (projection['omitted_tool_count'] or any(
                tool['description_truncated'] or tool['description_sanitized'] or
                not tool['parameters_complete'] or tool['omitted_parameter_count']
                for tool in projection['tools'])):
            raise ValueError
        if any(not parameter['name'].isprintable()
               for tool in projection['tools'] for parameter in tool['parameters']):
            raise ValueError
        return projection
    except Exception:
        raise ValueError('Policy capability catalog is invalid or unavailable.') from None


def project_policy_capabilities_for_discovery(discovery_by_server, ui_status):
    """Project the UI's captured catalog, preserving incomplete/unavailable state."""
    unavailable={'status':'unavailable','tools':[],'omitted_tool_count':0}
    try:
        if type(ui_status) is not dict or ui_status.get('status') not in (
                'complete','empty','in_progress','failed','cancelled','unavailable'):
            return unavailable
        status=ui_status['status']
        if status=='unavailable':
            return unavailable
        if (set(ui_status)!={'status','total','completed','failed'} or
                any(type(ui_status[key]) is not int or ui_status[key]<0
                    for key in ('total','completed','failed'))):
            return unavailable
        document=mcp_servers.load()
        servers=[mcp_servers.validate_server(row) for row in document['servers']]
        ids=[server['id'] for server in servers]
        if len(ids)!=len(set(ids)): return unavailable
        enabled={server['id']:server for server in servers if server['enabled']}
        complete=False
        if status=='empty':
            complete=(not enabled and ui_status.get('total')==0 and
                      ui_status.get('completed')==0 and ui_status.get('failed')==0)
        elif status=='complete':
            total=ui_status.get('total'); completed=ui_status.get('completed'); failed=ui_status.get('failed')
            complete=(type(total) is int and type(completed) is int and type(failed) is int and
                      total>0 and total==len(enabled) and completed==total and failed==0 and
                      type(discovery_by_server) is dict and
                      all(server_id in discovery_by_server and
                          type(discovery_by_server[server_id]) is dict and
                          discovery_by_server[server_id].get('connection_identity')==_connection_identity(server)
                          for server_id,server in enabled.items()))
        projection_status='complete' if complete else 'incomplete'
        registry=build_policy_tool_registry(discovery_by_server)
        if registry['configuration_token']!=_configuration_token(document) or mcp_servers.load()!=document:
            return unavailable
        return checked_policy_capability_projection(
            project_policy_capabilities(registry,discovery_status=projection_status))
    except Exception:
        # Catalog metadata is optional for text-only conversation. Any
        # validation, redaction or freshness failure becomes explicitly absent.
        return unavailable


def select_policy_tools(registry_snapshot, canonical_names, limit=5):
    """Return owned {definitions, tool_mapping} for exact bounded selections.

    Input is a trusted build_policy_tool_registry() snapshot and a list of exact
    canonical_name strings. A positive integer limit defaults to five. Excess
    selections reject as a whole; nothing is silently truncated. Output follows
    original registry order, regardless of selection-list order. Only function
    envelopes belong in future model requests; mapping remains trusted local
    metadata and is not execution authority or satisfaction of Always Ask.

    Current configuration must match the snapshot token; all registry identities
    and permissions are rechecked against existing validators. Any stale,
    disabled, unknown, duplicate or inconsistent reference rejects the selection.
    No discovery, connections, handlers, model requests or execution occur.
    """
    try:
        if type(limit) is not int or limit<1: raise ValueError
        if type(canonical_names) is not list or len(canonical_names)>limit: raise ValueError
        if any(type(name) is not str or not name for name in canonical_names): raise ValueError
        wanted=set(canonical_names)
        if len(wanted)!=len(canonical_names): raise ValueError
        if (type(registry_snapshot) is not dict or
                set(registry_snapshot)!={'tools','tool_mapping','configuration_token'}):
            raise ValueError
        snapshot=deepcopy(registry_snapshot)
        if type(snapshot['tools']) is not list or type(snapshot['tool_mapping']) is not dict: raise ValueError
        document=mcp_servers.load()
        if snapshot['configuration_token']!=_configuration_token(document): raise ValueError
        servers={}
        for row in document['servers']:
            server=mcp_servers.validate_server(row)
            if server['id'] in servers: raise ValueError
            servers[server['id']]=server
        records=[]
        for tool in snapshot['tools']:
            if type(tool) is not dict: raise ValueError
            server=servers.get(tool['server_id'])
            if server is None: raise ValueError
            eligible=eligible_tools(server,[{'name':tool['tool_name'],
                                            'description':tool['description'],'inputSchema':tool['inputSchema']}])
            if len(eligible)!=1: raise ValueError
            record=model_tool_definitions(eligible)[0]
            if record['definition']['function']['name']!=tool['canonical_name']: raise ValueError
            records.append(record)
        mapping=build_tool_mapping(records)
        if mapping!=snapshot['tool_mapping'] or not wanted<=mapping.keys(): raise ValueError
        selected=[record for record in records if record['definition']['function']['name'] in wanted]
        if mcp_servers.load()!=document: raise ValueError
        return {'definitions':[deepcopy(record['definition']) for record in selected],
                'tool_mapping':{record['definition']['function']['name']:
                                dict(mapping[record['definition']['function']['name']]) for record in selected}}
    except Exception:
        raise ValueError('Policy MCP selection is invalid, unavailable, stale, or exceeds its limit.') from None
