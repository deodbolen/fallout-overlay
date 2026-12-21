"""Keyboard-operated Yes Man chat for the desktop navigator and SSH TUI."""
import curses
import os
import signal
from pathlib import Path
from functools import lru_cache
import threading
import re
import shlex
import uuid
import hashlib
import json
import queue
from copy import deepcopy
from yes_man_mcp_response_diagnostics import guard_event, continuity_event
import yes_man
import yes_man_tool_settings
import navigator_settings
import yes_man_execution_mode as execution_mode
import yes_man_execution_mode_store as execution_mode_store
from yes_man_execution import execute_request, POLICY_UNAVAILABLE
from yes_man_request import RequestContext, RequestCancelled
from navigator_input import read_key
from text_entry import TextField, draw_box, cursor, cells
from chat_transcript import ChatTranscript
from chat_markdown import BOLD, ITALIC, CODE, HEADING, STRIKE, LINK, DisplayLine, render_message, safe_text


# A separate GUI exit signal avoids relying solely on bytes queued in VTE.
_exit_requested=threading.Event()
_exit_handler_installed=False
MODE_CONFIGURATION_ERROR='Execution-mode configuration is invalid or unreadable. No request was started.'
MODE_BUSY='Cannot change execution mode while a Yes Man request is active.'
MODE_CHANGED='Execution mode changed while Yes Man was open. Reopen Yes Man before sending.'
MODE_UNCERTAIN='Cannot change execution mode: MCP cleanup is unconfirmed. Restart Fallout Overlay before changing modes.'


def _execution_state(nav):
    """UI-owned activity guard, retained after leaving chat until workers exit."""
    state=getattr(nav,'yes_man_execution_state',None)
    if not isinstance(state,dict):
        state={'lock':threading.Lock(),'active':set(),'uncertain':False}
        nav.yes_man_execution_state=state
    return state


def _begin_request(nav, *, expected_mode=None):
    """Resolve and optionally compare the submission mode before binding work."""
    state=_execution_state(nav)
    with state['lock']:
        try: mode=execution_mode.resolve_mode(execution_mode_store.load())
        except (OSError,ValueError): raise ValueError(MODE_CONFIGURATION_ERROR) from None
        if expected_mode is not None and mode!=execution_mode.validate_mode(expected_mode):
            raise ValueError(MODE_CHANGED)
        context=RequestContext(mode)
        token=object()
        state['active'].add(token)
    return state,token,context


def configure_execution_mode(nav):
    """Save a preference; active/unresolved requests still block mode changes."""
    state=_execution_state(nav)
    with state['lock']:
        if state['active']: nav.message=MODE_BUSY; return
        if state['uncertain']: nav.message=MODE_UNCERTAIN; return
        try:
            previous=execution_mode_store.load()
            saved=execution_mode.resolve_mode(previous)
        except (OSError,ValueError): nav.message=MODE_CONFIGURATION_ERROR; return
    labels=['Standard'+(' [Saved]' if saved==execution_mode.STANDARD else ''),
            'Policy (Experimental)'+(' [Saved]' if saved==execution_mode.POLICY else ''),'Cancel']
    choice=nav.menu('YES MAN // SETTINGS // EXECUTION MODE',labels,
                    detail='Saved preference: '+('Standard' if saved==execution_mode.STANDARD else 'Policy (Experimental)')+
                    '. Runtime: Standard available. '+POLICY_UNAVAILABLE)
    if choice not in (0,1): return
    selected=(execution_mode.STANDARD,execution_mode.POLICY)[choice]
    with state['lock']:
        if state['active']: nav.message=MODE_BUSY; return
        if state['uncertain']: nav.message=MODE_UNCERTAIN; return
        try:
            execution_mode_store.save({'execution_mode':selected},expected=previous)
        except (OSError,ValueError) as error:
            nav.message=('Execution-mode preference changed elsewhere. Reload settings before saving.'
                         if str(error)=='Execution-mode configuration changed; reload before saving.'
                         else 'Could not save execution mode. Reload settings before continuing.')
            return
    nav.message=('Saved mode preference: Standard. Runtime: Standard available.' if selected==execution_mode.STANDARD
                 else 'Saved mode preference: Policy (Experimental). '+POLICY_UNAVAILABLE)


def _policy_view_lines(policy, connections, width):
    """Display metadata only; never resolve a connection or substitute a ref."""
    lines=['Name: '+policy['name'],'',
           'Default LLM (explicit):']
    def assignment(reference):
        connection=connections.get(reference)
        return [('  '+connection['display_name']) if connection is not None
                else '  Unavailable connection (missing or not verified)']
    lines.extend(assignment(policy['default_llm']))
    for role,label in (('reasoning','Reasoning'),('personality','Personality'),
                       ('tool_discovery','Tool discovery'),('tool_execution','Tool execution'),
                       ('routing','Routing')):
        explicit=role in policy['roles']
        reference=policy['roles'][role] if explicit else policy['default_llm']
        lines.extend(['',label+(' (explicit):' if explicit else ' (inherited from Default LLM):')])
        lines.extend(assignment(reference))
    return [part for line in lines for part in wrap_chat_line(safe_text(line),max(1,width-1))]


def _policy_details(nav,policy,connections):
    offset=0; width=None; lines=[]
    while True:
        height,current_width=nav.screen.getmaxyx()
        if current_width!=width:
            width=current_width; lines=_policy_view_lines(policy,connections,width)
        visible=max(1,height-7)
        offset=max(0,min(offset,max(0,len(lines)-visible)))
        nav.draw('YES MAN // LLM POLICY',lines,offset,highlight=False,
                 detail='Read only; unavailable references cannot be edited. '+POLICY_UNAVAILABLE,
                 footer='Up/Down: Scroll   Enter / Esc: Back')
        key=nav.menu_key()
        if key in ('\x1b','\x1d','\x7f',curses.KEY_BACKSPACE,'q','Q','\n','\r',curses.KEY_ENTER): return
        if key in (curses.KEY_UP,'k'): offset-=1
        elif key in (curses.KEY_DOWN,'j'): offset+=1
        elif key==curses.KEY_PPAGE: offset-=visible
        elif key==curses.KEY_NPAGE: offset+=visible


def _policy_select_connection(nav,optional=False):
    from yes_man_llm_policy_management import binding_candidates, bind_saved_connection
    try:
        snapshot=binding_candidates()
        rows=snapshot['connections']
        labels=[safe_text(row['display_name']+(' [Unavailable]' if row['unavailable'] else '')) for row in rows]
        if optional: labels.insert(0,'Inherit Default')
        choice=nav.menu('LLM POLICY // CONNECTION',labels+['Cancel'],
                        detail='Choose a saved profile. Unavailable records cannot be assigned.')
        if choice is None or choice==len(labels): return None
        if optional and choice==0: return {'id':None}
        row=rows[choice-int(optional)]
        if row['unavailable']:
            nav.menu('CONNECTION UNAVAILABLE',['Back'],detail=row['unavailable'])
            return None
        return bind_saved_connection(row,expected_revision=snapshot['revision'])
    except (OSError,ValueError,TypeError,KeyError,RecursionError):
        nav.menu('CONNECTION NOT SELECTED',['Back'],
                 detail='Connection changed, is unavailable, or storage failed. No substitution. Unresolved bindings require recovery.')
        return None


def _policy_editor(nav,view,policy=None):
    """Edit reference-only data against the exact displayed store/catalog revisions."""
    from uuid import uuid4
    from yes_man_llm_policy_management import create, update
    connections={row['id']:row for row in view['connections']}
    if policy is not None and any(reference not in connections for reference in
                                 [policy['default_llm'],*policy['roles'].values()]):
        _policy_details(nav,policy,connections)
        return
    draft=({'schema_version':2,'id':'policy_'+uuid4().hex,'name':'','default_llm':None,'roles':{}}
           if policy is None else dict(policy,roles=dict(policy['roles'])))
    roles=(('reasoning','Reasoning'),('personality','Personality'),
           ('tool_discovery','Tool Discovery'),('tool_execution','Tool Execution'),
           ('routing','Routing'))
    message='Configuration only. '+POLICY_UNAVAILABLE
    def label(reference):
        if reference is None: return '(required)'
        row=connections.get(reference)
        return row['display_name'] if row else 'Unavailable connection'
    while True:
        entries=[('name','Name: '+(draft['name'] or '(required)')),
                 ('default_llm','Default LLM: '+label(draft['default_llm']))]
        entries.extend((role,title+': '+(label(draft['roles'][role]) if role in draft['roles']
                                       else 'Inherit Default')) for role,title in roles)
        entries.extend([('view','View assignments'),('save','Save Policy'),('cancel','Cancel')])
        choice=nav.menu('YES MAN // '+('CREATE POLICY' if policy is None else 'EDIT POLICY'),
                        [safe_text(text) for _,text in entries],detail=message)
        if choice is None or entries[choice][0]=='cancel': return
        action=entries[choice][0]
        if action=='name':
            value=nav.text('LLM POLICY // NAME',draft['name'])
            if value is not None: draft['name']=value
        elif action=='view':
            if draft['default_llm'] is None:
                message='Choose a Default LLM first.'
            else: _policy_details(nav,draft,connections)
        elif action=='save':
            if not draft['name'].strip() or draft['default_llm'] is None:
                message='Policy name and Default LLM are required.'; continue
            try:
                guards={'expected_revision':view['revision'],
                        'expected_catalog_revision':view['catalog_revision']}
                if policy is None: create(draft,**guards)
                else: update(policy['id'],{key:draft[key] for key in ('name','default_llm','roles')},**guards)
                return
            except (OSError,ValueError,TypeError,KeyError,RecursionError):
                message=('Save rejected: invalid data, unavailable references, changed configuration or storage failure. '
                         'Inputs retained. Cancel and reopen to reload stale selections.')
        else:
            optional=action!='default_llm'
            selection=_policy_select_connection(nav,optional)
            if selection is None: continue
            if selection['id'] is None: draft['roles'].pop(action,None)
            else:
                connections={row['id']:row for row in selection['connections']}
                view=dict(view,connections=selection['connections'],catalog_revision=selection['revision'])
                reference=selection['id']
                if optional: draft['roles'][action]=reference
                else: draft['default_llm']=reference


