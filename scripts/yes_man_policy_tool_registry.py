"""Request-local Policy discovery metadata; no connections or execution."""
from copy import deepcopy
import hashlib
import json

import mcp_servers
from yes_man_mcp_runtime import eligible_tools, model_tool_definitions, build_tool_mapping


def build_policy_tool_registry(discovery_by_server):
    """Build owned {tools, tool_mapping} metadata from trusted discovery cache.

    Input follows existing application discovery state: exact saved server IDs
    map to {tools: tools/list metadata list, connection_identity: fingerprint}.
    Only previously discovered, currently enabled servers with matching current
    connection fingerprints and explicitly enabled tools are included. Missing
    or stale discovery is unavailable, never a reason to discover/connect here.

    tools records contain canonical_name, server_id, tool_name, description and
    inputSchema. tool_mapping separately preserves exact original identities and
    saved approval policies. Always Ask remains approval-required; metadata
    eligibility is NOT execution authority. Future execution must revalidate.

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
        return {'tools':tools,'tool_mapping':mapping}
    except Exception:
        raise ValueError('Policy MCP metadata is unavailable, invalid, or changed.') from None
