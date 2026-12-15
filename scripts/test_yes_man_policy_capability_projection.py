"""Bounded Policy capability metadata projection; no discovery or execution."""
from copy import deepcopy
import hashlib
import json
import unittest
from unittest.mock import patch

import mcp_servers
import yes_man_mcp_approval as approval
import yes_man_mcp_runtime as runtime
import yes_man_policy_discovery as discovery
import yes_man_policy_tool_registry as registry


class PolicyCapabilityProjectionTests(unittest.TestCase):
    def setUp(self):
        self.server_id = 'private-server-identity'
        self.endpoint = 'https://private.example.invalid/mcp'
        self.token = 'configured-bearer-secret'

    def server_and_document(self, tools, *, enabled=True, permissions=None):
        names=[tool['name'] for tool in tools]
        server={
            'id':self.server_id, 'name':'Private server label',
            'transport':'streamable-http', 'url':self.endpoint,
            'bearer_token':self.token, 'enabled':enabled,
            'tool_permissions':(permissions if permissions is not None else {
                name:{'enabled':True,'approval':'always_ask'} for name in names}),
        }
        return server, {'schema_version':1,'servers':[server]}

    def discovery(self, server, tools):
        fields=('id','transport','url','bearer_token','command','args','env','cwd')
        encoded=json.dumps({key:server[key] for key in fields if key in server},
                           sort_keys=True,separators=(',',':')).encode('utf-8')
        return {server['id']:{'tools':deepcopy(tools),
                              'connection_identity':hashlib.sha256(encoded).hexdigest()}}

    def build(self, tools, *, enabled=True, permissions=None):
        server,document=self.server_and_document(tools,enabled=enabled,permissions=permissions)
        with patch.object(mcp_servers,'load',return_value=document):
            snapshot=registry.build_policy_tool_registry(self.discovery(server,tools))
        return server,document,snapshot

    @staticmethod
    def tool(name='read_record',description='Read one record.',schema=None):
        if schema is None:
            schema={'type':'object','properties':{
                'recordId':{'type':'string'},'limit':{'type':'integer'}},
                'required':['recordId'],'additionalProperties':False}
        return {'name':name,'description':description,'inputSchema':schema}

    def project(self,snapshot,status='complete',document=None):
        if document is None:
            document={'schema_version':1,'servers':[]}
            if snapshot['tools']:
                # Tests using this helper supply a matching active document via
                # project_with_document; a missing server must fail closed.
                raise AssertionError('A matching document is required for nonempty snapshots.')
        with patch.object(mcp_servers,'load',return_value=document):
            return registry.project_policy_capabilities(snapshot,discovery_status=status)

    def test_complete_and_verified_empty_catalogs(self):
        server,document,snapshot=self.build([self.tool()])
        projected=self.project(snapshot,document=document)
        self.assertEqual(projected['status'],'complete')
        self.assertEqual([row['canonical_name'] for row in projected['tools']],
                         [row['canonical_name'] for row in snapshot['tools']])
        empty_server,empty_document,empty_snapshot=self.build([])
        empty=self.project(empty_snapshot,document=empty_document)
        self.assertEqual(empty,{'status':'complete','tools':[],'omitted_tool_count':0})

    def test_live_projection_wrapper_accepts_dailyroll_display_name_overlap(self):
        tool=self.tool('dailyroll_list_profiles','List user profiles.')
        server,document=self.server_and_document([tool])
        server['name']='DailyRoll'
        discovery_cache=self.discovery(server,[tool])
        status={'status':'complete','total':1,'completed':1,'failed':0}
        with patch.object(mcp_servers,'load',return_value=document):
            projected=registry.project_policy_capabilities_for_discovery(discovery_cache,status)
        self.assertEqual(projected['status'],'complete')
        self.assertEqual(len(projected['tools']),1)
        self.assertEqual(projected['tools'][0]['canonical_name'],
                         'mcp_dailyroll_list_profiles__'+
                         projected['tools'][0]['canonical_name'].rsplit('__',1)[-1])

    def test_live_projection_wrapper_rejects_sensitive_canonical_identity(self):
        self.token='credentialsecret'
        tool=self.tool(self.token,'Read a private record.')
        server,document=self.server_and_document([tool])
        discovery_cache=self.discovery(server,[tool])
        status={'status':'complete','total':1,'completed':1,'failed':0}
        with patch.object(mcp_servers,'load',return_value=document):
            projected=registry.project_policy_capabilities_for_discovery(discovery_cache,status)
        self.assertEqual(projected,
                         {'status':'unavailable','tools':[],'omitted_tool_count':0})

    def test_live_projection_wrapper_preserves_incomplete_and_unavailable_status(self):
        tool=self.tool()
        server,document=self.server_and_document([tool])
        discovery_cache=self.discovery(server,[tool])
        incomplete_status={'status':'in_progress','total':1,'completed':0,'failed':0}
        with patch.object(mcp_servers,'load',return_value=document):
            incomplete=registry.project_policy_capabilities_for_discovery(
                discovery_cache,incomplete_status)
            unavailable=registry.project_policy_capabilities_for_discovery(
                {},{'status':'unavailable'})
        self.assertEqual(incomplete['status'],'incomplete')
        self.assertEqual(len(incomplete['tools']),1)
        self.assertEqual(unavailable,
                         {'status':'unavailable','tools':[],'omitted_tool_count':0})

    def test_incomplete_and_unavailable_discovery_never_claim_complete(self):
        _,document,snapshot=self.build([self.tool()])
        incomplete=self.project(snapshot,status='incomplete',document=document)
        self.assertEqual(incomplete['status'],'incomplete')
        self.assertEqual(registry.project_policy_capabilities(None,discovery_status='unavailable'),
                         {'status':'unavailable','tools':[],'omitted_tool_count':0})
        with self.assertRaises(ValueError):
            registry.project_policy_capabilities(None,discovery_status='complete')

    def test_exact_identities_and_parameter_summaries(self):
        _,document,snapshot=self.build([self.tool()])
        projected=self.project(snapshot,document=document)
        item=projected['tools'][0]
        self.assertEqual(item['canonical_name'],snapshot['tools'][0]['canonical_name'])
        self.assertEqual(item['parameters'],[
            {'name':'limit','type':'integer','required':False},
            {'name':'recordId','type':'string','required':True},
        ])
        self.assertTrue(item['parameters_complete'])
        self.assertEqual(item['omitted_parameter_count'],0)

    def test_tool_count_limit_marks_projection_incomplete(self):
        tools=[self.tool('tool_'+str(index)) for index in range(registry.MAX_CAPABILITY_TOOLS+2)]
        _,document,snapshot=self.build(tools)
        projected=self.project(snapshot,document=document)
        self.assertEqual(projected['status'],'incomplete')
        self.assertEqual(len(projected['tools']),registry.MAX_CAPABILITY_TOOLS)
        self.assertEqual(projected['omitted_tool_count'],2)

    def test_parameter_count_and_name_limits_are_explicit(self):
        properties={f'field_{index:02d}':{'type':'string'}
                    for index in range(registry.MAX_CAPABILITY_PARAMETERS_PER_TOOL+2)}
        _,document,snapshot=self.build([self.tool(schema={
            'type':'object','properties':properties,'additionalProperties':False})])
        projected=self.project(snapshot,document=document)
        item=projected['tools'][0]
        self.assertEqual(projected['status'],'incomplete')
        self.assertEqual(len(item['parameters']),registry.MAX_CAPABILITY_PARAMETERS_PER_TOOL)
        self.assertEqual(item['omitted_parameter_count'],2)
        self.assertFalse(item['parameters_complete'])

        long_name='x'*(registry.MAX_CAPABILITY_PARAMETER_NAME_CHARS+1)
        _,document,snapshot=self.build([self.tool(schema={
            'type':'object','properties':{long_name:{'type':'string'}},'additionalProperties':False})])
        item=self.project(snapshot,document=document)['tools'][0]
        self.assertEqual(item['parameters'],[])
        self.assertEqual(item['omitted_parameter_count'],1)
        self.assertFalse(item['parameters_complete'])

    def test_description_and_serialized_byte_limits_are_explicit(self):
        long_description='d'* (registry.MAX_CAPABILITY_DESCRIPTION_CHARS+1)
        _,document,snapshot=self.build([self.tool(description=long_description)])
        projected=self.project(snapshot,document=document)
        self.assertEqual(projected['status'],'incomplete')
        self.assertEqual(len(projected['tools'][0]['description']),registry.MAX_CAPABILITY_DESCRIPTION_CHARS)
        self.assertTrue(projected['tools'][0]['description_truncated'])

        tools=[self.tool('bulk_'+str(index),description='x'*registry.MAX_CAPABILITY_DESCRIPTION_CHARS)
               for index in range(registry.MAX_CAPABILITY_TOOLS)]
        _,document,snapshot=self.build(tools)
        projected=self.project(snapshot,document=document)
        encoded=json.dumps(projected,ensure_ascii=True,separators=(',',':')).encode('utf-8')
        self.assertLessEqual(len(encoded),registry.MAX_CAPABILITY_BYTES)
        self.assertEqual(projected['status'],'incomplete')
        self.assertGreater(projected['omitted_tool_count'],0)

    def test_stale_malformed_and_disabled_tool_metadata_fails_closed(self):
        _,document,snapshot=self.build([self.tool()])
        changed=deepcopy(document)
        changed['servers'][0]['enabled']=False
        with patch.object(mcp_servers,'load',return_value=changed), self.assertRaises(ValueError):
            registry.project_policy_capabilities(snapshot)
        changed=deepcopy(document)
        changed['servers'][0]['tool_permissions']['read_record']['enabled']=False
        with patch.object(mcp_servers,'load',return_value=changed), self.assertRaises(ValueError):
            registry.project_policy_capabilities(snapshot)

        malformed=deepcopy(snapshot)
        malformed['tools'][0]['description']=None
        with patch.object(mcp_servers,'load',return_value=document), self.assertRaises(ValueError):
            registry.project_policy_capabilities(malformed)

        invalid_schema=self.tool(schema={'type':'object','properties':{'recordId':{'type':'bogus'}},
                                         'additionalProperties':False})
        _,document,invalid_snapshot=self.build([invalid_schema])
        with patch.object(mcp_servers,'load',return_value=document), self.assertRaises(ValueError):
            registry.project_policy_capabilities(invalid_snapshot)

        _,document,disabled_snapshot=self.build([self.tool()],permissions={
            'read_record':{'enabled':False,'approval':'always_ask'}})
        self.assertEqual(self.project(disabled_snapshot,document=document)['tools'],[])

    def test_sensitive_values_in_descriptions_and_internal_metadata_are_excluded(self):
        description='Use '+self.token+' at '+self.endpoint+'; server '+self.server_id
        _,document,snapshot=self.build([self.tool(description=description)])
        projected=self.project(snapshot,document=document)
        serialized=json.dumps(projected,ensure_ascii=True)
        for secret in (self.token,self.endpoint,self.server_id,snapshot['configuration_token']):
            self.assertNotIn(secret,serialized)
        for internal in ('tool_mapping','configuration_token','server_id','connection_identity',
                         'bearer_token','execution_handle'):
            self.assertNotIn(internal,serialized)

    def test_output_is_independent_and_projection_performs_no_external_work(self):
        _,document,snapshot=self.build([self.tool()])
        original=deepcopy(snapshot)
        with patch.object(mcp_servers,'load',return_value=document), \
             patch.object(registry,'build_policy_tool_registry',side_effect=AssertionError('new discovery')), \
             patch.object(discovery,'discover_policy_tools',side_effect=AssertionError('model discovery')), \
             patch.object(runtime,'coordinate_tool_invocation',side_effect=AssertionError('dispatch')), \
             patch.object(runtime,'invoke_authorized_tool',side_effect=AssertionError('dispatch')), \
             patch.object(approval,'request_invocation_approval',side_effect=AssertionError('approval')):
            first=registry.project_policy_capabilities(snapshot)
            second=registry.project_policy_capabilities(snapshot)
        first['tools'][0]['parameters'][0]['name']='caller mutation'
        self.assertEqual(snapshot,original)
        self.assertEqual(second['tools'][0]['parameters'][0]['name'],'limit')


if __name__=='__main__': unittest.main()