def _policy_choose_saved(nav,view):
    from yes_man_llm_policy_management import select_policy
    available={row['id'] for row in view['connections']}
    policies=view['policies']
    labels=[]
    for policy in policies:
        unavailable=any(ref not in available for ref in [policy['default_llm'],*policy['roles'].values()])
        labels.append(safe_text(policy['name'])+(' [Unavailable]' if unavailable else '')+
                      (' [Selected]' if policy['id']==view['selection']['policy_id'] else ''))
    choice=nav.menu('YES MAN // SELECT POLICY',labels+['Cancel'],
                    detail='Saved preference only. '+POLICY_UNAVAILABLE)
    if choice is None or choice==len(policies): return
    try:
        select_policy(policies[choice]['id'],expected_revision=view['revision'],
                      expected_catalog_revision=view['catalog_revision'],
                      expected_selection_revision=view['selection']['revision'])
    except (OSError,ValueError,TypeError,KeyError,RecursionError):
        nav.menu('POLICY NOT SELECTED',['Back'],
                 detail='Policy unavailable, configuration changed, or saving failed. Reload and select again.')


def policy_management_view(nav):
    """Policy management using the existing highlight-and-Enter UI."""
    from yes_man_llm_policy_management import list_policies
    selected=0; view=None; width=None; labels=[]; identifiers=[]
    def reload():
        try: return list_policies()
        except (OSError,ValueError,TypeError,KeyError,RecursionError): return None
    view=reload()
    while True:
        height,current_width=nav.screen.getmaxyx()
        if current_width!=width:
            width=current_width; labels=[]; identifiers=[]
            if view is None:
                labels=['Unable to read policies or verified connection metadata.']; identifiers=[None]
            elif not view['policies']:
                labels=['No LLM policies saved.']; identifiers=[None]
            else:
                available={connection['id'] for connection in view['connections']}
                for policy in view['policies']:
                    missing=any(reference not in available for reference in
                                [policy['default_llm'],*policy['roles'].values()])
                    rows=['Name: '+policy['name']]
                    if missing: rows.append('[Unavailable references]')
                    for row in rows:
                        wrapped=wrap_chat_line(safe_text(row),max(1,width-1))
                        labels.extend(wrapped); identifiers.extend([policy['id']]*len(wrapped))
            if view is not None:
                labels.append('Create Policy'); identifiers.append('__create__')
                labels.append('Select Policy'); identifiers.append('__select__')
            labels.append('Back'); identifiers.append(None)
        selected=max(0,min(selected,len(labels)-1))
        selection=view['selection'] if view is not None else None
        preference=('Selected Policy: '+selection['name'] if selection and selection['status']=='available' else
                    'Selected Policy: Unavailable' if selection and selection['status']=='unavailable' else
                    'Selected Policy: None')
        nav.draw('YES MAN // LLM POLICIES',labels,selected,detail=preference+' // '+POLICY_UNAVAILABLE,
                 footer='Up/Down: Select   Enter: Open   R: Refresh   Esc: Back')
        key=nav.menu_key()
        if key in ('\x1b','\x1d','\x7f',curses.KEY_BACKSPACE,'q','Q'): return
        if key in (curses.KEY_UP,'k'): selected-=1
        elif key in (curses.KEY_DOWN,'j'): selected+=1
        elif key==curses.KEY_PPAGE: selected-=max(1,height-7)
        elif key==curses.KEY_NPAGE: selected+=max(1,height-7)
        elif key in ('r','R'):
            view=reload(); width=None
        elif key in ('\n','\r',curses.KEY_ENTER):
            policy_id=identifiers[selected]
            if policy_id is None: return
            if policy_id=='__create__': _policy_editor(nav,view)
            elif policy_id=='__select__': _policy_choose_saved(nav,view)
            else:
                policy=next(row for row in view['policies'] if row['id']==policy_id)
                _policy_editor(nav,view,policy)
            view=reload(); width=None


def install_exit_handler():
    global _exit_handler_installed
    if not _exit_handler_installed:
        signal.signal(signal.SIGUSR1,lambda *_: _exit_requested.set())
        _exit_handler_installed=True
    _exit_requested.clear()


def secret(nav,label='LLM CONNECTION // API KEY',detail='Enter a replacement key. Empty clears it. Esc keeps the saved key.'):
    field=TextField(); cursor(True)
    try:
        while True:
            nav.draw(label,[],detail=detail)
            masked=TextField('*'*len(field.value)); masked.position=field.position
            draw_box(nav.screen,masked)
            key=read_key(nav.screen)
            if key in ('\n','\r',curses.KEY_ENTER): return field.value
            if key=='\x1b': return None
            field.edit(key)
    finally: cursor(False)


def configure(nav):
    try: config,editing_profile,profile_revision=yes_man.profile_editor_state()
    except (OSError,ValueError): nav.message='Could not load LLM profiles. Reload settings.'; return
    while True:
        entries=[('select','Select profile'),('server_type','Server type: '+config['protocol']),
                 ('api_protocol','API Protocol: '+{'chat_completions':'Chat Completions','responses':'Responses API'}.get(config['api_protocol'],'(invalid)')),
                 ('structured_output','Structured output: '+{
                     None:'Unconfigured','json_object':'JSON object mode',
                     'json_schema':'JSON Schema mode'}.get(config['structured_output'],'(invalid)')),
                 ('url','Server address: '+config['url']),('model','Model: '+(config['model'] or '(required)')),
                 ('api_key','API key: '+('Saved' if config['api_key'] else 'None')),
                 ('tls','Verify TLS certificate: '+('On' if config['verify_tls'] else 'Off')),
                 ('test','Test connection'),('save_as','Save as new profile'),
                 ('save','Save profile: '+editing_profile if editing_profile else 'Save new profile'),('cancel','Cancel')]
        choice=nav.menu('SETTINGS // LLM CONNECTIONS // '+(editing_profile or 'Unsaved connection'),
                        [label for _,label in entries],
                        detail=nav.message or 'Edits apply only to the named profile when saved. Cancel discards unsaved edits.')
        if choice is None: return
        action=entries[choice][0]
        if action=='cancel': return
        if action=='server_type':
            kind=nav.menu('SERVER TYPE',['OpenAI compatible','Ollama','Cancel'])
            if kind in (0,1):
                config['protocol']=('OpenAI compatible','Ollama')[kind]
                if config['url'] in (yes_man.DEFAULT['url'],'http://localhost:11434'):
                    config['url']='http://localhost:11434' if kind==1 else yes_man.DEFAULT['url']
        elif action in ('url','model','api_key'):
            field=action
            value=secret(nav) if field=='api_key' else nav.text('LLM CONNECTION // '+field.upper(),config[field])
            if value is not None: config[field]=value
        elif action=='save':
            try:
                name=editing_profile or nav.text('SAVE NEW LLM PROFILE AS')
                if name is None: continue
                yes_man.save_profile(name,config,overwrite=bool(editing_profile),expected=profile_revision)
                nav.yes_man_messages=[]
                nav.message='Profile saved: '+name.strip()
                return
            except (OSError,ValueError) as error: nav.message=str(error)
        elif action=='test': test_connection(nav,config)
        elif action=='tls': config['verify_tls']=not config['verify_tls']
        elif action=='save_as':
            name=nav.text('SAVE LLM PROFILE AS')
            if name is None: continue
            try:
                yes_man.save_profile(name,config)
                config,editing_profile,profile_revision=yes_man.profile_editor_state()
                nav.yes_man_messages=[]
                nav.message='Profile saved and selected: '+name.strip()
            except (OSError,ValueError) as error: nav.message=str(error)
        elif action=='select':
            selected=select_profile(nav)
            if selected is not None:
                try: config,editing_profile,profile_revision=yes_man.profile_editor_state()
                except (OSError,ValueError): nav.message='Could not load LLM profiles. Reload settings.'; return
        elif action=='api_protocol':
            selected=nav.menu('API Protocol',['Chat Completions','Responses API'],
                              detail='Responses API uses /v1/responses with the OpenAI compatible server type.')
            if selected in (0,1): config['api_protocol']=('chat_completions','responses')[selected]
        elif action=='structured_output':
            selected=nav.menu('STRUCTURED OUTPUT CAPABILITY',
                              ['Unconfigured','JSON object mode','JSON Schema mode','Cancel'],
                              detail='This records an explicitly configured capability; JSON Schema mode is not yet used for Routing.')
            if selected==0: config['structured_output']=None
            elif selected in (1,2):
                if config['protocol']=='Ollama':
                    nav.message='Structured output modes are unavailable for native Ollama connections.'
                else: config['structured_output']=('json_object','json_schema')[selected-1]


def select_profile(nav):
    try:
        document,revision=yes_man.profile_snapshot()
        names=sorted(document.get('profiles',{}),key=str.casefold)
        if not names:
            nav.message='No profiles saved. Use Settings > LLM Connections first.'; return None
        selected=nav.menu('SELECT LLM PROFILE',names+['Cancel'])
        if selected is None or selected==len(names): return None
        config=yes_man.select_profile(names[selected],expected=revision)
        nav.yes_man_messages=[]
        nav.message='Active profile saved: '+names[selected]
        return config
    except (OSError,ValueError) as error:
        nav.message=str(error)
        return None


def configure_tools(nav):
    config=yes_man_tool_settings.settings()
    while True:
        choice=nav.menu('SETTINGS // TOOLS // WEB SEARCH',[
            'Web search: '+('On' if config['search_enabled'] else 'Off'),
            'SearXNG address: '+(config['search_url'] or '(not configured)'), 'Save','Cancel'],
            detail=nav.message or 'Shared by all LLM profiles.')
        if choice is None or choice==3: return
        if choice==0: config['search_enabled']=not config['search_enabled']
        elif choice==1:
            value=nav.text('SEARXNG SERVER ADDRESS',config['search_url'])
            if value is not None: config['search_url']=value
        elif choice==2:
            try:
                yes_man_tool_settings.save(config)
                nav.yes_man_messages=[]
                nav.message='Web-search settings saved for all LLM profiles.'
                return
            except (OSError,ValueError) as error: nav.message=str(error)


