"""Request-local Policy discovery metadata; no connections or execution."""
from copy import deepcopy
import hashlib
import json

import mcp_servers
from yes_man_mcp_runtime import eligible_tools, model_tool_definitions, build_tool_mapping


def _configuration_token(document):
    return hashlib.sha256(json.dumps(document,sort_keys=True,ensure_ascii=True,
                                     separators=(',',':'),allow_nan=False).encode('ascii')).hexdigest()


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
        fields=('id','transport','url','bearer_token','command','args','env','cwd')
        for server_id in sorted(discovery):
            server=servers.get(server_id)
            if server is None or not server['enabled']: continue
            cached=discovery[server_id]
            if (type(cached) is not dict or type(cached.get('tools')) is not list or
                    type(cached.get('connection_identity')) is not str):
                raise ValueError
            # Match the existing discovery-cache identity convention. The digest
            # and its credential-bearing source never leave this local check.
            encoded=json.dumps({key:server[key] for key in fields if key in server},
                               sort_keys=True,separators=(',',':')).encode('utf-8')
            if hashlib.sha256(encoded).hexdigest()!=cached['connection_identity']: continue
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
