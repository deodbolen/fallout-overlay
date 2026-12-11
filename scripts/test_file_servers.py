import curses
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from browser import Navigator
import file_servers


class FileServerTests(unittest.TestCase):
    def setUp(self):
        environment=dict(os.environ)
        environment.pop('FALLOUT_EMBEDDED_SOCKET',None)
        isolated=patch.dict(os.environ,environment,clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)

    def navigator(self):
        screen=Mock(); screen.getmaxyx.return_value=(40,120)
        nav=Navigator(screen)
        nav.sound=Mock()
        return nav

    def select_page(self,nav,identity):
        nav.data_index=next(index for index,(key,_) in enumerate(nav.data_pages()) if key==identity)

    def test_servers_persist_without_passwords(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CONFIG_HOME': folder}):
            smb = file_servers.add_server('NAS', 'smb://nas/shared')
            sftp = file_servers.add_server('SSH files', 'sftp://user@server:2222/home/user')
            self.assertEqual(file_servers.servers(), [smb, sftp])
            with self.assertRaises(ValueError):
                file_servers.add_server('Unsafe', 'sftp://user:secret@server/home')
            self.assertEqual(len(file_servers.servers()), 2)

    def test_invalid_locations(self):
        for uri in ('file:///etc', 'https://example.com', 'smb://nas', 'sftp://', 'sftp://host:bad/path'):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                file_servers.validate_uri(uri)

    def test_data_pages_start_at_home_and_preserve_selection(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CONFIG_HOME': folder}):
            nav = self.navigator()
            nav.section = nav.sections.index('DATA')
            self.assertEqual(nav.data_pages()[nav.data_index], ('home', 'USERSPACE'))
            self.assertEqual(nav.data_pages(), [('root', 'ROOT'), ('home', 'USERSPACE'),
                                               ('trash', 'TRASH'), ('add', '+ Server')])
            nav.selected['home'] = 3
            nav.switch_data_page(curses.KEY_LEFT)
            self.assertEqual(nav.data_pages()[nav.data_index][0], 'root')
            nav.switch_data_page(curses.KEY_LEFT)
            self.assertEqual(nav.data_pages()[nav.data_index][0], 'root')
            nav.switch_data_page(curses.KEY_RIGHT)
            self.assertEqual(nav.selected['home'], 3)
            server = file_servers.add_server('NAS', 'smb://nas/share')
            nav.switch_data_page(curses.KEY_RIGHT)
            self.assertEqual(nav.data_pages()[nav.data_index], ('trash', 'TRASH'))
            self.select_page(nav,server['id'])
            self.assertEqual(nav.data_pages()[nav.data_index], (server['id'], 'NAS'))
            self.assertEqual(nav.rows()[0], 'server')
            nav.switch_data_page(curses.KEY_RIGHT)
            self.assertEqual(nav.data_pages()[nav.data_index][0], 'add')
            self.assertEqual(nav.rows()[2], ['+ Server'])
            nav.switch_data_page(curses.KEY_RIGHT)
            self.assertEqual(nav.data_pages()[nav.data_index][0], 'add')

    def test_network_appears_only_with_servers_and_keeps_selection(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CONFIG_HOME': folder}):
            nav = self.navigator()
            self.select_page(nav,'add')
            nav.discovered = [{'name': 'NAS', 'uri': 'smb://nas/'}]
            pages = nav.data_pages()
            self.assertIn(('network', 'NETWORK'), pages)
            self.assertEqual(pages[nav.data_index][0], 'add')
            self.select_page(nav,'network')
            nav.discovered = []
            pages = nav.data_pages()
            self.assertNotIn(('network', 'NETWORK'), pages)
            self.assertEqual(pages[nav.data_index][0], 'home')

    def test_generic_network_shortcuts_do_not_count_as_servers(self):
        from network_discovery import discovered_servers
        nas = {'name': 'NAS', 'uri': 'smb://nas/'}
        items = [{'name': 'Windows Network', 'uri': 'smb:///'},
                 {'name': 'Network', 'uri': 'network:///'}, nas]
        self.assertEqual(discovered_servers(items), [nas])

    def test_discovery_status_does_not_use_rpc_error_key(self):
        import sys
        import time
        from types import SimpleNamespace
        from network_discovery import Discovery
        discovery = Discovery(None)
        discovery.cache['network:///'] = {
            'items': [], 'loading': False, 'error': '', 'updated': time.monotonic()}
        repository = SimpleNamespace(Gio=Mock(), GLib=Mock(), Gtk=Mock())
        with patch.dict(sys.modules, {'gi.repository': repository}):
            result = discovery.browse('network:///')
        self.assertNotIn('error', result)
        self.assertEqual(result, {'items': [], 'loading': False, 'message': ''})


if __name__ == '__main__':
    unittest.main()