def mcp_servers_panel(nav):
    from mcp_servers import load, validate_server
    native=bool(os.environ.get('FALLOUT_EMBEDDED_SOCKET'))
    def refresh_servers():
        labels=['+ Add Server'] if native else []
        identifiers=[None] if native else []
        try:
            servers=[validate_server(server) for server in load()['servers']]
            if not servers:
                labels.append('No MCP servers configured.'); identifiers.append(None)
            for server in servers:
                # Explicit allowlist: never render whole records or exception text.
                labels.append(server['name']+' // '+server['transport']+' // '+
                              ('Enabled' if server['enabled'] else 'Disabled'))
                identifiers.append(server['id'])
        except (OSError,ValueError,TypeError,KeyError,RecursionError):
            labels.append('Unable to read MCP server configuration.'); identifiers.append(None)
        return labels,identifiers
    labels,identifiers=refresh_servers()
    selected=0
    while True:
        visible=max(1,nav.screen.getmaxyx()[0]-7)
        limit=len(labels)-1
        selected=max(0,min(selected,limit))
        nav.draw('MCP Servers',labels,selected,highlight=True,
                 detail='Configure external MCP servers and manage their tools.')
        key=nav.menu_key()
        if key in ('\x1b','\x7f',curses.KEY_BACKSPACE,'q','Q'): return
        if key in ('\n','\r',curses.KEY_ENTER):
            if native and selected==0:
                added=add_mcp_server_form(nav)
                if added is not None:
                    labels,identifiers=refresh_servers()
                    selected=next((index for index,identifier in enumerate(identifiers)
                                   if identifier==added['id']),0)
            elif identifiers[selected] is not None:
                server_id=identifiers[selected]
                mcp_server_actions(nav,server_id)
                labels,identifiers=refresh_servers()
                selected=next((index for index,identifier in enumerate(identifiers)
                               if identifier==server_id),0)
        elif key in (curses.KEY_DOWN,'j'): selected+=1
        elif key in (curses.KEY_UP,'k'): selected-=1
        elif key==curses.KEY_NPAGE: selected+=visible
        elif key==curses.KEY_PPAGE: selected-=visible
        elif key==curses.KEY_HOME: selected=0
        elif key==curses.KEY_END: selected=limit


def add_mcp_server_form(nav,server=None):
    """Add or edit saved connection settings without connecting to a server."""
    from mcp_servers import add_server, update_server, validate_server
    original=validate_server(server) if server is not None else None
    draft={'name':'','transport':'streamable-http','url':'','bearer_token':'',
           'command':'','arguments':''}
    if original is not None:
        draft.update(name=original['name'],transport=original['transport'],
                     url=original.get('url',''),command=original.get('command',''),
                     arguments=shlex.join(original.get('args',[])))
    selected=0
    server_id=original['id'] if original is not None else uuid.uuid4().hex
    error=''
    try:
        while True:
            http=draft['transport']=='streamable-http'
            fields=('name','transport','url','bearer_token') if http else ('name','transport','command','arguments')
            labels=['Server name: '+draft['name'],
                    'Transport type: '+('Streamable HTTP' if http else 'stdio')]
            if http:
                labels+=['Endpoint URL: '+draft['url'],
                         'Bearer token: '+('[replacement set]' if draft['bearer_token'] else
                           '(saved; leave blank to retain)' if original and original.get('bearer_token') else '(optional)')]
            else:
                labels+=['Executable command: '+draft['command'],'Arguments: '+draft['arguments']]
            can_add=bool(draft['name'].strip() and draft['url' if http else 'command'].strip())
            selectable=(0,1,2,3,4,5) if can_add else (0,1,2,3,5)
            if selected not in selectable: selected=5
            action='SAVE' if original is not None else 'ADD'
            labels+=[action if can_add else action+' (disabled)','CANCEL']
            nav.draw('EDIT MCP SERVER' if original is not None else 'ADD MCP SERVER',labels,selected,
                     detail=error or ('Connection changes disable the server and clear tool permissions.' if original is not None
                                      else 'New servers are saved disabled. No connection or tool permissions are granted.'))
            key=nav.menu_key()
            position=selectable.index(selected)
            if key in (curses.KEY_UP,'k'): selected=selectable[max(0,position-1)]
            elif key in (curses.KEY_DOWN,'j'): selected=selectable[min(len(selectable)-1,position+1)]
            elif key in ('\x1b','\x7f',curses.KEY_BACKSPACE): return
            elif key in ('\n','\r',curses.KEY_ENTER):
                if selected==5: return
                if selected==4:
                    record={'id':server_id,'name':draft['name'],'transport':draft['transport']}
                    if original is None: record.update(enabled=False,tool_permissions={})
                    if http:
                        record['url']=draft['url']
                        if draft['bearer_token']: record['bearer_token']=draft['bearer_token']
                        elif original and original['transport']=='streamable-http' and 'bearer_token' in original:
                            record['bearer_token']=original['bearer_token']
                    else:
                        try: arguments=shlex.split(draft['arguments'])
                        except ValueError:
                            error='Arguments have unmatched quotes. Use quotes around arguments containing spaces.'
                            continue
                        record.update(command=draft['command'],args=arguments)
                        if original is None: record['env']={}
                    try:
                        added=update_server(server_id,record) if original is not None else add_server(record)
                    except ValueError as failure:
                        # Configuration validators use fixed messages. Redact the
                        # entered token defensively; never show an I/O exception.
                        error=str(failure)
                        for token in (draft['bearer_token'],original.get('bearer_token','') if original else ''):
                            if token: error=error.replace(token,'[redacted]')
                        error=''.join(char for char in error if char.isprintable())[:300]
                        continue
                    except (OSError,TypeError,RecursionError):
                        error='Could not save MCP configuration. Check the configuration file, permissions, and disk space.'
                        continue
                    nav.message='MCP server saved. No connection established.'
                    return added
                error=''
                field=fields[selected]
                if field=='transport':
                    choice=nav.menu('MCP TRANSPORT',['Streamable HTTP','stdio','Cancel'])
                    if choice in (0,1): draft['transport']=('streamable-http','stdio')[choice]
                elif field=='bearer_token':
                    value=secret(nav,'MCP SERVER // BEARER TOKEN',
                                 detail='Leave blank to retain the saved token. Esc keeps the current draft.' if original and original.get('bearer_token')
                                 else 'Optional token. Empty clears the draft. Esc keeps the current draft.')
                    if value is not None: draft[field]=value
                else:
                    value=nav.text(labels[selected].split(':',1)[0].upper(),draft[field])
                    if value is not None: draft[field]=value
    finally:
        draft.clear()


def mcp_server_actions(nav,server_id):
    from mcp_servers import load, validate_server, update_server
    while True:
        try:
            server=next((validate_server(row) for row in load()['servers'] if row.get('id')==server_id),None)
            if server is None: raise ValueError
        except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError):
            nav.message='Could not read the selected MCP server configuration.'
            return None
        toggle_label='Disable Server' if server['enabled'] else 'Enable Server'
        status='Enabled' if server['enabled'] else 'Disabled'
        choice=nav.menu('MCP SERVER // '+server['name']+' // '+status,
                        ['Edit Server','Test Connection','Discover Tools',toggle_label,'Back'],detail=nav.message)
        if choice is None or choice==4: return None
        if choice==0:
            changed=add_mcp_server_form(nav,server)
            if changed is not None: return changed
        elif choice==1: test_mcp_connection(nav,server_id)
        elif choice==2: discover_mcp_tools(nav,server_id)
        elif choice==3:
            try:
                update_server(server_id,{'enabled':not server['enabled']})
            except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError):
                nav.message='Could not save the MCP server state. No state change was confirmed.'
            else:
                nav.message='MCP server state saved. No connection established or tool permissions changed.'
            # Reload persisted state on the next iteration before displaying it.


