"""Pure policy schema/resolution; catalogs and policies are entirely in memory."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import yes_man_llm_policy as policies


class LlmPolicyTests(unittest.TestCase):
    def policy(self, **changes):
        return dict({'schema_version': 1, 'id': 'policy-1', 'name': 'Personal policy',
                     'default_llm': 'Qwen', 'roles': {}}, **changes)

    def test_explicit_assignment_and_default_inheritance_for_every_role(self):
        self.assertEqual(policies.ROLES, ('reasoning', 'personality', 'tool_discovery', 'tool_execution', 'routing'))
        for role in policies.ROLES:
            with self.subTest(role=role):
                version = 2 if role == 'routing' else 1
                policy = policies.validate_policy(self.policy(schema_version=version, roles={role: 'Sol'}), ['Qwen', 'Sol'])
                self.assertEqual(policy['schema_version'], 2)
                for requested in policies.ROLES:
                    self.assertEqual(policies.resolve_role(policy, requested), 'Sol' if requested == role else 'Qwen')

    def test_v1_routing_is_rejected_and_v2_routing_is_optional(self):
        with self.assertRaisesRegex(ValueError, 'Unsupported LLM policy role'):
            policies.validate_policy(self.policy(roles={'routing': 'Sol'}), ['Qwen', 'Sol'])
        explicit = policies.validate_policy(
            self.policy(schema_version=2, roles={'routing': 'Sol'}), ['Qwen', 'Sol'])
        inherited = policies.validate_policy(self.policy(schema_version=2), ['Qwen', 'Sol'])
        self.assertEqual(explicit['schema_version'], 2)
        self.assertEqual(policies.resolve_role(explicit, 'routing'), 'Sol')
        self.assertEqual(policies.resolve_role(inherited, 'routing'), 'Qwen')

    def test_v1_normalizes_to_v2_without_mutating_input(self):
        legacy = self.policy(roles={'reasoning': 'Sol'})
        before = deepcopy(legacy)
        normalized = policies.validate_policy(legacy, ['Qwen', 'Sol'])
        self.assertEqual(normalized['schema_version'], 2)
        self.assertEqual(normalized['roles'], {'reasoning': 'Sol'})
        self.assertEqual(legacy, before)

    def test_default_is_required_and_not_a_duplicate_role(self):
        policy = self.policy()
        del policy['default_llm']
        policy['roles'] = {role: 'Qwen' for role in policies.ROLES}
        with self.assertRaises(ValueError): policies.validate_policy(policy, ['Qwen'])
        with self.assertRaises(ValueError):
            policies.validate_policy(self.policy(roles={'default': 'Qwen'}), ['Qwen'])

    def test_missing_roles_normalizes_without_mutation(self):
        policy = self.policy()
        del policy['roles']
        before = deepcopy(policy)
        normalized = policies.validate_policy(policy, ['Qwen'])
        self.assertEqual(normalized['roles'], {})
        self.assertEqual(policy, before)

    def test_unknown_and_future_roles_are_rejected(self):
        for role in ('', 'Reasoning', 'reasoning ', 'summarization', 'memory_extraction', 'vision',
                     'code_generation', 'default', None, True, 1):
            with self.subTest(role=role):
                with self.assertRaises(ValueError): policies.resolve_role(self.policy(), role)
                with self.assertRaises(ValueError):
                    policies.validate_policy(self.policy(roles={role: 'Qwen'}), ['Qwen'])
        for role in ([], {}):
            with self.assertRaises(ValueError): policies.resolve_role(self.policy(), role)

    def test_unknown_references_do_not_fall_back(self):
        for policy in (self.policy(default_llm='Unknown'), self.policy(roles={'reasoning': 'Unknown'}),
                       self.policy(default_llm='qwen'), self.policy(default_llm='Qwen', roles={'reasoning': 'Sol'})):
            with self.assertRaisesRegex(ValueError, 'unavailable saved configuration'):
                policies.validate_policy(policy, ['Qwen'])
        with self.assertRaises(ValueError): policies.validate_policy(self.policy(), [])

    def test_explicit_invalid_reference_cannot_inherit_default(self):
        for value in (None, '', ' ', 1, True, [], {}, ' Qwen', 'Qwen ', 'Qwen\n', 'x'*65):
            with self.subTest(value=value):
                for policy in (self.policy(default_llm=value), self.policy(roles={'reasoning': value})):
                    with self.assertRaises(ValueError): policies.validate_policy(policy, ['Qwen'])
                    with self.assertRaises(ValueError): policies.resolve_role(policy, 'reasoning')

    def test_ids_are_stable_exact_and_not_derived_from_names(self):
        for identity in ('policy-1', 'a', 'A_B-19', '1'*64):
            normalized = policies.validate_policy(self.policy(id=identity), ['Qwen'])
            self.assertEqual(normalized['id'], identity)
            normalized['name'] = 'Renamed display name'
            self.assertEqual(policies.validate_policy(normalized, ['Qwen'])['id'], identity)
        for identity in ('', ' policy', 'policy ', 'policy/id', 'policy.id', 'é', '-policy', '_policy',
                         'x'*65, None, True, 1, [], {}):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                policies.validate_policy(self.policy(id=identity), ['Qwen'])

    def test_duplicate_ids_rejected_without_mutation_and_order_preserved(self):
        source = [self.policy(), self.policy(id='policy-2', name='Personal policy')]
        before = deepcopy(source)
        normalized = policies.validate_policies(source, ['Qwen'])
        expected = [dict(row, schema_version=2) for row in source]
        self.assertEqual(normalized, expected)
        self.assertTrue(all(row['schema_version'] == 2 for row in normalized))
        self.assertEqual(source, before)
        normalized[0]['roles']['reasoning'] = 'Sol'
        self.assertEqual(source, before)
        duplicate = [self.policy(), self.policy(name='Different name')]
        original = deepcopy(duplicate)
        with self.assertRaisesRegex(ValueError, 'Duplicate LLM policy IDs'):
            policies.validate_policies(duplicate, ['Qwen'])
        self.assertEqual(duplicate, original)
        self.assertEqual(policies.validate_policies([], []), [])

    def test_schema_version_exact_integer(self):
        for version in (None, True, False, '1', '2', 1.0, 0, 3, [], {}):
            with self.subTest(version=version), self.assertRaises(ValueError):
                policies.validate_policy(self.policy(schema_version=version), ['Qwen'])

    def test_missing_required_fields_and_wrong_types(self):
        for key in ('schema_version', 'id', 'name', 'default_llm'):
            policy = self.policy()
            del policy[key]
            with self.assertRaises(ValueError): policies.validate_policy(policy, ['Qwen'])
        for source in (None, False, 1, 'policy', [], ()):
            with self.assertRaises(ValueError): policies.validate_policy(source, ['Qwen'])
            if type(source) is not list:
                with self.assertRaises(ValueError): policies.validate_policies(source, ['Qwen'])
        for roles in (None, False, 1, [], (), 'reasoning'):
            with self.assertRaises(ValueError): policies.validate_policy(self.policy(roles=roles), ['Qwen'])
        for name in ('', ' ', ' Name', 'Name ', 'bad\nname', 'x'*129, None, False, [], {}):
            with self.assertRaises(ValueError): policies.validate_policy(self.policy(name=name), ['Qwen'])

    def test_exact_profile_names_support_existing_printable_unicode(self):
        reference = 'FortiLab Qwen — 本地'
        policy = policies.validate_policy(self.policy(default_llm=reference, name='Personal — 本地'), [reference])
        self.assertEqual(policies.resolve_role(policy, 'reasoning'), reference)

    def test_identifier_catalog_is_only_identifiers_not_profile_objects(self):
        for catalog in (['Qwen'], ('Qwen',), {'Qwen'}, frozenset(('Qwen',))):
            self.assertEqual(policies.validate_policy(self.policy(), catalog)['default_llm'], 'Qwen')
        for catalog in (None, 'Qwen', {'Qwen': {'api_key': 'private'}}, ['Qwen', 'Qwen'],
                        [1], [None], [{}], [''], iter(['Qwen'])):
            with self.assertRaises(ValueError): policies.validate_policy(self.policy(), catalog)

    def test_legacy_single_model_is_an_implicit_view_without_migration(self):
        catalog = ['Qwen', 'Sol']
        before = list(catalog)
        implicit = policies.implicit_policy('Qwen', catalog)
        self.assertEqual(implicit, self.policy(schema_version=2, id='legacy-single-model', name='Legacy single model'))
        for role in policies.ROLES: self.assertEqual(policies.resolve_role(implicit, role), 'Qwen')
        self.assertEqual(catalog, before)
        with self.assertRaises(ValueError): policies.implicit_policy('Unsaved', catalog)
        with self.assertRaises(ValueError): policies.implicit_policy({'api_key': 'private'}, catalog)
        self.assertEqual(policies.implicit_policy('Sol', catalog)['default_llm'], 'Sol')
        self.assertEqual(implicit['default_llm'], 'Qwen')

    def test_independent_outputs_and_unchanged_input_structures(self):
        source = self.policy(roles={'reasoning': 'Sol'})
        catalog = ['Qwen', 'Sol']
        before = deepcopy((source, catalog))
        first = policies.validate_policy(source, catalog)
        second = policies.validate_policy(source, catalog)
        self.assertEqual(policies.resolve_role(source, 'reasoning'), 'Sol')
        self.assertEqual((source, catalog), before)
        first['roles']['reasoning'] = 'Qwen'
        first['name'] = 'Changed'
        self.assertEqual(second, dict(source, schema_version=2))
        self.assertEqual((source, catalog), before)

    def test_unknown_fields_and_secrets_are_rejected_with_sanitized_errors(self):
        secret = 'Bearer highly-sensitive-test-token'
        for field in ('url', 'api_key', 'bearer_token', 'credentials', 'profiles', 'model',
                      'permissions', 'execution_mode', 'unknown'):
            with self.assertRaises(ValueError) as caught:
                policies.validate_policy(self.policy(**{field: secret}), ['Qwen'])
            self.assertNotIn(secret, str(caught.exception))
        for policy in (self.policy(id=secret), self.policy(default_llm=secret),
                       self.policy(roles={secret: secret}), self.policy(schema_version=secret)):
            with self.assertRaises(ValueError) as caught: policies.validate_policy(policy, ['Qwen'])
            self.assertNotIn(secret, str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)
        valid = policies.validate_policy(self.policy(), ['Qwen'])
        self.assertEqual(set(valid), {'schema_version', 'id', 'name', 'default_llm', 'roles'})

    def test_operations_need_no_io_or_application_integration(self):
        with patch('builtins.open', side_effect=AssertionError('Unexpected file access')):
            policy = policies.validate_policy(self.policy(), ['Qwen'])
            self.assertEqual(policies.resolve_role(policy, 'reasoning'), 'Qwen')
            self.assertEqual(policies.validate_policies([policy], ['Qwen']), [dict(policy, schema_version=2)])
            self.assertEqual(policies.implicit_policy('Qwen', ['Qwen'])['default_llm'], 'Qwen')


if __name__ == '__main__': unittest.main()
