"""Pure execution-mode schema/defaults; production request paths stay separate."""
from copy import deepcopy
import unittest

import yes_man_execution_mode as modes


class ExecutionModeTests(unittest.TestCase):
    def test_only_two_exact_values_are_supported(self):
        self.assertEqual(modes.EXECUTION_MODES,('standard','policy'))
        self.assertEqual(modes.DEFAULT_MODE,'standard')
        for value in modes.EXECUTION_MODES:
            self.assertEqual(modes.validate_mode(value),value)
            self.assertEqual(modes.resolve_mode({'execution_mode':value}),value)
            self.assertEqual(modes.validate_config({'execution_mode':value}),{'execution_mode':value})

    def test_legacy_settings_default_without_model_or_credentials_inference(self):
        for config in ({},{'model':'policy','protocol':'Ollama','api_key':'private-value'},
                       {'profiles':{'policy':{'model':'standard'}},'active_profile':'policy'},
                       {'search_enabled':False,'skills':['policy']}):
            original=deepcopy(config)
            self.assertEqual(modes.resolve_mode(config),'standard')
            self.assertEqual(config,original)
        self.assertEqual(modes.validate_config({}),{'execution_mode':'standard'})

    def test_invalid_explicit_values_never_fall_back_or_get_coerced(self):
        for value in (None,True,False,0,1,1.0,'','Standard','Policy','STANDARD','POLICY',
                      ' standard','standard ','policy\n','policy\x00','experimental','auto',
                      [],{},['standard'],b'standard'):
            with self.subTest(type=type(value).__name__,value=repr(value)):
                for function,arg in ((modes.validate_mode,value),
                                     (modes.resolve_mode,{'execution_mode':value}),
                                     (modes.validate_config,{'execution_mode':value})):
                    with self.assertRaises(ValueError): function(arg)

    def test_malformed_documents_are_not_missing_configuration(self):
        for document in (None,False,True,0,'standard','policy',[],['standard']):
            for function in (modes.resolve_mode,modes.validate_config):
                with self.assertRaises(ValueError): function(document)

    def test_isolated_schema_rejects_credentials_profiles_permissions_and_unknown_fields(self):
        for field in ('api_key','model','protocol','api_protocol','profiles','tool_permissions',
                      'skills','mode','unknown'):
            config={'execution_mode':'standard',field:'private-value'}
            before=deepcopy(config)
            with self.assertRaises(ValueError): modes.validate_config(config)
            self.assertEqual(config,before)
            self.assertEqual(modes.resolve_mode(config),'standard')

    def test_normalization_returns_independent_documents_and_request_values(self):
        source={'execution_mode':'standard'}
        first=modes.validate_config(source); second=modes.validate_config(source)
        bound=modes.resolve_mode(source)
        self.assertIsNot(first,source); self.assertIsNot(first,second)
        source['execution_mode']='policy'
        self.assertEqual(bound,'standard')
        self.assertEqual(first,{'execution_mode':'standard'})
        first['execution_mode']='policy'
        self.assertEqual(second,{'execution_mode':'standard'})
        self.assertEqual(modes.resolve_mode(source),'policy')

    def test_invalid_value_errors_do_not_echo_secrets(self):
        secret='Bearer highly-sensitive-value'
        for function,arg in ((modes.validate_mode,secret),
                             (modes.resolve_mode,{'execution_mode':secret,'api_key':secret}),
                             (modes.validate_config,{'execution_mode':'standard','api_key':secret})):
            with self.assertRaises(ValueError) as caught: function(arg)
            self.assertNotIn(secret,str(caught.exception))
            self.assertNotIn('highly-sensitive',str(caught.exception))

    def test_existing_default_connection_config_resolves_to_standard_without_mutation(self):
        import yes_man
        legacy=deepcopy(yes_man.DEFAULT); before=deepcopy(legacy)
        self.assertNotIn('execution_mode',legacy)
        self.assertEqual(modes.resolve_mode(legacy),'standard')
        self.assertEqual(legacy,before)


if __name__=='__main__': unittest.main()