def _mcp_discovery_identity(server):
    """Bind in-memory discovery to a connection without retaining its secrets."""
    fields=('id','transport','url','bearer_token','command','args','env','cwd')
    encoded=json.dumps({key:server[key] for key in fields if key in server},
                       sort_keys=True,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _mcp_discovery_cache(nav):
    """Navigator-owned metadata shared with verified receipt handoffs only.

    Initialize on the navigator thread. All readers/writers use this lock;
    receipt synchronization takes it before the complete-definition store lock.
    Workers never call curses while holding or updating this metadata.
    """
    if not hasattr(nav,'yes_man_mcp_discovery_lock'):
        nav.yes_man_mcp_discovery_lock=threading.RLock()
    if not hasattr(nav,'yes_man_mcp_discovered'): nav.yes_man_mcp_discovered={}
    return nav.yes_man_mcp_discovered,nav.yes_man_mcp_discovery_lock


def discover_mcp_tools(nav,server_id):
    from mcp_servers import load, validate_server
    active=getattr(nav,'mcp_tool_discovery',None)
    if active and not active['done'].is_set():
        nav.message='MCP tool discovery is already running.'
        return
    try:
        server=next((validate_server(row) for row in load()['servers'] if row.get('id')==server_id),None)
        if server is None: raise ValueError
    except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError):
        nav.message='Could not read the saved MCP server configuration.'
        return
    cache,cache_lock=_mcp_discovery_cache(nav)
    # Refresh replaces this server's metadata only after successful discovery.
    from yes_man_mcp_definitions import invalidate
    with cache_lock:
        cache.pop(server_id,None)
        invalidate(server_id)
    state={'done':threading.Event(),'result':None,'context':RequestContext()}
    nav.mcp_tool_discovery=state
    def work(server=server,state=state):
        try:
            from yes_man_mcp_test import run_discovery
            state['result']=run_discovery(server,context=state['context'])
        except Exception:
            state['result']={'ok':False,'error':'Could not complete MCP tool discovery.'}
        finally: state['done'].set()
    try: threading.Thread(target=work,daemon=True).start()
    except RuntimeError:
        state['done'].set()
        nav.message='Could not start MCP tool discovery.'
        return
    nav.screen.timeout(100)
    try:
        while not state['done'].is_set():
            nav.draw('DISCOVER MCP TOOLS',[server['name'],'Initializing and listing tools…'],
                     detail='Timeout: 20 seconds plus bounded cleanup. Esc: Cancel.',highlight=False)
            try: key=nav.menu_key()
            except curses.error: continue
            if key in ('\x1b','\x1d',curses.KEY_BACKSPACE,'\x7f'): return
        result=state['result']
        if state['context'].is_cancelled(): return
        if not result['ok']:
            lines=wrap_chat_line(result['error'],max(1,nav.screen.getmaxyx()[1]-2))
            nav.screen.timeout(-1)
            nav.menu('MCP DISCOVERY FAILED',lines+['Back'])
            return
        entry={
            'connection_identity':_mcp_discovery_identity(server),
            'tools':deepcopy(result['tools'])}
        if result.get('complete_definition_status')=='complete':
            entry['complete_definition_receipt']=deepcopy(result['complete_definition_receipt'])
        with cache_lock: cache[server_id]=entry
        # Display only names/descriptions. Ignore permission-like fields supplied
        # by the server; grants come exclusively from saved local configuration.
        permissions=server.get('tool_permissions',{})
        secrets=[value for value in [server.get('bearer_token',''),*server.get('env',{}).values()] if value]
        def display(value):
            for secret_value in sorted(secrets,key=len,reverse=True):
                value=value.replace(secret_value,'[redacted]')
            return ''.join(char if char.isprintable() else ' ' for char in value)
        offset=0; selected=0
        nav.screen.timeout(-1)
        tools=result['tools']
        def permission_label(name):
            permission=permissions.get(name,{})
            if permission.get('enabled') is not True: return 'Disabled'
            return 'Always Allow' if permission.get('approval')=='always_allow' else 'Always Ask'
        while True:
            width=max(1,nav.screen.getmaxyx()[1]-2)
            lines=[]; headers=[]
            for tool in tools:
                heading=wrap_chat_line(display(tool['name'])+' // '+permission_label(tool['name']),width)
                headers.append((len(lines),len(heading)))
                lines.extend(heading)
                lines.extend(wrap_chat_line(display(tool['description']) or '(No description provided.)',width))
                lines.append('')
            if not lines: lines=['No tools returned by this MCP server.']
            visible=max(1,nav.screen.getmaxyx()[0]-7)
            offset=max(0,min(offset,max(0,len(lines)-visible)))
            nav.draw('MCP TOOLS // '+server['name'],lines,offset,highlight=False,refresh=False,
                     detail='Up/Down: select tool. Enter: permissions. Page Up/Down: scroll. Esc: Back.')
            if tools:
                start,count=headers[selected]
                for index in range(start,start+count):
                    if offset<=index<offset+visible:
                        nav.put(4+index-offset,lines[index],curses.A_REVERSE)
            nav.screen.refresh()
            key=nav.menu_key()
            if key in ('\x1b','\x1d','\x7f',curses.KEY_BACKSPACE,'q','Q'): return
            if key in ('\n','\r',curses.KEY_ENTER):
                if not tools: return
                saved=mcp_tool_permission_menu(nav,server,tools[selected],display)
                if saved is not None:
                    permissions[saved['tool_name']]={'enabled':saved['enabled'],'approval':saved['approval']}
            elif key in (curses.KEY_DOWN,'j') and tools:
                selected=min(len(tools)-1,selected+1); offset=headers[selected][0]
            elif key in (curses.KEY_UP,'k') and tools:
                selected=max(0,selected-1); offset=headers[selected][0]
            elif key==curses.KEY_NPAGE: offset+=visible
            elif key==curses.KEY_PPAGE: offset-=visible
            elif key==curses.KEY_HOME: selected=0; offset=0
            elif key==curses.KEY_END:
                selected=max(0,len(tools)-1); offset=headers[selected][0] if tools else 0
    finally:
        state['context'].cancel()
        nav.screen.timeout(-1)


def mcp_tool_permission_menu(nav,server,tool,display):
    from mcp_servers import load, validate_server, validate_tool_permission, set_tool_permission
    try:
        current=next((validate_server(row) for row in load()['servers'] if row.get('id')==server['id']),None)
        if current is None: raise ValueError
        identity_fields=('transport','url','bearer_token','command','args','env','cwd')
        if any(current.get(field)!=server.get(field) for field in identity_fields):
            nav.menu('MCP TOOL PERMISSIONS',['Server connection changed. Discover tools again.','Back'])
            return None
        permission=validate_tool_permission(dict(current['tool_permissions'].get(tool['name'],{}),tool_name=tool['name']))
    except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError):
        nav.menu('MCP TOOL PERMISSIONS',['Could not read saved tool permissions.','Back'])
        return None
    configured=0 if not permission['enabled'] else 2 if permission['approval']=='always_allow' else 1
    selected=configured
    error=''
    states=('Disabled','Always Ask','Always Allow')
    while True:
        labels=[('[current] ' if index==configured else '          ')+label for index,label in enumerate(states)]+['Back']
        nav.draw('TOOL PERMISSION // '+display(tool['name']),labels,selected,
                 detail=error or 'Future execution only. This does not enable the server or run the tool.')
        key=nav.menu_key()
        if key in ('\x1b','\x1d','\x7f',curses.KEY_BACKSPACE,'q','Q'): return None
        if key in (curses.KEY_UP,'k'): selected=max(0,selected-1)
        elif key in (curses.KEY_DOWN,'j'): selected=min(3,selected+1)
        elif key in ('\n','\r',curses.KEY_ENTER):
            if selected==3: return None
            choice=validate_tool_permission({'tool_name':tool['name'],'enabled':selected!=0,
                                            'approval':'always_allow' if selected==2 else 'always_ask'})
            try:
                return set_tool_permission(server['id'],choice,expected_server=server)
            except ValueError:
                error='Could not save permissions. The configuration may have changed; rediscover if needed.'
            except (OSError,TypeError,KeyError,RecursionError):
                error='Could not save permissions. Check configuration access and disk space.'


def test_mcp_connection(nav,server_id):
    from mcp_servers import load, validate_server
    active=getattr(nav,'mcp_connection_test',None)
    if active and not active['done'].is_set():
        nav.message='An MCP connection test is already running.'
        return
    try:
        server=next((validate_server(row) for row in load()['servers'] if row.get('id')==server_id),None)
        if server is None: raise ValueError
    except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError):
        nav.message='Could not read the saved MCP server configuration.'
        return
    from yes_man_mcp_definitions import invalidate
    _,cache_lock=_mcp_discovery_cache(nav)
    with cache_lock: invalidate(server_id)
    state={'done':threading.Event(),'result':None}
    nav.mcp_connection_test=state
    def work(server=server,state=state):
        try:
            from yes_man_mcp_test import run_test
            state['result']=run_test(server)
        except Exception:
            state['result']={'ok':False,'error':'Could not complete the connection test.'}
        finally: state['done'].set()
    try: threading.Thread(target=work,daemon=True).start()
    except RuntimeError:
        state['done'].set()
        nav.message='Could not start the connection test.'
        return
    nav.screen.timeout(100)
    try:
        while not state['done'].is_set():
            nav.draw('MCP CONNECTION TEST',[server['name'],'Testing MCP initialization…'],
                     detail='Timeout: 20 seconds plus bounded cleanup. Esc: Back.',highlight=False)
            try: key=nav.menu_key()
            except curses.error: continue
            if key in ('\x1b','\x1d'): return
        result=state['result']
        if result['ok']:
            lines=[server['name'],'Connection successful.','Protocol: '+result['protocol']]
        else: lines=[server['name']]+wrap_chat_line(result['error'],max(1,nav.screen.getmaxyx()[1]-2))
    finally: nav.screen.timeout(-1)
    nav.menu('MCP CONNECTION TEST',lines+['Back'])


def test_connection(nav,config):
    try: config=yes_man.validate(config)
    except ValueError as error:
        nav.message=str(error); return
    done=threading.Event(); errors=[]
    def work():
        try: yes_man.reply(dict(config,search_enabled=False),[{'role':'user','content':'Connection test. Reply with OK.'}])
        except Exception as error: errors.append(error)
        finally: done.set()
    threading.Thread(target=work,daemon=True).start()
    nav.screen.timeout(100)
    frame=0
    try:
        while not done.is_set():
            nav.draw('LLM CONNECTION // TEST CONNECTION',
                     ['Checking server and model'+'.'*(frame%3+1),yes_man.endpoint(config),config['model']],
                     detail='Sending a short test message. Esc returns to settings.',highlight=False)
            frame+=1
            try: key=read_key(nav.screen,100)
            except curses.error: continue
            if key=='\x1b':
                nav.message='Connection test dismissed.'; return
        nav.message=('Connection failed: '+str(errors[0])) if errors else 'Connection successful! Server and model replied.'
    finally: nav.screen.timeout(-1)


def _start_yes_man_discovery(nav):
    """Discover enabled saved servers off-thread, without granting permissions."""
    previous=getattr(nav,'yes_man_auto_discovery',None)
    if previous is not None: previous['context'].cancel()
    from yes_man_mcp_definitions import invalidate
    _,cache_lock=_mcp_discovery_cache(nav)
    with cache_lock: invalidate()
    state={'context':RequestContext(),'events':queue.SimpleQueue(),'done':threading.Event(),
           'total':0,'completed':0,'failed':0,'finished':False}
    nav.yes_man_auto_discovery=state
    def work():
        try:
            from mcp_servers import load, validate_server
            from yes_man_mcp_test import run_discovery
            servers=[validate_server(row) for row in load()['servers']]
            ids=[server['id'] for server in servers]
            if len(ids)!=len(set(ids)): raise ValueError
            servers=[server for server in servers if server['enabled']]
            state['events'].put(('start',[server['id'] for server in servers]))
            for server in servers:
                if state['context'].is_cancelled(): break
                try:
                    result=run_discovery(server,context=state['context'])
                    entry=({'connection_identity':_mcp_discovery_identity(server),
                            'tools':deepcopy(result['tools'])} if result.get('ok') is True else None)
                    if entry is not None and result.get('complete_definition_status')=='complete':
                        entry['complete_definition_receipt']=deepcopy(result['complete_definition_receipt'])
                except Exception:
                    entry=None
                if state['context'].is_cancelled(): break
                state['events'].put(('result',(server['id'],entry)))
        except Exception:
            state['events'].put(('error',None))
        finally:
            # FIFO completion is collected only after every cache update. The
            # Event alone can race with the UI draining the result queue.
            state['events'].put(('finished',None))
            state['done'].set()
    try: threading.Thread(target=work,daemon=True).start()
    except RuntimeError:
        state['events'].put(('error',None)); state['events'].put(('finished',None)); state['done'].set()
    return state


