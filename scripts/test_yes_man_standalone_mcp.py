"""Real headless chat/coordinator path with mocked model and MCP HTTP I/O."""
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, MagicMock, patch

import yes_man
import yes_man_ui as ui
import yes_man_mcp_runtime as runtime
import yes_man_mcp_terminal as terminal
from yes_man_request import RequestContext, RequestCancelled
import test_yes_man_search_delivery as delivery


def server_fixture(policy='always_allow', enabled=True):
    server={'id':'s','name':'Configured server','enabled':True,'transport':'streamable-http',
            'url':'https://mcp.example/mcp','bearer_token':'private-token','tool_permissions':{
                'inspect':{'enabled':enabled,'approval':policy}}}
    tools=[{'name':name,'description':'Inspect data','inputSchema':{'type':'object','properties':{}}}
           for name in ['inspect']+['other_'+str(i) for i in range(27)]]
    records=runtime.model_tool_definitions([{'server_id':'s','name':'inspect','description':'Inspect data',
        'inputSchema':tools[0]['inputSchema'],'permission':{'tool_name':'inspect','enabled':True,'approval':policy}}])
    mapping=runtime.build_tool_mapping(records); alias=next(iter(mapping))
    message={'role':'assistant','content':'','tool_calls':[{'type':'function','id':'call-1',
             'function':{'name':alias,'arguments':'{}'}}]}
    return server,tools,mapping,message


class StandaloneBridgeTests(unittest.TestCase):
    def invoke(self, policy='always_allow', enabled=True, decision=True, cancel=False):
        server,tools,mapping,message=server_fixture(policy,enabled)
        before=deepcopy((server,tools,mapping,message)); context=RequestContext()
        prompts=[]; transport=Mock(); transport.request.return_value={'content':[{'type':'text','text':'Actual result'}]}
        def present(proposal,resolve):
            prompts.append(proposal)
            if cancel: context.cancel()
            resolve(decision); resolve(True)  # Duplicate approval cannot override denial.
        with patch.dict('sys.modules',{'gi':None,'gi.repository':None,'yes_man_mcp_approval':None}), \
             patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch.object(runtime,'create_runtime_transport',return_value=transport) as factory:
            if cancel:
                with self.assertRaises(RequestCancelled):
                    terminal.mcp_tool_response(message,mapping,'OpenAI compatible',context,on_approval=present)
                result=None
            else:
                result=terminal.mcp_tool_response(message,mapping,'OpenAI compatible',context,on_approval=present)
        self.assertEqual((server,tools,mapping,message),before)
        return result,prompts,transport,factory

    def test_read_only_always_allow_uses_existing_dispatcher_without_gui(self):
        result,prompts,transport,factory=self.invoke()
        self.assertEqual(prompts,[])
        self.assertEqual(json.loads(result['tool_message']['content'])['status'],'success')
        transport.request.assert_called_once_with('tools/call',{'name':'inspect','arguments':{}},timeout=10)
        transport.close.assert_called_once()

    def test_approval_required_allows_only_explicit_yes(self):
        for decision in (True,False,'yes',None):
            with self.subTest(decision=decision):
                result,prompts,transport,factory=self.invoke('always_ask',decision=decision)
                self.assertEqual(len(prompts),1)
                self.assertEqual(prompts[0]['server_name'],'Configured server')
                self.assertNotIn('private-token',str(prompts))
                self.assertEqual(json.loads(result['tool_message']['content'])['status'],
                                 'success' if decision is True else 'denied')
                if decision is True: self.assertEqual(transport.request.call_count,1)
                else: factory.assert_not_called()

    def test_disabled_and_cancelled_calls_never_execute(self):
        result,prompts,transport,factory=self.invoke('always_allow',enabled=False)
        self.assertEqual(prompts,[]); factory.assert_not_called()
        self.assertEqual(json.loads(result['tool_message']['content'])['status'],'error')
        result,prompts,transport,factory=self.invoke('always_ask',cancel=True)
        factory.assert_not_called()

    def test_revocation_while_prompt_is_open_remains_authoritative(self):
        server,tools,mapping,message=server_fixture('always_ask')
        def revoke(proposal,resolve):
            server['tool_permissions']['inspect']['enabled']=False
            resolve(True)
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch.object(runtime,'create_runtime_transport') as factory:
            result=terminal.mcp_tool_response(message,mapping,'OpenAI compatible',on_approval=revoke)
        factory.assert_not_called()
        self.assertEqual(json.loads(result['tool_message']['content'])['status'],'error')

    def test_mixed_unknown_and_oversized_identity_rejected_before_coordinator(self):
        server,tools,mapping,message=server_fixture()
        invalid=[]
        mixed=deepcopy(message); mixed['tool_calls'].append({'id':'other','type':'function',
            'function':{'name':'web_search','arguments':'{"query":"test"}'}}); invalid.append(mixed)
        unknown=deepcopy(message); unknown['tool_calls'][0]['function']['name']='unknown'; invalid.append(unknown)
        oversized=deepcopy(message); oversized['tool_calls'][0]['id']='x'*1025; invalid.append(oversized)
        for item in invalid:
            with patch.object(terminal,'coordinate_tool_invocation') as coordinate:
                with self.assertRaises(ValueError): terminal.mcp_tool_response(item,mapping,'OpenAI compatible')
                coordinate.assert_not_called()

    def test_timeout_cancels_late_approval_instead_of_executing(self):
        server,tools,mapping,message=server_fixture('always_ask')
        now=[0]; prompts=[]
        def present(proposal,resolve): prompts.append(resolve); now[0]=301
        context=RequestContext()
        with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
             patch.object(runtime,'create_runtime_transport') as factory, \
             patch.object(terminal.time,'monotonic',side_effect=lambda:now[0]):
            with self.assertRaises(ValueError):
                terminal.mcp_tool_response(message,mapping,'OpenAI compatible',context,on_approval=present)
            self.assertTrue(context.is_cancelled())
            prompts[0](True)
            factory.assert_not_called()


