"""Terminal approval backend, coordinator, IPC polling, and mocked curses input."""
import importlib.util
import sys
from pathlib import Path
from copy import deepcopy
from types import ModuleType, SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

import embedded_client
import yes_man_ui as ui
import yes_man
import yes_man_mcp_runtime as runtime
from yes_man_mcp_authorization import InvocationApproval
from yes_man_request import RequestContext, RequestCancelled


class Loop:
    def __init__(self): self.timers={}; self.serial=0
    def idle_add(self, callback, *args): callback(*args); return 0
    def timeout_add(self, interval, callback):
        self.serial+=1; self.timers[self.serial]=callback; return self.serial
    def source_remove(self, source): self.timers.pop(source,None)
    def tick(self):
        for source,callback in list(self.timers.items()):
            if not callback(): self.timers.pop(source,None)


class TerminalApprovalTests(unittest.TestCase):
    def setUp(self):
        self.loop=Loop()
        gi=ModuleType('gi'); gi.require_version=lambda *args: None
        repo=ModuleType('gi.repository'); repo.GLib=self.loop; repo.Gtk=Mock(); repo.Gdk=Mock()
        self.repository=repo
        self.modules=patch.dict(sys.modules,{'gi':gi,'gi.repository':repo}); self.modules.start()
        self.addCleanup(self.modules.stop)
        spec=importlib.util.spec_from_file_location('yes_man_mcp_approval',Path(__file__).with_name('yes_man_mcp_approval.py'))
        self.backend=importlib.util.module_from_spec(spec); spec.loader.exec_module(self.backend)
        self.module_patch=patch.dict(sys.modules,{'yes_man_mcp_approval':self.backend}); self.module_patch.start()
        self.addCleanup(self.module_patch.stop)
        self.dialog=self.backend.TerminalApprovalDialog(Mock())

    def wait(self, predicate):
        deadline=time.monotonic()+2
        while not predicate():
            if time.monotonic()>deadline: self.fail('Asynchronous operation did not complete')
            time.sleep(.001)

    def approval(self, identifier='a'*32, arguments=None, context=None):
        approval=InvocationApproval(identifier,'model_tool','server','tool',arguments or {})
        completed=[]
        self.backend.request_invocation_approval(self.dialog,approval,display_name='Tool',server_name='Server',
            context=context,on_complete=lambda obj,allowed: completed.append((obj,allowed)))
        return approval,completed

    def test_allow_once_and_sequential_identities(self):
        first,done=self.approval(arguments={'password':'not-visible','nested':{'authorization':'secret'},'value':1})
        proposal=self.dialog.proposal()
        self.assertNotIn('not-visible',proposal['arguments'])
        self.assertNotIn('secret',proposal['arguments'])
        self.assertNotIn('server_id',proposal)
        self.assertTrue(self.dialog.decide('a'*32,True))
        self.assertEqual(done,[(first,True)])
        self.assertTrue(first.consume('a'*32,'model_tool','server','tool',
            {'password':'not-visible','nested':{'authorization':'secret'},'value':1}))
        self.assertFalse(self.dialog.decide('a'*32,True))
        second,other=self.approval('b'*32)
        self.assertFalse(self.dialog.decide('a'*32,True))
        self.assertEqual(other,[(second,False)])
        self.repository.Gtk.Window.assert_not_called()

    def test_denial_malformed_cancel_timeout_and_parent_close(self):
        for action in ('deny','malformed','cancel','timeout','close'):
            with self.subTest(action=action):
                self.dialog=self.backend.TerminalApprovalDialog(Mock())
                context=RequestContext(); approval,done=self.approval(context=context)
                if action=='deny': self.dialog.decide('a'*32,False)
                elif action=='malformed': self.dialog.decide('a'*32,'true')
                elif action=='cancel': context.cancel(); self.loop.tick()
                elif action=='timeout':
                    with patch.object(self.backend.time,'monotonic',return_value=float('inf')): self.loop.tick()
                else: self.dialog._parent_closed()
                self.assertEqual(done,[(approval,False)])
                self.assertNotEqual(approval.state,'approved')
                self.assertIsNone(self.dialog.proposal())

    def test_concurrent_request_cannot_replace_pending(self):
        first,done=self.approval()
        second,other=self.approval('b'*32)
        self.assertEqual(other,[(second,False)])
        self.assertEqual(self.dialog.proposal()['invocation_id'],'a'*32)
        self.assertEqual(done,[])
        self.dialog.decide('a'*32,False)
        self.assertEqual(done,[(first,False)])

    def test_coordinator_permissions_and_dispatcher_keep_authority(self):
        for policy,enabled,allow in (('always_ask',True,True),('always_ask',True,False),
                                     ('always_allow',True,None),('always_allow',False,None)):
            with self.subTest(policy=policy,enabled=enabled,allow=allow):
                self.dialog=self.backend.TerminalApprovalDialog(Mock())
                server={'id':'server','name':'Local server','transport':'streamable-http','url':'https://example.org/mcp',
                        'enabled':True,'tool_permissions':{'health':{'enabled':enabled,'approval':policy}}}
                records=runtime.model_tool_definitions([{'server_id':'server','name':'health','description':'Read',
                    'inputSchema':{'type':'object'},'permission':{'tool_name':'health','enabled':True,'approval':policy}}])
                mapping=runtime.build_tool_mapping(records); alias=next(iter(mapping))
                transport=Mock(); transport.request.return_value={'content':[{'type':'text','text':'ok'}]}
                completed=[]
                with patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}), \
                     patch.object(runtime,'create_runtime_transport',return_value=transport) as factory:
                    runtime.coordinate_tool_invocation(alias,{},mapping,self.dialog,RequestContext(),completed.append)
                    if policy=='always_ask' and enabled:
                        self.wait(lambda:self.dialog.proposal() is not None)
                        factory.assert_not_called()
                        self.dialog.decide(self.dialog.proposal()['invocation_id'],allow)
                    self.wait(lambda:bool(completed))
                    if enabled and allow is not False:
                        self.assertEqual(completed[0]['status'],'success')
                        transport.request.assert_called_once_with('tools/call',{'name':'health','arguments':{}},timeout=10)
                        transport.close.assert_called_once()
                    else:
                        factory.assert_not_called()
                        self.assertIn(completed[0]['status'],('denied','error'))
                self.assertIsNone(self.dialog.proposal())

    def test_host_ipc_binds_decision_to_request_and_invocation(self):
        # Exercise Host.handle without importing the GTK/VTE application shell.
        import ast
        import io
        import json
        import os
        import struct
        from mcp_delivery import checked_outcome, encode_poll_response
        tree=ast.parse(Path(__file__).with_name('embedded_app.py').read_text())
        host_class=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='Host')
        method=next(node for node in host_class.body if isinstance(node,ast.FunctionDef) and node.name=='handle')
        scope=dict(socket=SimpleNamespace(SOL_SOCKET=1,SO_PEERCRED=2),struct=struct,os=os,
                   json=json,threading=threading,GLib=self.loop,checked_outcome=checked_outcome,
                   encode_poll_response=encode_poll_response)
        exec(compile(ast.Module(body=[method],type_ignores=[]),'<host handler>','exec'),scope)
        host=SimpleNamespace(mcp_request=None,mcp_dialog=None,window=Mock(),closed=False)
        def send(command, **details):
            conn=Mock(); conn.__enter__=Mock(return_value=conn); conn.__exit__=Mock(return_value=False)
            conn.getsockopt.return_value=struct.pack('3i',1,os.getuid(),1)
            conn.makefile.return_value=io.BytesIO(json.dumps(dict(command=command,**details)).encode()+b'\n')
            scope['handle'](host,conn)
            return json.loads(conn.sendall.call_args.args[0])
        def route(message,mapping,protocol,dialog,context,complete):
            approval=InvocationApproval('a'*32,'model','server','health',{})
            self.backend.request_invocation_approval(dialog,approval,display_name='health',server_name='Actual server',
                context=context,on_complete=lambda obj,allowed:complete({'ok':False,'error':'Resolved'}))
        self.assertIs(send('mcp_capabilities')['terminal_approval'],True)
        with patch('yes_man.handle_mcp_tool_response',side_effect=route):
            self.assertEqual(send('mcp_response_start',request_id='b'*32,approval_ui='terminal',
                                  message={},tool_mapping={},protocol='Ollama'),{})
        self.assertIsInstance(host.mcp_dialog,self.backend.TerminalApprovalDialog)
        poll=send('mcp_response_poll',request_id='b'*32)
        self.assertEqual(poll['approval']['server_name'],'Actual server')
        self.assertIn('error',send('mcp_response_decide',request_id='c'*32,invocation_id='a'*32,approved=True))
        self.assertIsNotNone(host.mcp_dialog.proposal())
        self.assertIs(send('mcp_response_decide',request_id='b'*32,invocation_id='a'*32,approved=False)['accepted'],True)
        self.assertIs(send('mcp_response_poll',request_id='b'*32)['done'],True)
        self.repository.Gtk.Window.assert_not_called()