def _collect_yes_man_discovery(nav):
    """Collect scans on the UI thread; receipt handoffs share the metadata lock."""
    state=getattr(nav,'yes_man_auto_discovery',None)
    if state is None or state['context'].is_cancelled(): return state
    cache,cache_lock=_mcp_discovery_cache(nav)
    while True:
        try: event,value=state['events'].get_nowait()
        except queue.Empty: break
        if event=='start':
            state['total']=len(value)
            with cache_lock:
                for server_id in value: cache.pop(server_id,None)
        elif event=='result':
            server_id,entry=value
            state['completed']+=1
            if entry is not None:
                with cache_lock: cache[server_id]=entry
            else: state['failed']+=1
        elif event=='finished':
            state['finished']=True
        else:
            state['failed']+=1
    return state


def _policy_discovery_status(nav):
    """UI-collected completion evidence matching the captured cache snapshot."""
    state=_collect_yes_man_discovery(nav)
    if state is None: return {'status':'unavailable'}
    if state['context'].is_cancelled(): status='cancelled'
    elif not state.get('finished',False): status='in_progress'
    elif state['failed'] or state['completed']<state['total']: status='failed'
    elif not state['total']: status='empty'
    else: status='complete'
    return {'status':status,'total':state['total'],'completed':state['completed'],'failed':state['failed']}


def run(nav):
    if not hasattr(nav,'yes_man_messages'): nav.yes_man_messages=[]
    native_tty=not bool(os.environ.get('FALLOUT_EMBEDDED_SOCKET')) and os.isatty(1)
    if native_tty:
        try: os.write(1,b'\x1b[?2004h')
        except OSError: native_tty=False
    discovery=_start_yes_man_discovery(nav)
    try:
        while True:
            _collect_yes_man_discovery(nav)
            choice=nav.menu('YES MAN // PERSONAL ASSISTANT',['Chat','New conversation','Select LLM profile','Execution mode','Prompt Debugger','Back'],
                            detail=nav.message or 'Yes Man is ready. Configured MCP tools discover in the background.')
            if choice is None or choice==5: return
            if choice==1: nav.yes_man_messages=[]; nav.message='New conversation started.'
            elif choice==2: select_profile(nav)
            elif choice==3:
                configure_execution_mode(nav)
                if discovery is None or discovery['context'].is_cancelled():
                    discovery=_start_yes_man_discovery(nav)
            elif choice==4:
                from yes_man_prompt_debugger_ui import run as prompt_debugger
                prompt_debugger(nav)
            else:
                chat(nav)
                return
    finally:
        if discovery is not None: discovery['context'].cancel()
        if native_tty:
            try: os.write(1,b'\x1b[?2004l')
            except OSError: pass


def portrait(visible):
    if not os.environ.get('FALLOUT_EMBEDDED_SOCKET'): return False
    from embedded_client import request
    request('yes_man_portrait',visible=visible,timeout=2)
    return True


def wrap_chat_line(text,width):
    """Keep words together; split only words wider than the full panel."""
    width=max(1,width)
    lines=[]; current=''; spacing=''
    for token in re.findall(r'\s+|\S+',text):
        if token.isspace():
            spacing=token.expandtabs(4)
            continue
        gap=spacing if current else ''
        if current and cells(current+gap+token)>width:
            lines.append(current); current=''; gap=''
        current+=gap
        for char in token:
            if current and cells(current+char)>width:
                lines.append(current); current=''
            current+=char
        spacing=''
    lines.append(current)
    return lines


@lru_cache(maxsize=1)
def cli_portrait():
    lines=Path(__file__).resolve().parent.parent.joinpath('assets/yes-man-cli.txt').read_text(encoding='utf-8').splitlines()
    lines=[''.join(char if char.isprintable() else ' ' for char in line).rstrip() for line in lines]
    while lines and not lines[0].strip(): lines.pop(0)
    while lines and not lines[-1].strip(): lines.pop()
    margin=min((len(line)-len(line.lstrip()) for line in lines if line.strip()),default=0)
    return tuple(line[margin:] for line in lines)


@lru_cache(maxsize=16)
def fit_cli_portrait(width,height):
    lines=cli_portrait()
    source_width=max((len(line) for line in lines),default=0)
    if not lines or not source_width or width<1 or height<1: return ()
    scale=min(1,width/source_width,height/len(lines))
    columns=max(1,int(source_width*scale)); rows=max(1,int(len(lines)*scale))
    padded=[line.ljust(source_width) for line in lines]
    return tuple(''.join(padded[min(len(lines)-1,int((y+.5)/scale))]
                              [min(source_width-1,int((x+.5)/scale))]
                         for x in range(columns)) for y in range(rows))


def pick_chat_tool(nav):
    """Choose an explicitly permitted discovered tool; never execute in the picker."""
    from mcp_servers import load, validate_server
    from yes_man_tools import ToolRegistry
    from yes_man_mcp_runtime import prepare_conversation_mcp_tools
    from yes_man_mcp_authorization import _arguments_snapshot
    auto=_collect_yes_man_discovery(nav)
    try:
        servers=[validate_server(row) for row in load()['servers']]
        ids=[server['id'] for server in servers]
        if len(ids)!=len(set(ids)): raise ValueError
        shared_cache,cache_lock=_mcp_discovery_cache(nav)
        with cache_lock: cache=deepcopy(shared_cache)
        discovered={server['id']:deepcopy(cache[server['id']]['tools'])
                    for server in servers if server['enabled'] and server['id'] in cache
                    and _mcp_discovery_identity(server)==cache[server['id']]['connection_identity']}
        staged=prepare_conversation_mcp_tools(ToolRegistry(),discovered)
        bindings=list(staged['tool_mapping'].values())
        names={server['id']:server['name'] for server in servers}
    except Exception:
        nav.menu('SELECT TOOL',['Could not read available MCP tools.','Back'])
        return None
    labels=['No tool — normal chat']+[names[row['server_id']]+' // '+row['tool_name'] for row in bindings]
    if not bindings:
        nav.menu('SELECT TOOL',['Tool discovery is still running. Try again shortly.' if auto and not auto['done'].is_set()
                                else 'No enabled tools available.','Discover tools in Settings > Tools > MCP Servers.',
                                'Enable the server and choose a tool permission.','Back'])
        return None
    choice=nav.menu('SELECT TOOL',labels+['Cancel'],
                    detail='Select a tool explicitly. Saved permissions and approval still apply.')
    if choice is None or choice==len(labels): return None
    if choice==0: return (None,None)
    binding=bindings[choice-1]
    definition=staged['definitions'][choice-1]['function']
    schema=definition['parameters']
    defaults={key:value['default'] for key,value in schema.get('properties',{}).items()
              if isinstance(value,dict) and 'default' in value} if isinstance(schema.get('properties',{}),dict) else {}
    while True:
        choice=nav.menu('TOOL // '+binding['tool_name'],['Set arguments and select','View description / schema','Cancel'])
        if choice is None or choice==2: return None
        if choice==1:
            lines=wrap_chat_line(definition['description'],max(1,nav.screen.getmaxyx()[1]-2))
            for line in json.dumps(schema,ensure_ascii=False,indent=2).splitlines():
                lines.extend(wrap_chat_line(line,max(1,nav.screen.getmaxyx()[1]-2)))
            nav.menu('TOOL DETAILS',lines+['Back'])
            continue
        value=nav.text('TOOL ARGUMENTS (JSON object)',json.dumps(defaults,ensure_ascii=False))
        if value is None: return None
        try:
            def argument_pairs(items):
                parsed={}
                for key,item in items:
                    if key in parsed: raise ValueError
                    parsed[key]=item
                return parsed
            arguments=json.loads(value,object_pairs_hook=argument_pairs)
            arguments=json.loads(_arguments_snapshot(arguments))
        except Exception:
            nav.menu('TOOL ARGUMENTS',['Enter a valid JSON object, such as {} for no arguments.','Back'])
            continue
        return ({'server_id':binding['server_id'],'tool_name':binding['tool_name'],'arguments':arguments},
                names[binding['server_id']]+' / '+binding['tool_name'])


