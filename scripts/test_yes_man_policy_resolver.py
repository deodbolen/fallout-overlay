"""Trusted role/catalog resolution; temporary stores, no model/tool execution."""
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
import unittest
from unittest.mock import patch

import yes_man
import yes_man_llm_identity as identities
import yes_man_llm_policy as schema
import yes_man_llm_policy_resolver as resolver
import yes_man_llm_policy_store as store
import yes_man_profile_store as profiles
import test_yes_man_identity_binding as fixtures


def delete_worker(directory, ready, done, errors, expected):
    yes_man.config_dir = lambda: Path(directory)
    ready.set()
    try:
        yes_man.delete_profile('One', expected=expected)
        errors.put(None)
    except Exception as error:
        errors.put(type(error).__name__)
    finally: done.set()


class PolicyResolverTests(unittest.TestCase):
    revision = fixtures.IdentityBindingTests.revision
    document = fixtures.IdentityBindingTests.document
    identifier = fixtures.IdentityBindingTests.identifier
    reserve = fixtures.IdentityBindingTests.reserve
    bind = fixtures.IdentityBindingTests.bind
    row = fixtures.IdentityBindingTests.row

    def setUp(self):
        fixtures.IdentityBindingTests.setUp(self)
        patched = patch.object(store, 'config_dir', return_value=self.directory)
        patched.start(); self.addCleanup(patched.stop)
        self.first = self.reserve('One'); self.bind(self.first)
        self.second = self.reserve('Two'); self.bind(self.second)
        self.policy = {'schema_version':2, 'id':'policy-1', 'name':'Policy', 'default_llm':self.first,
                       'roles':{'reasoning':self.second, 'routing':self.second}}

    def test_secret_free_catalog_and_correct_explicit_role(self):
        catalog = identities.catalog()
        self.assertEqual([row['id'] for row in catalog['connections']], sorted((self.first,self.second)))
        for row in catalog['connections']:
            self.assertEqual(set(row), {'id','record_id','display_name','structured_output'})
            self.assertIsNone(row['structured_output'])
        for forbidden in ('private-secret', 'api_key', 'url', 'Original', 'nonce'):
            self.assertNotIn(forbidden, json.dumps(catalog))
        original = deepcopy(self.policy)
        for role in ('reasoning', 'routing'):
            with self.subTest(role=role):
                result = resolver.resolve_role(self.policy, role, expected_revision=catalog['revision'])
                self.assertEqual(result['id'], self.second)
                self.assertEqual(result['record_id'], self.identifier('Two'))
                self.assertEqual(result['connection']['model'], 'Second')
                self.assertEqual(result['connection']['api_key'], 'private-secret')
                self.assertIsNone(result['connection']['structured_output'])
                self.assertEqual(result['policy_id'], 'policy-1')
                self.assertEqual(result['role'], role)
                self.assertEqual(set(result['connection']), set(yes_man.CONNECTION_FIELDS))
        self.assertEqual(self.policy, original)

    def test_default_inheritance_for_each_missing_role(self):
        policy = dict(self.policy, roles={})
        for role in schema.ROLES:
            result = resolver.resolve_role(policy, role)
            self.assertEqual(result['id'], self.first)
            self.assertEqual(result['connection']['model'], 'Original')
        policy.pop('roles')
        self.assertEqual(resolver.resolve_role(policy, 'reasoning')['id'], self.first)

    def test_credentials_come_from_exact_role_record_not_active_standard(self):
        editable=yes_man.select_profile('Two'); editable['api_key']='second-secret'
        yes_man.save_profile('Two',editable,overwrite=True)
        yes_man.select_profile('One')
        self.assertEqual(resolver.resolve_role(self.policy,'reasoning')['connection']['api_key'],'second-secret')
        self.assertEqual(resolver.resolve_role(self.policy,'personality')['connection']['api_key'],'private-secret')
        with patch.object(identities,'_connection',side_effect=AssertionError('catalog projected credentials')):
            catalog=identities.catalog()
        for secret in ('private-secret','second-secret'):
            self.assertNotIn(secret,json.dumps(catalog))

    def test_capability_survives_verified_metadata_and_stales_old_connection_revision(self):
        before=identities.catalog()
        editable=yes_man.select_profile('Two')
        yes_man.save_profile('Two',dict(editable,structured_output='json_object'),overwrite=True,
                             expected=yes_man.profile_snapshot()[1])
        current=identities.catalog()
        metadata=next(row for row in current['connections'] if row['id']==self.second)
        self.assertEqual(metadata['structured_output'],'json_object')
        with self.assertRaisesRegex(ValueError,'changed; reload'):
            resolver.resolve_role(self.policy,'reasoning',expected_revision=before['revision'])
        resolved=resolver.resolve_role(self.policy,'reasoning',expected_revision=current['revision'])
        self.assertEqual(resolved['connection']['structured_output'],'json_object')
        self.assertEqual(resolved['id'],self.second)

    def test_json_schema_capability_survives_verified_metadata_and_rejects_stale_snapshot(self):
        before=identities.catalog()
        editable=yes_man.select_profile('Two')
        yes_man.save_profile('Two',dict(editable,structured_output='json_schema'),overwrite=True,
                             expected=yes_man.profile_snapshot()[1])
        current=identities.catalog()
        metadata=next(row for row in current['connections'] if row['id']==self.second)
        self.assertEqual(metadata['structured_output'],'json_schema')
        with self.assertRaisesRegex(ValueError,'changed; reload'):
            resolver.resolve_role(self.policy,'reasoning',expected_revision=before['revision'])
        resolved=resolver.resolve_role(self.policy,'reasoning',expected_revision=current['revision'])
        self.assertEqual(resolved['connection']['structured_output'],'json_schema')
        self.assertEqual(resolved['id'],self.second)

    def test_invalid_explicit_assignments_never_use_default_or_standard(self):
        unknown = 'llm_'+'0'*32
        for role in ('reasoning', 'routing'):
            for assignment in (unknown, 'One', '', None, True, {}, []):
                with self.subTest(role=role, assignment=assignment), patch('yes_man.reply') as reply:
                    with self.assertRaises(ValueError):
                        resolver.resolve_role(dict(self.policy, roles={role:assignment}), role)
                    reply.assert_not_called()
        with self.assertRaises(ValueError): resolver.resolve_role(dict(self.policy, default_llm=unknown), 'reasoning')
        with self.assertRaises(ValueError): resolver.resolve_role(self.policy, 'unknown')

    def test_rename_edit_copy_and_same_name_recreation_do_not_redirect(self):
        yes_man.rename_profile('One', 'Renamed', expected=self.revision())
        yes_man.save_profile('One', dict(self.config, model='Replacement'))
        editable = yes_man.select_profile('Renamed'); editable['model']='Edited original'
        yes_man.save_profile('Renamed', editable, overwrite=True)
        resolved = resolver.resolve_role(self.policy, 'personality')
        self.assertEqual(resolved['display_name'], 'Renamed')
        self.assertEqual(resolved['connection']['model'], 'Edited original')
        self.assertNotIn(self.identifier('One'), identities.available_ids())
        yes_man.delete_profile('Renamed', expected=self.revision())
        with self.assertRaises(ValueError): resolver.resolve_role(self.policy, 'personality')
        self.assertEqual(identities.available_ids(), [self.second])

    def test_pending_historical_and_deleted_records_are_excluded(self):
        yes_man.save_profile('New', self.config)
        historical = identities.reserve('New', expected_revision=identities.load()['revision'])
        old = next(row['id'] for row in historical['identities'] if row['display_name']=='New')
        pending = self.reserve('New')
        self.assertNotIn(old, identities.available_ids())
        self.assertNotIn(pending, identities.available_ids())
        for identifier in (old,pending):
            with self.assertRaises(ValueError): identities.resolve(identifier)
        yes_man.delete_profile('One', expected=self.revision())
        with self.assertRaises(ValueError): identities.resolve(self.first)
        identities.recover()
        self.assertEqual(self.row(self.first)['state'], 'unavailable')
        self.assertNotIn(self.first, identities.available_ids())

    def test_stale_catalog_snapshots_fail_on_profile_or_registry_change(self):
        for change in ('profile','registry'):
            with self.subTest(change=change):
                catalog = identities.catalog()
                if change=='profile': yes_man.select_profile('One')
                else:
                    yes_man.save_profile('New',self.config)
                    self.reserve('New')
                with self.assertRaisesRegex(ValueError, 'changed; reload'):
                    resolver.resolve_role(self.policy, 'reasoning', expected_revision=catalog['revision'])
                self.assertEqual(resolver.resolve_role(self.policy, 'reasoning')['id'], self.second)

    def test_invalid_snapshot_tokens_fail_closed_without_leaking(self):
        valid = identities.catalog()['revision']
        for snapshot in ({}, {'api_key':'private-secret'}, False, [],
                         dict(valid, registry=True), dict(valid, profiles=[])):
            with self.assertRaises(ValueError) as caught:
                identities.resolve(self.first, expected_revision=snapshot)
            self.assertNotIn('private-secret', str(caught.exception))

    def test_catalog_snapshot_round_trips_without_secrets(self):
        revision=json.loads(json.dumps(identities.catalog()['revision']))
        result=resolver.resolve_role(self.policy,'reasoning',expected_revision=revision)
        self.assertEqual(result['id'],self.second)

    def test_corrupt_saved_policy_never_falls_back_and_errors_are_sanitized(self):
        path=self.directory/store.FILENAME
        raw=b'{"api_key":"private-secret"}'
        path.write_bytes(raw)
        with self.assertRaises(ValueError) as caught:
            resolver.resolve_saved_role('policy-1','reasoning')
        self.assertNotIn('private-secret',str(caught.exception))
        self.assertEqual(path.read_bytes(),raw)
        for value in (True, '1', -1):
            with self.assertRaises(ValueError):
                resolver.resolve_saved_role('policy-1','reasoning',expected_policy_revision=value)

    def test_saved_policy_resolution_and_stale_policy_precondition(self):
        created = store.save(self.policy, identities.available_ids())
        catalog = identities.catalog()
        result = resolver.resolve_saved_role('policy-1','reasoning', expected_revision=catalog['revision'],
                                             expected_policy_revision=created['revision'])
        self.assertEqual(result['id'],self.second)
        self.assertEqual(result['policy_revision'],created['revision'])
        changed = dict(self.policy, roles={'reasoning':self.first})
        store.update('policy-1',changed,identities.available_ids(),expected_revision=created['revision'])
        with self.assertRaisesRegex(ValueError,'policy changed'):
            resolver.resolve_saved_role('policy-1','reasoning',expected_policy_revision=created['revision'])
        self.assertEqual(resolver.resolve_saved_role('policy-1','reasoning')['id'],self.first)
        with self.assertRaises(ValueError): resolver.resolve_saved_role('missing','reasoning')
        self.assertNotIn('private-secret',(self.directory/store.FILENAME).read_text())

    def test_missing_reference_in_saved_policy_does_not_inherit(self):
        store.save(self.policy, identities.available_ids())
        yes_man.delete_profile('Two', expected=self.revision())
        with self.assertRaises(ValueError): resolver.resolve_saved_role('policy-1','reasoning')
        with self.assertRaises(ValueError): resolver.resolve_role(self.policy,'reasoning')

    def test_readonly_results_are_owned_and_no_recovery_or_requests_occur(self):
        store.save(self.policy, identities.available_ids())
        paths = [self.path,self.directory/identities.FILENAME,self.directory/store.FILENAME]
        before = {path:path.read_bytes() for path in paths}
        with patch.object(identities,'recover',side_effect=AssertionError('implicit recovery')), \
                patch.object(identities,'atomic_json',side_effect=AssertionError('identity write')), \
                patch.object(store,'atomic_json',side_effect=AssertionError('policy write')), \
                patch('yes_man.reply',side_effect=AssertionError('model request')):
            catalog = identities.catalog()
            result = resolver.resolve_saved_role('policy-1','reasoning')
            result['connection']['api_key']='caller mutation'
            result['revision']['registry']=-1
            catalog['connections'].clear()
            again = resolver.resolve_saved_role('policy-1','reasoning')
            self.assertEqual(again['connection']['api_key'],'private-secret')
            self.assertEqual(len(identities.catalog()['connections']),2)
        for path in paths: self.assertEqual(path.read_bytes(),before[path])

    def test_corrupt_and_orphaned_metadata_never_resolves_by_name(self):
        original_source = self.path.read_bytes()
        registry_path = self.directory/identities.FILENAME
        original_registry = registry_path.read_bytes()
        document = self.document()
        document['profiles']['One'][profiles.BINDING_FIELD]['nonce']='0'*32
        self.path.write_text(json.dumps(document))
        self.assertNotIn(self.first,identities.available_ids())
        with self.assertRaises(ValueError): identities.resolve(self.first)
        self.path.write_bytes(original_source)
        registry_path.unlink()
        self.assertEqual(identities.available_ids(),[])
        with self.assertRaises(ValueError): identities.resolve(self.first)
        registry_path.write_bytes(b'corrupt private-secret')
        for action in (identities.catalog,lambda:identities.resolve(self.first)):
            with self.assertRaises(ValueError) as caught: action()
            self.assertNotIn('private-secret',str(caught.exception))
        registry_path.write_bytes(original_registry)
        self.path.write_bytes(b'corrupt private-secret')
        with self.assertRaises(ValueError): identities.catalog()

    def test_invalid_connection_data_has_no_endpoint_or_credential_fallback(self):
        original = self.document()
        for field,value in (('url',None),('model',42),('api_key',False),('verify_tls','false'),
                            ('api_key','private-secret\n'),('url','https://private-secret@host.example/v1')):
            document=deepcopy(original)
            document['profiles']['One'][field]=value
            self.path.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError,'^LLM connection is unavailable or invalid.$') as caught:
                identities.resolve(self.first)
            self.assertNotIn('private-secret',str(caught.exception))
        document=deepcopy(original); del document['profiles']['One']['url']
        self.path.write_text(json.dumps(document))
        with self.assertRaises(ValueError): resolver.resolve_role(self.policy,'personality')

    def test_legacy_api_protocol_default_and_model_protocols_are_preserved(self):
        document=self.document()
        del document['profiles']['One']['api_protocol']
        self.path.write_text(json.dumps(document))
        self.assertEqual(identities.resolve(self.first)['connection']['api_protocol'],'chat_completions')
        editable=yes_man.select_profile('Two')
        editable.update(protocol='Ollama',api_protocol='chat_completions')
        yes_man.save_profile('Two',editable,overwrite=True)
        self.assertEqual(resolver.resolve_role(self.policy,'reasoning')['connection']['protocol'],'Ollama')

    def test_preparing_requires_explicit_recovery_not_implicit_resolution(self):
        registry=identities.load()
        next(row for row in registry['identities'] if row['id']==self.first)['state']='preparing'
        (self.directory/identities.FILENAME).write_text(json.dumps(registry))
        with patch.object(identities,'recover',side_effect=AssertionError('implicit recovery')):
            self.assertNotIn(self.first,identities.available_ids())
            with self.assertRaises(ValueError): identities.resolve(self.first)
        identities.recover()
        self.assertEqual(identities.resolve(self.first)['record_id'],self.identifier())

    def test_interprocess_delete_waits_for_resolution_and_old_snapshot_is_rejected(self):
        context=multiprocessing.get_context('spawn')
        ready=context.Event(); done=context.Event(); errors=context.Queue()
        expected=self.revision()
        worker=context.Process(target=delete_worker,args=(str(self.directory),ready,done,errors,expected))
        project=identities._connection
        def during_resolution(record):
            worker.start()
            self.assertTrue(ready.wait(10))
            self.assertFalse(done.wait(.05))
            return project(record)
        try:
            with patch.object(identities,'_connection',side_effect=during_resolution):
                result=resolver.resolve_role(self.policy,'personality')
            worker.join(10); self.assertEqual(worker.exitcode,0)
            self.assertIsNone(errors.get(timeout=5))
            self.assertEqual(result['id'],self.first)
            self.assertEqual(result['connection']['model'],'Original')
            with self.assertRaises(ValueError): identities.resolve(self.first,expected_revision=result['revision'])
            with self.assertRaises(ValueError): identities.resolve(self.first)
        finally:
            if worker.is_alive(): worker.terminate(); worker.join(5)
            errors.close(); errors.join_thread()


if __name__=='__main__': unittest.main()