class TerminalPromptTests(unittest.TestCase):
    def test_inline_prompt_disappears_without_history_or_cache_mutation(self):
        from chat_transcript import ChatTranscript
        from test_chat_presentation import Screen
        from text_entry import TextField
        for key in ('y','n','\x1b'):
            with self.subTest(key=key):
                source=[{'role':'user','content':'Earlier question'},
                        {'role':'assistant','content':'Earlier answer'}]*100
                transcript=ChatTranscript(source); before=[dict(row) for row in transcript]
                cached=transcript.wrapped_lines(73,ui.wrap_chat_line)
                screen=Screen(width=120)
                nav=SimpleNamespace(screen=screen,draw=lambda *a,**k:screen.output.clear())
                field=TextField('Unsent draft')
                proposal={'server_name':'Server','tool_name':'health','arguments':'{"text":"**literal**"}'}
                shown=[]
                def read(*args):
                    shown.append(''.join(call[2] for call in screen.output))
                    return key
                with patch.object(ui,'cursor'),patch.object(ui.curses,'flushinp'), \
                     patch.object(ui.curses,'has_colors',return_value=False), \
                     patch.object(ui,'_exit_requested',threading.Event()),patch.object(ui,'read_key',side_effect=read), \
                     patch('chat_transcript.render_message',side_effect=AssertionError('history rewrapped')):
                    result=ui.terminal_mcp_approval(nav,proposal,RequestContext(),threading.Event(),
                                                    transcript=transcript,field=field)
                self.assertEqual(result,key=='y')
                self.assertIn('AUTHORIZATION',shown[0])
                self.assertIn('**literal**',shown[0])
                self.assertNotIn('AUTHORIZATION',''.join(call[2] for call in screen.output))
                self.assertEqual([dict(row) for row in transcript],before)
                self.assertIs(transcript.wrapped_lines(73,ui.wrap_chat_line),cached)
                self.assertEqual(field.value,'Unsent draft')

    def prompt(self, keys, context=None, done=None):
        nav=SimpleNamespace(screen=Mock(),draw=Mock())
        nav.screen.getmaxyx.side_effect=[(30,100),(14,25),(40,120)]*5
        proposal={'server_name':'Server\x1b[31m','tool_name':'health','arguments':'{\n  "value": 1\n}'}
        with patch.object(ui,'cursor'),patch.object(ui.curses,'flushinp'), \
             patch.object(ui,'_exit_requested',threading.Event()),patch.object(ui,'read_key',side_effect=keys), \
             patch.object(ui,'chat_panel',return_value=(0,10)) as panel:
            result=ui.terminal_mcp_approval(nav,proposal,context or RequestContext(),done or threading.Event())
        nav.panel=panel
        return result,nav

    def test_explicit_y_only_and_resize(self):
        result,nav=self.prompt([ui.curses.KEY_RESIZE,ui.curses.KEY_DOWN,'Y'])
        self.assertTrue(result)
        self.assertEqual(nav.panel.call_count,4)
        for call in nav.panel.call_args_list[:-1]:
            text=''.join(call.kwargs['transient_lines'])
            self.assertNotIn('\x1b',text)
            self.assertIn('Default: DENY',text)
        self.assertNotIn('transient_lines',nav.panel.call_args.kwargs)
        nav.draw.assert_not_called()
        for key in ('n','N','\x1b','\x1d','\n','\r',ui.curses.KEY_ENTER):
            self.assertFalse(self.prompt([key])[0])

    def test_cancellation_completion_and_display_failure_deny(self):
        context=RequestContext(); context.cancel()
        self.assertFalse(self.prompt([],context=context)[0])
        done=threading.Event(); done.set()
        self.assertFalse(self.prompt([],done=done)[0])
        self.assertFalse(self.prompt([RuntimeError('display failure')])[0])


