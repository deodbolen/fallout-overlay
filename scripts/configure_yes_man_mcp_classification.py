"""Explicit local administrator CLI; metadata discovery only, never tools/call."""
import argparse
import json

import mcp_servers
from yes_man_request import RequestContext
from yes_man_mcp_test import run_discovery
from yes_man_mcp_definitions import require_definition, connection_identity
from yes_man_mcp_classification import CLASSIFICATIONS, load, set_classification


def main():
    parser=argparse.ArgumentParser(description='Explicit administrator MCP classification; never executes tools.')
    sub=parser.add_subparsers(dest='action',required=True)
    sub.add_parser('servers',help='List saved server IDs and labels without connection secrets.')
    tools=sub.add_parser('tools',help='Freshly discover complete tool metadata for one saved server.')
    tools.add_argument('--server-id',required=True)
    assign=sub.add_parser('set',help='Explicitly assign a label to a freshly discovered exact tool.')
    assign.add_argument('--server-id',required=True)
    assign.add_argument('--tool-name',required=True)
    assign.add_argument('--classification',required=True,choices=CLASSIFICATIONS)
    args=parser.parse_args()
    try:
        servers=[mcp_servers.validate_server(row) for row in mcp_servers.load()['servers']]
        if len({row['id'] for row in servers})!=len(servers): raise ValueError
        if args.action=='servers':
            print(json.dumps({'servers':[{'id':row['id'],'name':row['name'],'enabled':row['enabled']}
                                        for row in servers]},ensure_ascii=True,indent=2))
            return 0
        server=next(row for row in servers if row['id']==args.server_id)
        if not server['enabled']: raise ValueError
        # Read revision before blocking discovery so another administrator edit
        # causes a conflict rather than an implicit overwrite.
        before=load() if args.action=='set' else None
        context=RequestContext()
        discovered=run_discovery(server,context=context)
        if discovered.get('ok') is not True or discovered.get('complete_definition_status')!='complete': raise ValueError
        receipt=discovered['complete_definition_receipt']
        if args.action=='tools':
            rows=[]
            for tool in discovered['tools']:
                record=require_definition(receipt,tool['name'])
                rows.append({'tool_name':tool['name'],'definition_digest':record['definition_digest']})
            print(json.dumps({'tools':rows,'execution_attempted':False},ensure_ascii=True,indent=2))
            return 0
        full=require_definition(receipt,args.tool_name)
        current=[mcp_servers.validate_server(row) for row in mcp_servers.load()['servers']]
        if len({row['id'] for row in current})!=len(current): raise ValueError
        server_now=next(row for row in current if row['id']==server['id'])
        if not server_now['enabled'] or connection_identity(server_now)!=receipt['connection_identity']: raise ValueError
        saved=set_classification(server_now,full['definition'],args.classification,
                                 expected_revision=before['revision'])
        print(json.dumps({'classification':args.classification,'revision':saved['revision'],
                          'definition_digest':full['definition_digest'],'execution_attempted':False},
                         ensure_ascii=True,indent=2))
        return 0
    except KeyboardInterrupt:
        print('Classification configuration cancelled. No tool was executed.')
        return 130
    except Exception:
        print('Classification could not be saved or listed. Check availability, complete metadata and concurrent edits. No tool was executed.')
        return 1


if __name__=='__main__':
    raise SystemExit(main())
