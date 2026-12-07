#!/usr/bin/env python3
"""Keyboard directory tree for the RobCo drop-down terminal."""
import curses
import threading
from datetime import datetime
from digital_clock import clock_lines
import os
from pathlib import Path
import subprocess

from navigator_tree import Tree
from navigator_input import read_key
from text_entry import TextField, draw_box, cursor as input_cursor
from system_dashboard import SystemDashboard
from terminal_text import export_text, copy_terminal_text, copy_view

from ssh_manager import Catalog, username, generate_path, remote_directory, scp_args, host_details
from terminal_sessions import Sessions
from path_completion import directory_matches, complete_directory
import crt_settings
import sound_settings
import system_audio
import navigator_settings
import file_servers
import tool_belt
import trash_store
import time
from network_discovery import discovered_servers
from urllib.parse import urlsplit
from section_transition import animate as animate_section
from file_actions import rename_directory, source_file, new_name, destination, copy_file, move_file, compress_file, file_info, create_entry, download_file
import configparser
import shutil
import shlex
import mimetypes

ENTER = ('\n','\r',curses.KEY_ENTER)
SETTINGS_TABS=('DISPLAY','AUDIO','CONTROLS','NETWORK','SYSTEM','LLM Connections','Tools')

class SectionChanged(Exception):
    """Leave a submenu when the user switches the top-level section."""
    pass

