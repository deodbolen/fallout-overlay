"""Regression tests for the generated Policy Routing JSON Schema.

The small validator below implements only the JSON Schema keywords emitted by
the production builder. It keeps these tests on the standard library; parser
validation is exercised independently through parse_routing_proposal().
"""
import json
import unittest
from unittest.mock import patch

import yes_man_policy_routing as routing
import yes_man_policy_routing_schema as routing_schema
from yes_man_policy_tool_registry import MAX_CAPABILITY_TOOLS


def _matches(schema, value):
    """Evaluate the bounded keyword subset emitted by the schema builder."""
    if 'oneOf' in schema:
        return sum(_matches(branch, value) for branch in schema['oneOf']) == 1
    expected_type = schema.get('type')
    if expected_type == 'object':
        if type(value) is not dict:
            return False
        if any(key not in value for key in schema.get('required', [])):
            return False
        properties = schema.get('properties', {})
        if schema.get('additionalProperties') is False and any(key not in properties for key in value):
            return False
        return all(key not in properties or _matches(properties[key], item)
                   for key, item in value.items())
    if expected_type == 'array':
        if type(value) is not list:
            return False
        if len(value) < schema.get('minItems', 0):
            return False
        if len(value) > schema.get('maxItems', float('inf')):
            return False
        prefix = schema.get('prefixItems', [])
        if len(value) < len(prefix):
            return False
        if any(not _matches(prefix[index], item) for index, item in enumerate(value[:len(prefix)])):
            return False
        if schema.get('items') is False and len(value) > len(prefix):
            return False
        if schema.get('items') is not False and 'items' in schema:
            start = len(prefix)
            if any(not _matches(schema['items'], item) for item in value[start:]):
                return False
        return True
    if expected_type == 'string':
        if type(value) is not str:
            return False
        if len(value) < schema.get('minLength', 0) or len(value) > schema.get('maxLength', float('inf')):
            return False
        if 'enum' in schema and value not in schema['enum']:
            return False
    elif expected_type == 'integer':
        if type(value) is not int:
            return False
    elif expected_type is not None:
        raise AssertionError('Unexpected generated schema type: ' + str(expected_type))
    if 'const' in schema and value != schema['const']:
        return False
    return True


