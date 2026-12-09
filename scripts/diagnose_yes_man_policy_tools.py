"""Opt-in Tool Execution native-call probe; never executes a function.

Invoke explicitly: python3 scripts/diagnose_yes_man_policy_tools.py --case A
Case B additionally requires --canonical-name. C/D obtain fresh metadata using
the existing bounded MCP discovery client. D requires the exact operation task.
Uses the selected policy's verified Tool Execution connection, not Standard's
active profile. One model request at most; no MCP registration or dispatch.
Only fixed categories, counts, booleans and HTTP status leave this module.
"""
import argparse
import hashlib
import json
import re
import ssl
from urllib.error import HTTPError, URLError

import yes_man
from yes_man_llm_policy_resolver import resolve_selected_roles
from yes_man_responses import response_message
from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
from yes_man_request import RequestContext


def _pairs(items):
    result={}
    for key,value in items:
        if key in result: raise ValueError
        result[key]=value
    return result


def _invalid_constant(_):
    raise ValueError


def _json(value):
    return json.loads(value,object_pairs_hook=_pairs,parse_constant=_invalid_constant)


def _fresh_discovery(context,server_id=None):
    """Initialize/list only; use saved connections, never caller-supplied schemas."""
    import mcp_servers
    from yes_man_mcp_test import run_discovery
    document=mcp_servers.load()
    servers=[mcp_servers.validate_server(row) for row in document['servers']]
    ids=[server['id'] for server in servers]
    if len(ids)!=len(set(ids)): raise ValueError
    servers=[server for server in servers if server['enabled'] and
             (server_id is None or server['id']==server_id)]
    if not servers: raise ValueError
    metadata={}
    fields=('id','transport','url','bearer_token','command','args','env','cwd')
    for server in servers:
        context.raise_if_cancelled()
        result=run_discovery(server,context=context)
        context.raise_if_cancelled()
        if result.get('ok') is not True: raise ValueError
        encoded=json.dumps({key:server[key] for key in fields if key in server},
                           sort_keys=True,separators=(',',':')).encode('utf-8')
        metadata[server['id']]={'tools':result['tools'],
            'connection_identity':hashlib.sha256(encoded).hexdigest()}
    if mcp_servers.load()!=document: raise ValueError
    return metadata


