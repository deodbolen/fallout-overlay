"""Profile-only API protocol preference regression coverage; no network or GTK."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import yes_man
import yes_man_ui


class ApiProtocolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for target in ('yes_man.config_dir', 'yes_man_tool_settings.config_dir'):
            patched = patch(target, return_value=self.directory)
            patched.start()
            self.addCleanup(patched.stop)
        self.path = self.directory / 'yes-man.json'
        self.legacy = {'protocol': 'OpenAI compatible', 'url': 'https://llm.example/v1',
                       'model': 'Qwen', 'api_key': 'test-secret', 'verify_tls': False}

    def test_legacy_profile_defaults_without_rewriting_saved_profile(self):
        document = dict(self.legacy, profiles={'Qwen': dict(self.legacy)}, active_profile='Qwen')
        self.path.write_text(json.dumps(document))
        before = self.path.read_bytes()
        self.assertEqual(yes_man.settings()['api_protocol'], 'chat_completions')
        self.assertEqual(self.path.read_bytes(), before)
        selected = yes_man.select_profile('Qwen')
        self.assertEqual(selected['api_protocol'], 'chat_completions')
        self.assertEqual(json.loads(self.path.read_text())['profiles']['Qwen'], self.legacy)
        for key, value in self.legacy.items():
            self.assertEqual(selected[key], value)

    def test_new_profiles_default_and_protocol_is_per_profile(self):
        yes_man.save_profile('Qwen', self.legacy)
        yes_man.save_profile('Other', dict(self.legacy, api_protocol='responses'))
        self.assertEqual(yes_man.settings()['api_protocol'], 'responses')
        self.assertEqual(yes_man.select_profile('Qwen')['api_protocol'], 'chat_completions')
        self.assertEqual(yes_man.select_profile('Other')['api_protocol'], 'responses')

    def test_round_trip_both_values_preserves_fields_and_other_settings(self):
        sentinel = b'{"schema_version":1,"servers":[]}'
        mcp_path = self.directory / 'mcp-servers.json'
        mcp_path.write_bytes(sentinel)
        tools_path = self.directory / 'yes-man-tools.json'
        tools_path.write_text('{"search_enabled":false,"search_url":"http://localhost:8888"}')
        tools_before = tools_path.read_bytes()
        record_id=None
        for protocol in ('responses', 'chat_completions'):
            exists='Lab' in yes_man.profiles()
            yes_man.save_profile('Lab', dict(self.legacy, api_protocol=protocol), overwrite=exists,
                                 expected=yes_man.profile_snapshot()[1])
            selected = yes_man.select_profile('Lab')
            self.assertEqual(selected['api_protocol'], protocol)
            stored = json.loads(self.path.read_text())['profiles']['Lab']
            self.assertEqual({key:stored[key] for key in yes_man.CONNECTION_FIELDS}, dict(self.legacy, api_protocol=protocol))
            if record_id is None: record_id=stored['_llm_id']
            self.assertEqual(stored['_llm_id'],record_id)
            self.assertEqual(mcp_path.read_bytes(), sentinel)
            self.assertEqual(tools_path.read_bytes(), tools_before)

    def test_invalid_protocol_does_not_overwrite_profiles(self):
        yes_man.save_profile('Qwen', self.legacy)
        before = self.path.read_bytes()
        for value in ('invalid', '', None, True, 42):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'API protocol'):
                yes_man.save_profile('Bad', dict(self.legacy, api_protocol=value))
            self.assertEqual(self.path.read_bytes(), before)

    def test_selector_saves_reopens_and_switches_back(self):
        yes_man.save_profile('Qwen', self.legacy)
        nav = Mock()
        nav.message = ''
        nav.text.return_value = 'Responses profile'
        nav.menu.side_effect = [2, 1, 8, 10]
        yes_man_ui.configure(nav)
        self.assertIn('API Protocol: Chat Completions', nav.menu.call_args_list[0].args[1])
        selector = nav.menu.call_args_list[1]
        self.assertEqual(selector.args[0], 'API Protocol')
        self.assertEqual(selector.args[1], ['Chat Completions', 'Responses API'])
        self.assertEqual(yes_man.settings()['api_protocol'], 'responses')
        nav.menu.reset_mock()
        nav.menu.side_effect = [10]
        yes_man_ui.configure(nav)
        self.assertIn('API Protocol: Responses API', nav.menu.call_args.args[1])
        nav.menu.side_effect = [2, 0, 9]
        yes_man_ui.configure(nav)
        self.assertEqual(yes_man.settings()['api_protocol'], 'chat_completions')

    def test_save_edits_only_the_named_profile_and_survives_reselection(self):
        yes_man.save_profile('Qwen', self.legacy)
        other = dict(self.legacy, model='Other', api_key='other-secret')
        yes_man.save_profile('Other', other)
        before = json.loads(self.path.read_text())['profiles']['Other']
        yes_man.select_profile('Qwen')
        nav = Mock()
        nav.message = ''
        nav.menu.side_effect = [2, 1, 9]
        yes_man_ui.configure(nav)
        options = nav.menu.call_args_list[0].args[1]
        self.assertEqual(options[-3:], ['Save as new profile', 'Save profile: Qwen', 'Cancel'])
        self.assertEqual(yes_man.active_profile(), 'Qwen')
        self.assertEqual(json.loads(self.path.read_text())['profiles']['Other'], before)
        self.assertEqual(yes_man.select_profile('Other')['api_protocol'], 'chat_completions')
        self.assertEqual(yes_man.select_profile('Qwen')['api_protocol'], 'responses')
        for key, value in self.legacy.items():
            self.assertEqual(yes_man.settings()[key], value)

    def test_cancel_does_not_save_profile_edits(self):
        yes_man.save_profile('Qwen', self.legacy)
        before = self.path.read_bytes()
        nav = Mock()
        nav.message = ''
        nav.menu.side_effect = [2, 1, 10]
        yes_man_ui.configure(nav)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