def _chat_colors(nav):
    """Reserve chat pairs 2–8; pair 1 remains the navigator's terminal green."""
    colored=curses.has_colors()
    colors=getattr(curses,'COLORS',0); pairs=getattr(curses,'COLOR_PAIRS',0)
    changeable=colored and curses.can_change_color()
    try: italic=bool(getattr(curses,'A_ITALIC',0) and curses.tigetstr('sitm'))
    except curses.error: italic=False
    key=(colored,colors,pairs,changeable,italic)
    cached=getattr(nav,'yes_man_chat_colors',None)
    if isinstance(cached,dict) and cached.get('key')==key: return cached
    base=curses.color_pair(1) if colored else 0
    palette={'key':key,'frame':base,'assistant':base,'assistant_label':base|curses.A_BOLD,
             'user':base,'user_label':base|curses.A_BOLD|curses.A_UNDERLINE,
             'notice':base,'notice_label':base|curses.A_BOLD,
             'tool':base,'tool_label':base|curses.A_BOLD,
             'error':base|curses.A_BOLD,'error_label':base|curses.A_BOLD|curses.A_REVERSE,
             'italic':getattr(curses,'A_ITALIC',0) if italic else curses.A_UNDERLINE,
             'portrait':base|curses.A_REVERSE}
    try:
        if colored and pairs>=8:
            background=-1
            if changeable and colors>25:
                for index,rgb in {20:(25,90,40),21:(350,650,750),22:(820,900,920),
                                  23:(470,650,520),24:(550,760,600),25:(1000,550,550)}.items():
                    curses.init_color(index,*rgb)
                background=20
                foregrounds=(curses.COLOR_GREEN,21,22,24,23,25)
            elif colors>=256:
                foregrounds=(curses.COLOR_GREEN,73,253,108,109,203)
            else:
                foregrounds=(curses.COLOR_GREEN,curses.COLOR_CYAN,curses.COLOR_WHITE,
                             curses.COLOR_CYAN,curses.COLOR_GREEN,curses.COLOR_RED)
            for pair,foreground in enumerate(foregrounds,2): curses.init_pair(pair,foreground,background)
            palette.update(frame=curses.color_pair(2),assistant=curses.color_pair(2),
                           assistant_label=curses.color_pair(2)|curses.A_BOLD,
                           user_label=curses.color_pair(3)|curses.A_BOLD,user=curses.color_pair(4),
                           notice_label=curses.color_pair(5)|curses.A_BOLD,notice=curses.color_pair(6),
                           tool_label=curses.color_pair(5)|curses.A_BOLD,tool=curses.color_pair(6),
                           error_label=curses.color_pair(7)|curses.A_BOLD,error=curses.color_pair(7)|curses.A_BOLD)
    except curses.error: pass
    try:
        if colored and pairs>8:
            curses.init_pair(8,curses.COLOR_BLACK,curses.COLOR_GREEN)
            palette['portrait']=curses.color_pair(8)
    except curses.error: pass
    nav.yes_man_chat_colors=palette
    return palette