class PollingApprovalTests(unittest.TestCase):
    def proposal(self, identifier='a'*32):
        return {'invocation_id':identifier,'server_name':'Server','tool_name':'health','arguments':'{}'}

    def test_polling_continues_while_decision_pending_and_duplicate_is_ignored(self):
        calls=[]; replies=[]; resolve=[]
        outcome={'ok':True,'tool_message':{'role':'tool','content':'denied'}}
        def request(command,**kwargs):
            calls.append((command,kwargs))
            if command=='mcp_response_poll':
                replies.append(1)
                if len(replies)==2: resolve[0](True); resolve[0](False)
                return {'done':True,'outcome':outcome} if len(replies)==3 else {'done':False,'approval':self.proposal()}
            return {'accepted':True}
        def present(proposal,callback): resolve.append(callback)
        with patch.object(embedded_client,'request',side_effect=request),patch.object(embedded_client.time,'sleep'):
            self.assertEqual(embedded_client.mcp_tool_response({}, {},'OpenAI compatible',on_approval=present),outcome)
        self.assertEqual(len(resolve),1)
        decisions=[kwargs for command,kwargs in calls if command=='mcp_response_decide']
        self.assertEqual(len(decisions),1)
        self.assertIs(decisions[0]['approved'],True)
        self.assertEqual(decisions[0]['invocation_id'],'a'*32)
        self.assertEqual(decisions[0]['request_id'],calls[0][1]['request_id'])
        self.assertEqual(calls[0][1]['approval_ui'],'terminal')

    def test_missing_ui_denies_and_malformed_or_replaced_proposals_cancel(self):
        for proposals in ([self.proposal()], [{'invocation_id':'bad'}], [self.proposal(),self.proposal('b'*32)]):
            calls=[]; polls=[]
            def request(command,**kwargs):
                calls.append((command,kwargs))
                if command=='mcp_response_poll':
                    polls.append(1)
                    index=len(polls)-1
                    return {'done':False,'approval':proposals[index]} if index<len(proposals) else {'done':True,'outcome':{'ok':False,'error':'Denied'}}
                return {}
            with patch.object(embedded_client,'request',side_effect=request),patch.object(embedded_client.time,'sleep'):
                if len(proposals)==1 and 'server_name' in proposals[0]:
                    embedded_client.mcp_tool_response({}, {},'Ollama')
                    decision=next(kwargs for command,kwargs in calls if command=='mcp_response_decide')
                    self.assertIs(decision['approved'],False)
                else:
                    with self.assertRaises(ValueError):
                        embedded_client.mcp_tool_response({}, {},'Ollama',on_approval=lambda *args:None)
                    self.assertIn('mcp_response_cancel',[command for command,_ in calls])
                    self.assertNotIn('mcp_response_decide',[command for command,_ in calls])

    def test_worker_timeout_and_cancellation_forward_cancel(self):
        for cancel in (True,False):
            context=RequestContext(); calls=[]
            def request(command,**kwargs):
                calls.append(command)
                if command=='mcp_response_poll' and cancel: context.cancel()
                return {'done':False}
            ticks=iter((0,0,301))
            with patch.object(embedded_client,'request',side_effect=request), \
                 patch.object(embedded_client.time,'monotonic',side_effect=lambda:next(ticks)), \
                 patch.object(embedded_client.time,'sleep'):
                with self.assertRaises(RequestCancelled if cancel else ValueError):
                    embedded_client.mcp_tool_response({}, {},'Ollama',context=context)
            self.assertEqual(calls[-1],'mcp_response_cancel')