def diagnose(case='A',*,canonical_name=None,user_task=None,server_id=None):
    """Return sanitized evidence from one native named-function request.

    Native Ollama named choice is unsupported by the existing adapter contract,
    so that profile returns unsupported without network I/O. Cancellation is
    not claimed to interrupt blocking I/O; the transport's 90-second timeout
    and 4-MiB response bound are retained. No retries or protocol fallback.
    """
    report={'case_id':case if case in ('A','B','C','D') else None,
            'protocol':None,'http_status':None,'error_category':None,'output_token_count':None,
            'native_call_count':None,'function_name_match':None,
            'completion_status':'not_requested','provider_compatibility':'unverified'}
    def fail(category,compatibility='not_established'):
        report['error_category']=category
        report['provider_compatibility']=compatibility
        return report
    phase='configuration_unavailable'
    context=RequestContext()
    try:
        if case not in ('A','B','C','D'): return fail('invalid_case')
        resolved=resolve_selected_roles()
        config=resolved['roles']['tool_execution']['connection']
        # Resolver already validates the exact saved record and API preference.
        # Do not print or retain any resolved records in the report.
        config=yes_man._connection_settings(config)
        del resolved
        report['protocol']='ollama' if config['protocol']=='Ollama' else config['api_protocol']
        if config['protocol']=='Ollama':
            return fail('named_tool_choice_unsupported','unsupported')
        definition={'type':'function','function':{'name':'ping_test',
            'description':'Synthetic compatibility probe only. This function is never executed.',
            'parameters':{'type':'object','properties':{},'required':[],
                          'additionalProperties':False}}}
        messages=[{'role':'user','content':'Request the ping_test function once with an empty argument object.'}]
        name='ping_test'
        if case=='B' or (case in ('C','D') and canonical_name is not None):
            if (type(canonical_name) is not str or
                    re.fullmatch(MCP_TOOL_ALIAS_PATTERN,canonical_name) is None):
                return fail('exact_canonical_name_required')
            name=canonical_name
            definition['function']['name']=name
            messages=[{'role':'user','content':'Request the '+name+' function once with an empty argument object.'}]
        if case in ('C','D'):
            if case=='D' and (type(user_task) is not str or not user_task.strip() or len(user_task)>16384):
                return fail('exact_operation_task_required')
            phase='metadata_discovery_failed'
            discovery_metadata=_fresh_discovery(context,server_id)
            phase='trusted_definition_unavailable'
            from yes_man_policy_tool_registry import build_policy_tool_registry, select_policy_tools
            registry=build_policy_tool_registry(discovery_metadata)
            matches=[tool for tool in registry['tools'] if tool['tool_name']=='dailyroll_list_profiles' and
                     (canonical_name is None or tool['canonical_name']==canonical_name)]
            if len(matches)>1: return fail('ambiguous_trusted_definition')
            if len(matches)!=1: return fail('trusted_definition_unavailable')
            name=matches[0]['canonical_name']
            definition=select_policy_tools(registry,[name],limit=1)['definitions'][0]
            messages=[{'role':'user','content':'Request the '+name+' function once with an empty argument object.'}]
        model_request={'messages':messages,'tool_definitions':[definition],'tool_choice':name}
        if case=='D':
            if type(user_task) is not str or not user_task.strip() or len(user_task)>16384:
                return fail('exact_operation_task_required')
            from yes_man_policy_mcp_execution import _tool_proposal_request
            model_request=_tool_proposal_request([definition],user_task,target=name)
        responses=config['api_protocol']=='responses'
        phase='request_construction_rejected'
        config,target,payload=yes_man._completion_request(config,model_request['messages'],
            tool_definitions=model_request['tool_definitions'],tool_choice=model_request['tool_choice'])
        headers={'Content-Type':'application/json','Accept':'application/json'}
        if config['api_key']: headers['Authorization']='Bearer '+config['api_key']
        request=yes_man.Request(target,data=json.dumps(payload).encode('utf-8'),
                                headers=headers,method='POST')
        handlers=[yes_man.NoRedirect()]
        if not config['verify_tls']:
            handlers.append(yes_man.HTTPSHandler(context=ssl._create_unverified_context()))
        phase='connection_failed'
        report['completion_status']='requested'
        with yes_man.open_llm(yes_man.build_opener(*handlers),request,timeout=90) as response:
            if type(response.status) is not int: raise ValueError
            report['http_status']=response.status
            raw=response.read(4*1024*1024+1)
        phase='malformed_provider_response'
        if len(raw)>4*1024*1024: return fail('response_size_limit')
        data=_json(raw)
        if type(data) is not dict: raise ValueError
        usage=data.get('usage')
        if type(usage) is dict:
            tokens=usage.get('output_tokens' if responses else 'completion_tokens')
            if type(tokens) is int and tokens>=0: report['output_token_count']=tokens
        if data.get('error'):
            report['completion_status']='rejected'
            return fail('provider_request_rejected')
        phase='malformed_native_call'
        if responses:
            # Inspect native envelopes BEFORE normalization; prose is never
            # parsed as a call, even when it resembles function-call JSON.
            output=data.get('output')
            if type(output) is not list or any(type(item) is not dict for item in output): raise ValueError
            calls=[item for item in output if item.get('type')=='function_call']
            report['native_call_count']=len(calls)
            status=data.get('status','completed')
            report['completion_status']='completed' if status=='completed' else 'incomplete'
            if status!='completed': return fail('incomplete_provider_response')
            for item in output:
                if item.get('type')=='message':
                    content=item.get('content')
                    if type(content) is not list or any(type(block) is not dict for block in content): raise ValueError
                    if any(block.get('type')=='refusal' for block in content):
                        report['completion_status']='rejected'
                        return fail('provider_explicit_refusal')
            if not calls: return fail('missing_native_call')
            if len(calls)!=1: return fail('multiple_native_calls')
            # Reuse production argument/correlation/native replay validation.
            normalized=response_message(data)
            call=normalized['tool_calls'][0]
        else:
            choices=data.get('choices')
            if type(choices) is not list or len(choices)!=1 or type(choices[0]) is not dict: raise ValueError
            choice=choices[0]
            message=choice.get('message')
            if type(message) is not dict or message.get('role')!='assistant': raise ValueError
            calls=message.get('tool_calls')
            if calls is None: calls=[]
            if type(calls) is not list: raise ValueError
            report['native_call_count']=len(calls)
            finish=choice.get('finish_reason')
            if finish=='content_filter' or message.get('refusal'):
                report['completion_status']='rejected'
                return fail('provider_explicit_refusal')
            report['completion_status']='completed' if finish in ('stop','tool_calls') else 'incomplete'
            if report['completion_status']!='completed': return fail('incomplete_provider_response')
            if not calls: return fail('missing_native_call')
            if len(calls)!=1: return fail('multiple_native_calls')
            call=calls[0]
            if (type(call) is not dict or call.get('type')!='function' or
                    type(call.get('id')) is not str or not call['id'].strip()): raise ValueError
        function=call.get('function')
        if type(function) is not dict or type(function.get('name')) is not str: raise ValueError
        report['function_name_match']=function['name']==name
        arguments=function.get('arguments')
        if type(arguments) is not str: raise ValueError
        arguments=_json(arguments)
        if type(arguments) is not dict: raise ValueError
        if case in ('A','B') and arguments!={}: raise ValueError
        if case in ('C','D'):
            from yes_man_policy_mcp_schema import validate_policy_mcp_arguments
            validate_policy_mcp_arguments(arguments,definition['function']['parameters'])
        if not report['function_name_match']: return fail('function_name_mismatch')
        report['provider_compatibility']='native_named_call_confirmed'
        return report
    except HTTPError as error:
        report['http_status']=error.code
        report['completion_status']='rejected'
        category=('authentication_rejected' if error.code==401 else
                  'gateway_timeout' if error.code==504 else
                  'gateway_or_provider_request_rejected')
        error.close()  # Never read or display reflected error bodies.
        return fail(category)
    except TimeoutError:
        return fail('local_request_timeout')
    except URLError as error:
        return fail('local_request_timeout' if isinstance(error.reason,TimeoutError) else 'connection_failed')
    except KeyboardInterrupt:
        context.cancel()
        return fail('diagnostic_cancelled')
    except Exception:
        return fail(phase)
    finally:
        context.cancel()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',choices=('A','B','C','D'),default='A')
    parser.add_argument('--canonical-name',help='Exact canonical list_profiles identifier; never resolved approximately')
    parser.add_argument('--server-id',help='Exact saved MCP server ID to discover for C/D; optional if unique')
    parser.add_argument('--task',help='Exact production operation task for case D (without Execute MCP tool prefix)')
    options=parser.parse_args()
    report=diagnose(options.case,canonical_name=options.canonical_name,user_task=options.task,
                    server_id=options.server_id)
    print(json.dumps(report,ensure_ascii=True,allow_nan=False,indent=2))
    return 0 if report['provider_compatibility']=='native_named_call_confirmed' else 1


if __name__=='__main__': raise SystemExit(main())
