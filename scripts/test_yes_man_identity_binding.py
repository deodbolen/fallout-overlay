"""Verified ID/nonce binding and every durable write boundary, with temp files."""
from copy import deepcopy
import json
import multiprocessing
from types import SimpleNamespace
from pathlib import Path
import unittest
from unittest.mock import patch

import yes_man
import yes_man_llm_identity as identity
import yes_man_profile_store as profiles
import test_yes_man_record_identity as fixtures


class Crash(BaseException): pass


def bind_worker(directory, barrier, results, identifier, registry_revision, profile_revision):
    identity.config_dir = lambda: Path(directory)
    try:
        barrier.wait(10)
        identity.bind(identifier, expected_revision=registry_revision, expected_profile_revision=profile_revision)
        results.put('bound')
    except ValueError:
        results.put('conflict')
    except Exception:
        results.put('unexpected')


class IdentityBindingTests(unittest.TestCase):
    setUp = fixtures.RecordIdentityTests.setUp
    revision = fixtures.RecordIdentityTests.revision
    document = fixtures.RecordIdentityTests.document
    identifier = fixtures.RecordIdentityTests.identifier

    def reserve(self, name='One'):
        document = identity.reserve(name, expected_revision=identity.load()['revision'],
                                    expected_profile_revision=self.revision())
        record_id = self.identifier(name)
        return next(row['id'] for row in document['identities'] if row.get('record_id') == record_id)

    def bind(self, identifier):
        return identity.bind(identifier, expected_revision=identity.load()['revision'],
                             expected_profile_revision=self.revision())

    def row(self, identifier):
        return next(row for row in identity.load()['identities'] if row['id'] == identifier)

    def test_valid_binding_returns_verified_metadata_and_secret_free_catalog(self):
        identifier = self.reserve()
        record_id = self.identifier()
        before_config = {key:self.document()['profiles']['One'][key] for key in yes_man.CONNECTION_FIELDS}
        self.assertEqual(self.row(identifier)['record_id'], record_id)
        with self.assertRaises(ValueError): identity.verify_binding(identifier)
        self.bind(identifier)
        self.assertEqual(identity.verify_binding(identifier),
                         {'id':identifier, 'record_id':record_id, 'display_name':'One',
                          'structured_output':None})
        self.assertEqual(self.row(identifier)['state'], 'bound')
        self.assertEqual({key:self.document()['profiles']['One'][key] for key in yes_man.CONNECTION_FIELDS}, before_config)
        self.assertEqual(identity.available_ids(), [identifier])
        resolved=identity.resolve(identifier)
        self.assertEqual(resolved['record_id'],record_id)
        self.assertEqual(resolved['connection']['api_key'],before_config['api_key'])
        self.assertIsNone(resolved['connection']['structured_output'])
        self.assertIsNone(identity.catalog()['connections'][0]['structured_output'])
        self.assertNotIn('private-secret',json.dumps(identity.catalog()))
        raw = (self.directory/identity.FILENAME).read_text()
        for secret in ('private-secret', 'Original', 'same.example', 'api_key', 'url', 'model'):
            self.assertNotIn(secret, raw)
        for filename in (identity.FILENAME, identity.LOCK_FILENAME, 'yes-man.json', 'yes-man-profiles.lock'):
            self.assertEqual((self.directory/filename).stat().st_mode & 0o777, 0o600)

    def test_historical_name_only_reservation_cannot_be_promoted(self):
        old = identity.reserve('One', expected_revision=0)['identities'][0]['id']
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'lacks verifiable record proof'): self.bind(old)
        self.assertEqual(self.path.read_bytes(), before)
        fresh = self.reserve()
        self.assertNotEqual(old, fresh)
        self.bind(fresh)
        self.assertEqual(self.row(old)['state'], 'pending')
        with self.assertRaises(ValueError): identity.verify_binding(old)

    def test_stale_profile_and_registry_snapshots_do_not_bind(self):
        stale_profile = self.revision()
        yes_man.select_profile('Two')
        with self.assertRaises(ValueError):
            identity.reserve('One', expected_revision=0, expected_profile_revision=stale_profile)
        identifier = self.reserve()
        stale_registry = identity.load()['revision']
        other = self.reserve('Two')
        with self.assertRaises(ValueError):
            identity.bind(identifier, expected_revision=stale_registry, expected_profile_revision=self.revision())
        stale_profile = self.revision()
        yes_man.select_profile('One')
        with self.assertRaises(ValueError):
            identity.bind(other, expected_revision=identity.load()['revision'], expected_profile_revision=stale_profile)
        self.assertEqual(self.row(identifier)['state'], 'pending')
        self.assertEqual(self.row(other)['state'], 'pending')

    def test_rename_name_reuse_and_edits_follow_original_record_only(self):
        identifier = self.reserve()
        original = self.identifier()
        yes_man.rename_profile('One', 'Renamed', expected=self.revision())
        yes_man.save_profile('One', self.config)
        self.bind(identifier)
        self.assertEqual(identity.verify_binding(identifier)['display_name'], 'Renamed')
        self.assertEqual(identity.verify_binding(identifier)['record_id'], original)
        self.assertNotIn(profiles.BINDING_FIELD, self.document()['profiles']['One'])
        editable = yes_man.select_profile('Renamed')
        editable['model'] = 'Edited'
        marker = deepcopy(self.document()['profiles']['Renamed'][profiles.BINDING_FIELD])
        yes_man.save_profile('Renamed', editable, overwrite=True)
        yes_man.rename_profile('Renamed', 'Again', expected=self.revision())
        self.assertEqual(self.document()['profiles']['Again'][profiles.BINDING_FIELD], marker)
        self.assertEqual(identity.verify_binding(identifier)['display_name'], 'Again')

    def test_delete_recreate_and_copy_never_inherit_binding(self):
        identifier = self.reserve()
        self.bind(identifier)
        original = self.identifier()
        full_record = deepcopy(self.document()['profiles']['One'])
        yes_man.save_profile('Copy', full_record)
        self.assertNotIn(profiles.BINDING_FIELD, self.document()['profiles']['Copy'])
        yes_man.delete_profile('One', expected=self.revision())
        self.assertIn(identifier, self.document()[profiles.RETIRED_BINDINGS_FIELD])
        self.assertIn(original, self.document()[profiles.RETIRED_FIELD])
        yes_man.save_profile('One', full_record)
        with self.assertRaises(ValueError): identity.verify_binding(identifier)
        identity.recover()
        self.assertEqual(self.row(identifier)['state'], 'unavailable')
        self.assertNotEqual(self.identifier(), original)
        self.assertNotIn(profiles.BINDING_FIELD, self.document()['profiles']['One'])

    def test_deleted_pending_record_is_unavailable_not_retargeted(self):
        identifier = self.reserve()
        yes_man.delete_profile('One', expected=self.revision())
        yes_man.save_profile('One', self.config)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError): self.bind(identifier)
        identity.recover()
        self.assertEqual(self.row(identifier)['state'], 'unavailable')
        self.assertEqual(self.path.read_bytes(), before)

    def test_delete_between_source_commit_and_finalization_cannot_bind_replacement(self):
        identifier = self.reserve()
        recover = identity.recover
        def delete_before_finalize():
            yes_man.delete_profile('One', expected=self.revision())
            yes_man.save_profile('One', self.config)
            return recover()
        with patch.object(identity, 'recover', side_effect=delete_before_finalize):
            result = self.bind(identifier)
        self.assertEqual(next(row for row in result['identities'] if row['id'] == identifier)['state'], 'unavailable')
        self.assertIn(identifier, self.document()[profiles.RETIRED_BINDINGS_FIELD])
        self.assertNotIn(profiles.BINDING_FIELD, self.document()['profiles']['One'])
        with self.assertRaises(ValueError): identity.verify_binding(identifier)

    def test_duplicate_reservations_and_registry_record_ids_reject(self):
        identifier = self.reserve()
        before = (self.directory/identity.FILENAME).read_bytes()
        with self.assertRaises(ValueError): self.reserve()
        self.assertEqual((self.directory/identity.FILENAME).read_bytes(), before)
        registry = identity.load()
        duplicate = dict(registry['identities'][0], id='llm_'+'f'*32, display_name='Different label')
        registry['identities'].append(duplicate)
        (self.directory/identity.FILENAME).write_text(json.dumps(registry))
        with self.assertRaises(ValueError): identity.load()
        with self.assertRaises(ValueError): identity.verify_binding(identifier)

    def test_every_write_boundary_is_recovered_without_replaying_source(self):
        initial_source = self.path.read_bytes()
        registry_path = self.directory/identity.FILENAME
        for boundary in ('before-intent', 'after-intent', 'before-profile', 'after-profile', 'before-final', 'after-final'):
            with self.subTest(boundary=boundary):
                self.path.write_bytes(initial_source)
                registry_path.unlink(missing_ok=True)
                identifier = self.reserve()
                atomic = identity.atomic_json
                def injected(path, document):
                    if path.name == 'yes-man.json': stage = 'profile'
                    else:
                        row = next(row for row in document['identities'] if row['id'] == identifier)
                        stage = 'intent' if row['state'] == 'preparing' else 'final'
                    if boundary == 'before-'+stage: raise Crash()
                    atomic(path, document)
                    if boundary == 'after-'+stage: raise Crash()
                with patch.object(identity, 'atomic_json', side_effect=injected):
                    with self.assertRaises(Crash): self.bind(identifier)
                if boundary != 'after-final':
                    with self.assertRaises(ValueError): identity.verify_binding(identifier)
                source_after_crash = self.path.read_bytes()
                identity.recover()
                expected = 'bound' if boundary in ('after-profile','before-final','after-final') else 'pending'
                self.assertEqual(self.row(identifier)['state'], expected)
                self.assertEqual(self.path.read_bytes(), source_after_crash)
                recovered_bytes = registry_path.read_bytes()
                identity.recover()
                self.assertEqual(registry_path.read_bytes(), recovered_bytes)
                if expected == 'bound': self.assertEqual(identity.verify_binding(identifier)['record_id'], self.identifier())
                else:
                    self.assertNotIn(profiles.BINDING_FIELD, self.document()['profiles']['One'])
                    with self.assertRaises(ValueError): identity.verify_binding(identifier)

    def test_missing_or_corrupt_registry_never_reconstructs_by_label(self):
        identifier = self.reserve(); self.bind(identifier)
        registry_path = self.directory/identity.FILENAME
        original = registry_path.read_bytes()
        registry_path.unlink()
        with self.assertRaises(ValueError): identity.verify_binding(identifier)
        self.assertEqual(identity.recover()['identities'], [])
        with self.assertRaises(ValueError): self.reserve()
        registry_path.write_bytes(b'corrupt private-secret')
        with self.assertRaises(ValueError): identity.recover()
        self.assertEqual(registry_path.read_bytes(), b'corrupt private-secret')
        registry_path.write_bytes(original)
        self.assertEqual(identity.verify_binding(identifier)['record_id'], self.identifier())

    def test_interrupted_proof_reservation_never_writes_profile_marker(self):
        source = self.path.read_bytes()
        registry_path = self.directory/identity.FILENAME
        atomic = identity.atomic_json
        for boundary in ('before', 'after'):
            with self.subTest(boundary=boundary):
                registry_path.unlink(missing_ok=True)
                def interrupted(path, document):
                    self.assertEqual(path.name, identity.FILENAME)
                    if boundary == 'before': raise Crash()
                    atomic(path, document)
                    raise Crash()
                with patch.object(identity, 'atomic_json', side_effect=interrupted):
                    with self.assertRaises(Crash): self.reserve()
                self.assertEqual(self.path.read_bytes(), source)
                current = identity.recover()
                self.assertEqual(len(current['identities']), 0 if boundary == 'before' else 1)
                for row in current['identities']:
                    self.assertEqual(row['state'], 'pending')
                    with self.assertRaises(ValueError): identity.verify_binding(row['id'])

    def test_source_io_failure_is_sanitized_and_recovery_does_not_retry(self):
        identifier = self.reserve()
        atomic = identity.atomic_json
        source = self.path.read_bytes()
        def fail_source(path, document):
            if path.name == 'yes-man.json': raise OSError('private-secret')
            atomic(path, document)
        with patch.object(identity, 'atomic_json', side_effect=fail_source):
            with self.assertRaisesRegex(ValueError, '^LLM binding commit failed; recover before retrying.$'):
                self.bind(identifier)
        self.assertEqual(self.row(identifier)['state'], 'preparing')
        identity.recover()
        self.assertEqual(self.row(identifier)['state'], 'pending')
        self.assertEqual(self.path.read_bytes(), source)

    def test_duplicate_source_markers_or_retired_alias_fail_closed(self):
        identifier = self.reserve(); self.bind(identifier)
        original = self.document()
        registry_path = self.directory/identity.FILENAME
        before = registry_path.read_bytes()
        duplicate = deepcopy(original)
        duplicate['profiles']['Two'][profiles.BINDING_FIELD] = deepcopy(duplicate['profiles']['One'][profiles.BINDING_FIELD])
        retired_live = dict(original, **{profiles.RETIRED_BINDINGS_FIELD: [identifier]})
        for document in (duplicate, retired_live):
            self.path.write_text(json.dumps(document))
            with self.assertRaises(ValueError): identity.verify_binding(identifier)
            with self.assertRaises(ValueError): identity.recover()
            self.assertEqual(registry_path.read_bytes(), before)

    def test_corrupt_missing_and_conflicting_source_fail_closed(self):
        identifier = self.reserve(); self.bind(identifier)
        source = self.path.read_bytes()
        registry_path = self.directory/identity.FILENAME
        before_registry = registry_path.read_bytes()
        self.path.write_bytes(b'corrupt private-secret')
        with self.assertRaises(ValueError): identity.recover()
        self.assertEqual(registry_path.read_bytes(), before_registry)
        with self.assertRaises(ValueError): identity.verify_binding(identifier)
        self.path.write_bytes(source)
        document = self.document()
        document['profiles']['One'][profiles.BINDING_FIELD]['nonce'] = '0'*32
        self.path.write_text(json.dumps(document))
        with self.assertRaises(ValueError): identity.verify_binding(identifier)
        identity.recover()
        self.assertEqual(self.row(identifier)['state'], 'unavailable')
        self.path.write_bytes(source)  # Restoring a marker cannot reactivate a terminal row.
        with self.assertRaises(ValueError): identity.verify_binding(identifier)

    def test_retired_alias_cannot_be_reused_after_registry_loss(self):
        identifier = self.reserve(); self.bind(identifier)
        yes_man.delete_profile('One', expected=self.revision())
        (self.directory/identity.FILENAME).unlink()
        yes_man.save_profile('One', self.config)
        with patch.object(identity.uuid, 'uuid4', return_value=SimpleNamespace(hex=identifier[4:])):
            with self.assertRaisesRegex(ValueError, 'Duplicate LLM identity'): self.reserve()

    def test_missing_source_invalidates_binding_permanently(self):
        identifier = self.reserve(); self.bind(identifier)
        source = self.path.read_bytes()
        self.path.unlink()
        with self.assertRaises(ValueError): identity.verify_binding(identifier)
        identity.recover()
        self.assertEqual(self.row(identifier)['state'], 'unavailable')
        self.path.write_bytes(source)
        with self.assertRaises(ValueError): identity.verify_binding(identifier)

    def test_concurrent_bind_writers_have_one_winner(self):
        identifier = self.reserve()
        context = multiprocessing.get_context('spawn')
        barrier = context.Barrier(3); results = context.Queue()
        expected_registry = identity.load()['revision']; expected_profile = self.revision()
        workers = [context.Process(target=bind_worker,
            args=(str(self.directory),barrier,results,identifier,expected_registry,expected_profile)) for _ in range(2)]
        try:
            for worker in workers: worker.start()
            barrier.wait(10)
            outcomes = [results.get(timeout=10) for _ in workers]
            for worker in workers:
                worker.join(10); self.assertEqual(worker.exitcode, 0)
            self.assertEqual(sorted(outcomes), ['bound','conflict'])
        finally:
            for worker in workers:
                if worker.is_alive(): worker.terminate(); worker.join(5)
            results.close(); results.join_thread()
        self.assertEqual(identity.verify_binding(identifier)['record_id'], self.identifier())


if __name__ == '__main__': unittest.main()
