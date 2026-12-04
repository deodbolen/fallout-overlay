"""Persistent display preference and existing Settings navigation."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from browser import Navigator, SETTINGS_TABS
import navigator_settings as settings
from chat_transcript import ChatTranscript
import yes_man_ui as ui


class ResponseVisibilityTests(unittest.TestCase):
    def test_default_off_persists_and_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(settings,'config_dir',return_value=Path(folder)):
            self.assertFalse(settings.see_mcp_response())
            path=Path(folder)/'settings.json'
            path.write_text(json.dumps({'navigator_font_size':12,'unrelated':{'value':True}}))
            for value in (True,False):
                settings.save_see_mcp_response(value)
                self.assertEqual(settings.see_mcp_response(),value)
                document=json.loads(path.read_text())
                self.assertEqual(document['navigator_font_size'],12)
                self.assertEqual(document['unrelated'],{'value':True})
                self.assertEqual(path.stat().st_mode & 0o777,0o600)
            before=path.read_bytes()
            with self.assertRaises(ValueError): settings.save_see_mcp_response('true')
            self.assertEqual(path.read_bytes(),before)

    def test_invalid_settings_do_not_enable_raw_responses(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(settings,'config_dir',return_value=Path(folder)):
            path=Path(folder)/'settings.json'
            for source in ('invalid','[]','null','{"see_mcp_response":"true"}'):
                path.write_text(source)
                self.assertFalse(settings.see_mcp_response())

    def test_tools_entry_highlight_and_enter_toggles_saved_value(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(settings,'config_dir',return_value=Path(folder)):
            screen=Mock(); screen.getmaxyx.return_value=(40,140)
            nav=Navigator(screen); nav.section=nav.sections.index('⚙️'); nav.settings_index=SETTINGS_TABS.index('Tools')
            for iteration,state in enumerate(('Off','On','Off')):
                page,_,labels,actions=nav.rows()
                index=labels.index('See MCP Response: '+state)
                self.assertEqual(settings.see_mcp_response(),state=='On')
                if iteration<2: nav.activate(page,index,actions)

    def test_existing_raw_messages_hide_and_reappear_without_losing_summary(self):
        transcript=ChatTranscript([{'role':'tool','content':'health: success\nRaw result',
            '_mcp_summary':'health: success','_mcp_raw_response':'Raw result'},
            {'role':'assistant','content':'Actual answer'}])
        transcript.wrapped_lines(40,ui.wrap_chat_line)
        for enabled in (False,True,False):
            with patch.object(settings,'see_mcp_response',return_value=enabled):
                ui._refresh_mcp_response_visibility(transcript)
            self.assertEqual(transcript[0]['content'],'health: success'+('\nRaw result' if enabled else ''))
            self.assertEqual('Raw result' in transcript.wrapped_lines(40,ui.wrap_chat_line),enabled)
            self.assertEqual(transcript[1]['content'],'Actual answer')

    def test_routine_activity_has_no_display_lines_but_errors_and_chat_remain(self):
        transcript=ChatTranscript([
            {'role':'user','content':'Actual question'},
            {'role':'tool','content':'inspect: requested. Waiting for approval or execution.','_mcp_status':'requested'},
            {'role':'tool','content':'inspect: success','_mcp_status':'success'},
            {'role':'tool','content':'modify: denied','_mcp_status':'denied'},
            {'role':'tool','content':'inspect: error','_mcp_status':'error'},
            {'role':'assistant','content':'Actual answer'}])
        for enabled in (False,True,False):
            with patch.object(settings,'see_mcp_response',return_value=enabled):
                ui._refresh_mcp_response_visibility(transcript)
            lines=transcript.wrapped_lines(80,ui.wrap_chat_line)
            self.assertEqual(any('requested' in line for line in lines),enabled)
            self.assertEqual('inspect: success' in lines,enabled)
            for content in ('Actual question','modify: denied','inspect: error','Actual answer'):
                self.assertIn(content,lines)
            with patch('chat_transcript.render_message',side_effect=AssertionError('cached redraw reparsed')):
                for _ in range(10): self.assertIs(transcript.wrapped_lines(80,ui.wrap_chat_line),lines)
        self.assertEqual(len(transcript),6)


if __name__=='__main__': unittest.main()
