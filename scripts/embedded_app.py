#!/usr/bin/python3
"""Native GTK host: navigator and each session get their own VTE view and font."""
import json
import random
import time
import os
from pathlib import Path
import signal
import socket
import struct
import sys
import threading
import uuid
import fcntl
import cairo
import gi
ROOT=Path(__file__).resolve().parent.parent
# Bind to the VTE library already installed on Debian, with a project-local typelib.
gi.require_version('Gtk','3.0')
try:
    gi.require_version('Vte','2.91')
except ValueError:
    # Compatibility fallback for existing installs; new installs use Debian's matching typelib.
    gi.require_version('GIRepository','2.0')
    from gi.repository import GIRepository
    GIRepository.Repository.prepend_search_path(str(ROOT/'vendor/typelib'))
    gi.require_version('Vte','2.91')
gi.require_foreign('cairo')
from gi.repository import Gtk,Gdk,GLib,Vte,Pango,PangoCairo,GdkPixbuf,Gio
from ssh_manager import atomic_json,state_dir
from sounds import Sounds
import navigator_settings
import crt_settings
from terminal_text import vte_text,export_text,PROMPT_DEBUGGER_CLIPBOARD_MAX
from network_discovery import Discovery
from mcp_delivery import checked_outcome, encode_poll_response

NAV_FONT='DejaVu Sans Mono 16'
SHELL_FONT='DejaVu Sans Mono 14'
EDITOR_FONT='DejaVu Sans Mono 11'
CHAT_FONT_SIZE=10


def runtime():
    directory=Path(os.environ.get('XDG_RUNTIME_DIR',str(Path.home()/'.cache')))/'fallout-ui'
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    return directory


def color(value):
    result=Gdk.RGBA(); result.parse(value); return result