class StandaloneChatTests(unittest.TestCase):
    def setUp(self):
        mode_loader = patch.object(ui.execution_mode_store, 'load',
                                   return_value={'execution_mode': 'standard'})
        mode_loader.start()
        self.addCleanup(mode_loader.stop)

    def test_model_sees_and_calls_eligible_tools_in_terminal_with_28_discovered(self):
        for api,protocol in (('chat_completions','OpenAI compatible'),('responses','OpenAI compatible'),
                             ('chat_completions','Ollama')):
            for policy,decision in (('always_allow',None),('always_ask','y'),('always_ask','n')):
                with self.subTest(api=api,protocol=protocol,policy=policy,decision=decision):
                    self.chat_case(api,protocol,policy,decision)

    def chat_case(self, api, protocol, policy, decision):
        server,tools,mapping,message=server_fixture(policy)
        before=deepcopy(server); alias=next(iter(mapping))
        screen=Mock(); screen.getmaxyx.return_value=(35,120)
        nav=SimpleNamespace(screen=screen,yes_man_messages=[],yes_man_mcp_discovered={
            's':{'connection_identity':ui._mcp_discovery_identity(server),'tools':tools}})
        fixture=delivery.SearchDeliveryTests()
        call=fixture.response(api,protocol,True)
        if api=='responses':
            call['output'][-1].update(name=alias,arguments='{}')
        else:
            envelope=call['message'] if protocol=='Ollama' else call['choices'][0]['message']
            envelope['tool_calls']=message['tool_calls']
        opener=MagicMock(); opener.open.side_effect=[fixture.stream(call),fixture.stream(fixture.response(api,protocol))]
        transport=Mock(); transport.request.return_value={'content':[{'type':'text','text':'Verified result'}]}
        keys=iter(('h','i','\n')); waiting=threading.Event(); prompt_count=[]
        deadline=time.monotonic()+3
        def panel(*args,**kwargs):
            if kwargs.get('transient_lines') is not None:
                prompt_count.append(1); waiting.set()
            return (0,15)
        def read(*args):
            try: return next(keys)
            except StopIteration: pass
            if waiting.is_set(): waiting.clear(); return decision
            if any(row['role']=='assistant' for row in nav.yes_man_messages): return '\x1b'
            if time.monotonic()>deadline: raise RuntimeError('Chat did not complete')
            time.sleep(.001); return '\x00'
        with ExitStack() as stack:
            env=dict(os.environ); env.pop('FALLOUT_EMBEDDED_SOCKET',None)
            stack.enter_context(patch.dict(os.environ,env,clear=True))
            stack.enter_context(patch.dict('sys.modules',{'gi':None,'gi.repository':None,'yes_man_mcp_approval':None}))
            stack.enter_context(patch('yes_man.settings',return_value=fixture.config(api,protocol)))
            stack.enter_context(patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}))
            stack.enter_context(patch.object(runtime,'create_runtime_transport',return_value=transport))
            stack.enter_context(patch('yes_man.build_opener',return_value=opener))
            stack.enter_context(patch.object(ui,'_collect_yes_man_discovery',return_value=None))
            stack.enter_context(patch.object(ui,'_exit_requested',threading.Event()))
            stack.enter_context(patch.object(ui,'install_exit_handler'))
            stack.enter_context(patch.object(ui,'portrait',return_value=False))
            stack.enter_context(patch.object(ui,'cursor'))
            stack.enter_context(patch.object(ui.curses,'mousemask',return_value=(0,0)))
            stack.enter_context(patch.object(ui.curses,'flushinp'))
            stack.enter_context(patch.object(ui,'chat_panel',side_effect=panel))
            stack.enter_context(patch.object(ui,'read_key',side_effect=read))
            ipc=stack.enter_context(patch('embedded_client.mcp_tool_response'))
            ui.chat(nav)
        ipc.assert_not_called()
        payloads=[json.loads(call.args[0].data) for call in opener.open.call_args_list]
        names=[tool['name'] if api=='responses' else tool['function']['name'] for tool in payloads[0]['tools']]
        self.assertEqual(set(names),{'web_search',alias})
        self.assertEqual(len(prompt_count),0 if policy=='always_allow' else 1)
        if decision=='n': transport.request.assert_not_called()
        else: transport.request.assert_called_once_with('tools/call',{'name':'inspect','arguments':{}},timeout=10)
        tool=(next(item for item in payloads[1]['input'] if item.get('type')=='function_call_output')['output']
              if api=='responses' else payloads[1]['messages'][-1]['content'])
        result=json.loads(tool)
        self.assertEqual(result['status'],'denied' if decision=='n' else 'success')
        self.assertEqual(nav.yes_man_messages[-1]['content'],'Final answer')
        self.assertEqual(server,before)


if __name__=='__main__': unittest.main()