def chat_panel(nav,messages,field,offset,status,native,tool_label=None,tool_focus=False,thinking_context=None,
               transient_lines=None):
    screen=nav.screen; height,width=screen.getmaxyx()
    left=(int(width*.35) if native else (width-5)//2+4) if width>=60 else 1
    right=width-2; top=4; bottom=height-4
    capacity=max(1,right-left-3); visible=max(1,bottom-top-5)
    nav.draw('YES MAN // CHAT',[],detail=status,refresh=False)
    palette=_chat_colors(nav)
    attr=palette['frame']
    def put(row,col,text,style=0,base=None):
        if row<0 or row>=height-1 or col<0 or col>=width-1: return
        visible=[]; columns=0
        for char in safe_text(text):
            size=cells(char)
            if columns+size>width-col-1: break
            visible.append(char); columns+=size
        text=''.join(visible)
        # Clip in display cells first, never partway through UTF-8 bytes.
        try: screen.addnstr(row,col,text,len(text.encode('utf-8')),(attr if base is None else base)|style)
        except curses.error: pass
    for row in range(top,bottom+1): put(row,left,' '*max(1,right-left+1))
    put(top,left,'┌'+'─'*max(1,right-left-1)+'┐')
    put(bottom,left,'└'+'─'*max(1,right-left-1)+'┘')
    for row in range(top+1,bottom):
        put(row,left,'│'); put(row,right,'│')
    put(bottom-3,left,'├'+'─'*max(1,right-left-1)+'┤')
    put(bottom-2,left+2,'[+ Tool]',curses.A_REVERSE if tool_focus else curses.A_BOLD)
    nav.yes_man_tool_button=(bottom-2,left+2,left+10)
    put(bottom-2,left+12,('TOOL: '+tool_label if tool_label else 'MESSAGE')[:max(0,right-left-13)],curses.A_BOLD)
    if not native and left>6:
        panel_left=2; panel_top=top
        panel_w=left-4; panel_h=max(1,bottom-top+1)
        artwork=fit_cli_portrait(max(1,panel_w-4),max(1,panel_h-4))
        art_width=max((cells(line) for line in artwork),default=0)
        for row in range(panel_top,panel_top+panel_h):
            put(row,panel_left,' '*panel_w,base=palette['portrait'])
        art_left=panel_left+(panel_w-art_width)//2
        art_top=panel_top+(panel_h-len(artwork))//2
        for row,line in enumerate(artwork,art_top):
            put(row,art_left,line,base=palette['portrait'])
    if isinstance(messages,ChatTranscript):
        layout=messages
    else:
        layout=getattr(nav,'yes_man_transcript_layout',None)
        if not isinstance(layout,ChatTranscript):
            layout=ChatTranscript()
            nav.yes_man_transcript_layout=layout
        layout.sync(messages)
    lines=layout.wrapped_lines(capacity,wrap_chat_line)
    # The indicator belongs to the active request, never to stored messages or
    # the permanent wrapping cache. Keep the virtual tail viewport-sized so
    # showing/hiding it cannot copy or rewrap the accumulated transcript.
    thinking_lines=(render_message('notice','Yes Man is thinking…',capacity,wrap_chat_line)
                    if thinking_context is not None and not thinking_context.is_cancelled() else [])
    if transient_lines is not None: thinking_lines=transient_lines
    offset=max(0,min(offset,max(0,len(lines)+len(thinking_lines)-visible)))
    shown_lines=lines[offset:offset+visible]
    if len(shown_lines)<visible:
        start=max(0,offset-len(lines))
        shown_lines+=thinking_lines[start:start+visible-len(shown_lines)]
    for row,line in enumerate(shown_lines,top+1):
        role=getattr(line,'role','notice')
        if role not in ('user','assistant','notice','tool','error'): role='notice'
        label=getattr(line,'label',False)
        base=palette[role+('_label' if label else '')]
        if label: put(row,left+1,'!' if role=='error' else '>' if role=='user' else '|',base=base)
        column=left+2
        for text,flags in getattr(line,'runs',((str(line),0),)):
            if label: text=text[:capacity]
            style=0
            if flags&BOLD: style|=curses.A_BOLD
            if flags&ITALIC: style|=palette['italic']
            if flags&CODE: style|=curses.A_REVERSE
            if flags&HEADING: style|=curses.A_UNDERLINE
            if flags&STRIKE: style|=getattr(curses,'A_STRIKEOUT',0) or (curses.A_DIM|curses.A_UNDERLINE)
            if flags&LINK: style|=curses.A_UNDERLINE
            put(row,column,text,style,base=base)
            column+=cells(text)
    start=0
    while start<field.position and cells(field.value[start:field.position])>=capacity: start+=1
    shown=''
    for char in field.value[start:]:
        if cells(shown+char)>capacity: break
        shown+=char
    put(bottom-1,left+2,shown)
    try: screen.move(bottom-1,left+2+cells(field.value[start:field.position]))
    except curses.error: pass
    screen.refresh()
    return offset,visible


def terminal_mcp_approval(nav, proposal, context, done, *, transcript=None, field=None,
                          native=True, chat_offset=10**9):
    """Transient in-chat prompt; no approval text enters history or model context."""
    transcript=transcript if transcript is not None else ChatTranscript()
    field=field if field is not None else TextField()
    try:
        from chat_markdown import safe_text
        lines=['MCP TOOL ACCESS REQUEST','',
               'Server:     '+safe_text(proposal['server_name']),
               'Tool:       '+safe_text(proposal['tool_name']),
               'Permission: Always Ask',
               'Arguments (credentials redacted; display only):',
               *[safe_text(line) for line in proposal['arguments'].splitlines()],'',
               ('Approve this proposal only? No tool will execute.' if proposal.get('_approval_only') is True
                else 'Authorize this operation? This invocation only.'),
               '[N] DENY   [Y] ALLOW ONCE', 'ESC: Cancel   Enter: Deny   Default: DENY']
        offset=10**9; wrapped=[]; last_width=None
        cursor(False)
        try: curses.flushinp()  # Typing queued before the prompt is not consent.
        except curses.error: pass
        while not done.is_set() and not context.is_cancelled() and not _exit_requested.is_set():
            height,width=nav.screen.getmaxyx()
            if width!=last_width:
                capacity=max(1,width-2-((int(width*.35) if native else (width-5)//2+4) if width>=60 else 1)-3)
                wrapped=[DisplayLine('AUTHORIZATION','notice',(('AUTHORIZATION',BOLD),),label=True)]
                for line in lines:
                    # Proposed arguments are literal display data, not Markdown.
                    wrapped.extend(DisplayLine(part,'notice',((part,0),))
                                   for part in wrap_chat_line(line,capacity))
                wrapped.append(DisplayLine('','notice'))
                last_width=width
            offset,visible=chat_panel(nav,transcript,field,offset,'MCP authorization: Y allows once; N denies.',
                                      native,transient_lines=wrapped)
            try: key=read_key(nav.screen,100)
            except curses.error: continue
            if key in ('y','Y'):
                return not done.is_set() and not context.is_cancelled() and not _exit_requested.is_set()
            if key in ('n','N','\x1b','\x1d','\n','\r',curses.KEY_ENTER,curses.KEY_BACKSPACE): return False
            if key in (curses.KEY_UP,curses.KEY_PPAGE): offset=max(0,offset-(visible if key==curses.KEY_PPAGE else 1))
            if key in (curses.KEY_DOWN,curses.KEY_NPAGE): offset+=visible if key==curses.KEY_NPAGE else 1
        return False
    except Exception:
        return False
    finally:
        # Remove the virtual tail immediately on every exit path, including Y/N.
        try: chat_panel(nav,transcript,field,chat_offset,'',native)
        except Exception: pass
        cursor(True)


def _refresh_mcp_response_visibility(transcript):
    """Hide routine MCP activity by default, retaining errors and stored data."""
    show=navigator_settings.see_mcp_response()
    for message in transcript:
        summary=message.get('_mcp_summary')
        raw=message.get('_mcp_raw_response')
        if message.get('role')=='tool':
            status=message.get('_mcp_status')
            if status is None and isinstance(summary,str): status=summary.splitlines()[0].rsplit(': ',1)[-1]
            hidden=not show and status not in ('error','denied','cancelled')
            if message.get('_hidden') is not hidden: message['_hidden']=hidden
        if isinstance(summary,str) and isinstance(raw,str):
            content=summary+('\n'+raw if show and raw else '')
            if message['content']!=content: message['content']=content


def _inspect_policy_original(nav,transcript):
    """Reuse navigator selection/scroll widgets; inspect retained source only."""
    responses=[message for message in transcript if message.get('role')=='assistant' and
               type(message.get('_policy_result')) is dict]
    if not responses:
        nav.menu('YES MAN // ORIGINAL ANSWER',['Back'],detail='No retained Policy original is available for these responses.')
        return
    labels=[str(index+1)+'. '+safe_text(message['content']).replace('\n',' ')[:100]
            for index,message in enumerate(responses)]
    selected=nav.menu('YES MAN // SELECT RESPONSE',labels+['Back'],
                      detail='Select a response, then press Ctrl+O to inspect its original Reasoning answer.')
    if selected is None or selected==len(responses): return
    record=responses[selected]['_policy_result'].get('factual_answer')
    if type(record) is not dict or type(record.get('text')) is not str: return
    show_original=False; offset=0; width=None; lines=[]
    while True:
        height,current_width=nav.screen.getmaxyx()
        if current_width!=width:
            width=current_width
            text=record['text'] if show_original else responses[selected]['content']
            lines=[part for line in safe_text(text).split('\n') for part in wrap_chat_line(line,max(1,width-2))]
        visible=max(1,height-7)
        offset=max(0,min(offset,max(0,len(lines)-visible)))
        nav.draw('YES MAN // '+('ORIGINAL REASONING ANSWER' if show_original else 'SELECTED RESPONSE'),
                 lines,offset,highlight=False,detail='Presentation is not execution evidence.',
                 footer='Ctrl+O: Original   Up/Down: Scroll   Enter / Esc: Back')
        key=nav.menu_key()
        if key=='\x0f': show_original=True; width=None; offset=0
        elif key in ('\x1b','\x1d','\n','\r',curses.KEY_ENTER): return
        elif key in (curses.KEY_UP,'k'): offset-=1
        elif key in (curses.KEY_DOWN,'j'): offset+=1
        elif key==curses.KEY_PPAGE: offset-=visible
        elif key==curses.KEY_NPAGE: offset+=visible


def chat(nav):
    try: chat_entry_mode=execution_mode.resolve_mode(execution_mode_store.load())
    except (OSError,ValueError): nav.message=MODE_CONFIGURATION_ERROR; return
    policy_chat=chat_entry_mode==execution_mode.POLICY
    if policy_chat:
        config={}
    else:
        config=yes_man.settings()
        try: yes_man.validate(config)
        except ValueError:
            nav.message='Configure a connection under Settings > LLM Connections.'
            return
    messages=nav.yes_man_messages; offset=10**9
    # Display-only events must never become model conversation/routing data.
    if getattr(nav,'yes_man_display_source',None) is not messages:
        nav.yes_man_display_source=messages
        nav.yes_man_display_messages=ChatTranscript(messages)
    elif not isinstance(nav.yes_man_display_messages,ChatTranscript):
        nav.yes_man_display_messages=ChatTranscript(nav.yes_man_display_messages)
    transcript=nav.yes_man_display_messages
    if not hasattr(nav,'yes_man_sequence_reports'):
        nav.yes_man_sequence_reports=queue.SimpleQueue()
    sequence_reports=nav.yes_man_sequence_reports
    _refresh_mcp_response_visibility(transcript)
    discovery_progress=None
    activity=queue.SimpleQueue()
    normal_status='Enter: Send   Tab / Ctrl+T: + Tool   ↑↓: Scroll   Esc: Back'
    if policy_chat:
        normal_status='Policy: chat or one MCP operation. Ctrl+O: Select response / original. Esc: Back'
    status=normal_status
    selected_tool=None; tool_label=None; tool_focus=False
    previous_mouse=None
    try: previous_mouse=curses.mousemask(curses.BUTTON1_CLICKED|curses.BUTTON1_RELEASED)[1]
    except curses.error: pass
    field=TextField()
    task=None; result=[]; errors=[]; presentation=[]; done=threading.Event()
    request_context=None
    approvals=queue.SimpleQueue()
    install_exit_handler()
    native=portrait(True)
    nav.screen.timeout(100); cursor(True)
    try:
        while True:
            if _exit_requested.is_set(): return
            while True:
                try: original_transcript,report=sequence_reports.get_nowait()
                except queue.Empty: break
                original_transcript.append(report)
                if original_transcript is transcript: offset=10**9
            try: proposal,resolve=approvals.get_nowait()
            except queue.Empty: pass
            else:
                approval_done=proposal.get('_approval_done') if isinstance(proposal,dict) else None
                if not isinstance(approval_done,threading.Event): approval_done=done
                resolve(terminal_mcp_approval(nav,proposal,request_context,approval_done,transcript=transcript,
                                             field=field,native=native,chat_offset=offset)
                        if task is not None and not done.is_set() and not request_context.is_cancelled() else False)
            auto=_collect_yes_man_discovery(nav)
            if auto is not None and not auto['context'].is_cancelled():
                progress=(id(auto),auto['total'],auto['completed'],auto['failed'],auto.get('finished',False))
                if progress!=discovery_progress:
                    discovery_progress=progress
                    if auto['total'] or auto['failed']:
                        notice=('MCP discovery finished: '+str(max(0,auto['completed']-auto['failed']))+' server(s) ready; '+str(auto['failed'])+' unavailable.'
                                if auto.get('finished',False) else 'Discovering MCP tools: '+str(auto['completed'])+'/'+str(auto['total'])+' server(s) checked.')
                        transcript.append({'role':'notice','content':notice}); offset=10**9
            while True:
                try: event=activity.get_nowait()
                except queue.Empty: break
                if request_context is not None and not request_context.is_cancelled():
                    transcript.append(event)
                    if not event.get('_hidden'): offset=10**9
            discovery_status=''
            if auto is not None and not auto['context'].is_cancelled():
                if not auto.get('finished',False): discovery_status='   MCP discovering: '+str(auto['completed'])+'/'+str(auto['total'])
                elif auto['failed']: discovery_status='   MCP discovery: '+str(auto['failed'])+' server(s) unavailable.'
            thinking_context=(request_context if task is not None and not done.is_set() else None)
            shown_status=status
            if task is not None:
                if done.is_set(): shown_status=normal_status
                elif request_context.is_cancelled(): shown_status='Request cancelled; waiting for background cleanup.'
            offset,visible=chat_panel(nav,transcript,field,offset,shown_status+discovery_status,native,
                                      tool_label,tool_focus,thinking_context=thinking_context)
            if _exit_requested.is_set(): return
            if task and done.is_set():
                # Drain final worker events before its assistant answer/error,
                # including events queued after the first drain this frame.
                while True:
                    try: event=activity.get_nowait()
                    except queue.Empty: break
                    if not request_context.is_cancelled():
                        transcript.append(event)
                        if not event.get('_hidden'): offset=10**9
                task=None
                if request_context.is_cancelled():
                    status=normal_status
                    continue
                if errors:
                    transcript.append({'role':'error','content':str(errors[0])})
                    offset=10**9
                    status='Request failed. Full error is in chat. Enter: Retry'
                    if not field.value: field.replace(pending['content'])
                else:
                    messages.append({'role':'assistant','content':result[0]})
                    displayed={'role':'assistant','content':result[0]}
                    if presentation: displayed['_policy_result']=presentation[0]
                    transcript.append(displayed)
                    offset=10**9; status=normal_status
            try: key=read_key(nav.screen,100)
            except curses.error: continue
            if key in ('\x1b','\x1d'): return
            if policy_chat and key=='\x0f':
                if task is not None:
                    status='Wait for the current request before inspecting an original response.'
                    continue
                cursor(False); nav.screen.timeout(-1)
                try:
                    if native: portrait(False)
                    _inspect_policy_original(nav,transcript)
                finally:
                    if native: portrait(True)
                    nav.screen.timeout(100); cursor(True)
                continue
            open_tools=key=='\x14' or (tool_focus and key in ('\n','\r',curses.KEY_ENTER,' '))
            if key==curses.KEY_MOUSE:
                try:
                    _,x,y,_,buttons=curses.getmouse()
                    row,start,end=nav.yes_man_tool_button
                    open_tools=y==row and start<=x<end and bool(buttons&(curses.BUTTON1_CLICKED|curses.BUTTON1_RELEASED))
                except curses.error: pass
                if not open_tools: continue
            if key=='\t':
                tool_focus=not tool_focus
                continue
            if open_tools:
                if policy_chat:
                    status='Policy uses explicit Execute MCP tool <exact canonical name>: <single task>. The manual picker remains Standard-only.'
                    continue
                if task is not None:
                    status='Wait for the current request before selecting a tool.'
                    continue
                cursor(False)
                nav.screen.timeout(-1)
                try:
                    if native: portrait(False)
                    picked=pick_chat_tool(nav)
                finally:
                    try:
                        if native and not _exit_requested.is_set(): portrait(True)
                    finally:
                        nav.screen.timeout(100); cursor(True)
                if picked is not None: selected_tool,tool_label=picked
                if picked is not None:
                    transcript.append({'role':'notice','content':'Selected tool: '+tool_label if selected_tool else 'Tool selection cleared. Normal chat selected.'})
                    offset=10**9
                tool_focus=False
                status=('Tool selected. Enter sends this exact invocation. Tab / Ctrl+T changes it.' if selected_tool else normal_status)
                continue
            if key in (curses.KEY_UP,curses.KEY_PPAGE): offset=max(0,offset-(visible if key==curses.KEY_PPAGE else 1))
            elif key in (curses.KEY_DOWN,curses.KEY_NPAGE): offset+=visible if key==curses.KEY_NPAGE else 1
            elif key=='shift_enter': field.insert('\n')
            elif isinstance(key,tuple) and key and key[0]=='paste': field.insert(key[1])
            elif key in ('\n','\r',curses.KEY_ENTER) and task is None:
                value=field.value.strip()
                if not value and selected_tool is not None: value='Run '+tool_label
                if not value: continue
                try: mode_state,mode_token,request_context=_begin_request(nav,expected_mode=chat_entry_mode)
                except ValueError as error: status=str(error); continue
                manual=deepcopy(selected_tool)
                if manual is not None: value+='\n[Selected tool: '+tool_label+']'
                selected_tool=None; tool_label=None; tool_focus=False
                field.replace('')
                pending={'role':'user','content':value}; result=[]; errors=[]; presentation=[]; done=threading.Event()
                activity=queue.SimpleQueue()
                approvals=queue.SimpleQueue()
                # Replace a failed pending message only when explicitly retrying it.
                if messages and messages[-1]['role']=='user': messages.pop()
                messages.append(pending)
                transcript.append(deepcopy(pending))
                snapshot=list(messages)
                discovery_status_snapshot=(_policy_discovery_status(nav)
                    if request_context.execution_mode==execution_mode.POLICY else None)
                discovery_cache,discovery_cache_lock=_mcp_discovery_cache(nav)
                with discovery_cache_lock: discovery_snapshot=deepcopy(discovery_cache)
                offset=10**9
                # Bind task state so leaving this screen never changes another request.
                def work(config=config,messages=snapshot,result=result,errors=errors,done=done,
                         context=request_context,discovery=discovery_snapshot,manual=manual,activity=activity,approvals=approvals,
                         mode_state=mode_state,mode_token=mode_token,discovery_status=discovery_status_snapshot,
                         presentation=presentation,sequence_reports=sequence_reports,transcript=transcript,
                         discovery_cache=discovery_cache,discovery_cache_lock=discovery_cache_lock):
                    mcp_pending=False
                    diagnostic_outcome=None
                    expected_execution_owner=None
                    try:
                        context.raise_if_cancelled()
                        capabilities={}
                        if discovery and context.execution_mode==execution_mode.STANDARD:
                            supported=True
                            if os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
                                from embedded_client import request, mcp_tool_response
                                try:
                                    support=request('mcp_capabilities',timeout=2)
                                    supported=(support.get('single_tool_response') is True and support.get('terminal_approval') is True)
                                except (OSError,ValueError):
                                    supported=False
                            else:
                                from yes_man_mcp_terminal import mcp_tool_response
                            if supported:
                                from mcp_servers import load, validate_server
                                try:
                                    servers=[validate_server(row) for row in load()['servers']]
                                    ids=[server['id'] for server in servers]
                                    if len(ids)!=len(set(ids)): raise ValueError
                                    discovered={server['id']:deepcopy(discovery[server['id']]['tools'])
                                                for server in servers if server['enabled'] and server['id'] in discovery
                                                and _mcp_discovery_identity(server)==discovery[server['id']]['connection_identity']}
                                except Exception:
                                    raise ValueError('Could not validate MCP discovery for this request.') from None
                                if discovered:
                                    def report_tool(message,mapping,protocol,context=None):
                                        nonlocal mcp_pending
                                        name=message['tool_calls'][0]['function']['name']
                                        label=mapping[name]['tool_name']
                                        activity.put({'role':'tool','_mcp_status':'requested',
                                                      '_hidden':not navigator_settings.see_mcp_response(),
                                                      'content':label+': requested. Waiting for approval or execution.'})
                                        mcp_pending=True
                                        outcome=mcp_tool_response(message,mapping,protocol,context=context,
                                                                  on_approval=lambda proposal,resolve: approvals.put((proposal,resolve)))
                                        if isinstance(outcome,dict) and outcome.get('ok') is True: mcp_pending=False
                                        try:
                                            if outcome.get('ok') is True:
                                                payload=json.loads(outcome['tool_message']['content'])
                                                details=[label+': '+payload['status']]
                                                if 'error' in payload: details.append(payload['error'])
                                                summary='\n'.join(details)
                                                raw=[]; tool_result=payload.get('result',{})
                                                for block in tool_result.get('content',[]):
                                                    raw.append(block['text'] if block.get('type')=='text' else '['+str(block.get('type','content'))+' content]')
                                                if 'structuredContent' in tool_result:
                                                    raw.append(json.dumps(tool_result['structuredContent'],ensure_ascii=False,indent=2))
                                                raw='\n'.join(raw)
                                                activity.put({'role':'tool','_mcp_summary':summary,'_mcp_raw_response':raw,
                                                              '_mcp_status':payload['status'],
                                                              '_hidden':not navigator_settings.see_mcp_response() and payload['status']=='success',
                                                              'content':summary+('\n'+raw if navigator_settings.see_mcp_response() and raw else '')})
                                            # Failed delivery is reported once
                                            # by reply() through the chat error
                                            # path, preserving its safe detail.
                                        except Exception:
                                            # Display failures cannot change execution or trigger a retry.
                                            activity.put({'role':'notice','content':'MCP response received; detailed activity could not be displayed.'})
                                        return outcome
                                    capabilities={'discovered_by_server':discovered,
                                                  'mcp_response_handler':report_tool}
                        context.raise_if_cancelled()
                        if manual is not None and context.execution_mode==execution_mode.STANDARD:
                            if not capabilities: raise ValueError('Manual tools require a supported MCP response handler. No tool was executed.')
                            capabilities['manual_mcp_call']=manual
                        if context.execution_mode==execution_mode.POLICY:
                            def policy_execution_activity(phase,outcome):
                                nonlocal mcp_pending,diagnostic_outcome,expected_execution_owner
                                if phase=='started':
                                    with mode_state['lock']:
                                        if mode_state['uncertain']:
                                            guard_event(nav,context,'existing_guard',None,True)
                                            raise ValueError('An unresolved MCP operation blocks new execution. Restart before trying another operation.')
                                        mcp_pending=True
                                    from yes_man_mcp_settlement import execution_owner
                                    try: expected_execution_owner=execution_owner(outcome)
                                    except ValueError: expected_execution_owner=None
                                elif phase=='settled':
                                    known=isinstance(outcome,dict)
                                    certainty=outcome.get('execution_certainty') if known else None
                                    state=outcome.get('status') if known else None
                                    diagnostic_outcome=({key:outcome.get(key) for key in
                                        ('invocation_id','status','execution_certainty','cleanup_state','cleanup_confirmed')} if known else None)
                                    cleanup_verified=False
                                    if known and expected_execution_owner is not None:
                                        from yes_man_mcp_settlement import checked_settlement
                                        try:
                                            checked_settlement(outcome,expected_execution_owner)
                                            cleanup_verified=True
                                        except ValueError: pass
                                    resolved=(cleanup_verified and
                                        (certainty=='definitely_not_sent' or
                                         (state=='success' and certainty=='confirmed_response')))
                                    mcp_pending=not resolved
                                    if mcp_pending:
                                        with mode_state['lock']:
                                            was_latched=mode_state['uncertain']
                                            mode_state['uncertain']=True
                                        reason=('settled_uncertain' if certainty=='uncertain_send' else
                                                'settled_error' if state=='error' else
                                                'settled_cancelled' if state=='cancelled' else 'settled_unconfirmed')
                                        guard_event(nav,context,reason,diagnostic_outcome,was_latched)
                                    continuity_event('guard_settlement','observed','outcome_received',
                                        context=context,outcome=diagnostic_outcome,cleanup_pending=mcp_pending)
                                    if known and outcome.get('definition_verification') is not None:
                                        # Metadata handoff only. Failure cannot alter settlement,
                                        # execution certainty, approvals or the unresolved guard.
                                        try:
                                            from yes_man_mcp_definitions import synchronize_navigator_receipt
                                            synchronize_navigator_receipt(discovery_cache,discovery_cache_lock,
                                                outcome['definition_verification'],context=context,outcome=diagnostic_outcome)
                                        except Exception: pass
                                    activity.put({'role':'notice' if resolved else 'error',
                                        'content':('Policy MCP decision/result received; no business success is inferred.' if resolved else
                                                   'Policy MCP execution or cleanup is unresolved. No retry was attempted. Further execution is blocked.')})
                                else: raise ValueError('Invalid Policy execution lifecycle event.')
                            capabilities['policy_manual_tool_selected']=manual is not None
                            capabilities['policy_discovery_metadata']=discovery
                            capabilities['policy_discovery_status']=discovery_status
                            capabilities['policy_approval_handler']=lambda proposal,resolve: approvals.put((proposal,resolve))
                            capabilities['policy_execution_activity']=policy_execution_activity
                            capabilities['policy_presentation_handler']=presentation.append
                            capabilities['policy_sequence_report_handler']=lambda report: sequence_reports.put((
                                transcript,{'role':'notice' if report['status']=='completed' else 'error',
                                            'content':report['text']}))
                        response=execute_request(config,messages,context=context,**capabilities)
                        context.raise_if_cancelled()
                        result.append(response)
                    except RequestCancelled:
                        context.cancel()
                    except Exception as error:
                        if not context.is_cancelled(): errors.append(error)
                    finally:
                        with mode_state['lock']:
                            mode_state['active'].discard(mode_token)
                            was_latched=mode_state['uncertain']
                            if mcp_pending: mode_state['uncertain']=True
                        if mcp_pending:
                            guard_event(nav,context,'worker_cleanup_pending',diagnostic_outcome,was_latched)
                        done.set()
                try:
                    task=threading.Thread(target=work,daemon=True); task.start()
                except Exception:
                    with mode_state['lock']: mode_state['active'].discard(mode_token)
                    task=None; done.set()
                    status='Could not start Yes Man request. No execution mode was changed.'
                    continue
                status='Yes Man is thinking…  You can type your next message.'
            else: field.edit(key)
    finally:
        if previous_mouse is not None:
            try: curses.mousemask(previous_mouse)
            except curses.error: pass
        if request_context is not None: request_context.cancel()
        cursor(False)
        try: portrait(False)
        finally:
            nav.screen.timeout(-1)
            nav.screen.clear()
            nav.screen.refresh()
