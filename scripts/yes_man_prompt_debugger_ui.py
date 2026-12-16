"""Navigator views for process-local Prompt Debugger captures."""
import curses
import json
import os

import yes_man_prompt_debugger as debugger
from chat_markdown import safe_text
from terminal_text import write_all, PROMPT_DEBUGGER_CLIPBOARD_MAX


def _combined_body(record,formatted=False):
    metadata={key:record[key] for key in
              ('id','timestamp','interaction_id','number','stage','method','endpoint',
               'http_status','duration_seconds','state','response_complete')}
    metadata.update(request_bytes=len(record['request']),response_bytes=len(record['response']))
    sections=[b'========== METADATA ==========\n'+
              json.dumps(metadata,ensure_ascii=False,indent=2).encode('utf-8')]
    for side in ('request','response'):
        body=record[side]
        if formatted:
            try: body=json.dumps(json.loads(body),ensure_ascii=False,indent=2).encode('utf-8')
            except (ValueError,UnicodeError,RecursionError): pass
        sections.append(('========== '+side.upper()+' BODY ==========\n').encode('ascii')+body)
    return b'\n\n'.join(sections)


def _body_view(nav,record,side):
    from yes_man_ui import wrap_chat_line
    body=_combined_body(record) if side=='combined' else record[side]
    formatted=False; offset=0; width=None; lines=[]; notice=''
    while True:
        height,current_width=nav.screen.getmaxyx()
        if width!=current_width:
            width=current_width
            text=body.decode('utf-8',errors='backslashreplace')
            if formatted and side=='combined':
                text=_combined_body(record,formatted=True).decode('utf-8',errors='backslashreplace')
            elif formatted:
                try: text=json.dumps(json.loads(body),ensure_ascii=False,indent=2)
                except (ValueError,UnicodeError,RecursionError):
                    notice='Not a complete JSON document; showing original text (including any stream events).'
            lines=[part for line in safe_text(text).split('\n')
                   for part in wrap_chat_line(line,max(1,width-2))]
        visible=max(1,height-7)
        offset=max(0,min(offset,max(0,len(lines)-visible)))
        nav.draw('PROMPT DEBUGGER // '+side.upper()+' // '+('FORMATTED' if formatted else 'RAW'),
                 lines,offset,highlight=False,
                 detail=notice or ('Exact bytes retained in memory. Copy sends the full original payload. '+
                     ('Capture is incomplete.' if side in ('response','combined') and not record['response_complete'] else '')),
                 footer='R: Raw   F: Formatted JSON   C: Copy original   Up/Down/PgUp/PgDn   Esc: Back')
        key=nav.menu_key()
        if key in ('\x1b','\x1d','\n','\r',curses.KEY_ENTER): return
        if key in ('r','R','f','F'):
            formatted=key in ('f','F'); width=None; offset=0; notice=''
        elif key in ('c','C'):
            if len(body)>PROMPT_DEBUGGER_CLIPBOARD_MAX:
                notice='Capture exceeds the 8 MiB clipboard limit; it remains available in memory.'
            else:
                try:
                    if os.environ.get('FALLOUT_EMBEDDED_SOCKET'):
                        from embedded_client import clipboard_write
                        clipboard_write(body)
                        notice='Full original payload copied to the desktop clipboard.'
                    else:
                        # Terminal-only runs retain the existing OSC 52 behavior.
                        import base64
                        write_all(b'\x1b]52;c;'+base64.b64encode(body)+b'\x07')
                        notice='Full original payload sent to terminal clipboard; terminal acceptance is unconfirmed.'
                except Exception:
                    notice='Clipboard copy failed; capture remains available in memory.'
        elif key in (curses.KEY_UP,'k'): offset-=1
        elif key in (curses.KEY_DOWN,'j'): offset+=1
        elif key==curses.KEY_PPAGE: offset-=visible
        elif key==curses.KEY_NPAGE: offset+=visible


def _request_view(nav,record):
    duration=record['duration_seconds']
    metadata=[record['timestamp'],
              'Interaction: '+record['interaction_id']+'   Request: '+str(record['number']),
              'Stage: '+(record['stage'] or 'not explicitly available'),
              record['method']+' '+record['endpoint'],
              'HTTP: '+str(record['http_status'])+'   State: '+record['state'],
              'Duration: '+('pending' if duration is None else str(round(duration,3))+' seconds'),
              'Request bytes: '+str(len(record['request']))+'   Response bytes: '+str(len(record['response']))]
    while True:
        choice=nav.menu('PROMPT DEBUGGER // REQUEST '+str(record['number']),
                        ['Complete capture (copy all)','Request body','Response body','Metadata','Back'],
                        detail=record['timestamp']+' // '+record['state'])
        if choice is None or choice==4: return
        if choice==3:
            from yes_man_ui import wrap_chat_line
            width=max(1,nav.screen.getmaxyx()[1]-2)
            lines=[part for line in metadata for part in wrap_chat_line(safe_text(line),width)]
            nav.menu('PROMPT DEBUGGER // METADATA',lines+['Back'])
            continue
        _body_view(nav,record,('combined','request','response')[choice])


def _browse(nav):
    while True:
        records=debugger.captures()
        groups={}
        for record in records: groups.setdefault(record['interaction_id'],[]).append(record)
        if not groups:
            nav.menu('PROMPT DEBUGGER // CAPTURES',['Back'],detail='No requests captured in this process.')
            return
        identities=list(groups)
        labels=[group[:12]+' // '+rows[0]['timestamp']+' // '+str(len(rows))+' request(s)'
                for group,rows in groups.items()]
        choice=nav.menu('PROMPT DEBUGGER // USER INTERACTIONS',labels+['Back'])
        if choice is None or choice==len(labels): return
        group=identities[choice]
        while True:
            # Refresh pending captures when returning from a request view.
            rows=[row for row in debugger.captures() if row['interaction_id']==group]
            labels=['#'+str(row['number'])+' '+(row['stage'] or 'LLM')+' // HTTP '+str(row['http_status'])+
                    ' // '+row['state'] for row in rows]
            selected=nav.menu('PROMPT DEBUGGER // '+group[:12],labels+['Back'])
            if selected is None or selected==len(labels): break
            _request_view(nav,rows[selected])


def run(nav):
    try:
        while True:
            choice=nav.menu('YES MAN // PROMPT DEBUGGER',
                ['Capture: '+('ENABLED' if debugger.enabled() else 'DISABLED')+' (toggle)',
                 'Inspect captured requests','Clear all captures','Back'],
                detail='Memory only. Full prompts/results may contain sensitive data. No authentication headers are captured.')
            if choice is None or choice==3: return
            if choice==0: debugger.set_enabled(not debugger.enabled())
            elif choice==1: _browse(nav)
            elif choice==2: debugger.clear()
    except Exception:
        nav.message='Prompt Debugger could not display captures. Inference settings are unchanged.'
