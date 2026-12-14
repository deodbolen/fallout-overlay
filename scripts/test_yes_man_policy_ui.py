"""Policy Routing settings UI contract; no terminal or model integration."""
import unittest
from unittest.mock import patch

import yes_man_ui


class ScriptedNavigator:
    def __init__(self, connection_choice):
        self.connection_choice = connection_choice
        self.selections = [6, 8]
        self.connection_labels = None

    def menu(self, title, labels, **kwargs):
        if title == 'LLM POLICY // CONNECTION':
            self.connection_labels = labels
            return self.connection_choice
        return self.selections.pop(0)


class PolicyRoutingUiTests(unittest.TestCase):
    first = 'llm_'+'a'*32
    second = 'llm_'+'b'*32

    def setUp(self):
        self.connections = [
            {'id': self.first, 'display_name': 'Primary', 'unavailable': None},
            {'id': self.second, 'display_name': 'Routing Model', 'unavailable': None},
        ]
        self.policy = {
            'schema_version': 2, 'id': 'policy-1', 'name': 'Policy',
            'default_llm': self.first,
            'roles': {'reasoning': self.second, 'tool_discovery': self.first},
        }
        self.view = {
            'connections': self.connections, 'revision': 7,
            'catalog_revision': {'profiles': 3, 'registry': 4},
        }

    def test_viewer_shows_routing_assignment_and_inheritance_without_secrets(self):
        connections = {
            self.first: {'display_name': 'Primary', 'api_key': 'private-one'},
            self.second: {'display_name': 'Routing Model', 'api_key': 'private-two'},
        }
        inherited = yes_man_ui._policy_view_lines(self.policy, connections, 120)
        self.assertIn('Routing (inherited from Default LLM):', inherited)
        self.assertIn('Primary', inherited)
        self.assertNotIn('private-one', '\n'.join(inherited))
        self.assertNotIn('private-two', '\n'.join(inherited))

        explicit_policy = dict(self.policy, roles=dict(self.policy['roles'], routing=self.second))
        explicit = yes_man_ui._policy_view_lines(explicit_policy, connections, 120)
        self.assertIn('Routing (explicit):', explicit)
        self.assertIn('Routing Model', explicit)

    def _edit_routing(self, connection_choice):
        nav = ScriptedNavigator(connection_choice)
        bound_revision = {'profiles': 5, 'registry': 6}
        initial_revision = {'profiles': 3, 'registry': 4}
        bound = {'id': self.second, 'connections': self.connections, 'revision': bound_revision}
        candidates = {'connections': self.connections, 'revision': initial_revision}
        policy = self.policy
        if connection_choice == 0:
            policy = dict(self.policy, roles=dict(self.policy['roles'], routing=self.second))
        expected_catalog_revision = initial_revision if connection_choice == 0 else bound_revision
        with patch('yes_man_llm_policy_management.binding_candidates', return_value=candidates), \
             patch('yes_man_llm_policy_management.bind_saved_connection', return_value=bound) as bind, \
             patch('yes_man_llm_policy_management.update') as update:
            yes_man_ui._policy_editor(nav, self.view, policy)
        update.assert_called_once()
        _, changes = update.call_args.args
        self.assertEqual(update.call_args.kwargs['expected_revision'], 7)
        self.assertEqual(update.call_args.kwargs['expected_catalog_revision'], expected_catalog_revision)
        self.assertEqual(changes['roles']['reasoning'], self.second)
        self.assertEqual(changes['roles']['tool_discovery'], self.first)
        return nav, changes, bind

    def test_editor_saves_explicit_routing_and_preserves_existing_assignments(self):
        nav, changes, bind = self._edit_routing(connection_choice=2)
        self.assertEqual(changes['roles']['routing'], self.second)
        self.assertIn('Inherit Default', nav.connection_labels)
        bind.assert_called_once()
        self.assertEqual(bind.call_args.args[0]['id'], self.second)
        self.assertEqual(bind.call_args.kwargs['expected_revision'], {'profiles': 3, 'registry': 4})

    def test_editor_saves_default_inheritance_for_routing(self):
        nav, changes, bind = self._edit_routing(connection_choice=0)
        self.assertNotIn('routing', changes['roles'])
        self.assertEqual(changes['roles']['reasoning'], self.second)
        self.assertEqual(changes['roles']['tool_discovery'], self.first)
        self.assertIn('Inherit Default', nav.connection_labels)
        bind.assert_not_called()


if __name__ == '__main__':
    unittest.main()