class ChatApprovalIntegrationTests(unittest.TestCase):
    def setUp(self):
        mode_loader = patch.object(ui.execution_mode_store, 'load',
                                   return_value={'execution_mode': 'standard'})
        mode_loader.start()
        self.addCleanup(mode_loader.stop)

    def test_chat_returns_after_allow_deny_and_escape_on_main_input_thread(self):
        from contextlib import ExitStack
        import json
        for decision in ('y','n','\x1b'):
            with self.subTest(decision=decision):
                server={'id':'s','name':'Server','enabled':True,'transport':'streamable-http',
                        'url':'https://example.org/mcp','tool_permissions':{
                            'health':{'enabled':True,'approval':'always_ask'}}}
                tools=[{'name':'health','description':'Read','inputSchema':{'type':'object'}}]
                records=runtime.model_tool_definitions(runtime.eligible_tools(server,tools))
                alias=records[0]['definition']['function']['name']
                call={'role':'assistant','content':'','tool_calls':[{'type':'function','id':'call-1',
                      'function':{'name':alias,'arguments':'{}'}}]}
                screen=Mock(); screen.getmaxyx.return_value=(30,100)
                nav=SimpleNamespace(screen=screen,yes_man_messages=[],yes_man_mcp_discovered={
                    's':{'connection_identity':ui._mcp_discovery_identity(server),'tools':tools}})
                showing=threading.Event(); approvals=[]; threads=[]
                def draw(*args,**kwargs):
                    threads.append(threading.get_ident()); showing.set()
                nav.draw=draw
                keys=iter(('h','i','\n')); deadline=time.monotonic()+3
                def read(*args):
                    try: return next(keys)
                    except StopIteration: pass
                    if showing.is_set(): showing.clear(); return decision
                    if any(row['role']=='assistant' for row in nav.yes_man_messages): return '\x1b'
                    if time.monotonic()>deadline: raise RuntimeError('Chat failed to return')
                    time.sleep(.001); return '\x00'
                def bridge(message,mapping,protocol,context=None,on_approval=None):
                    event=threading.Event()
                    def resolve(allowed): approvals.append(allowed); event.set()
                    on_approval({'invocation_id':'a'*32,'server_name':'Server','tool_name':'health','arguments':'{}'},resolve)
                    if not event.wait(2): raise RuntimeError('Terminal did not resolve approval')
                    outcome={'status':'success' if approvals[-1] else 'denied','call_index':0,'invocation_id':'a'*32,
                             'model_tool_name':alias,'tool_call_id':'call-1'}
                    if approvals[-1]: outcome['result']={'content':[{'type':'text','text':'ok'}]}
                    return {'ok':True,'tool_message':yes_man.format_mcp_tool_result(outcome,protocol)}
                with ExitStack() as stack:
                    stack.enter_context(patch.dict('os.environ',{'FALLOUT_EMBEDDED_SOCKET':'/mock'}))
                    stack.enter_context(patch('yes_man.settings',return_value=dict(yes_man.DEFAULT,model='test',search_enabled=False)))
                    stack.enter_context(patch('mcp_servers.load',return_value={'schema_version':1,'servers':[server]}))
                    stack.enter_context(patch.object(ui,'_collect_yes_man_discovery',return_value=None))
                    stack.enter_context(patch.object(ui,'_exit_requested',threading.Event()))
                    stack.enter_context(patch.object(ui,'install_exit_handler'))
                    stack.enter_context(patch.object(ui,'portrait',return_value=True))
                    stack.enter_context(patch.object(ui,'cursor'))
                    stack.enter_context(patch.object(ui.curses,'mousemask',return_value=(0,0)))
                    stack.enter_context(patch.object(ui.curses,'flushinp'))
                    def panel_draw(*args,**kwargs):
                        if kwargs.get('transient_lines') is not None:
                            threads.append(threading.get_ident()); showing.set()
                        return (0,10)
                    panel=stack.enter_context(patch.object(ui,'chat_panel',side_effect=panel_draw))
                    stack.enter_context(patch.object(ui,'read_key',side_effect=read))
                    stack.enter_context(patch('embedded_client.request',return_value={'single_tool_response':True,'terminal_approval':True}))
                    stack.enter_context(patch('embedded_client.mcp_tool_response',side_effect=bridge))
                    stack.enter_context(patch('yes_man._completion',side_effect=[call,{'content':'Finished.'}]))
                    ui.chat(nav)
                self.assertEqual(approvals,[decision=='y'])
                self.assertEqual(nav.yes_man_messages[-1],{'role':'assistant','content':'Finished.'})
                self.assertTrue(all(ident==threading.get_ident() for ident in threads))
                self.assertGreater(panel.call_count,1)


if __name__=='__main__': unittest.main()
