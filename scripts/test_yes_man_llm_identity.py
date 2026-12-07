"""Pending identity reservations; all connection resolution remains gated."""
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yes_man
import yes_man_llm_identity as identity
import yes_man_llm_policy_store as policies


def reserve_worker(directory, barrier, results, name):
    identity.config_dir = lambda: Path(directory)
    try:
        barrier.wait(10)
        identity.reserve(name, expected_revision=0)
        results.put('saved')
    except ValueError:
        results.put('rejected')
    except Exception:
        results.put('unexpected')


class LlmIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for target in ('yes_man_llm_identity.config_dir', 'yes_man.config_dir',
                       'yes_man_tool_settings.config_dir', 'yes_man_llm_policy_store.config_dir'):
            patcher = patch(target, return_value=self.directory)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.connection = dict(yes_man.DEFAULT, model='Test model', url='https://same.example/v1', api_key='private-secret')
        self.document = dict(self.connection, profiles={'One': deepcopy(self.connection), 'Two': deepcopy(self.connection)},
                             active_profile='One')
        self.source = self.directory/'yes-man.json'
        self.source.write_text(json.dumps(self.document))
        self.path = self.directory/identity.FILENAME

    def reserve(self, name='One', revision=0):
        document = identity.reserve(name, expected_revision=revision)
        return next(row['id'] for row in document['identities'] if row['display_name'] == name)

    def test_missing_registry_is_read_only_empty_and_no_catalog(self):
        before = self.source.read_bytes()
        self.assertEqual(identity.load(), {'schema_version': 1, 'revision': 0, 'identities': []})
        self.assertEqual(identity.available_ids(), [])
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse(self.path.exists())

    def test_explicit_selection_random_id_survives_reload_but_remains_pending(self):
        before = self.source.read_bytes()
        identifier = self.reserve()
        self.assertRegex(identifier, r'^llm_[0-9a-f]{32}$')
        record = identity.load()['identities'][0]
        self.assertEqual(record, {'id': identifier, 'display_name': 'One', 'state': 'pending'})
        self.assertEqual(identity.load()['identities'][0]['id'], identifier)
        self.assertEqual(identity.available_ids(), [])
        with self.assertRaisesRegex(ValueError, 'lifecycle integration'): identity.resolve(identifier)
        self.assertEqual(self.source.read_bytes(), before)

    def test_distinct_names_with_identical_endpoints_have_distinct_ids(self):
        first = self.reserve()
        second = self.reserve('Two', revision=1)
        self.assertNotEqual(first, second)
        self.assertEqual({row['id'] for row in identity.load()['identities']}, {first, second})
        for identifier in (first, second):
            with self.assertRaises(ValueError): identity.resolve(identifier)
        self.assertEqual(identity.available_ids(), [])

    def test_random_generation_is_not_derived_from_connection_or_name(self):
        generated = '1'*32
        with patch.object(identity.uuid, 'uuid4', return_value=SimpleNamespace(hex=generated)):
            identifier = self.reserve()
        self.assertEqual(identifier, 'llm_'+generated)
        self.assertNotIn('same.example', identifier)

    def test_duplicate_label_and_uuid_collision_never_overwrite(self):
        first = self.reserve()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'already exists'): self.reserve(revision=1)
        with patch.object(identity.uuid, 'uuid4', return_value=SimpleNamespace(hex=first[4:])):
            with self.assertRaisesRegex(ValueError, 'Duplicate LLM identity'): self.reserve('Two', revision=1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_explicit_and_unnamed_legacy_connections_are_rejected(self):
        for name in ('', ' ', None, 1, 'Missing'):
            with self.assertRaises(ValueError): identity.reserve(name, expected_revision=0)
        self.source.write_text(json.dumps(self.connection))  # Unnamed legacy only.
        before = self.source.read_bytes()
        with self.assertRaises(ValueError): self.reserve()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.source.read_bytes(), before)

    def test_rename_delete_recreate_and_overwrite_never_resolve_by_name(self):
        identifier = self.reserve()
        registry = self.path.read_bytes()
        changed = deepcopy(self.document)
        changed['profiles']['Renamed'] = changed['profiles'].pop('One')
        self.source.write_text(json.dumps(changed))
        with self.assertRaises(ValueError): identity.resolve(identifier)
        changed['profiles'].pop('Renamed')
        self.source.write_text(json.dumps(changed))
        with self.assertRaises(ValueError): identity.resolve(identifier)
        yes_man.save_profile('One', dict(self.connection, model='Replacement'))
        with self.assertRaises(ValueError): identity.resolve(identifier)
        with self.assertRaisesRegex(ValueError, 'already exists'): self.reserve(revision=1)
        self.assertEqual(identity.available_ids(), [])
        self.assertEqual(self.path.read_bytes(), registry)

    def test_mutation_between_observation_and_registry_commit_cannot_create_binding(self):
        atomic = identity.atomic_json
        revision = yes_man.profile_snapshot()[1]
        started = threading.Event(); finished = threading.Event(); errors = []
        workers = []
        def edit():
            started.set()
            try:
                yes_man.save_profile('One', dict(self.connection, model='Concurrent replacement'), overwrite=True,
                                     expected=revision)
            except Exception as error: errors.append(error)
            finally: finished.set()
        def racing_write(path, document):
            worker = threading.Thread(target=edit); workers.append(worker); worker.start()
            self.assertTrue(started.wait(5))
            self.assertFalse(finished.wait(.05))  # Registry now holds the profile lock too.
            atomic(path, document)
        with patch.object(identity, 'atomic_json', side_effect=racing_write): identifier = self.reserve()
        for worker in workers: worker.join(5); self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(yes_man.settings()['model'], 'Concurrent replacement')
        with self.assertRaises(ValueError): identity.resolve(identifier)
        self.assertEqual(identity.available_ids(), [])

    def test_pending_id_is_not_a_usable_policy_reference(self):
        identifier = self.reserve()
        policy = {'schema_version': 1, 'id': 'policy-1', 'name': 'Policy', 'default_llm': identifier}
        with self.assertRaisesRegex(ValueError, 'unavailable saved configuration'):
            policies.save(policy, identity.available_ids())
        self.assertFalse((self.directory/policies.FILENAME).exists())

    def test_stale_edits_and_invalid_revisions_never_write(self):
        self.reserve()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'changed; reload'): self.reserve('Two', revision=0)
        for revision in (None, True, '1', -1, 1.0):
            with self.assertRaises(ValueError): self.reserve('Two', revision=revision)
        self.assertEqual(self.path.read_bytes(), before)

    def test_concurrent_process_writers_reject_stale_revision(self):
        context = multiprocessing.get_context('spawn')
        barrier = context.Barrier(3)
        results = context.Queue()
        workers = [context.Process(target=reserve_worker, args=(str(self.directory), barrier, results, name))
                   for name in ('One', 'Two')]
        try:
            for worker in workers: worker.start()
            barrier.wait(10)
            outcomes = [results.get(timeout=10) for _ in workers]
            for worker in workers:
                worker.join(10)
                self.assertEqual(worker.exitcode, 0)
            self.assertEqual(sorted(outcomes), ['rejected', 'saved'])
        finally:
            for worker in workers:
                if worker.is_alive(): worker.terminate(); worker.join(5)
            results.close(); results.join_thread()
        document = identity.load()
        self.assertEqual(document['revision'], 1)
        self.assertEqual(len(document['identities']), 1)

    def test_corruption_and_forged_active_records_fail_closed(self):
        self.reserve()
        original = identity.load()
        duplicate_id = deepcopy(original)
        duplicate_id['identities'].append(dict(original['identities'][0], display_name='Two'))
        duplicate_name = deepcopy(original)
        duplicate_name['identities'].append(dict(original['identities'][0], id='llm_'+'f'*32))
        active = deepcopy(original)
        active['identities'][0]['state'] = 'active'
        for raw in (b'private-secret', b'null', b'[]', b'\xff', b'{}',
                    b'{"schema_version":1,"schema_version":1,"revision":0,"identities":[]}',
                    json.dumps(duplicate_id).encode(), json.dumps(duplicate_name).encode(),
                    json.dumps(active).encode(), json.dumps(dict(original, api_key='private-secret')).encode(),
                    b'x'*(identity.MAX_FILE_BYTES+1)):
            self.path.write_bytes(raw)
            for action in (identity.load, identity.available_ids, lambda: self.reserve('Two', revision=1)):
                with self.assertRaises(ValueError) as caught: action()
                self.assertNotIn('private-secret', str(caught.exception))
                self.assertEqual(self.path.read_bytes(), raw)

    def test_ambiguous_source_json_duplicate_names_and_bad_records_reject(self):
        for raw in (b'{"profiles":{"One":{},"One":{}}}', b'{"profiles":{"One":null}}', b'private-secret'):
            self.source.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, 'unavailable or ambiguous'): self.reserve()
            self.assertFalse(self.path.exists())
            self.assertEqual(self.source.read_bytes(), raw)

    def test_atomic_failure_permissions_and_independent_results(self):
        self.reserve()
        before = self.path.read_bytes()
        with patch('pathlib.Path.replace', side_effect=OSError('private-secret')):
            with self.assertRaisesRegex(ValueError, '^Could not save LLM identity reservation.$'):
                self.reserve('Two', revision=1)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.directory.glob('*.tmp')), [])
        document = identity.load()
        document['identities'][0]['display_name'] = 'Only a display label'
        self.assertEqual(identity.load()['identities'][0]['display_name'], 'One')
        for filename in (identity.FILENAME, identity.LOCK_FILENAME):
            self.assertEqual((self.directory/filename).stat().st_mode & 0o777, 0o600)

    def test_standard_settings_profiles_and_other_configs_are_preserved(self):
        extra = {'yes-man-execution-mode.json': b'{"execution_mode":"standard"}',
                 'mcp-servers.json': b'{"permissions":"unchanged"}',
                 'yes-man-llm-policies.json': b'{"unchanged":true}', 'history.json': b'[]'}
        for name, data in extra.items(): (self.directory/name).write_bytes(data)
        before = self.source.read_bytes()
        self.reserve()
        self.assertEqual(self.source.read_bytes(), before)
        for name, data in extra.items(): self.assertEqual((self.directory/name).read_bytes(), data)
        text = self.path.read_text()
        for forbidden in ('private-secret', 'same.example', 'Test model', 'api_key', 'url', 'model'):
            self.assertNotIn(forbidden, text)
        selected = yes_man.select_profile('Two')
        self.assertEqual({key: selected[key] for key in yes_man.CONNECTION_FIELDS},
                         {key: self.connection[key] for key in yes_man.CONNECTION_FIELDS})
        self.assertEqual(yes_man.active_profile(), 'Two')
        self.assertEqual(identity.load()['revision'], 1)


if __name__ == '__main__': unittest.main()