class Navigator:
    def __init__(self,screen):
        self.screen=screen
        self.tree=Tree(Path.home())
        self.tree.expanded.add(self.tree.root)
        self.data_index=1
        self.network_history=['network:///']
        self.discovered=[]
        self.discovery_checked=0
        self.previous_data_pages=[]
        self.data_trees={'home':self.tree,'root':Tree(Path('/'))}
        self.data_trees['root'].expanded.add(Path('/'))
        self.data_selections={}
        self.file_selection=set()
        self.file_anchor=None
        self.catalog=Catalog()
        if os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
            from embedded_client import Sessions as EmbeddedSessions
            self.sessions=EmbeddedSessions()
        else: self.sessions=Sessions()
        self.section=0
        self.sections=['HOME','DATA','SSH','TERMINAL','INV','⚙️']
        self.inv_index=0
        self.settings_index=0
        self.home_index=0
        self.dashboard=SystemDashboard()
        self.page='hosts'
        self.selected={}
        self.message=''
        self.apps=None
        self.transition_pending=False

    def sound(self,event):
        if os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
            from embedded_client import request
            request('sound',event=event)

    def navigation_sound(self,key):
        if key in (curses.KEY_UP,curses.KEY_DOWN): self.sound('focus')
        elif key in ENTER: self.sound('ok')
        elif key=='\x1b': self.sound('cancel')

    def switch_section(self,key):
        if key in (curses.KEY_F1,curses.KEY_F2):
            step=-1 if key==curses.KEY_F1 else 1
        elif key in ('[',']'):
            step=-1 if key=='[' else 1
        elif isinstance(key,tuple) and len(key)==3 and key[0]=='section':
            if key[1]!='ctrlshift' and key[1]!=navigator_settings.section_modifier(): return False
            step=key[2]
        else:
            if not isinstance(key,int) or key in (curses.KEY_LEFT,curses.KEY_RIGHT): return False
            name=curses.keyname(key)
            if name not in (b'kLFT5',b'kRIT5',b'kLFT6',b'kRIT6',b'kLFT9',b'kRIT9'): return False
            if not os.environ.get('FALLOUT_EMBEDDED_SOCKET') and not name.endswith(b'6'):
                modifier='super' if name.endswith(b'9') else 'ctrl'
                if modifier!=navigator_settings.section_modifier(): return False
            step=1 if name.startswith(b'kRIT') else -1
        self.section=(self.section+step)%len(self.sections)
        self.sound('static'); self.sound('select')
        self.transition_pending=True
        return True

    def modifier_key(self,key):
        if key!='\x07': return False
        chosen='super' if navigator_settings.section_modifier()=='ctrl' else 'ctrl'
        navigator_settings.save_section_modifier(chosen)
        self.message='Section modifier: '+chosen.title()+'. Ctrl+Shift+Left / Right also change sections.'
        return True

    def menu_key(self):
        key=read_key(self.screen)
        if self.modifier_key(key): return -1
        if key=='\t' and not os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
            self.terminal_help()
            return -1
        self.navigation_sound(key)
        if self.switch_section(key): raise SectionChanged()
        return key

    def terminal_help(self):
        from shortcut_help import text
        section=('HOME','DATA','SSH','TERMINAL','INV','SETTINGS')[self.section]
        context=getattr(self,'terminal_help_context',('', ''))
        # Ctrl+I and Tab have the same byte in an ordinary terminal.
        lines=text(section,navigator_settings.section_modifier(),context[0],context[1]).splitlines()
        lines=[line for line in lines if not line.startswith(('F12','Ctrl+Shift+B','Ctrl+Shift+M'))]
        lines.append('Super+arrows require terminal forwarding; Ctrl+Shift+arrows are also supported.')
        offset=0
        while True:
            self.screen.erase()
            height,_=self.screen.getmaxyx()
            self.put(0,'KEYBOARD SHORTCUTS',curses.A_BOLD)
            for row,line in enumerate(lines[offset:offset+max(1,height-3)],2): self.put(row,line)
            self.screen.refresh()
            try: key=read_key(self.screen)
            except curses.error: continue
            if key in ('\x1b','\t','q',*ENTER): return
            if key==curses.KEY_DOWN: offset=min(max(0,len(lines)-max(1,height-3)),offset+1)
            if key==curses.KEY_UP: offset=max(0,offset-1)

    def put(self,y,text,attr=0):
        h,w=self.screen.getmaxyx()
        if 0<=y<h and w>1:
            text=''.join(c if c.isprintable() else '?' for c in str(text))
            try: self.screen.addnstr(y,0,text,w-1,attr)
            except curses.error: pass

    def draw(self,title,labels,selected=0,footer='',detail='',refresh=True,highlight=True):
        self.terminal_help_context=(title,footer)
        if refresh: self.native_clock('')
        h,w=self.screen.getmaxyx(); self.screen.erase()
        tabs='   '.join(('[  '+s+'  ]' if s=='⚙️' else '['+s+']') if i==self.section else s for i,s in enumerate(self.sections))
        self.put(0,'ROBCO TERMLINK // '+tabs,curses.A_BOLD)
        self.put(1,'▀'*max(0,w-1),curses.A_BOLD)
        self.put(3,title,curses.A_BOLD)
        visible=max(1,h-7); offset=max(0,selected-visible+1)
        if not highlight: offset=min(selected,max(0,len(labels)-visible))
        for index,label in enumerate(labels[offset:offset+visible],offset):
            self.put(4+index-offset,label,curses.A_REVERSE if highlight and index==selected else 0)
        self.put(h-2,detail or self.message)
        footer=footer.replace('CTRL+←→',navigator_settings.section_modifier().upper()+'+←→')
        if os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
            context=(self.section,title,footer)
            if getattr(self,'shortcut_context',None)!=context:
                from embedded_client import request
                request('shortcut_context',section=self.section,title=title,context=footer)
                self.shortcut_context=context
        if refresh: self.screen.refresh()

    def native_clock(self,value):
        if not os.environ.get('FALLOUT_EMBEDDED_SOCKET'): return False
        if getattr(self,'clock_value',None)!=value:
            from embedded_client import request
            request('clock',value=value)
            self.clock_value=value
        return True

    def draw_clock(self):
        now=datetime.now()
        # Present the frame only after the digits are drawn, avoiding a blank flash.
        self.draw('HOME // [CLOCK]   SYSTEM',[],footer='',detail=' ',refresh=False)
        h,w=self.screen.getmaxyx()
        value=now.strftime('%H:%M')
        if not self.native_clock(value):
            # Keep the standalone terminal fallback at the original clock height.
            height=5*max(1,min(max(1,h-7)//5,max(1,w-1)//27//2))
            lines=clock_lines(value,max(1,w-5),height)
            top=4+max(0,(h-8-len(lines))//2)
            for offset,line in enumerate(lines):
                left=max(0,(w-1-len(line))//2-12)
                self.put(top+offset,' '*left+line)
        date=now.strftime('%A, %B %d, %Y')
        self.put(h-2,date.center(max(1,w-1)))
        self.screen.refresh()

    def menu(self,title,options,detail=''):
        index=0
        while True:
            self.draw(title,options,index,detail=detail)
            key=self.menu_key()
            if key in (curses.KEY_UP,'k'): index=max(0,index-1)
            elif key in (curses.KEY_DOWN,'j'): index=min(len(options)-1,index+1)
            elif key in ENTER: return index
            elif key in ('\x1b','q'): return None

    def text(self,label,initial='',directory_base=None):
        field=TextField(initial)
        selected=0; explicit=False
        input_cursor(True)
        try:
            while True:
                value=field.value
                matches=directory_matches(value,directory_base) if directory_base is not None else []
                if directory_base is not None:
                    selected=min(selected,max(0,len(matches)-1))
                    limit=max(1,self.screen.getmaxyx()[0]-12)
                    start=max(0,selected-limit+1)
                    labels=['','','','','Available directories:']+[entry for entry in matches[start:start+limit]]
                    if not matches: labels.append('(no matching directories)')
                    self.draw(label,labels,selected-start+5 if matches else 0,footer='TAB COMPLETE  ↑↓ CHOOSE  ENTER ACCEPT  CTRL+U CLEAR  ESC CANCEL',refresh=False)
                else:
                    self.draw(label,[],footer='TYPE VALUE  ←→ MOVE CURSOR  ENTER ACCEPT  CTRL+U CLEAR  ESC CANCEL',refresh=False)
                draw_box(self.screen,field)
                key=read_key(self.screen)
                if key in ENTER: return value.strip()
                if key=='\x1b': return None
                if directory_base is not None and key in (curses.KEY_UP,curses.KEY_DOWN,curses.KEY_BTAB):
                    step=1 if key==curses.KEY_DOWN else -1
                    selected=max(0,min(len(matches)-1,selected+step)); explicit=True
                    continue
                if directory_base is not None and key=='\t':
                    field.replace(complete_directory(value,matches,selected,explicit))
                    selected=0; explicit=False
                    continue
                selected=0; explicit=False
                field.edit(key)
        finally: input_cursor(False)

    def host_form(self,host=None):
        current=dict(host or {'name':'','address':'','user':'','key':''})
        field=0
        while True:
            keys=self.catalog.read()['keys']
            keyname=next((k['name'] for k in keys if k['id']==current['key']),'None (password)')
            labels=['Common name: '+current['name'],'IP or FQDN: '+current['address'],'User: '+(current['user'] or '(logged-in user: '+username(current)+')'),'SSH key: '+keyname,'SAVE','CONNECT WITHOUT SAVING','CANCEL']
            self.draw('EDIT HOST' if host else '+ HOST',labels,field)
            key=self.menu_key()
            if key==curses.KEY_UP: field=max(0,field-1)
            elif key==curses.KEY_DOWN: field=min(6,field+1)
            elif key=='\x1b': return
            elif key in ENTER:
                if field<3:
                    name=('name','address','user')[field]
                    value=self.text(labels[field].split(':')[0],current[name])
                    if value is not None: current[name]=value
                elif field==3:
                    choice=self.menu('SSH KEY',['None (password)']+[k['name'] for k in keys]+['Cancel'])
                    if choice is not None and choice<=len(keys): current['key']='' if choice==0 else keys[choice-1]['id']
                elif field==4:
                    try:
                        self.catalog.save_host(current['name'],current['address'],current['user'],current['key'],current.get('id'))
                        self.message='Host saved.'; return
                    except ValueError as error: self.message=str(error)
                elif field==5:
                    try:
                        temporary=host_details(current['name'].strip() or current['address'],current['address'],current['user'],current['key'])
                        selected_key=next((item for item in keys if item['id']==temporary['key']),None)
                        if temporary['key'] and selected_key is None:
                            raise ValueError('Selected SSH key is no longer saved.')
                        self.launch('connect',temporary['name'],host=temporary,key=selected_key)
                        return
                    except ValueError as error: self.message=str(error)
                else: return

    def launch(self,action,label,**details):
        session=self.sessions.launch(action,label,**details)
        self.section=self.sections.index('TERMINAL')
        self.selected['terminal']=len(self.sessions.items) # + terminal row occupies index 0
        self.message=''
        self.attach_session(session)

    def attach_session(self,session):
        def selected(current):
            self.selected['terminal']=self.sessions.items.index(current)+1
        action=self.sessions.attach(self.screen,session,selected)
        if action in ('section_previous','section_next'):
            self.switch_section(('section','ctrlshift',-1 if action=='section_previous' else 1))

    def choose_key(self):
        keys=self.catalog.read()['keys']
        if not keys:
            self.message='Generate a key under SSH > SSH-KEY first.'; return None
        choice=self.menu('SELECT SSH KEY',[k['name'] for k in keys]+['Cancel'])
        return keys[choice] if choice is not None and choice<len(keys) else None

    def push_form(self,host,key):
        directory='~/.ssh'; selected=0
        while True:
            self.draw('PUSH '+key['name']+' TO '+host['name'],['Remote directory: '+directory,'PUSH','CANCEL'],selected,detail='Only the public key is sent; authorized_keys is preserved.')
            pressed=self.menu_key()
            if pressed==curses.KEY_DOWN: selected=min(2,selected+1)
            elif pressed==curses.KEY_UP: selected=max(0,selected-1)
            elif pressed=='\x1b': return
            elif pressed in ENTER:
                if selected==0:
                    value=self.text('REMOTE SSH DIRECTORY',directory)
                    if value is not None: directory=value
                elif selected==1:
                    try:
                        directory=remote_directory(directory)
                        self.launch('push','Push '+key['name']+' > '+host['name'],host=host,key=key,directory=directory)
                        return
                    except ValueError as error: self.message=str(error)
                else: return

    def host_actions(self,host):
        choice=self.menu(host['name']+' // '+username(host)+'@'+host['address'],['Connect','Edit','Push new key','Cancel'])
        if choice==0:
            key=next((k for k in self.catalog.read()['keys'] if k['id']==host['key']),None)
            if host['key'] and not key:
                self.message='Saved key is missing. Edit the host or choose Push new key.'; return
            self.launch('connect',host['name'],host=host,key=key)
        elif choice==1: self.host_form(host)
        elif choice==2:
            key=self.choose_key()
            if key: self.push_form(host,key)

    def key_actions(self,key):
        choice=self.menu('SSH KEY // '+key['name'],['Push to host','Revoke','Cancel'])
        if choice==0:
            hosts=self.catalog.read()['hosts']
            if not hosts: self.message='Add a host first.'; return
            hostindex=self.menu('PUSH TO HOST',[h['name']+' // '+h['address'] for h in hosts]+['Cancel'])
            if hostindex is not None and hostindex<len(hosts): self.push_form(hosts[hostindex],key)
        elif choice==1:
            records=[r for r in self.catalog.read()['installed'] if r['key']==key['id']]
            if not records: self.message='No successful pushes are tracked for this key.'; return
            names=', '.join(r['host']['name'] for r in records)
            confirm=self.menu('REVOKE '+key['name'],['Revoke from all tracked hosts','Cancel'],detail=names+' // local key will be kept')
            if confirm==0: self.launch('revoke','Revoke '+key['name'],key=key,records=records)

    def applications(self):
        apps={}
        locations=[Path(os.environ.get('XDG_DATA_HOME',Path.home()/'.local/share'))]+[Path(p) for p in os.environ.get('XDG_DATA_DIRS','/usr/local/share:/usr/share').split(':')]
        for location in locations:
            for path in (location/'applications').glob('*.desktop'):
                if path.name in apps: continue
                cfg=configparser.ConfigParser(interpolation=None,strict=False)
                try:
                    cfg.read(path); item=cfg['Desktop Entry']
                    apps[path.name]=None
                    if item.get('Type')!='Application' or item.getboolean('Hidden',False) or item.getboolean('NoDisplay',False): continue
                    if item.get('TryExec') and not shutil.which(item['TryExec']): continue
                    apps[path.name]={'name':item.get('Name',path.stem),'path':str(path),'terminal':item.getboolean('Terminal',False),'exec':item.get('Exec','')}
                except (OSError,ValueError,KeyError,configparser.Error): continue
        return sorted((v for v in apps.values() if v),key=lambda a:a['name'].casefold())

    def switch_data_page(self,key):
        if self.sections[self.section]!='DATA' or key not in (curses.KEY_LEFT,curses.KEY_RIGHT): return False
        self.file_selection.clear(); self.file_anchor=None
        self.data_selections[self.data_index]=self.selected.get('home',0)
        self.data_index=max(0,min(len(self.data_pages())-1,self.data_index+(1 if key==curses.KEY_RIGHT else -1)))
        self.selected['home']=self.data_selections.get(self.data_index,0)
        self.message=''
        self.sound('select')
        return True

    def switch_ssh_page(self,key):
        if self.sections[self.section]!='SSH' or key not in (curses.KEY_LEFT,curses.KEY_RIGHT): return False
        self.page='hosts' if key==curses.KEY_LEFT else 'keys'
        self.message=''
        self.sound('select')
        return True

    def switch_inventory_page(self,key):
        if self.sections[self.section]!='INV' or key not in (curses.KEY_LEFT,curses.KEY_RIGHT): return False
        self.inv_index=0 if key==curses.KEY_LEFT else 1
        self.message=''
        self.sound('select')
        return True

    def switch_settings_page(self,key):
        if self.sections[self.section]!='⚙️' or key not in (curses.KEY_LEFT,curses.KEY_RIGHT): return False
        self.settings_index=max(0,min(len(SETTINGS_TABS)-1,self.settings_index+(1 if key==curses.KEY_RIGHT else -1)))
        self.message=''
        self.sound('select')
        return True

    def switch_home_page(self,key):
        if self.sections[self.section]!='HOME' or key not in (curses.KEY_LEFT,curses.KEY_RIGHT): return False
        self.home_index=0 if key==curses.KEY_LEFT else 1
        self.message=''
        self.sound('select')
        return True

    def data_pages(self):
        if os.environ.get('FALLOUT_EMBEDDED_SOCKET') and time.monotonic()-self.discovery_checked>=2:
            self.discovery_checked=time.monotonic()
            try:
                from embedded_client import request
                result=request('browse_network',uri='network:///')
                self.discovered=discovered_servers(result.get('items',[]))
            except (OSError,ValueError):
                self.discovered=[]
        pages=[('root','ROOT'),('home','USERSPACE'),('trash','TRASH')]+[(server['id'],server['name']) for server in file_servers.servers()]
        if self.discovered: pages.append(('network','NETWORK'))
        pages.append(('add','+ Server'))
        previous=self.previous_data_pages
        if previous and pages!=previous:
            identity=previous[min(self.data_index,len(previous)-1)][0]
            self.data_index=next((i for i,(key,_) in enumerate(pages) if key==identity),1)
            if identity=='network' and not self.discovered:
                self.network_history=['network:///']
        self.previous_data_pages=pages
        return pages

    def add_file_server(self):
        name=self.text('SERVER NAME')
        if name is None: return
        uri=self.text('SERVER ADDRESS // smb://server/share OR sftp://user@server/path')
        if uri is None: return
        server=file_servers.add_server(name,uri)
        self.data_index=next(i for i,(identity,_) in enumerate(self.data_pages()) if identity==server['id'])
        self.message='Server saved.'

    def connect_file_server(self,server):
        if not os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
            raise ValueError('Remote servers require the embedded navigator. Launch with F12.')
        from embedded_client import request
        self.draw('CONNECTING // '+server['name'],[],detail='Complete the desktop authentication prompt if requested.')
        result=request('mount_server',uri=server['uri'])
        root=Path(result['path'])
        if not root.is_dir(): raise ValueError('The server location is not an accessible directory.')
        tree=Tree(root); tree.expanded.add(root)
        self.data_trees[server['id']]=tree
        self.selected['home']=0
        self.message='Connected to '+server['name']

    def rows(self):
        if self.sections[self.section]=='HOME':
            if self.home_index==0: return 'clock','HOME // [CLOCK]   SYSTEM',[],[]
            return 'dashboard','HOME // CLOCK   [SYSTEM]',self.dashboard.lines(self.screen.getmaxyx()[1]),[]
        if self.sections[self.section]=='DATA':
            pages=self.data_pages()
            identity,label=pages[self.data_index]
            title='DATA // '+'   '.join('['+name+']' if i==self.data_index else name for i,(_,name) in enumerate(pages))
            if identity=='trash':
                entries=trash_store.entries()
                return 'trash',title,['Empty Trash']+[item['name']+('/' if item['directory'] else '') for item in entries],entries
            if identity=='network':
                if not os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
                    return 'network',title,['Network discovery requires the embedded navigator'],[]
                from embedded_client import request
                result=request('browse_network',uri=self.network_history[-1])
                entries=discovered_servers(result.get('items',[])) if self.network_history[-1]=='network:///' else result.get('items',[])
                status='Searching…' if result['loading'] else result.get('message','') or ('No SMB servers found' if not entries else 'Select a server or share')
                self.message=status
                return 'network',title,['Refresh network']+[entry['name'] for entry in entries],entries
            if identity=='add': return 'addserver',title,['+ Server'],[]
            if identity not in self.data_trees:
                server=next(server for server in file_servers.servers() if server['id']==identity)
                return 'server',title,['Connect to '+server['name'],server['uri']],[server]
            self.tree=self.data_trees[identity]
            rows=self.tree.rows()
            labels=[]
            for path,depth,directory in rows:
                marker=('[-]' if path in self.tree.expanded else '[+]') if directory else ' · '
                labels.append(('[*] ' if path in self.file_selection else '    ')+ '  '*min(depth,20)+marker+' '+(str(path) if path==self.tree.root else path.name+('/' if directory else '')))
            return 'home',title,labels,rows
        if self.sections[self.section]=='SSH':
            data=self.catalog.read()
            keys_page=self.page in ('keys','savedkeys')
            title='SSH // '+('HOSTS   [KEYS]' if keys_page else '[HOSTS]   KEYS')
            if not keys_page:
                hosts=sorted(data['hosts'],key=lambda h:h['name'].casefold())
                return 'hosts',title,['+ HOST']+[h['name']+' // '+username(h)+'@'+h['address'] for h in hosts],hosts
            keys=sorted(data['keys'],key=lambda k:k['name'].casefold())
            return 'keys',title,['+ KEY']+[k['name'] for k in keys],keys
        if self.sections[self.section]=='TERMINAL':
            self.sessions.prune()
            return 'terminal','TERMINAL',['+ Local terminal']+[s.label+' // '+s.status for s in self.sessions.items],self.sessions.items
        if self.sections[self.section]=='⚙️':
            status='Enabled' if crt_settings.running() and crt_settings.enabled() else 'Disabled'
            animation='Enabled' if crt_settings.running() and crt_settings.animation_enabled() else 'Disabled'
            tabs=SETTINGS_TABS
            # Keep the selected Settings tab visible on narrow SSH terminals.
            start=0; end=len(tabs)
            width=max(1,self.screen.getmaxyx()[1]-1)
            def heading():
                return 'SETTINGS // '+('‹ ' if start else '')+'   '.join(
                    '['+name+']' if i==self.settings_index else name
                    for i,name in enumerate(tabs[start:end],start))+(' ›' if end<len(tabs) else '')
            while len(heading())>width and end-start>1:
                if self.settings_index-start>end-1-self.settings_index: start+=1
                else: end-=1
            title=heading()
            groups=(
                [('CRT overlay: '+status,0),('CRT scan animation: '+animation,1),
                 ('CRT effects and fan always on: '+('On' if crt_settings.always_on() else 'Off'),9),
                 ('Navigator font size: '+str(navigator_settings.font_size())+' pt',3),
                 ('Background: '+navigator_settings.background_mode().title(),4),
                 ('Terminal scrollback: '+str(navigator_settings.scrollback_lines())+' lines',10)],
                [('System volume',7),('Overlay sound volume',2)],
                [('Section modifier: '+navigator_settings.section_modifier().title(),5)],
                [('Configure network connections',8)],
                [('Update',6),('Force Restart Overlay',16)],
                [('Connection settings',11),('Select LLM profile',15),('Yes Man execution mode',18),
                 ('LLM Policies (read only)',19)],
                [('Web search',12),('MCP Servers',14),
                 ('See MCP Response: '+('On' if navigator_settings.see_mcp_response() else 'Off'),17)],
            )
            entries=groups[self.settings_index]
            return 'settings_'+tabs[self.settings_index].lower(),title,[label for label,_ in entries],[action for _,action in entries]
        title='INV // '+('[TOOL BELT]   APPLICATIONS' if self.inv_index==0 else 'TOOL BELT   [APPLICATIONS]')
        if self.apps is None: self.apps=self.applications()
        if self.inv_index==0:
            favorites=tool_belt.applications(self.apps)
            return 'toolbelt',title,[app['name'] for app in favorites] or ['Tool belt is empty'],favorites
        return 'apps',title,[a['name'] for a in self.apps] or ['No applications'],self.apps

    def application_actions(self,app):
        if app.get('builtin')=='yes-man':
            from yes_man_ui import run, select_profile
            choice=self.menu('YES MAN',['Launch','Select LLM profile','Cancel'])
            if choice==0: run(self)
            elif choice==1: select_profile(self)
            return
        saved=tool_belt.contains(app)
        choice=self.menu(app['name'],['Launch','Remove from Tool Belt' if saved else 'Add to Tool Belt','Cancel'])
        if choice==0: self.activate('apps',0,[app])
        elif choice==1:
            tool_belt.set_favorite(app,not saved)
            self.message=app['name']+(' removed from Tool Belt.' if saved else ' added to Tool Belt.')

    def export_session_text(self,session,text):
        value=self.text('EXPORT PLAIN TEXT',str(Path.home()/('fallout-session-'+session.id[:8]+'.txt')))
        if value is not None:
            path=export_text(value,text)
            self.message='Exported plain UTF-8 text to '+str(path)

    def copy_session_text(self,text):
        copy_terminal_text(text)
        self.message='Plain-text clipboard request sent. If your terminal blocks it, use Export plain text.'

    def history_view(self,session):
        from terminal_display import text_slice
        raw=session.text().splitlines(keepends=True)
        if not raw:
            self.message='This session has no retained output.'; return
        selected=max(0,len(raw)-1); anchor=None; horizontal=0
        while True:
            low,high=sorted((selected,anchor if anchor is not None else selected))
            width=max(1,self.screen.getmaxyx()[1]-10)
            labels=[('*' if anchor is not None and low<=i<=high else ' ')+f'{i+1:6d} '+
                    text_slice(line.rstrip('\n'),horizontal,width) for i,line in enumerate(raw)]
            self.draw('HISTORY // '+session.label,labels,selected,
                      footer='↑↓ SELECT  PAGE UP/DOWN SCROLL  ←→ PAN  SPACE MARK RANGE  ENTER COPY / EXPORT  ESC BACK',
                      detail=self.message or f'{len(raw)} retained lines; snapshot of this session only.')
            key=self.menu_key()
            if key in ('\x1b','q',curses.KEY_BACKSPACE,'\x7f'): return
            if key==curses.KEY_UP: selected=max(0,selected-1)
            elif key==curses.KEY_DOWN:selected=min(len(raw)-1,selected+1)
            elif key==curses.KEY_PPAGE:selected=max(0,selected-max(1,self.screen.getmaxyx()[0]-7))
            elif key==curses.KEY_NPAGE:selected=min(len(raw)-1,selected+max(1,self.screen.getmaxyx()[0]-7))
            elif key==curses.KEY_HOME:selected=0
            elif key==curses.KEY_END:selected=len(raw)-1
            elif key==curses.KEY_LEFT:horizontal=max(0,horizontal-8)
            elif key==curses.KEY_RIGHT:horizontal+=8
            elif key==' ':anchor=selected if anchor is None else None
            elif key in ENTER:
                text=''.join(raw[low:high+1])
                choice=self.menu('SELECTED HISTORY',['Copy view of selected lines','Copy selected lines','Export selected lines','Select all','Back'])
                if choice==0:copy_view(self.screen,text,session.label)
                elif choice==1:self.copy_session_text(text)
                elif choice==2:self.export_session_text(session,text)
                elif choice==3:anchor=0;selected=len(raw)-1

    def terminal_actions(self,session):
        if not hasattr(session,'text'):
            choice=self.menu(session.label,['Resume','Close session','Cancel'])
            if choice==0:self.attach_session(session)
            elif choice==1:session.close()
            return
        choice=self.menu(session.label,['Resume','View history / select text','Copy view','Copy all plain text','Export plain text','Close session','Cancel'])
        if choice==0:self.attach_session(session)
        elif choice==1:self.history_view(session)
        elif choice==2:copy_view(self.screen,session.text(),session.label)
        elif choice==3:self.copy_session_text(session.text())
        elif choice==4:self.export_session_text(session,session.text())
        elif choice==5:session.close()

    def open_document(self,path):
        path=Path(path)
        mime=mimetypes.guess_type(str(path))[0] or ''
        sample=path.open('rb')
        with sample: data=sample.read(8192)
        text=mime.startswith('text/') or mime in ('application/json','application/xml','application/javascript')
        if not text and b'\0' not in data:
            try: data.decode('utf-8'); text=True
            except UnicodeDecodeError: pass
        if text:
            if not shutil.which('nano'): raise ValueError('Nano is not installed.')
            self.launch('editor','Nano: '+path.name,path=str(path),cwd=str(path.parent))
        else: self.open_gui(path)

    def hide_for_application(self):
        if os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
            from embedded_client import request
            request('hide')

    def require_desktop(self):
        if os.environ.get('FALLOUT_TERMINAL_ONLY'):
            raise ValueError('This action requires the graphical desktop. Use a terminal application in SSH.')

    def open_gui(self,path,application=None):
        self.require_desktop()
        path=Path(path).absolute()
        if application is not None:
            executable=Path(application).expanduser()
            if not executable.is_absolute():
                raise ValueError('Enter the full application executable path.')
            if not executable.is_file() or not os.access(executable,os.X_OK):
                raise ValueError('Select an existing executable application.')
            argv=[str(executable),str(path)]
        else: argv=['xdg-open',str(path)]
        subprocess.Popen(argv,cwd=str(path.parent),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.hide_for_application()
        self.message='Opened '+path.name+' with '+(Path(application).name if application else 'the default desktop application')+'.'

    def open_with(self,path):
        application=''
        while True:
            embedded=bool(os.environ.get('FALLOUT_EMBEDDED_SOCKET'))
            options=['Application path: '+(application or '(choose executable)')]
            if embedded: options.append('Browse…')
            options+=['Open','Cancel']
            choice=self.menu('OPEN WITH // '+path.name,options,detail=self.message or 'Choose the application executable, for example /usr/bin/mousepad.')
            if choice is None or choice==len(options)-1: return
            if choice==0:
                value=self.text('APPLICATION EXECUTABLE PATH',application)
                if value is not None: application=value
            elif embedded and choice==1:
                from embedded_client import request
                value=request('choose_application',initial=application).get('path')
                if value: application=value
            else:
                try:
                    self.open_gui(path,application)
                    return
                except (OSError,ValueError) as error: self.message=str(error)

    def new_entry(self,directory):
        choice=self.menu('NEW // '+directory.name,['Directory','File','Cancel'],detail=str(directory))
        if choice not in (0,1): return
        kind=('Directory','File')[choice]
        name=''; index=0
        while True:
            self.draw('NEW '+kind.upper(),['Name: '+name,'CREATE','CANCEL'],index,detail=self.message or 'Inside '+str(directory))
            key=self.menu_key()
            if key==curses.KEY_UP: index=max(0,index-1)
            elif key==curses.KEY_DOWN: index=min(2,index+1)
            elif key=='\x1b': return
            elif key in ENTER:
                if index==0:
                    value=self.text('NAME FOR NEW '+kind.upper(),name)
                    if value is not None:
                        name=value; index=1
                elif index==1:
                    try:
                        path=create_entry(directory,name,kind)
                        self.tree.expanded.add(directory)
                        if name.startswith('.'): self.tree.hidden=True
                        rows=self.tree.rows()
                        self.selected['home']=next((i for i,row in enumerate(rows) if row[0]==path),0)
                        self.message='Created '+kind.lower()+': '+str(path)
                        return
                    except (OSError,ValueError) as error: self.message=str(error)
                else: return

    def file_destination(self,path,operation):
        directory=str(Path.home())+'/'; index=0
        while True:
            self.draw(operation.upper()+' // '+path.name,['Destination directory: '+directory,operation.upper(),'CANCEL'],index,detail=self.message or 'Existing files are never overwritten. Relative paths start at the source directory.')
            key=self.menu_key()
            if key==curses.KEY_UP: index=max(0,index-1)
            elif key==curses.KEY_DOWN: index=min(2,index+1)
            elif key=='\x1b': return
            elif key in ENTER:
                if index==0:
                    value=self.text('DESTINATION DIRECTORY',directory,directory_base=path.parent)
                    if value is not None: directory=value
                elif index==1:
                    try:
                        target=destination(path,directory)
                        self.draw(operation.upper()+' // '+path.name,['Working…'],detail=str(target))
                        if operation=='Copy': copy_file(path,target)
                        else: move_file(path,target)
                        self.message=operation+' complete: '+str(target)
                        return
                    except (OSError,ValueError) as error: self.message=str(error)
                else: return

    def scp_file(self,path):
        paths=path if isinstance(path,list) else [path]
        path=paths[0]
        label=path.name if len(paths)==1 else str(len(paths))+' files'
        user=username({}); address=''; directory='~/'; index=0
        while True:
            self.draw('SCP // '+label,['User: '+user,'Host: '+(address or '(enter hostname or IP)'),
                      'Path: '+directory,'Send','Cancel'],index,
                      footer='↑↓ SELECT  ENTER EDIT / SELECT  ESC CANCEL',
                      detail=self.message or 'Copies the file. An existing remote file with the same name will be replaced.')
            key=self.menu_key()
            if key==curses.KEY_UP: index=max(0,index-1)
            elif key==curses.KEY_DOWN: index=min(4,index+1)
            elif key in ('\x1b',curses.KEY_BACKSPACE,'\x7f'): return
            elif key in ENTER:
                if index<3:
                    value=self.text(('USER','HOST // HOSTNAME OR IP','REMOTE PATH')[index],(user,address,directory)[index])
                    if value is not None:
                        if index==0: user=value
                        elif index==1: address=value
                        else: directory=value
                elif index==3:
                    catalog=self.catalog.read()
                    saved=next((item for item in catalog['hosts'] if item['address']==address and username(item)==user),None)
                    host={'name':address,'address':address,'user':user,'key':saved['key'] if saved else ''}
                    keyfile=next((item for item in catalog['keys'] if item['id']==host['key']),None)
                    if host['key'] and keyfile is None:
                        self.message='The saved SSH key is missing. Edit the host in SSH settings.'; continue
                    try:
                        commands=[scp_args(source,host,directory,keyfile) for source in paths]
                        argv=commands[0][:-2]+[command[-2] for command in commands]+[commands[0][-1]]
                    except (OSError,ValueError) as error:
                        self.message=str(error); continue
                    self.launch('command','SCP: '+label+' → '+address,argv=argv)
                    return
                else: return

    def select_file_range(self,items,index,step):
        if self.file_anchor is None: self.file_anchor=index
        target=max(0,min(len(items)-1,index+step))
        low,high=sorted((self.file_anchor,target))
        self.file_selection={path for path,_,directory in items[low:high+1] if not directory}
        self.selected['home']=target

    def batch_file_actions(self,paths):
        paths=[source_file(path) for path in paths]
        remote=any(identity not in ('home','root') and tree is self.tree for identity,tree in self.data_trees.items())
        actions=['Copy','Move','Download' if remote else 'SCP','Delete','Compress','File info','Cancel']
        choice=self.menu(str(len(paths))+' FILES',actions,detail=', '.join(path.name for path in paths))
        if choice is None or choice==6: return
        if choice==2 and not remote:
            self.scp_file(paths); return
        targets=[]
        if choice in (0,1):
            folder=self.text('DESTINATION DIRECTORY',str(Path.home())+'/',directory_base=paths[0].parent)
            if folder is None: return
            targets=[destination(path,folder) for path in paths]
            if len(set(targets))!=len(targets) or any(target.exists() or target.is_symlink() for target in targets):
                raise ValueError('Destination names conflict or already exist. No files changed.')
        if choice==3 and self.menu('DELETE '+str(len(paths))+' FILES',['Move all to Trash','Cancel'])!=0: return
        if choice==5:
            self.menu('FILE INFO',[line for path in paths for line in [str(path),*file_info(path),'']]+['Close'])
            return
        completed=0; errors=[]
        for i,path in enumerate(paths):
            try:
                if choice==0: copy_file(path,targets[i])
                elif choice==1: move_file(path,targets[i])
                elif choice==2: download_file(path)
                elif choice==3:
                    result=subprocess.run(['gio','trash','--',str(path)],capture_output=True,text=True)
                    if result.returncode: raise ValueError(result.stderr.strip() or 'Could not move to Trash.')
                elif choice==4: self.compress_with_progress(path)
                completed+=1
                self.file_selection.discard(path)
            except (OSError,ValueError) as error: errors.append(path.name+': '+str(error))
        self.file_anchor=None
        self.message=str(completed)+' / '+str(len(paths))+' files completed.'+(' '+ '; '.join(errors) if errors else '')

    def compress_with_progress(self,path):
        result=[]; errors=[]; done=threading.Event()
        def work():
            try: result.append(compress_file(path))
            except BaseException as error: errors.append(error)
            finally: done.set()
        worker=threading.Thread(target=work,daemon=True)
        worker.start()
        frame=0
        try:
            while True:
                height,width=self.screen.getmaxyx()
                logo=['VAULT-TEC',
                      '          ╭───────╮          ',
                      '  ━━━━━━━━┤   ●   ├━━━━━━━━  ',
                      '    ━━━━━━┤       ├━━━━━━    ',
                      '          ╰───────╯          ']
                spinner='|/-\\'[frame%4]
                lines=logo+['',spinner+'  COMPRESSING'+'.'*(frame%4+1),'',path.name]
                self.draw('VAULT-TEC // COMPRESSION',[],detail='Creating '+path.name+'.zip',refresh=False)
                top=max(3,(height-len(lines))//2)
                for row,line in enumerate(lines,top):
                    self.put(row,' '*max(0,(width-len(line))//2)+line,curses.A_BOLD)
                self.screen.refresh()
                if done.wait(0.1): break
                frame+=1
        finally:
            # Do not leave a background archive writer behind if the UI fails.
            worker.join()
        if errors: raise errors[0]
        return result[0]

    def directory_actions(self,path):
        choice=self.menu('DIRECTORY // '+path.name,
                         ['Open','Open terminal here','New file / directory','Directory info','Open GUI','Delete','Compress','Rename','Cancel'],
                         detail=str(path))
        if choice==0:
            self.tree.expanded.add(path)
        elif choice==1: self.launch('shell','Local: '+path.name,cwd=str(path))
        elif choice==2: self.new_entry(path)
        elif choice==3: self.menu('DIRECTORY INFO',file_info(path)+['Close'])
        elif choice==4: self.open_gui(path)
        elif choice==5:
            if path==self.tree.root:
                self.message='The Data page root cannot be deleted.'; return
            if self.menu('DELETE DIRECTORY // '+path.name,['Move to Trash','Cancel'],detail='Includes everything inside '+str(path))==0:
                result=subprocess.run(['gio','trash','--',str(path)],capture_output=True,text=True)
                if result.returncode: raise ValueError(result.stderr.strip() or 'Could not move directory to Trash.')
                self.tree.expanded.discard(path)
                self.message='Moved to Trash: '+path.name

        elif choice==6:
            archive=self.compress_with_progress(path)
            self.message='Created '+str(archive)

        elif choice==7:
            if path==self.tree.root:
                self.message='The Data page root cannot be renamed.'; return
            name=self.text('RENAME DIRECTORY // '+path.name,path.name)
            if name is None: return
            target=rename_directory(path,name)
            self.tree.expanded={target/item.relative_to(path) if item==path or path in item.parents else item
                                for item in self.tree.expanded}
            rows=self.tree.rows()
            self.selected['home']=next((i for i,row in enumerate(rows) if row[0]==target),0)
            self.message='Renamed to '+target.name

    def file_actions(self,path):
        if path.is_dir(): return self.directory_actions(path)
        source_file(path)
        remote=any(identity not in ('home','root') and tree is self.tree for identity,tree in getattr(self,'data_trees',{}).items())
        transfer='Download' if remote else 'SCP'
        choice=self.menu('FILE // '+path.name,['Rename','Copy','Move',transfer,'Delete','Compress','File info','Open','Open GUI','Open with >','Cancel'],detail=str(path))
        if choice==0:
            name=self.text('RENAME // '+path.name,path.name)
            if name is not None:
                target=move_file(path,new_name(path,name))
                rows=self.tree.rows()
                self.selected['home']=next((i for i,row in enumerate(rows) if row[0]==target),self.selected.get('home',0))
                self.message='Renamed to '+target.name
        elif choice in (1,2): self.file_destination(path,'Copy' if choice==1 else 'Move')
        elif choice==3:
            if remote:
                self.draw('DOWNLOADING // '+path.name,['Working…'],detail='Saving to your Downloads folder.')
                target=download_file(path)
                self.message='Downloaded to '+str(target)
            else: self.scp_file(path)
        elif choice==4:
            if self.menu('DELETE // '+path.name,['Move to Trash','Cancel'],detail=str(path))==0:
                result=subprocess.run(['gio','trash','--',str(path)],capture_output=True,text=True)
                if result.returncode: raise ValueError(result.stderr.strip() or 'Could not move the file to Trash.')
                self.message='Moved to Trash: '+path.name
        elif choice==5:
            archive=self.compress_with_progress(path); self.message='Created '+archive.name
        elif choice==6:
            self.menu('FILE INFO',file_info(path)+['Close'],detail='Enter or Esc to close.')
        elif choice==7: self.open_document(path)
        elif choice==8: self.open_gui(path)
        elif choice==9: self.open_with(path)

    def update_settings(self):
        self.require_desktop()
        self.hide_for_application()
        command=['/usr/bin/python3',str(Path(__file__).with_name('update_app.py'))]
        env=dict(os.environ)
        env.pop('FALLOUT_EMBEDDED_SOCKET',None)
        env.pop('FALLOUT_SOUND_SOCKET',None)
        subprocess.Popen(['xfce4-terminal','--disable-server','--title=Fallout Update',
                          '--command='+shlex.join(command)],env=env,start_new_session=True)
        self.message='Update window opened.'

    def force_restart_overlay(self):
        self.require_desktop()
        choice=self.menu('FORCE RESTART OVERLAY',['Cancel','Restart Overlay'],
                         detail='Closes all overlay terminal and SSH sessions, then relaunches the overlay.')
        if choice!=1: return
        env=dict(os.environ)
        env.pop('FALLOUT_EMBEDDED_SOCKET',None)
        env.pop('FALLOUT_SOUND_SOCKET',None)
        subprocess.Popen(['/usr/bin/python3',str(Path(__file__).with_name('restart_overlay.py'))],
                         env=env,start_new_session=True,stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.message='Restarting overlay…'

    def font_settings(self):
        while True:
            size=navigator_settings.font_size()
            self.draw('NAVIGATOR FONT SIZE',[str(size)+' pt'],footer='+/- ADJUST  ENTER SET SIZE  ESC BACK',detail=self.message or '8–32 pt. Changes save and apply immediately.')
            key=self.menu_key()
            if key in ('\x1b',curses.KEY_BACKSPACE,'\x7f'): return
            if key in ('+','=','-'):
                navigator_settings.save_font_size(max(navigator_settings.MIN_SIZE,min(navigator_settings.MAX_SIZE,size+(1 if key in ('+','=') else -1))))
            elif key in ENTER:
                value=self.text('NAVIGATOR FONT SIZE (8–32 pt)',str(size))
                if value is not None:
                    try:
                        navigator_settings.save_font_size(value)
                        self.message='Navigator font size saved.'
                    except (ValueError,TypeError): self.message='Enter a whole number from 8 to 32.'

    def network_settings(self):
        self.require_desktop()
        executable=shutil.which('nm-connection-editor')
        if not executable:
            raise ValueError('Network configuration requires nm-connection-editor. Run the installer.')
        subprocess.Popen([executable],start_new_session=True)
        self.hide_for_application()
        self.message='Network connection editor opened.'

    def system_volume_settings(self):
        index=0
        while True:
            volume,muted=system_audio.status()
            self.draw('SYSTEM VOLUME',['Output volume: '+str(volume)+'%',
                       'Muted: '+('Yes' if muted else 'No'),'Back'],index,
                       footer='↑↓ SELECT  +/- ADJUST  ENTER SET / TOGGLE  ESC BACK',
                       detail=self.message or 'Controls the default desktop audio output.')
            key=self.menu_key()
            if key==curses.KEY_UP: index=max(0,index-1)
            elif key==curses.KEY_DOWN: index=min(2,index+1)
            elif key in ('\x1b',curses.KEY_BACKSPACE,'\x7f'): return
            elif key in ('+','=','-') and index==0:
                system_audio.set_volume(max(0,min(100,volume+(5 if key in ('+','=') else -5))))
            elif key in ENTER:
                if index==2: return
                if index==1: system_audio.toggle_mute()
                else:
                    value=self.text('SYSTEM VOLUME (0–100%)',str(volume))
                    if value is not None:
                        try:
                            system_audio.set_volume(value)
                            self.message='System volume changed.'
                        except (ValueError,TypeError) as error: self.message=str(error)

    def volume_settings(self):
        index=0
        fields=['effects_volume','fan_volume']
        while True:
            levels=sound_settings.levels()
            labels=['Sound effects: '+str(levels['effects_volume'])+'%','Fan hum: '+str(levels['fan_volume'])+'%','Back']
            self.draw('VOLUME',labels,index,'↑↓ SELECT  +/- ADJUST  ENTER SET LEVEL  ESC BACK',self.message or '0% mutes. Changes save and apply immediately.')
            key=self.menu_key()
            if key==curses.KEY_UP: index=max(0,index-1)
            elif key==curses.KEY_DOWN: index=min(2,index+1)
            elif key in ('\x1b',curses.KEY_BACKSPACE,'\x7f'): return
            elif key in ('+','=', '-') and index<2:
                field=fields[index]
                sound_settings.save(field,max(0,min(100,levels[field]+(5 if key in ('+','=') else -5))))
            elif key in ENTER:
                if index==2: return
                field=fields[index]
                value=self.text('VOLUME 0–100 (%)',str(levels[field]))
                if value is not None:
                    try:
                        sound_settings.save(field,value)
                        self.message='Volume saved.'
                    except (ValueError,TypeError): self.message='Enter a number from 0 to 100.'

    def activate(self,page,index,items):
        if page=='trash':
            if index==0:
                if not items:
                    self.message='Trash is empty.'; return
                if self.menu('EMPTY TRASH',['Cancel','Empty Trash'],detail='Permanently delete all '+str(len(items))+' items?')==1:
                    trash_store.empty(items)
                    self.message='Trash emptied.'
            else:
                item=items[index-1]
                choice=self.menu(item['name'],['Restore','Permanently delete','Cancel'],detail=item['original'])
                if choice==0:
                    trash_store.restore(item)
                    self.message='Restored '+item['name']+'.'
                elif choice==1 and self.menu('PERMANENTLY DELETE',['Cancel','Permanently delete'],detail=item['name'])==1:
                    trash_store.delete(item)
                    self.message='Permanently deleted '+item['name']+'.'
            return
        if page=='network':
            if not os.environ.get('FALLOUT_EMBEDDED_SOCKET'): return
            from embedded_client import request
            if index==0:
                request('browse_network',uri=self.network_history[-1],refresh=True)
            else:
                entry=items[index-1]; parsed=urlsplit(entry['uri'])
                if parsed.scheme=='smb' and parsed.hostname and parsed.path.strip('/'):
                    saved=next((server for server in file_servers.servers() if server['uri']==entry['uri']),None)
                    server=saved or file_servers.add_server(entry['name'],entry['uri'])
                    self.data_index=next(i for i,(identity,_) in enumerate(self.data_pages()) if identity==server['id'])
                    self.connect_file_server(server)
                else:
                    self.network_history.append(entry['uri'])
                    self.selected['network']=0
            return
        if page=='addserver':
            self.add_file_server(); return
        if page=='server':
            self.connect_file_server(items[0]); return
        if page=='home':
            path,depth,directory=items[index]
            if directory:
                if path in self.tree.expanded: self.tree.expanded.remove(path)
                else: self.tree.expanded.add(path)
            else: self.open_document(path)
        elif page=='ssh': self.page='hosts' if index==0 else 'keys'
        elif page=='hosts':
            if index==0: self.host_form()
            else: self.host_actions(items[index-1])
        elif page=='keys':
            if index==0:
                name=self.text('NEW KEY NAME')
                if name:
                    generate_path(name)
                    self.launch('generate','Generate '+name,name=name)
            else: self.key_actions(items[index-1])
        elif page=='savedkeys':
            if items: self.key_actions(items[index])
        elif page=='terminal':
            if index==0: self.launch('shell','Local terminal',cwd=str(Path.home()))
            else:
                session=items[index-1]
                if session.status!='closed': self.attach_session(session)
                self.sessions.prune()
        elif page.startswith('settings_'):
            index=items[index]
            if index==17:
                navigator_settings.save_see_mcp_response(not navigator_settings.see_mcp_response()); return
            if index==16:
                self.force_restart_overlay(); return
            if index in (11,12,14,15,18,19):
                from yes_man_ui import configure, configure_tools, mcp_servers_panel, select_profile, configure_execution_mode, policy_management_view
                {11:configure,12:configure_tools,14:mcp_servers_panel,15:select_profile,18:configure_execution_mode,19:policy_management_view}[index](self)
                return
            if index==10:
                value=self.text('TERMINAL SCROLLBACK (10,000–100,000 lines)',str(navigator_settings.scrollback_lines()))
                if value is not None:navigator_settings.save_scrollback_lines(value)
                return
            if index==9:
                crt_settings.set_always_on(not crt_settings.always_on()); return
            if index==8:
                self.network_settings(); return
            if index==7:
                self.system_volume_settings(); return
            if index==6:
                self.update_settings(); return
            if index==5:
                navigator_settings.save_section_modifier('super' if navigator_settings.section_modifier()=='ctrl' else 'ctrl')
                return
            if index==4:
                navigator_settings.cycle_background()
                return
            if index==3:
                self.font_settings(); return
            if index==2:
                self.volume_settings(); return
            label='CRT OVERLAY' if index==0 else 'CRT SCAN ANIMATION'
            detail='Faint static scanlines.' if index==0 else 'Five faint phosphor scan lines; one sweep every 12 seconds.'
            choice=self.menu(label,['Enable','Disable','Cancel'],detail=detail+' Clicks pass through.')
            if choice in (0,1):
                toggle=crt_settings.set_enabled if index==0 else crt_settings.set_animation
                toggle(choice==0)
                self.message=label+' '+('enabled.' if choice==0 else 'disabled.')
        elif page in ('apps','toolbelt') and items:
            app=items[index]
            if app.get('builtin')=='yes-man':
                from yes_man_ui import run
                run(self); return
            if app['terminal']:
                args=[]
                for token in shlex.split(app['exec']):
                    if token in ('%f','%F','%u','%U','%i'): continue
                    args.append(token.replace('%c',app['name']).replace('%k',app['path']).replace('%%','%'))
                if args: self.launch('command',app['name'],argv=args)
            else:
                self.require_desktop()
                subprocess.Popen(['gio','launch',app['path']],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                self.hide_for_application()

    def run(self):
        self.screen.timeout(300)
        try:
            while True:
                try:
                    page,title,labels,items=self.rows()
                    limit=len(labels)-(max(1,self.screen.getmaxyx()[0]-7) if page=='dashboard' else 1)
                    index=max(0,min(self.selected.get(page,0),limit))
                    self.selected[page]=index
                    detail=(self.message or str(items[index][0])) if page=='home' else self.message
                    if page=='dashboard' and not detail:
                        detail='LIVE  |  '+datetime.now().strftime('%H:%M:%S')+'  |  '+str(index+1)+'–'+str(min(len(labels),index+max(1,self.screen.getmaxyx()[0]-7)))+' / '+str(len(labels))
                    redraw=self.draw_clock if page=='clock' else lambda: self.draw(title,labels,index,detail=detail,highlight=page not in ('dashboard','mcp_servers'))
                    if self.transition_pending:
                        self.transition_pending=False
                        animate_section(self.screen,redraw)
                    else:
                        redraw()
                    try: key=read_key(self.screen,300)
                    except curses.error: continue
                    self.message=''
                    self.navigation_sound(key)
                    if page=='home' and key in (curses.KEY_UP,curses.KEY_DOWN,curses.KEY_NPAGE,curses.KEY_PPAGE,'j','k',*ENTER):
                        self.file_selection.clear(); self.file_anchor=None
                    if page=='home' and key=='\x1b' and self.file_selection:
                        self.file_selection.clear(); self.file_anchor=None; continue
                    if self.switch_section(key): pass
                    elif self.modifier_key(key): pass
                    elif key=='\t' and not os.environ.get('FALLOUT_EMBEDDED_SOCKET'): self.terminal_help()
                    elif self.switch_data_page(key): pass
                    elif self.switch_ssh_page(key): pass
                    elif self.switch_inventory_page(key): pass
                    elif self.switch_settings_page(key): pass
                    elif self.switch_home_page(key): pass
                    elif page=='home' and key in ('select_up','select_down',curses.KEY_SR,curses.KEY_SF):
                        self.select_file_range(items,index,-1 if key in ('select_up',curses.KEY_SR) else 1)
                    elif key in (curses.KEY_DOWN,'j'): self.selected[page]=min(len(labels)-1,index+1)
                    elif key in (curses.KEY_UP,'k'): self.selected[page]=max(0,index-1)
                    elif key==curses.KEY_NPAGE: self.selected[page]=min(len(labels)-1,index+max(1,self.screen.getmaxyx()[0]-7))
                    elif key==curses.KEY_PPAGE: self.selected[page]=max(0,index-max(1,self.screen.getmaxyx()[0]-7))
                    elif key in ENTER:
                        self.screen.timeout(-1)
                        try: self.activate(page,index,items)
                        finally: self.screen.timeout(300)
                    elif key in (curses.KEY_BACKSPACE,'\x7f','\x1b'):
                        if page=='home':
                            path=items[index][0]
                            if path in self.tree.expanded: self.tree.expanded.remove(path)
                            else: self.selected[page]=next((i for i,r in enumerate(items) if r[0]==path.parent),0)
                        elif page=='network' and len(self.network_history)>1:
                            self.network_history.pop(); self.selected['network']=0
                        elif page=='savedkeys': self.page='keys'
                    elif key=='\x0e' and page=='home':
                        if items[index][2]:
                            self.screen.timeout(-1)
                            try: self.new_entry(items[index][0])
                            finally: self.screen.timeout(300)
                        else: self.message='Select a directory to create an item.'
                    elif key in ('o','O') and page=='home':
                        path,_,directory=items[index]
                        if directory: self.launch('shell','Local: '+path.name,cwd=str(path))
                        else: self.open_document(path)
                    elif key in ('m','M','\x0f') and page=='home':
                        self.screen.timeout(-1)
                        try:
                            paths=[row[0] for row in items if row[0] in self.file_selection]
                            if len(paths)>1: self.batch_file_actions(paths)
                            else: self.file_actions(paths[0] if paths else items[index][0])
                        finally: self.screen.timeout(300)
                    elif key in ('m','M','\x0f') and page in ('apps','toolbelt') and items:
                        self.screen.timeout(-1)
                        try: self.application_actions(items[index])
                        finally: self.screen.timeout(300)
                    elif key in ('m','M','\x0f') and page=='terminal' and index>0:
                        self.screen.timeout(-1)
                        try:self.terminal_actions(items[index-1])
                        finally:self.screen.timeout(300)
                    elif key in ('h','H') and page=='home': self.tree.hidden=not self.tree.hidden
                    elif key in ('s','S') and page=='home':
                        path,_,directory=items[index]
                        self.launch('shell','Local: '+path.name,cwd=str(path if directory else path.parent))
                    elif key in ('q','Q'):
                        active=any(s.process.poll() is None for s in self.sessions.items)
                        self.screen.timeout(-1)
                        try:
                            if not active or self.menu('ACTIVE TERMINALS',['Close sessions and exit','Cancel'])==0: return
                        finally: self.screen.timeout(300)
                except SectionChanged:
                    self.screen.timeout(300)
                    self.message=''
                except (OSError,ValueError) as error:
                    self.message=str(error)
        finally: self.sessions.close()


def browser(screen):
    curses.curs_set(0); screen.keypad(True)
    if curses.has_colors():
        curses.start_color(); curses.use_default_colors(); curses.init_pair(1,curses.COLOR_GREEN,-1)
        screen.bkgd(' ',curses.color_pair(1))
    Navigator(screen).run()

if __name__=='__main__':
    try: curses.wrapper(browser)
    except KeyboardInterrupt: pass
