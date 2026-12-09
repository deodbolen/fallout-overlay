"""Opt-in Chat Completions tool-format probe. Never executes a function."""
import argparse
import json
import re
import ssl
from urllib.error import HTTPError, URLError

import yes_man

DEFAULT_PROFILE='FortiAIGate-Frank-yesman'


def diagnose(profile=DEFAULT_PROFILE):
    """Send exactly one synthetic request through a saved profile; return safe fields.

    Read-only: does not select/save the profile, run reply(), or dispatch tools.
    Always probes Chat Completions, without changing the profile's API preference.
    """
    report={'http_status':None,'finish_reason':None,'tool_calls_exists':False,
            'functions':[],'literal_tool_call_markup':None}
    key=''
    try:
        saved=yes_man._profile_document().get('profiles',{}).get(profile)
        if not isinstance(saved,dict):
            report['error']='Saved profile was not found.'
            return report
        config=yes_man._connection_settings(saved)
        if config['protocol']!='OpenAI compatible':
            report['error']='Diagnostic requires an OpenAI-compatible profile.'
            return report
        key=config['api_key']
        target=yes_man.endpoint(dict(config,api_protocol='chat_completions'))
        payload={'model':config['model'],'stream':False,'temperature':0,'max_tokens':128,
                 'tool_choice':'auto','messages':[{'role':'user','content':'Call get_test_status with target=qwen.'}],
                 'tools':[{'type':'function','function':{'name':'get_test_status',
                     'description':'Synthetic diagnostic only; this function will not be executed.',
                     'parameters':{'type':'object','properties':{'target':{'type':'string'}},
                                   'required':['target'],'additionalProperties':False}}}]}
        headers={'Content-Type':'application/json','Accept':'application/json'}
        if key: headers['Authorization']='Bearer '+key
        request=yes_man.Request(target,data=json.dumps(payload).encode('utf-8'),headers=headers,method='POST')
        handlers=[yes_man.NoRedirect()]
        if not config['verify_tls']:
            handlers.append(yes_man.HTTPSHandler(context=ssl._create_unverified_context()))
        with yes_man.open_llm(yes_man.build_opener(*handlers),request,timeout=90) as response:
            status=response.status
            if type(status) is not int: raise ValueError
            report['http_status']=status
            raw=response.read(4*1024*1024+1)
        if len(raw)>4*1024*1024:
            report['error']='Diagnostic response exceeded the size limit.'
            return report

        def pairs(items):
            parsed={}
            for name,value in items:
                if name in parsed: raise ValueError
                parsed[name]=value
            return parsed

        def invalid_constant(_): raise ValueError

        def clean(text,limit):
            if not isinstance(text,str): raise ValueError
            if key: text=text.replace(key,'[redacted]')
            text=re.sub(r'(?i)bearer\s+\S+','[redacted]',text)
            return ''.join(char for char in text if char.isprintable())[:limit]

        def redact(value,depth=0):
            if depth>16: raise ValueError
            if isinstance(value,str): return clean(value,8192)
            if isinstance(value,list): return [redact(item,depth+1) for item in value]
            if isinstance(value,dict):
                return {clean(name,256):('[redacted]' if re.search(
                    r'(?i)token|password|secret|credential|authorization|cookie|api.?key|private.?key',name)
                    else redact(item,depth+1)) for name,item in value.items()}
            return value

        data=json.loads(raw,object_pairs_hook=pairs,parse_constant=invalid_constant)
        choice=data['choices'][0]; message=choice['message']
        if not isinstance(message,dict): raise ValueError
        finish=choice.get('finish_reason')
        report['finish_reason']=clean(finish,80) if finish is not None else None
        content=message.get('content')
        if content is not None and not isinstance(content,str): raise ValueError
        report['literal_tool_call_markup']=bool(re.search(r'<\s*/?\s*tool_calls?\b',content or '',re.I))
        calls=message.get('tool_calls')
        report['tool_calls_exists']='tool_calls' in message and calls is not None
        if calls is None: calls=[]
        if not isinstance(calls,list) or len(calls)>16: raise ValueError
        functions=[]
        for call in calls:
            if not isinstance(call,dict) or call.get('type')!='function': raise ValueError
            function=call['function']; arguments=function['arguments']
            if isinstance(arguments,str): arguments=json.loads(arguments,object_pairs_hook=pairs,parse_constant=invalid_constant)
            if not isinstance(arguments,dict): raise ValueError
            encoded=json.dumps(redact(arguments),ensure_ascii=True,allow_nan=False,separators=(',',':'))
            if len(encoded)>8192: raise ValueError
            functions.append({'name':clean(function['name'],256),'arguments':json.loads(encoded)})
        report['functions']=functions
    except HTTPError as error:
        report['http_status']=error.code
        report['error']=('Gateway returned HTTP 504 (upstream timeout).' if error.code==504
                         else 'HTTP request failed. Redirects are not followed.')
        error.close()  # Never display or parse potentially secret-reflecting bodies.
    except TimeoutError:
        report['error']='Local diagnostic request timed out.'
    except URLError as error:
        report['error']=('Local diagnostic request timed out.' if isinstance(error.reason,TimeoutError)
                         else 'Diagnostic connection failed; check connectivity and TLS trust.')
    except Exception:
        report['error']='Diagnostic configuration or response was invalid; details withheld.'
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',default=DEFAULT_PROFILE,help='Saved Yes Man connection profile name')
    report=diagnose(parser.parse_args().profile)
    print(json.dumps(report,ensure_ascii=True,allow_nan=False,indent=2))
    return 1 if 'error' in report else 0


if __name__=='__main__': raise SystemExit(main())
