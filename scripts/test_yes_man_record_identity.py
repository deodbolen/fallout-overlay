"""Immutable record IDs within guarded profile transactions, no live binding."""
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yes_man
import yes_man_profile_store as store
import yes_man_llm_identity as registry
import test_yes_man_profile_store as fixtures


def identity_worker(directory, barrier, results, name, expected, identify):
    yes_man.config_dir = lambda: Path(directory)
    try:
        barrier.wait(10)
        if identify:
            identifier = yes_man.identify_profile('One', expected=expected)
        else:
            yes_man.save_profile(name, dict(yes_man.DEFAULT, model='Identical', api_key='private-secret'))
            identifier = yes_man.profile_snapshot()[0]['profiles'][name][store.IDENTITY_FIELD]
        results.put(('saved', identifier))
    except ValueError:
        results.put(('conflict', None))
    except Exception:
        results.put(('unexpected', None))


class RecordIdentityTests(unittest.TestCase):
    revision = fixtures.ProfileTransactionTests.revision

    def setUp(self):
        fixtures.ProfileTransactionTests.setUp(self)
        patcher = patch.object(registry, 'config_dir', return_value=self.directory)
        patcher.start(); self.addCleanup(patcher.stop)

    def document(self): return yes_man.profile_snapshot()[0]
    def identifier(self, name='One'): return self.document()['profiles'][name][store.IDENTITY_FIELD]

    def make_legacy(self):
        document = self.document()
        for record in document['profiles'].values(): record.pop(store.IDENTITY_FIELD, None)
        self.path.write_text(json.dumps(document))

    def test_new_record_uses_random_identity_not_connection_fields(self):
        generated = '1'*32
        source = dict(self.config, **{store.IDENTITY_FIELD: self.identifier()})
        before = deepcopy(source)
        with patch.object(store.uuid, 'uuid4', return_value=SimpleNamespace(hex=generated)):
            yes_man.save_profile('Copy', source)
        self.assertEqual(self.identifier('Copy'), 'llm_'+generated)
        self.assertNotEqual(self.identifier('Copy'), self.identifier())
        self.assertEqual(source, before)
        self.assertRegex(self.identifier(), r'^llm_[0-9a-f]{32}$')

    def test_rename_selection_and_all_connection_edits_preserve_original_id(self):
        identifier = self.identifier()
        other = self.identifier('Two')
        yes_man.rename_profile('One', 'Renamed', expected=self.revision())
        self.assertEqual(self.identifier('Renamed'), identifier)
        selected = yes_man.select_profile('Renamed')
        self.assertNotIn(store.IDENTITY_FIELD, selected)
        forged = dict(selected, model='Edited', url='https://changed.example/v1', api_key='changed-secret',
                      api_protocol='responses', verify_tls=False, **{store.IDENTITY_FIELD: other})
        yes_man.save_profile('Renamed', forged, overwrite=True, expected=selected.revision)
        record = self.document()['profiles']['Renamed']
        self.assertEqual(record[store.IDENTITY_FIELD], identifier)
        self.assertEqual(record['api_key'], 'changed-secret')
        self.assertEqual(self.identifier('Two'), other)
        self.assertNotIn(store.IDENTITY_FIELD, self.document())
        self.assertNotIn(store.IDENTITY_FIELD, yes_man.settings())

    def test_copy_and_delete_recreate_never_reuse_live_or_retired_id(self):
        old = self.identifier()
        full_record = deepcopy(self.document()['profiles']['One'])
        yes_man.save_profile('Copy', full_record)
        copied = self.identifier('Copy')
        self.assertNotEqual(copied, old)
        yes_man.delete_profile('One', expected=self.revision())
        self.assertIn(old, self.document()[store.RETIRED_FIELD])
        yes_man.save_profile('One', full_record)
        replacement = self.identifier()
        self.assertEqual(len({old, copied, replacement}), 3)
        self.assertIn(old, self.document()[store.RETIRED_FIELD])

    def test_live_and_retired_uuid_collisions_reject_without_retry(self):
        old = self.identifier()
        for retired in (False, True):
            if retired: yes_man.delete_profile('One', expected=self.revision())
            before = self.path.read_bytes()
            with patch.object(store.uuid, 'uuid4', return_value=SimpleNamespace(hex=old[4:])) as generate:
                with self.assertRaisesRegex(ValueError, 'collision'):
                    yes_man.save_profile('New', self.config)
                generate.assert_called_once_with()
            self.assertEqual(self.path.read_bytes(), before)

    def test_legacy_edits_selection_and_rename_do_not_guess_identity(self):
        self.make_legacy()
        before = self.path.read_bytes()
        self.assertNotIn(store.IDENTITY_FIELD, yes_man.settings())
        self.assertEqual(self.path.read_bytes(), before)
        selected = yes_man.select_profile('One')
        selected['model'] = 'Edited'
        yes_man.save_profile('One', selected, overwrite=True)
        yes_man.rename_profile('One', 'Renamed', expected=self.revision())
        for record in self.document()['profiles'].values(): self.assertNotIn(store.IDENTITY_FIELD, record)

    def test_explicit_identification_marks_only_current_record_and_not_reservation(self):
        self.make_legacy()
        pending = registry.reserve('One', expected_revision=0)
        registry_path = self.directory/registry.FILENAME
        before_registry = registry_path.read_bytes()
        before_profiles = deepcopy(self.document()['profiles'])
        assigned = yes_man.identify_profile('One', expected=self.revision())
        self.assertEqual(assigned, self.identifier())
        self.assertNotEqual(assigned, pending['identities'][0]['id'])
        record = self.document()['profiles']['One']
        self.assertEqual({key:value for key,value in record.items() if key != store.IDENTITY_FIELD}, before_profiles['One'])
        self.assertEqual(self.document()['profiles']['Two'], before_profiles['Two'])
        self.assertEqual(registry_path.read_bytes(), before_registry)
        self.assertEqual(registry.available_ids(), [])
        for identifier in (assigned, pending['identities'][0]['id']):
            with self.assertRaises(ValueError): registry.resolve(identifier)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'already has'): yes_man.identify_profile('One', expected=self.revision())
        self.assertEqual(self.path.read_bytes(), before)

    def test_stale_identification_edit_rename_and_delete_do_not_change_id(self):
        self.make_legacy()
        stale = self.revision()
        yes_man.select_profile('Two')
        with self.assertRaisesRegex(ValueError, 'changed; reload'): yes_man.identify_profile('One', expected=stale)
        assigned = yes_man.identify_profile('One', expected=self.revision())
        stale = self.revision()
        yes_man.select_profile('One')
        before = self.path.read_bytes()
        for action in (lambda: yes_man.save_profile('One', self.config, overwrite=True, expected=stale),
                       lambda: yes_man.rename_profile('One', 'Renamed', expected=stale),
                       lambda: yes_man.delete_profile('One', expected=stale)):
            with self.assertRaises(ValueError): action()
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.identifier(), assigned)

    def test_unnamed_and_missing_connections_are_not_identified(self):
        self.path.write_text(json.dumps(self.config))
        before = self.path.read_bytes()
        for name in ('', 'One', 'Missing'):
            with self.assertRaises(ValueError): yes_man.identify_profile(name, expected=self.revision())
            self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn(store.IDENTITY_FIELD, yes_man.settings())

    def test_duplicate_malformed_and_retired_live_metadata_fail_closed(self):
        original = self.document()
        cases = []
        for value in (None, '', 'One', 'llm_'+'A'*32, {}, 1):
            changed = deepcopy(original)
            changed['profiles']['One'][store.IDENTITY_FIELD] = value
            cases.append(changed)
        duplicate = deepcopy(original)
        duplicate['profiles']['Two'][store.IDENTITY_FIELD] = self.identifier()
        cases.append(duplicate)
        for retired in ('invalid', [self.identifier()], ['llm_'+'0'*32]*2):
            cases.append(dict(original, **{store.RETIRED_FIELD: retired}))
        for document in cases:
            self.path.write_text(json.dumps(document))
            before = self.path.read_bytes()
            with self.assertRaises(ValueError): yes_man.profile_snapshot()
            with self.assertRaises(ValueError): yes_man.save_profile('New', self.config)
            self.assertEqual(self.path.read_bytes(), before)

    def test_ambiguous_duplicate_json_keys_do_not_select_a_record(self):
        expected = self.revision()
        raw = b'{"profiles":{"One":{},"One":{}}}'
        self.path.write_bytes(raw)
        with self.assertRaises(ValueError): yes_man.profile_snapshot()
        with self.assertRaises(ValueError): yes_man.identify_profile('One', expected=expected)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_interrupted_create_edit_delete_and_identify_commit_neither_half(self):
        actions = (lambda: yes_man.save_profile('New', self.config),
                   lambda: yes_man.save_profile('One', self.config, overwrite=True, expected=self.revision()),
                   lambda: yes_man.delete_profile('One', expected=self.revision()))
        for action in actions:
            before = self.path.read_bytes()
            with patch('pathlib.Path.replace', side_effect=OSError('Injected failure')):
                with self.assertRaises(OSError): action()
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(list(self.directory.glob('*.tmp')), [])
        self.make_legacy()
        before = self.path.read_bytes()
        with patch('pathlib.Path.replace', side_effect=OSError('Injected failure')):
            with self.assertRaises(OSError): yes_man.identify_profile('One', expected=self.revision())
        self.assertEqual(self.path.read_bytes(), before)

    def test_interprocess_create_and_identify_use_shared_lock(self):
        context = multiprocessing.get_context('spawn')
        for identify in (False, True):
            if identify: self.make_legacy()
            barrier = context.Barrier(3); results = context.Queue()
            expected = self.revision()
            workers = [context.Process(target=identity_worker,
                args=(str(self.directory), barrier, results, name, expected, identify)) for name in ('New1','New2')]
            try:
                for worker in workers: worker.start()
                barrier.wait(10)
                outcomes = [results.get(timeout=10) for _ in workers]
                for worker in workers:
                    worker.join(10); self.assertEqual(worker.exitcode, 0)
                self.assertEqual(sorted(status for status,_ in outcomes),
                                 ['conflict','saved'] if identify else ['saved','saved'])
                ids = [identifier for status,identifier in outcomes if status == 'saved']
                self.assertEqual(len(ids), len(set(ids)))
            finally:
                for worker in workers:
                    if worker.is_alive(): worker.terminate(); worker.join(5)
                results.close(); results.join_thread()


if __name__ == '__main__': unittest.main()
