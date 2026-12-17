"""Keep unknown Alt/Option escape sequences out of navigator actions."""
import curses

PASTE_START='\x1b[200~'
PASTE_END='\x1b[201~'


def _read_paste(screen):
    """Read an xterm bracketed paste as one string, retaining its newlines."""
    data=[]
    while True:
        key=screen.get_wch()
        if isinstance(key,str):
            data.append(key)
            if ''.join(data).endswith(PASTE_END):
                pasted=''.join(data)[:-len(PASTE_END)]
                return pasted.replace('\r\n','\n').replace('\r','\n')
        elif isinstance(key,int):
            data.append(chr(key))


def read_key(screen,delay=-1):
    key=screen.get_wch()
    if key== '\x1b':
        screen.timeout(30)
        try:
            following=screen.get_wch()
        except curses.error:
            return key
        if following=='[':
            sequence='['
            for _ in range(32):
                try: part=screen.get_wch()
                except curses.error: break
                sequence+=part if isinstance(part,str) else ''
                if isinstance(part,str) and part in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz~': break
            if sequence=='[200~':
                screen.timeout(delay)
                return ('paste',_read_paste(screen))
            if sequence=='[13;2u': return 'shift_enter'
            return -1
        screen.timeout(delay)
        return key
    if key!='\x1b': return key
    screen.timeout(30)
    try:
        try: following=screen.get_wch()
        except curses.error: return key  # A standalone Escape still cancels.
        # Some terminals encode Alt+arrow as Escape followed by an arrow's
        # ordinary Escape sequence. Drain it as one unassigned combination.
        alt_prefix=following=='\x1b'
        while following=='\x1b':
            try: following=screen.get_wch()
            except curses.error: return -1
        if following in ('[','O'):
            sequence=following
            for _ in range(32):
                try: part=screen.get_wch()
                except curses.error: break
                if isinstance(part,str): sequence+=part
                if isinstance(part,int) or (isinstance(part,str) and '@'<=part<='~'):
                    break
            if not alt_prefix:
                recognized={'[1;2A':'select_up','[1;2B':'select_down',
                            '[1;5D':('section','ctrl',-1),'[1;5C':('section','ctrl',1),
                            '[1;6D':('section','ctrlshift',-1),'[1;6C':('section','ctrlshift',1),
                            '[1;9D':('section','super',-1),'[1;9C':('section','super',1)}
                if sequence in recognized: return recognized[sequence]
        return -1
    finally:
        screen.timeout(delay)