class Host:
    def __init__(self,path,listener):
        self.sounds=Sounds()
        self.path=path; self.listener=listener; self.records={}; self.current=None
        self.waiter=None; self.closed=False; self.nav_pid=None
        self.shortcut_context={'section':0,'title':'HOME','context':''}
        self.shortcut_dialog=None
        self.mcp_dialog=None
        self.mcp_request=None
        self.transparent=navigator_settings.transparent()
        self.background_mode=navigator_settings.background_mode()
        self.window=Gtk.Window(title='ROBCO TERMLINK')
        self.window.connect('map',lambda *args: crt_settings.set_host_visible(True))
        self.window.connect('unmap',lambda *args: crt_settings.set_host_visible(False))
        self.discovery=Discovery(self.window)
        visual=self.window.get_screen().get_rgba_visual()
        if visual: self.window.set_visual(visual)
        self.window.set_app_paintable(True)
        self.window.connect('draw',self.clear_window)
        self.window.connect('key-press-event',self.background_shortcut)
        self.window.set_decorated(False); self.window.set_keep_above(True)
        self.window.connect('delete-event',self.delete)
        self.window.connect('destroy',lambda *args: Gtk.main_quit())
        self.window.maximize()
        self.box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.window.add(self.box)
        self.heading=Gtk.Label(); self.heading.set_xalign(0)
        self.heading.set_margin_start(8); self.heading.set_margin_top(4); self.heading.set_margin_bottom(4)
        self.box.pack_start(self.heading,False,False,0)
        overlay=Gtk.Overlay(); self.box.pack_start(overlay,True,True,0)
        self.background=Gtk.DrawingArea(); self.background.connect('draw',self.draw_background)
        overlay.add(self.background)
        self.pixbuf=GdkPixbuf.Pixbuf.new_from_file(str(ROOT/'assets/navigator-background.svg'))
        self.stack=Gtk.Stack(); self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        overlay.add_overlay(self.stack)
        self.background_notice=Gtk.Label()
        self.background_notice.set_halign(Gtk.Align.END)
        self.background_notice.set_valign(Gtk.Align.START)
        self.background_notice.set_margin_top(8); self.background_notice.set_margin_end(12)
        self.background_notice.set_no_show_all(True)
        overlay.add_overlay(self.background_notice)
        overlay.set_overlay_pass_through(self.background_notice,True)
        self.background_notice_timer=None
        self.static_until=0; self.static_timer=None
        self.footer=Gtk.Label()
        self.footer.set_no_show_all(True)
        self.footer.set_xalign(0); self.footer.set_margin_start(8); self.footer.set_margin_end(8)
        self.footer.set_margin_top(4); self.footer.set_margin_bottom(4)
        self.footer.set_name('session-reminder')
        self.box.pack_end(self.footer,False,False,0)
        css=Gtk.CssProvider()
        css.load_from_data(b'window { background: transparent; color: #b6ffa3; } vte-terminal { background: transparent; } label { color: #b6ffa3; } #session-reminder { font-family: \"DejaVu Sans Mono\"; font-size: 11pt; }')
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(),css,Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.yes_man_visible=False
        self.yes_man_pixbuf=GdkPixbuf.Pixbuf.new_from_file(str(ROOT/'assets/YesManGreen.png'))
        self.clock_value=''
        self.nav_font_size=navigator_settings.font_size()
        self.navigator=self.terminal('DejaVu Sans Mono '+str(self.nav_font_size))
        self.navigator.connect_after('draw',self.draw_clock)
        self.navigator.connect_after('draw',self.draw_yes_man)
        self.navigator.connect('key-press-event',self.nav_keys)
        self.navigator.connect('child-exited',self.nav_exited)
        self.stack.add_named(self.navigator,'navigator')
        self.power_button=Gtk.Button(label='⏻ Power')
        self.power_button.set_name('home-power')
        self.power_button.set_halign(Gtk.Align.END); self.power_button.set_valign(Gtk.Align.END)
        self.power_button.set_margin_end(16); self.power_button.set_margin_bottom(8)
        self.power_button.set_no_show_all(True)
        self.power_button.set_tooltip_text('Sleep, log out, restart or shut down')
        self.power_button.connect('clicked',self.open_power_menu)
        overlay.add_overlay(self.power_button)
        self.stack.connect('notify::visible-child-name',lambda *args: self.update_power_button())
        env=dict(os.environ,FALLOUT_EMBEDDED_SOCKET=str(path),TERM='xterm-256color')
        self.spawn(self.navigator,[sys.executable,str(ROOT/'scripts/browser.py')],str(Path.home()),env,self.nav_spawned)
        self.window.show_all(); self.show_navigator(); self.sounds.play('load')
        from external_terminals import watch
        self.desktop_windows = watch(self)
        threading.Thread(target=self.serve,daemon=True).start()
        GLib.timeout_add(250,self.refresh)

    def update_power_button(self):
        self.power_button.set_visible(self.shortcut_context['section']==0 and self.stack.get_visible_child_name()=='navigator')

    def open_power_menu(self,button):
        # Use XFCE's session dialog so power actions follow the desktop's policies.
        try:
            pid,_,_,_=GLib.spawn_async(['xfce4-session-logout'],flags=GLib.SpawnFlags.SEARCH_PATH|GLib.SpawnFlags.DO_NOT_REAP_CHILD)
        except GLib.Error as error:
            dialog=Gtk.MessageDialog(transient_for=self.window,modal=True,message_type=Gtk.MessageType.ERROR,buttons=Gtk.ButtonsType.CLOSE,text='Could not open the power menu')
            dialog.format_secondary_text(str(error)); dialog.run(); dialog.destroy()
            return
        self.window.hide()
        def finished(pid,status):
            GLib.spawn_close_pid(pid)
            if not self.closed:
                self.window.show(); self.window.present()
                self.navigator.grab_focus()
        GLib.child_watch_add(pid,finished)

    def terminal(self,font):
        terminal=Vte.Terminal()
        terminal.set_clear_background(False)
        terminal.connect('draw',self.draw_background)
        terminal.connect_after('draw',self.draw_static)
        terminal.connect('button-press-event',self.terminal_menu)
        terminal.connect('key-press-event',self.typing_sound)
        terminal.connect('key-press-event',self.help_shortcut)
        terminal.set_font(Pango.FontDescription(font))
        terminal.set_color_foreground(color('#b6ffa3'))
        terminal.set_color_background(color('rgba(5,10,6,0)'))
        terminal.set_color_cursor(color('#9dff72'))
        terminal.set_cursor_blink_mode(Vte.CursorBlinkMode.ON)
        palette='#09110b;#ff6b6b;#9dff72;#ffe478;#8ab4ff;#eda6ff;#89f5ee;#d7f5d0;#6a8c6b;#ff9393;#b6ffa3;#fff3a1;#b4ceff;#f6c5ff;#b6fff6;#f3fff0'
        terminal.set_colors(color('#b6ffa3'),color('rgba(5,10,6,0)'),[color(c) for c in palette.split(';')])
        terminal.set_scrollback_lines(navigator_settings.scrollback_lines()); terminal.set_audible_bell(False)
        terminal.set_scroll_on_output(False)
        terminal.set_scroll_on_keystroke(True)
        terminal.set_rewrap_on_resize(True)
        terminal.set_mouse_autohide(True)
        return terminal

    def clear_window(self,widget,context):
        context.save()
        context.set_operator(cairo.OPERATOR_SOURCE)
        context.set_source_rgba(0,0,0,0)
        context.paint(); context.restore()
        return False

    def help_shortcut(self,widget,event):
        modifiers=event.state&Gtk.accelerator_get_default_mod_mask()
        if modifiers!=Gdk.ModifierType.CONTROL_MASK or Gdk.keyval_to_lower(event.keyval)!=Gdk.KEY_i:
            return False
        if self.shortcut_dialog is not None:
            self.shortcut_dialog.response(Gtk.ResponseType.CLOSE)
            return True
        from shortcut_help import text
        context=self.shortcut_context
        names=('HOME','DATA','SSH','TERMINAL','INV','SETTINGS')
        section='SESSION' if self.stack.get_visible_child_name()!='navigator' else names[max(0,min(5,context['section']))]
        body=text(section,navigator_settings.section_modifier(),
                  'TERMINAL SESSION' if section=='SESSION' else context['title'],
                  '' if section=='SESSION' else context['context'])
        dialog=Gtk.Dialog(title='Keyboard shortcuts',transient_for=self.window,modal=True)
        self.shortcut_dialog=dialog
        dialog.add_button('Close',Gtk.ResponseType.CLOSE)
        dialog.set_default_response(Gtk.ResponseType.CLOSE)
        dialog.set_default_size(620,520)
        dialog.connect('key-press-event',self.help_shortcut)
        scroll=Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
        label=Gtk.Label(label=body)
        label.set_xalign(0); label.set_yalign(0); label.set_line_wrap(True)
        label.set_margin_start(20); label.set_margin_end(20)
        label.set_margin_top(16); label.set_margin_bottom(16)
        scroll.add(label)
        dialog.get_content_area().pack_start(scroll,True,True,0)
        dialog.show_all()
        try: dialog.run()
        finally:
            self.shortcut_dialog=None
            dialog.destroy()
            widget.grab_focus()
        return True

    def background_shortcut(self,widget,event):
        if self.yes_man_visible and event.keyval==Gdk.KEY_Escape:
            return self.nav_keys(self.navigator,event)
        if self.help_shortcut(widget,event): return True
        if self.modifier_shortcut(widget,event): return True
        modifiers=Gdk.ModifierType.CONTROL_MASK|Gdk.ModifierType.SHIFT_MASK
        if event.state&modifiers==modifiers and Gdk.keyval_to_lower(event.keyval)==Gdk.KEY_b:
            mode=navigator_settings.cycle_background()
            self.background_mode=mode
            self.transparent=mode=='transparent'
            self.window.queue_draw()
            self.background.queue_draw()
            for child in self.stack.get_children(): child.queue_draw()
            if self.transparent and not self.window.get_screen().is_composited():
                message='Transparency needs XFCE compositing enabled'
            else: message='Background: '+mode.upper()
            self.background_notice.set_markup('<span background="#050a06" foreground="#9dff72" weight="bold">  '+message+'  </span>')
            self.background_notice.show()
            if self.background_notice_timer: GLib.source_remove(self.background_notice_timer)
            def clear_notice():
                self.background_notice.hide(); self.background_notice_timer=None
                return False
            self.background_notice_timer=GLib.timeout_add(2500,clear_notice)
            return True
        return False

    def modifier_shortcut(self,widget,event):
        modifiers=Gdk.ModifierType.CONTROL_MASK|Gdk.ModifierType.SHIFT_MASK
        state=event.state&Gtk.accelerator_get_default_mod_mask()
        key=Gdk.keyval_to_lower(event.keyval)
        if not ((state==modifiers and key==Gdk.KEY_m) or
                (state==Gdk.ModifierType.CONTROL_MASK and key==Gdk.KEY_g)):
            return False
        chosen='super' if navigator_settings.section_modifier()=='ctrl' else 'ctrl'
        navigator_settings.save_section_modifier(chosen)
        self.background_notice.set_text('Section navigation: '+chosen.upper()+' + Left / Right')
        self.background_notice.show()
        if self.background_notice_timer: GLib.source_remove(self.background_notice_timer)
        def clear_notice():
            self.background_notice.hide(); self.background_notice_timer=None
            return False
        self.background_notice_timer=GLib.timeout_add(2500,clear_notice)
        return True

    def draw_background(self,widget,context):
        if self.background_mode=='transparent' and self.window.get_screen().is_composited(): return False
        if self.background_mode=='black':
            context.set_source_rgb(0,0,0); context.paint()
            return False
        size=widget.get_allocation()
        context.set_source_rgb(5/255,10/255,6/255); context.paint()
        context.save(); context.scale(size.width/self.pixbuf.get_width(),size.height/self.pixbuf.get_height())
        Gdk.cairo_set_source_pixbuf(context,self.pixbuf,0,0); context.paint(); context.restore()
        return False

    def draw_yes_man(self,widget,context):
        if not self.yes_man_visible: return False
        size=widget.get_allocation()
        cell_h=max(1,widget.get_char_height())
        available_h=max(1,size.height-8*cell_h)
        available_w=max(1,size.width*.30)
        image=self.yes_man_pixbuf
        # A deep bezel and smooth rounded corners frame the portrait like a TV.
        bezel=max(3,min(14,available_w*.045))
        factor=min(max(1,available_w-2*bezel)/image.get_width(),
                   max(1,available_h-2*bezel)/image.get_height())
        width=image.get_width()*factor; height=image.get_height()*factor
        outer_w=width+2*bezel; outer_h=height+2*bezel
        context.save()
        context.translate(16,3*cell_h+(available_h-outer_h)/2)

        def bubble(x,y,w,h):
            # Elliptical corner arcs join straight edges with matching tangents.
            # Keep the curve symmetrical instead of bowing each edge separately.
            radius_x=max(1,outer_w*.20-x); radius_y=max(1,outer_h*.20-y)
            k=.5522847498307936
            context.new_path()
            context.move_to(x+radius_x,y)
            context.line_to(x+w-radius_x,y)
            context.curve_to(x+w-radius_x+k*radius_x,y,
                             x+w,y+radius_y-k*radius_y,x+w,y+radius_y)
            context.line_to(x+w,y+h-radius_y)
            context.curve_to(x+w,y+h-radius_y+k*radius_y,
                             x+w-radius_x+k*radius_x,y+h,x+w-radius_x,y+h)
            context.line_to(x+radius_x,y+h)
            context.curve_to(x+radius_x-k*radius_x,y+h,
                             x,y+h-radius_y+k*radius_y,x,y+h-radius_y)
            context.line_to(x,y+radius_y)
            context.curve_to(x,y+radius_y-k*radius_y,
                             x+radius_x-k*radius_x,y,x+radius_x,y)
            context.close_path()

        bubble(0,0,outer_w,outer_h)
        context.set_source_rgb(.035,.09,.045); context.fill_preserve()
        context.set_source_rgba(.61,1,.45,.85); context.set_line_width(2); context.stroke()
        context.save()
        bubble(bezel,bezel,width,height); context.clip()
        context.translate(bezel,bezel); context.scale(factor,factor)
        Gdk.cairo_set_source_pixbuf(context,image,0,0); context.paint()
        context.restore()
        bubble(bezel,bezel,width,height)
        context.set_source_rgba(.35,.65,.28,.9); context.set_line_width(2); context.stroke()
        context.restore()
        return False

    def draw_clock(self,widget,context):
        if not self.clock_value: return False
        size=widget.get_allocation()
        cell_w=max(1,widget.get_char_width()); cell_h=max(1,widget.get_char_height())
        columns=max(1,size.width//cell_w); rows=max(1,size.height//cell_h)
        # Match the first clock's five-row glyphs and original scaling limits.
        scale=max(1,min(max(1,rows-7)//5,columns//27//2))
        target_h=min(5*scale*cell_h,max(1,size.height-7*cell_h))
        layout=widget.create_pango_layout(self.clock_value)
        font=Pango.FontDescription('DejaVu Sans Book')
        font.set_absolute_size(100*Pango.SCALE)
        layout.set_font_description(font)
        ink,_=layout.get_pixel_extents()
        factor=min(target_h/max(1,ink.height),max(1,size.width-5*cell_w)/max(1,ink.width))
        font.set_absolute_size(100*factor*Pango.SCALE)
        layout.set_font_description(font)
        ink,_=layout.get_pixel_extents()
        x=max(0,(size.width-ink.width)/2-12*cell_w)-ink.x
        y=3*cell_h+max(0,(size.height-7*cell_h-ink.height)/2)-ink.y
        context.save(); Gdk.cairo_set_source_rgba(context,color('#9dff72'))
        context.move_to(x,y); PangoCairo.show_layout(context,layout); context.restore()
        return False

    def draw_static(self,widget,context):
        remaining=self.static_until-time.monotonic()
        if remaining<=0: return False
        size=widget.get_allocation(); fade=min(1,remaining/.24)
        rng=random.Random()
        context.set_source_rgba(.61,1,.45,.48*fade*fade)
        for _ in range(int(size.width*size.height/260)):
            context.rectangle(rng.randrange(max(1,size.width)),rng.randrange(max(1,size.height)),rng.randrange(2,10),1)
        context.fill()
        y=int(size.height*(1-fade))
        context.set_source_rgba(.61,1,.45,.32*fade)
        context.rectangle(0,y,size.width,2); context.fill()
        return False

    def animate_session_switch(self):
        self.sounds.play('static')
        self.static_until=time.monotonic()+.24
        self.stack.get_visible_child().queue_draw()
        if self.static_timer is None:
            self.static_timer=GLib.timeout_add(25,self.static_frame)

    def static_frame(self):
        child=self.stack.get_visible_child()
        if self.closed or child is None:
            self.static_timer=None
            return False
        child.queue_draw()
        if self.closed or time.monotonic()>=self.static_until:
            self.static_timer=None
            return False
        return True

    def spawn(self,terminal,argv,cwd,env,callback):
        terminal.spawn_async(Vte.PtyFlags.DEFAULT,cwd,argv,[k+'='+v for k,v in env.items()],GLib.SpawnFlags.DEFAULT,None,None,-1,None,callback,None)

    def nav_spawned(self,terminal,pid,error,*args):
        if error:
            print(error,file=sys.stderr); self.shutdown()
        else: self.nav_pid=pid

    def typing_sound(self,widget,event):
        if not event.state&(Gdk.ModifierType.CONTROL_MASK|Gdk.ModifierType.MOD1_MASK):
            code=Gdk.keyval_to_unicode(event.keyval)
            if event.keyval==Gdk.KEY_BackSpace or (code and chr(code).isprintable()): self.sounds.play('type')
        return False

    def sudo_feedback(self,widget):
        # Only retry-message counts are retained; screen text is never logged.
        text=widget.get_accessible().get_text(0,-1) or ''
        count=text.count('Sorry, try again.')
        previous=getattr(widget,'sudo_retry_count',0)
        if count>previous: self.sounds.play('bad')
        widget.sudo_retry_count=count

    def nav_keys(self,widget,event):
        if self.yes_man_visible:
            shift=bool(event.state&Gdk.ModifierType.SHIFT_MASK)
            ctrl=bool(event.state&Gdk.ModifierType.CONTROL_MASK)
            if event.keyval in (Gdk.KEY_Return,Gdk.KEY_KP_Enter):
                if shift and not ctrl:
                    widget.feed_child(b'\x1b[13;2u')
                    return True
                if ctrl: return True
            if event.keyval in (Gdk.KEY_Return,Gdk.KEY_KP_Enter) and (shift or ctrl):
                return True
            if event.keyval in (Gdk.KEY_v,Gdk.KEY_V) and event.state&Gdk.ModifierType.CONTROL_MASK:
                self.paste_yes_man(widget)
                return True
        if self.yes_man_visible and event.keyval==Gdk.KEY_Escape:
            # Bypass VTE's Escape/selection handling and terminal sequence timing.
            if self.nav_pid:
                try: os.kill(self.nav_pid,signal.SIGUSR1)
                except ProcessLookupError: pass
            else: widget.feed_child(b'\x1d')
            return True
        if self.modifier_shortcut(widget,event): return True
        if event.keyval in (Gdk.KEY_F1,Gdk.KEY_F2) and not event.state&Gtk.accelerator_get_default_mod_mask():
            widget.feed_child(b'\x1bOP' if event.keyval==Gdk.KEY_F1 else b'\x1bOQ'); return True
        modifiers=Gdk.ModifierType.CONTROL_MASK|Gdk.ModifierType.MOD1_MASK|Gdk.ModifierType.SUPER_MASK
        if event.state&Gdk.ModifierType.SHIFT_MASK and not event.state&modifiers and event.keyval in (Gdk.KEY_Up,Gdk.KEY_Down):
            widget.feed_child(b'\x1b[1;2A' if event.keyval==Gdk.KEY_Up else b'\x1b[1;2B'); return True
        if event.keyval in (Gdk.KEY_Left,Gdk.KEY_Right) and event.state&modifiers:
            chosen=Gdk.ModifierType.SUPER_MASK if navigator_settings.section_modifier()=='super' else Gdk.ModifierType.CONTROL_MASK
            if event.state&modifiers==chosen and not event.state&Gdk.ModifierType.SHIFT_MASK:
                # Normalize the chosen modifier for the curses navigator.
                widget.feed_child(b'\x1b[1;5D' if event.keyval==Gdk.KEY_Left else b'\x1b[1;5C')
            return True
        if self.power_button.get_visible() and not event.state&modifiers:
            if event.keyval in (Gdk.KEY_p,Gdk.KEY_P):
                self.open_power_menu(self.power_button); return True
            if event.keyval==Gdk.KEY_Tab:
                self.power_button.grab_focus(); return True
        if event.state&Gdk.ModifierType.CONTROL_MASK and event.keyval in (Gdk.KEY_m,Gdk.KEY_M):
            widget.feed_child(b'\x0f'); return True
        return False

    def paste_yes_man(self,widget):
        clipboard=Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.request_text(lambda _clipboard,text: self.feed_bracketed_paste(
            widget,(text or '').replace('\r\n','\n').replace('\r','\n')))

    @staticmethod
    def feed_bracketed_paste(widget,text):
        """Preserve the existing terminal protocol around one clipboard payload."""
        widget.feed_child(b'\x1b[200~'+text.encode('utf-8')+b'\x1b[201~')

    def terminal_menu(self,widget,event):
        if event.button!=3: return False
        menu=Gtk.Menu()
        copy=Gtk.MenuItem(label='Copy')
        copy.set_sensitive(widget.get_has_selection())
        copy.connect('activate',lambda item: widget.copy_clipboard_format(Vte.Format.TEXT))
        menu.append(copy)
        copy_all=Gtk.MenuItem(label='Copy all plain text')
        copy_all.connect('activate',lambda item:self.copy_all_terminal_text(widget))
        menu.append(copy_all)
        export=Gtk.MenuItem(label='Export plain text')
        export.connect('activate',lambda item:self.export_terminal_text(widget))
        menu.append(export)
        paste=Gtk.MenuItem(label='Paste')
        paste.connect('activate',lambda item: self.paste_menu(widget))
        menu.append(paste)
        select=Gtk.MenuItem(label='Select all')
        select.connect('activate',lambda item: widget.select_all())
        menu.append(select)
        menu.show_all(); menu.popup_at_pointer(event)
        return True

    def paste_menu(self,widget):
        if self.yes_man_visible: self.paste_yes_man(widget)
        else: widget.paste_clipboard()

    def copy_all_terminal_text(self,widget):
        text=vte_text(widget,Gio,Vte)
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text,-1)

    def export_terminal_text(self,widget):
        dialog=Gtk.FileChooserDialog(title='Export plain terminal text',parent=self.window,action=Gtk.FileChooserAction.SAVE)
        dialog.add_buttons('Cancel',Gtk.ResponseType.CANCEL,'Export',Gtk.ResponseType.OK)
        dialog.set_current_name('fallout-session.txt')
        try:
            if dialog.run()==Gtk.ResponseType.OK:
                export_text(dialog.get_filename(),vte_text(widget,Gio,Vte))
        except (OSError,ValueError,GLib.Error) as error:
            message=Gtk.MessageDialog(transient_for=self.window,modal=True,message_type=Gtk.MessageType.ERROR,
                                      buttons=Gtk.ButtonsType.CLOSE,text='Could not export terminal text')
            message.format_secondary_text(str(error));message.run();message.destroy()
        finally:dialog.destroy()

    def keyboard_selection(self,widget,step):
        accessible=widget.get_accessible()
        text=accessible.get_text(0,-1)
        state=getattr(widget,'keyboard_selection_range',None)
        if state is None:
            anchor=accessible.get_caret_offset()
            state=(anchor,anchor)
        anchor,end=state
        start=text.rfind('\n',0,end)+1
        column=end-start
        if step<0:
            previous=max(0,start-1)
            line=text.rfind('\n',0,previous)+1
            end=min(previous,line+column)
        else:
            boundary=text.find('\n',end)
            if boundary<0: end=len(text)
            else:
                line=boundary+1
                boundary=text.find('\n',line)
                end=min(len(text) if boundary<0 else boundary,line+column)
        low,high=sorted((anchor,end))
        if accessible.get_n_selections(): accessible.set_selection(0,low,high)
        elif low!=high: accessible.add_selection(low,high)
        widget.keyboard_selection_range=(anchor,end)

    def session_keys(self,widget,event):
        if self.modifier_shortcut(widget,event): return True
        if event.keyval in (Gdk.KEY_F1,Gdk.KEY_F2) and not event.state&Gtk.accelerator_get_default_mod_mask():
            self.cycle(-1 if event.keyval==Gdk.KEY_F1 else 1); return True
        if event.keyval in (Gdk.KEY_Return,Gdk.KEY_KP_Enter):
            self.sounds.play('ok')
        if event.state&Gdk.ModifierType.SHIFT_MASK and not event.state&Gdk.ModifierType.CONTROL_MASK and event.keyval in (Gdk.KEY_Up,Gdk.KEY_Down):
            self.keyboard_selection(widget,-1 if event.keyval==Gdk.KEY_Up else 1)
            return True
        if not (event.state&Gdk.ModifierType.CONTROL_MASK and event.state&Gdk.ModifierType.SHIFT_MASK):
            widget.keyboard_selection_range=None
        modifiers=Gdk.ModifierType.CONTROL_MASK|Gdk.ModifierType.SHIFT_MASK
        if event.state&modifiers==modifiers:
            key=Gdk.keyval_to_lower(event.keyval)
            if key==Gdk.KEY_w:
                if self.current is not None: self.close_session(self.current)
                return True
            if key==Gdk.KEY_c:
                widget.copy_clipboard_format(Vte.Format.TEXT); return True
            if key==Gdk.KEY_v:
                widget.paste_clipboard(); return True
            if key==Gdk.KEY_a:
                widget.select_all(); return True
        if event.state&Gdk.ModifierType.CONTROL_MASK:
            if event.keyval==Gdk.KEY_bracketright: self.detach(); return True
            if event.keyval in (Gdk.KEY_Up,Gdk.KEY_Down):
                self.cycle(-1 if event.keyval==Gdk.KEY_Up else 1); return True
        return False

    def launch(self,action,label,details):
        if action not in ('connect','push','revoke','generate','shell','editor','command'): raise ValueError('Unknown terminal action.')
        sid=uuid.uuid4().hex; path=state_dir()/'sessions'/(sid+'.json')
        atomic_json(path,{'id':sid,'action':action,'label':label,'status':'starting',**details})
        terminal=self.terminal(EDITOR_FONT if action=='editor' else SHELL_FONT)
        terminal.connect('key-press-event',self.session_keys)
        terminal.connect('child-exited',lambda widget,status: self.child_exited(sid,status))
        terminal.connect('contents-changed',self.sudo_feedback)
        record={'id':sid,'label':label,'action':action,'path':path,'terminal':terminal,'pid':None,'closed':False,'font':EDITOR_FONT if action=='editor' else SHELL_FONT}
        self.records[sid]=record; self.stack.add_named(terminal,sid); terminal.show()
        def spawned(widget,pid,error,*args):
            if error:
                record['closed']=True; terminal.feed(('Cannot start terminal: '+str(error)).encode())
            else: record['pid']=pid
        env=dict(os.environ,TERM='xterm-256color',FALLOUT_SOUND_SOCKET=str(self.path))
        env.pop('FALLOUT_EMBEDDED_SOCKET',None)
        self.spawn(terminal,[sys.executable,str(ROOT/'scripts/session.py'),str(path)],str(details.get('cwd',Path.home())),env,spawned)
        return {'id':sid,'label':label}

    def status(self,record):
        if record['closed']: return 'closed'
        try: return json.loads(record['path'].read_text()).get('status','starting')
        except (OSError,ValueError): return 'starting'

    def show_session(self,sid):
        if sid not in self.records: raise ValueError('Session not found.')
        record=self.records[sid]
        if self.current is not None and self.current!=sid: self.animate_session_switch()
        self.current=sid; self.stack.set_visible_child_name(sid)
        self.heading.set_text('TERMINAL // '+record['label']); self.heading.show()
        GLib.idle_add(record['terminal'].grab_focus)

    def show_navigator(self):
        self.stack.set_visible_child_name('navigator'); self.heading.hide(); self.footer.hide()
        GLib.idle_add(self.navigator.grab_focus)

    def detach(self):
        selected=self.current; self.current=None; self.show_navigator()
        if self.waiter:
            self.waiter({'id':selected}); self.waiter=None

    def cycle(self,step):
        active=[sid for sid,record in self.records.items() if self.status(record) in ('running','starting')]
        if not active: return
        index=active.index(self.current) if self.current in active else (-1 if step==1 else 0)
        self.show_session(active[(index+step)%len(active)])

    def child_exited(self,sid,status):
        self.remove_session(sid)

    def remove_session(self,sid):
        record=self.records.pop(sid,None)
        if record is None: return
        record['closed']=True
        if self.current==sid: self.detach()
        record['path'].unlink(missing_ok=True)
        GLib.idle_add(record['terminal'].destroy)

    def refresh(self):
        if self.closed: return False
        self.sounds.refresh()
        mode=navigator_settings.background_mode()
        if mode!=self.background_mode:
            self.background_mode=mode
            self.transparent=mode=='transparent'
            self.window.queue_draw()
            self.background.queue_draw()
            for child in self.stack.get_children(): child.queue_draw()
        size=CHAT_FONT_SIZE if self.yes_man_visible else navigator_settings.font_size()
        capacity=navigator_settings.scrollback_lines()
        for child in self.stack.get_children():
            if child.get_scrollback_lines()!=capacity:child.set_scrollback_lines(capacity)
        if size!=self.nav_font_size:
            self.navigator.set_font(Pango.FontDescription('DejaVu Sans Mono '+str(size)))
            self.nav_font_size=size
        for record in self.records.values():
            if record['closed']: continue
            try: data=json.loads(record['path'].read_text())
            except (OSError,ValueError): continue
            font=EDITOR_FONT if record['action']=='editor' and data.get('view')!='shell' else SHELL_FONT
            if font!=record['font']:
                record['terminal'].set_font(Pango.FontDescription(font)); record['font']=font
        return True

    def close_session(self,sid):
        record=self.records.get(sid)
        if not record: return
        if record['closed']:
            self.remove_session(sid); return
        try:
            pty=record['terminal'].get_pty()
            if pty:
                foreground=os.tcgetpgrp(pty.get_fd())
                if foreground!=os.getpgrp(): os.killpg(foreground,signal.SIGHUP)
        except OSError: pass
        if record['pid']:
            try: os.killpg(record['pid'],signal.SIGHUP)
            except OSError: pass
        self.remove_session(sid)

    def serve(self):
        while not self.closed:
            try: connection,_=self.listener.accept()
            except OSError: break
            threading.Thread(target=self.handle,args=(connection,),daemon=True).start()

    def mount_server(self,uri,reply):
        from file_servers import validate_uri
        location=Gio.File.new_for_uri(validate_uri(uri))
        operation=Gtk.MountOperation.new(self.window)
        operation.set_password_save(Gio.PasswordSave.NEVER)
        attempts=0
        def resolve_path():
            nonlocal attempts
            path=location.get_path()
            if path:
                reply({'path':path}); return False
            attempts+=1
            if attempts>=20:
                reply({'error':'Server mounted but no filesystem path is available. Install gvfs-fuse and log out/in, then reconnect.'})
                return False
            return True
        def mounted(source,result):
            try:
                source.mount_enclosing_volume_finish(result)
            except GLib.Error as error:
                if not error.matches(Gio.io_error_quark(),Gio.IOErrorEnum.ALREADY_MOUNTED):
                    reply({'error':error.message}); return
            if resolve_path(): GLib.timeout_add(100,resolve_path)
        location.mount_enclosing_volume(Gio.MountMountFlags.NONE,operation,None,mounted)

    def handle(self,connection):
        with connection:
            try:
                _,uid,_=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                if uid!=os.getuid(): raise ValueError('Unauthorized client.')
                stream=connection.makefile('rb'); line=stream.readline(65537)
                if len(line)>65536: raise ValueError('Request too large.')
                request=json.loads(line); done=threading.Event(); response={}
                if request.get('command')=='clipboard_write':
                    size=request.get('size')
                    if (set(request)!={'command','size'} or type(size) is not int or
                            size<0 or size>PROMPT_DEBUGGER_CLIPBOARD_MAX):
                        raise ValueError('Clipboard payload is invalid or too large.')
                    payload=stream.read(size)
                    if len(payload)!=size or stream.read(1):
                        raise ValueError('Clipboard payload framing is invalid.')
                    request['_clipboard_text']=payload.decode('utf-8',errors='backslashreplace')
                def reply(value): response.update(value); done.set()
                def dispatch():
                    try:
                        command=request['command']
                        if command=='launch': reply(self.launch(request['action'],request['label'],request.get('details',{})))
                        elif command=='clipboard_write':
                            clipboard=Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
                            clipboard.set_text(request['_clipboard_text'],-1)
                            clipboard.store()
                            reply({})
                        elif command=='shortcut_context':
                            self.shortcut_context={'section':int(request['section']),'title':str(request.get('title',''))[:160],'context':str(request.get('context',''))[:512]}
                            self.update_power_button()
                            reply({})
                        elif command=='mcp_capabilities': reply({'single_tool_response':True,'terminal_approval':True})
                        elif command=='mcp_response_start':
                            from yes_man_request import RequestContext
                            from yes_man_mcp_approval import TerminalApprovalDialog
                            from yes_man import handle_mcp_tool_response
                            request_id=request.get('request_id')
                            if not isinstance(request_id,str) or len(request_id)!=32 or any(c not in '0123456789abcdef' for c in request_id):
                                raise ValueError('Invalid MCP request identity.')
                            if self.mcp_request is not None and self.mcp_request['outcome'] is None:
                                raise ValueError('An MCP request is already pending.')
                            if request.get('approval_ui')!='terminal':
                                raise ValueError('Terminal approval support is required.')
                            if self.mcp_dialog is None: self.mcp_dialog=TerminalApprovalDialog(self.window)
                            state={'id':request_id,'context':RequestContext(),'outcome':None}
                            self.mcp_request=state
                            def completed(outcome):
                                if state['outcome'] is not None: return
                                state['outcome']=checked_outcome(outcome)
                            try:
                                handle_mcp_tool_response(request['message'],request['tool_mapping'],request['protocol'],
                                                         self.mcp_dialog,state['context'],completed)
                            except Exception:
                                state['context'].cancel()
                                completed({'ok':False,'error':'MCP response bridge could not start.'})
                            reply({})
                        elif command in ('mcp_response_poll','mcp_response_cancel','mcp_response_decide'):
                            state=self.mcp_request
                            if state is None or state['id']!=request.get('request_id'):
                                raise ValueError('Unknown MCP request identity.')
                            if command=='mcp_response_cancel':
                                state['context'].cancel(); reply({})
                            elif command=='mcp_response_decide':
                                accepted=(state['outcome'] is None and self.mcp_dialog is not None and
                                          self.mcp_dialog.decide(request.get('invocation_id'),request.get('approved')))
                                reply({'accepted':accepted})
                            else: reply({'done':state['outcome'] is not None,'outcome':state['outcome'],
                                         'approval':self.mcp_dialog.proposal() if state['outcome'] is None else None})
                        elif command=='browse_network': reply(self.discovery.browse(request.get('uri','network:///'),request.get('refresh',False)))
                        elif command=='mount_server': self.mount_server(request['uri'],reply)
                        elif command=='yes_man_portrait':
                            self.yes_man_visible=bool(request.get('visible',False))
                            size=CHAT_FONT_SIZE if self.yes_man_visible else navigator_settings.font_size()
                            self.navigator.set_font(Pango.FontDescription('DejaVu Sans Mono '+str(size)))
                            self.nav_font_size=size
                            self.navigator.queue_draw(); reply({})
                        elif command=='clock':
                            self.clock_value=str(request.get('value',''))[:5]
                            self.update_power_button()
                            self.navigator.queue_draw(); reply({})
                        elif command=='choose_application': reply({'path':self.choose_application(request.get('initial',''))})
                        elif command=='status': reply({'status':self.status(self.records[request['id']]) if request['id'] in self.records else 'closed'})
                        elif command=='close': self.close_session(request['id']); reply({})
                        elif command=='attach':
                            if self.waiter: raise ValueError('A terminal is already attached.')
                            self.show_session(request['id']); self.waiter=reply
                        elif command=='sound':
                            self.sounds.play(request.get('event','')); reply({})
                        elif command=='hide':
                            self.window.hide(); reply({})
                        elif command=='toggle':
                            self.sounds.play('load')
                            if self.window.get_visible(): self.window.hide()
                            else:
                                self.window.show(); self.window.present()
                                self.stack.get_visible_child().grab_focus()
                            reply({})
                        elif command=='shutdown_for_update':
                            reply({})
                            GLib.timeout_add(200,lambda: (self.shutdown(),False)[1])
                        else: raise ValueError('Unknown host command.')
                    except Exception as error:
                        command=request.get('command')
                        if command=='clipboard_write': message='Desktop clipboard write failed.'
                        elif isinstance(command,str) and command.startswith('mcp_response_'):
                            message='MCP host request failed.'
                        else: message=str(error)
                        reply({'error':message})
                    return False
                GLib.idle_add(dispatch)
                while not done.wait(.2):
                    if self.closed: return
                encoded=(encode_poll_response(response) if request.get('command')=='mcp_response_poll'
                         else json.dumps(response).encode()+b'\n')
                connection.sendall(encoded)
            except (OSError,ValueError,KeyError) as error:
                try: connection.sendall(json.dumps({'error':str(error)}).encode()+b'\n')
                except OSError: pass

    def choose_application(self,initial):
        dialog=Gtk.FileChooserDialog(title='Choose application executable',parent=self.window,action=Gtk.FileChooserAction.OPEN)
        dialog.add_buttons('Cancel',Gtk.ResponseType.CANCEL,'Select',Gtk.ResponseType.OK)
        dialog.set_current_folder('/usr/bin')
        if initial and Path(initial).expanduser().is_file():
            dialog.set_filename(str(Path(initial).expanduser()))
        try:
            if dialog.run()==Gtk.ResponseType.OK: return dialog.get_filename()
            return None
        finally: dialog.destroy()

    def delete(self,*args):
        live=any(not record['closed'] for record in self.records.values())
        if live:
            dialog=Gtk.MessageDialog(transient_for=self.window,modal=True,message_type=Gtk.MessageType.QUESTION,buttons=Gtk.ButtonsType.OK_CANCEL,text='Close all terminal sessions and exit?')
            choice=dialog.run(); dialog.destroy()
            if choice!=Gtk.ResponseType.OK: return True
        self.shutdown(); return True

    def nav_exited(self,*args): self.shutdown()

    def shutdown(self):
        if self.closed: return
        if self.mcp_request is not None: self.mcp_request['context'].cancel()
        for sid in list(self.records): self.close_session(sid)
        self.closed=True
        self.sounds.close()
        self.listener.close(); self.path.unlink(missing_ok=True)
        if self.nav_pid:
            try: os.killpg(self.nav_pid,signal.SIGHUP)
            except OSError: pass
        self.window.destroy()


def main():
    path=runtime()/'embedded.sock'
    # Subsequent F12 invocations toggle the existing host without killing sessions.
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
            client.connect(str(path)); client.sendall(b'{"command":"toggle"}\n'); client.recv(4096)
        return
    except OSError: pass
    lock=(runtime()/'embedded.lock').open('a')
    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: return
    path.unlink(missing_ok=True)
    listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); listener.bind(str(path)); os.chmod(path,0o600); listener.listen(16)
    host=Host(path,listener)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT,signal.SIGTERM,lambda: (host.shutdown(),False)[1])
    try: Gtk.main()
    finally:
        host.shutdown(); lock.close()

if __name__=='__main__': main()
