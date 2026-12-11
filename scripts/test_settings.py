import curses
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from browser import Navigator, SETTINGS_TABS
import crt_settings

class SettingsTests(unittest.TestCase):
    def setUp(self):
        environment=dict(os.environ)
        environment.pop('FALLOUT_EMBEDDED_SOCKET',None)
        isolated=patch.dict(os.environ,environment,clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        for target,value in (('navigator_settings.section_modifier','ctrl'),
                             ('navigator_settings.font_size',16),
                             ('navigator_settings.background_mode','transparent'),
                             ('navigator_settings.scrollback_lines',10000),
                             ('crt_settings.always_on',False)):
            setting=patch(target,return_value=value)
            setting.start()
            self.addCleanup(setting.stop)

    def navigator(self):
        screen=Mock(); screen.getmaxyx.return_value=(40,120)
        navigator=Navigator(screen)
        navigator.sound=Mock()
        return navigator

    def test_right_navigation_reaches_settings(self):
        navigator=self.navigator()
        self.assertFalse(navigator.switch_section(curses.KEY_RIGHT))
        self.assertFalse(navigator.switch_section(curses.KEY_LEFT))
        with patch('curses.keyname',return_value=b'kRIT5'):
            for expected in (1,2,3,4,5,0):
                navigator.switch_section(999)
                self.assertEqual(navigator.section,expected)
        with patch('curses.keyname',return_value=b'kLFT5'):
            navigator.switch_section(998)
            self.assertEqual(navigator.section,5)
        navigator.section=navigator.sections.index('⚙️')
        navigator.settings_index=SETTINGS_TABS.index('DISPLAY')
        with patch('crt_settings.running',return_value=False):
            self.assertEqual(navigator.rows()[0],'settings_display')
            self.assertIn('Disabled',navigator.rows()[2][0])
    def test_toggle_saved_and_autostart_disabled(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{'XDG_CONFIG_HOME':d}):
            self.assertFalse(crt_settings.enabled())
            crt_settings.save(True)
            self.assertTrue(crt_settings.enabled())
            crt_settings.save(False)
            self.assertFalse(crt_settings.enabled())
            self.assertIn('Hidden=true',(Path(d)/'autostart/fallout-crt.desktop').read_text())
    def test_animation_has_separate_toggle(self):
        navigator=self.navigator()
        navigator.section=navigator.sections.index('⚙️')
        navigator.settings_index=SETTINGS_TABS.index('DISPLAY')
        with patch('crt_settings.running',return_value=True), patch('crt_settings.enabled',return_value=False), patch('crt_settings.animation_enabled',return_value=True):
            page,_,labels,actions=navigator.rows()
            self.assertEqual(page,'settings_display')
            self.assertEqual(labels,['CRT overlay: Disabled','CRT scan animation: Enabled',
                                    'CRT effects and fan always on: Off','Navigator font size: 16 pt',
                                    'Background: Transparent','Terminal scrollback: 10000 lines'])
            self.assertEqual(actions,[0,1,9,3,4,10])
        navigator.menu=Mock(return_value=0)
        with patch('crt_settings.set_animation') as toggle:
            navigator.activate(page,actions.index(1),actions)
            toggle.assert_called_once_with(True)

    def test_static_disable_preserves_animation_startup(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{'XDG_CONFIG_HOME':d}):
            from ssh_manager import atomic_json
            atomic_json(Path(d)/'fallout-ui/settings.json',{'crt_animation':True})
            crt_settings.save(False)
            self.assertTrue(crt_settings.animation_enabled())
            self.assertIn('Hidden=false',(Path(d)/'autostart/fallout-crt.desktop').read_text())

    def test_settings_menu_actions_and_cancel(self):
        navigator=self.navigator()
        navigator.section=navigator.sections.index('⚙️')
        navigator.settings_index=SETTINGS_TABS.index('DISPLAY')
        with patch('crt_settings.running',return_value=False):
            page,_,_,actions=navigator.rows()
        for choice,expected in ((0,True),(1,False),(2,None)):
            navigator.menu=Mock(return_value=choice)
            with patch('crt_settings.set_enabled') as toggle:
                navigator.activate(page,actions.index(0),actions)
                if expected is None: toggle.assert_not_called()
                else: toggle.assert_called_once_with(expected)

if __name__=='__main__': unittest.main()
