"""Mocked diagnostic HTTP requests. Never contacts the saved gateway."""
from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

import diagnose_yes_man_tools as diagnostic
import yes_man


class ToolDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.secret='mock-private-key-42'
        self.connection=dict(yes_man.DEFAULT,url='https://10.2.3.182/ai/openai/v1',
            model='fortilab-vllm-fortilab-qwen',api_key=self.secret,api_protocol='responses')
        self.document={'profiles':{diagnostic.DEFAULT_PROFILE:self.connection},'active_profile':'Other'}

    def run_diagnostic(self, data=None, failure=None, status=200):
        opener=MagicMock()
        if failure is not None: opener.open.side_effect=failure
        else:
            response=opener.open.return_value.__enter__.return_value
            response.status=status
            response.read.return_value=json.dumps(data).encode()
        before=deepcopy(self.document)
        with patch('yes_man._profile_document',return_value=self.document), \
             patch('yes_man.build_opener',return_value=opener), \
             patch('yes_man.reply',side_effect=AssertionError('No orchestration allowed')), \
             patch('yes_man_mcp_runtime.invoke_authorized_tool',side_effect=AssertionError('No execution allowed')):
            report=diagnostic.diagnose()
        self.assertEqual(self.document,before)
        self.assertNotIn(self.secret,json.dumps(report))
        return report,opener

    def structured(self, name='get_test_status', arguments='{"target":"qwen"}'):
        return {'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':None,
            'tool_calls':[{'id':'call-1','type':'function','function':{'name':name,'arguments':arguments}}]}}]}

    def test_structured_tool_calls_and_exact_outbound_request(self):
        report,opener=self.run_diagnostic(self.structured())
        self.assertEqual(report,{'http_status':200,'finish_reason':'tool_calls','tool_calls_exists':True,
            'functions':[{'name':'get_test_status','arguments':{'target':'qwen'}}],'literal_tool_call_markup':False})
        opener.open.assert_called_once()
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://10.2.3.182/ai/openai/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'),'Bearer '+self.secret)
        self.assertEqual(opener.open.call_args.kwargs['timeout'],90)
        payload=json.loads(request.data)
        self.assertEqual(payload['model'],'fortilab-vllm-fortilab-qwen')
        self.assertEqual(payload['tool_choice'],'auto')
        self.assertEqual(payload['temperature'],0)
        self.assertEqual(payload['max_tokens'],128)
        self.assertFalse(payload['stream'])
        self.assertEqual(payload['messages'],[{'role':'user','content':'Call get_test_status with target=qwen.'}])
        self.assertEqual(payload['tools'][0]['function']['name'],'get_test_status')
        self.assertEqual(payload['tools'][0]['function']['parameters'],{
            'type':'object','properties':{'target':{'type':'string'}},'required':['target'],'additionalProperties':False})
        self.assertNotIn(self.secret,json.dumps(payload))
        self.assertNotIn('url',report)

    def test_textual_tool_markup_is_detected_without_printing_content(self):
        report,_=self.run_diagnostic({'choices':[{'finish_reason':'stop','message':{
            'content':'<tool_call>{"name":"get_test_status","target":"qwen"}</tool_call>'+self.secret}}]})
        self.assertTrue(report['literal_tool_call_markup'])
        self.assertFalse(report['tool_calls_exists'])
        self.assertEqual(report['functions'],[])
        self.assertEqual(report['finish_reason'],'stop')
        self.assertNotIn('content',report)

    def test_timeouts_connection_http_504_and_authentication_errors_are_sanitized(self):
        for failure in (TimeoutError(self.secret),URLError(TimeoutError(self.secret)),URLError(self.secret),
                        HTTPError('https://secret-host',504,self.secret,{},io.BytesIO(self.secret.encode())),
                        HTTPError('https://secret-host',401,self.secret,{},io.BytesIO(self.secret.encode()))):
            with self.subTest(type=type(failure).__name__):
                report,opener=self.run_diagnostic(failure=failure)
                self.assertIn('error',report)
                opener.open.assert_called_once()
                if isinstance(failure,HTTPError): self.assertEqual(report['http_status'],failure.code)
                else: self.assertIsNone(report['http_status'])
                if isinstance(failure,TimeoutError) or isinstance(getattr(failure,'reason',None),TimeoutError):
                    self.assertIn('timed out',report['error'])
                self.assertNotIn('secret-host',json.dumps(report))

    def test_echoed_secret_in_names_finish_reason_or_arguments_is_redacted(self):
        for arguments in (json.dumps({'target':self.secret,'authorization':'Bearer other-secret',
                                      'nested':[{'api_key':'other-key'}]}),{'target':self.secret}):
            data=self.structured(self.secret+'\x1b[31m',arguments)
            data['choices'][0]['finish_reason']=self.secret
            report,_=self.run_diagnostic(data)
            encoded=json.dumps(report)
            self.assertIn('[redacted]',encoded)
            self.assertNotIn('other-secret',encoded)
            self.assertNotIn('other-key',encoded)
            self.assertNotIn('\\u001b',encoded)

    def test_invalid_json_arguments_and_oversized_responses_fail_safely(self):
        for arguments in ('{"target":1,"target":2}','[]','{"target":NaN}',self.secret):
            report,_=self.run_diagnostic(self.structured(arguments=arguments))
            self.assertIn('error',report)
            self.assertEqual(report['functions'],[])
        opener=MagicMock(); response=opener.open.return_value.__enter__.return_value
        response.status=200; response.read.return_value=b'x'*(4*1024*1024+1)
        with patch('yes_man._profile_document',return_value=self.document),patch('yes_man.build_opener',return_value=opener):
            self.assertIn('size limit',diagnostic.diagnose()['error'])

    def test_profile_loading_is_read_only_and_does_not_switch_active_profile(self):
        with tempfile.TemporaryDirectory() as folder,patch('yes_man.config_dir',return_value=Path(folder)):
            path=Path(folder)/'yes-man.json'; path.write_text(json.dumps(self.document))
            before=path.read_bytes()
            with patch('yes_man.build_opener') as build:
                response=build.return_value.open.return_value.__enter__.return_value
                response.status=200; response.read.return_value=json.dumps(self.structured()).encode()
                self.assertTrue(diagnostic.diagnose()['tool_calls_exists'])
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(list(Path(folder).iterdir()),[path])

    def test_missing_profile_and_cli_output_are_safe(self):
        with patch('yes_man._profile_document',return_value={}),patch('yes_man.build_opener') as build:
            self.assertIn('not found',diagnostic.diagnose()['error'])
            build.assert_not_called()
        output=io.StringIO()
        with patch('sys.argv',['diagnose_yes_man_tools.py']),patch.object(diagnostic,'diagnose',return_value={
            'http_status':504,'error':'Gateway returned HTTP 504 (upstream timeout).'}),contextlib.redirect_stdout(output):
            self.assertEqual(diagnostic.main(),1)
        self.assertEqual(json.loads(output.getvalue())['http_status'],504)


if __name__=='__main__': unittest.main()