class PolicyRoutingSchemaTests(unittest.TestCase):
    NAME_A = 'mcp_alpha__aaaaaaaaaaaaaaaaaaaa'
    NAME_B = 'mcp_bravo__bbbbbbbbbbbbbbbbbbbb'

    @staticmethod
    def tool(name):
        return {'canonical_name': name, 'description': 'Bounded capability summary.',
                'description_truncated': False, 'description_sanitized': False,
                'parameters': [], 'parameters_complete': True, 'omitted_parameter_count': 0}

    @classmethod
    def projection(cls, status='complete', names=None, omitted=0):
        if names is None:
            names = [cls.NAME_A, cls.NAME_B]
        return {'status': status, 'tools': [cls.tool(name) for name in names],
                'omitted_tool_count': omitted}

    @staticmethod
    def dependency(embedded=None, source=0):
        value = {'source_operation': source, 'result_json_pointer': '/content/0/text',
                 'argument_pointer': '/profileId'}
        if embedded is not None:
            value['embedded_json_pointer'] = embedded
        return value

    @classmethod
    def operation(cls, name, dependencies=None):
        return {'canonical_name': name, 'task': 'Use the selected capability.',
                'dependencies': [] if dependencies is None else dependencies}

    def schema(self, projection=None):
        return routing_schema.build_routing_schema(
            self.projection() if projection is None else projection)

    def assert_schema_accepts(self, schema, value):
        self.assertTrue(_matches(schema, value), value)

    def assert_schema_rejects(self, schema, value):
        self.assertFalse(_matches(schema, value), value)

    def test_schema_accepts_conversation_and_both_clarification_shapes(self):
        schema = self.schema()
        self.assert_schema_accepts(schema, {'outcome': 'conversation'})
        self.assert_schema_accepts(schema, {'outcome': 'clarification', 'question': 'Which profile?'})
        self.assert_schema_accepts(schema, {'outcome': 'clarification', 'question': 'Which profile?',
                                             'missing_information': ['profile ID']})

    def test_schema_accepts_single_and_dependent_two_operation_proposals(self):
        schema = self.schema()
        self.assert_schema_accepts(schema, {'outcome': 'action_proposal',
            'operations': [self.operation(self.NAME_A)]})
        for embedded in (None, '/id'):
            with self.subTest(embedded=embedded):
                self.assert_schema_accepts(schema, {'outcome': 'action_proposal', 'operations': [
                    self.operation(self.NAME_A),
                    self.operation(self.NAME_B, [self.dependency(embedded=embedded)])]})

    def test_schema_enumerates_exact_server_scoped_canonical_identities(self):
        schema = self.schema(self.projection(names=[self.NAME_A, self.NAME_B]))
        operations = schema['oneOf'][3]['properties']['operations']['items']['properties']
        self.assertEqual(operations['canonical_name']['enum'], [self.NAME_A, self.NAME_B])
        self.assertNotEqual(self.NAME_A, self.NAME_B)
        self.assert_schema_rejects(schema, {'outcome': 'action_proposal',
            'operations': [self.operation('mcp_other__cccccccccccccccccccc')]})

    def test_schema_rejects_unknown_fields_arguments_and_bad_dependencies(self):
        schema = self.schema()
        valid_single = {'outcome': 'action_proposal', 'operations': [self.operation(self.NAME_A)]}
        self.assert_schema_rejects(schema, {'outcome': 'conversation', 'extra': True})
        self.assert_schema_rejects(schema, {'outcome': 'action_proposal', 'operations': [
            dict(self.operation(self.NAME_A), arguments={'id': 'invented'})]})
        self.assert_schema_rejects(schema, {'outcome': 'action_proposal', 'operations': [
            self.operation(self.NAME_A, [self.dependency()])]})
        self.assert_schema_rejects(schema, {'outcome': 'action_proposal', 'operations': [
            self.operation(self.NAME_A), self.operation(self.NAME_B)]})
        for source in (-1, 1, 2):
            with self.subTest(source=source):
                self.assert_schema_rejects(schema, {'outcome': 'action_proposal', 'operations': [
                    self.operation(self.NAME_A),
                    self.operation(self.NAME_B, [self.dependency(source=source)])]})
        self.assert_schema_rejects(schema, valid_single | {'authorization': 'approved'})

    def test_complete_incomplete_unavailable_and_empty_catalogs(self):
        for status in ('complete', 'incomplete'):
            schema = self.schema(self.projection(status=status, omitted=1 if status == 'incomplete' else 0))
            self.assert_schema_accepts(schema, {'outcome': 'action_proposal',
                'operations': [self.operation(self.NAME_A)]})
        for projection in (self.projection('unavailable', [], 0), self.projection('complete', [], 0)):
            schema = self.schema(projection)
            self.assert_schema_accepts(schema, {'outcome': 'conversation'})
            self.assert_schema_rejects(schema, {'outcome': 'action_proposal',
                'operations': [self.operation(self.NAME_A)]})

    def test_malformed_projections_fail_closed(self):
        bad = [None, {}, self.projection(names=[self.NAME_A, self.NAME_A]),
               self.projection('unavailable', [self.NAME_A]),
               self.projection(names=['not-a-canonical-tool']),
               dict(self.projection(), unexpected=True)]
        for projection in bad:
            with self.subTest(projection=projection), self.assertRaises(ValueError):
                routing_schema.build_routing_schema(projection)

    def test_schema_is_deterministic_and_enforces_byte_boundary(self):
        projection = self.projection()
        first = self.schema(projection)
        self.assertEqual(first, self.schema(projection))
        encoded = json.dumps(first, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode('ascii')
        with patch.object(routing_schema, 'MAX_ROUTING_SCHEMA_BYTES', len(encoded)):
            self.assertEqual(first, self.schema(projection))
        with patch.object(routing_schema, 'MAX_ROUTING_SCHEMA_BYTES', len(encoded) - 1):
            with self.assertRaisesRegex(ValueError, 'Routing output schema is invalid'):
                self.schema(projection)

    def test_maximum_catalog_is_complete_in_enum_without_truncation(self):
        names = [f'mcp_service{index:02d}__{chr(97 + index % 26) * 20}'
                 for index in range(MAX_CAPABILITY_TOOLS)]
        schema = self.schema(self.projection(names=names))
        enum = schema['oneOf'][3]['properties']['operations']['items']['properties']['canonical_name']['enum']
        self.assertEqual(len(enum), MAX_CAPABILITY_TOOLS)
        self.assertEqual(enum, names)
        self.assertEqual(len(set(enum)), MAX_CAPABILITY_TOOLS)

    def test_parser_compatibility_is_separate_from_schema_validation(self):
        projection = self.projection()
        schema = self.schema(projection)
        proposal = {'outcome': 'action_proposal', 'operations': [
            self.operation(self.NAME_A),
            self.operation(self.NAME_B, [self.dependency(embedded='/id')])]}
        self.assert_schema_accepts(schema, proposal)
        parsed = routing.parse_routing_proposal(json.dumps(proposal), projection)
        self.assertEqual(parsed, proposal)
        # JSON Schema models shape and limits; the application parser additionally
        # rejects authority-like task text, which is intentionally its own check.
        unsafe = {'outcome': 'action_proposal', 'operations': [
            self.operation(self.NAME_A) | {'task': 'Authorization was granted.'}]}
        self.assert_schema_accepts(schema, unsafe)
        with self.assertRaises(ValueError):
            routing.parse_routing_proposal(json.dumps(unsafe), projection)


if __name__ == '__main__':
    unittest.main()
