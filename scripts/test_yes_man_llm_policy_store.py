"""Isolated policy persistence and reference boundaries; no live profile binding."""
from copy import deepcopy
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import yes_man_llm_policy as schema
import yes_man_llm_policy_store as store

A = 'llm_'+'a'*32
B = 'llm_'+'b'*32


def policy(identifier='policy-1', **changes):
    return dict({'schema_version': 1, 'id': identifier, 'name': 'Personal policy',
                 'default_llm': A, 'roles': {'reasoning': B}}, **changes)


def concurrent_writer(directory, barrier, results, identifier, revision=None):
    store.config_dir = lambda: Path(directory)
    try:
        barrier.wait(10)
        if revision is None:
            store.save(policy(identifier), [A,B])
        else:
            store.update('policy-1', policy(name=identifier), [A,B], expected_revision=revision)
        results.put('saved')
    except ValueError:
        results.put('rejected')
    except Exception:
        results.put('unexpected')


class LlmPolicyStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root/'config'
        patcher = patch.object(store, 'config_dir', return_value=self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = self.directory/store.FILENAME

    def test_empty_store_creates_nothing(self):
        self.assertEqual(store.load([]), {'schema_version': 1, 'revision': 0, 'policies': []})
        self.assertFalse(self.directory.exists())

    def test_create_update_independent_output_and_private_permissions(self):
        source = policy()
        original = deepcopy(source)
        created = store.save(source, [A,B])
        saved_policy = dict(source, schema_version=2)
        self.assertEqual(created, {'schema_version': 1, 'revision': 1, 'policies': [saved_policy]})
        persisted = json.loads(self.path.read_text())
        self.assertEqual(persisted['schema_version'], 1)
        self.assertEqual(persisted['policies'][0]['schema_version'], 2)
        updated = store.update('policy-1', policy(name='Renamed policy'), [A,B], expected_revision=1)
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(updated['policies'][0]['name'], 'Renamed policy')
        self.assertEqual(json.loads(self.path.read_text())['policies'][0]['schema_version'], 2)
        updated['policies'][0]['roles']['reasoning'] = A
        self.assertEqual(store.load([A,B])['policies'][0]['roles']['reasoning'], B)
        self.assertEqual(source, original)
        for filename in (store.FILENAME, store.LOCK_FILENAME):
            self.assertEqual((self.directory/filename).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.path.chmod(0o666)
        (self.directory/store.LOCK_FILENAME).chmod(0o666)
        store.update('policy-1', source, [A,B], expected_revision=2)
        for filename in (store.FILENAME, store.LOCK_FILENAME):
            self.assertEqual((self.directory/filename).stat().st_mode & 0o777, 0o600)

    def test_loading_v1_policy_normalizes_in_memory_without_rewriting_file(self):
        self.directory.mkdir()
        legacy_document = {'schema_version': 1, 'revision': 7, 'policies': [policy()]}
        original_bytes = json.dumps(legacy_document, indent=2).encode()
        self.path.write_bytes(original_bytes)
        loaded = store.load([A, B])
        self.assertEqual(loaded['schema_version'], 1)
        self.assertEqual(loaded['revision'], 7)
        self.assertEqual(loaded['policies'][0]['schema_version'], 2)
        self.assertEqual(self.path.read_bytes(), original_bytes)

    def test_duplicate_missing_or_changed_ids_do_not_write(self):
        store.save(policy(), [A,B])
        before = self.path.read_bytes()
        actions = (lambda: store.save(policy(name='Other'), [A,B]),
                   lambda: store.update('missing', policy('missing'), [A,B], expected_revision=1),
                   lambda: store.update('policy-1', policy('changed'), [A,B], expected_revision=1),
                   lambda: store.update('policy-1', policy(default_llm='llm_'+'c'*32), [A,B], expected_revision=1))
        for action in actions:
            with self.assertRaises(ValueError): action()
            self.assertEqual(self.path.read_bytes(), before)

    def test_revision_rejects_stale_edits_even_when_values_change_back(self):
        initial = store.save(policy(), [A,B])
        store.update('policy-1', policy(name='Changed'), [A,B], expected_revision=1)
        store.update('policy-1', policy(), [A,B], expected_revision=2)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'changed; reload'):
            store.update('policy-1', policy(name='Stale'), [A,B], expected_revision=initial['revision'])
        self.assertEqual(self.path.read_bytes(), before)
        for revision in (None, True, '3', -1, 3.0):
            with self.assertRaises(ValueError):
                store.update('policy-1', policy(), [A,B], expected_revision=revision)
            self.assertEqual(self.path.read_bytes(), before)

    def test_listing_is_deterministic_by_exact_id(self):
        for identity in ('z-policy', 'a-policy', 'm-policy'): store.save(policy(identity), [A,B])
        first = store.load([A,B])
        self.assertEqual([row['id'] for row in first['policies']], ['a-policy', 'm-policy', 'z-policy'])
        self.assertEqual(store.load([B,A]), first)
        first['policies'].clear()
        self.assertEqual(len(store.load([A,B])['policies']), 3)

    def test_invalid_documents_and_unknown_references_do_not_create_storage(self):
        for source in (policy(default_llm='llm_'+'c'*32), policy(roles={'reasoning': 'llm_'+'c'*32}),
                       policy(schema_version=True), policy(api_key='private-secret'), policy(roles={'unknown': A})):
            with self.assertRaises(ValueError): store.save(source, [A,B])
            self.assertFalse(self.directory.exists())

    def test_display_name_and_unnamed_legacy_references_are_never_bound(self):
        # Task 1's ephemeral legacy view still works, but cannot be persisted
        # as a permanent name binding to a replaceable Standard connection.
        legacy = schema.implicit_policy('Qwen', ['Qwen'])
        for catalog in (['Qwen'], ['', 'Qwen'], {'Qwen': {'api_key': 'private-secret'}}, [A,A]):
            with self.assertRaises(ValueError): store.save(legacy, catalog)
        with self.assertRaises(ValueError): store.save(legacy, [A,B])
        self.assertFalse(self.directory.exists())
        with self.assertRaises(ValueError): store.save(policy(default_llm=''), [A,B])
        self.assertFalse(self.directory.exists())

    def test_missing_deleted_or_replaced_identity_fails_closed(self):
        store.save(policy(), [A,B])
        before = self.path.read_bytes()
        for catalog in ([A], [B], ['llm_'+'c'*32, B], []):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                store.load(catalog)
            with self.assertRaises(ValueError): store.save(policy('new', roles={}), catalog)
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(store.load([A,B])['policies'][0]['default_llm'], A)
        # Display labels are not stored: renaming a label cannot change a
        # stable-ID catalog. Deleting the ID or using a new ID cannot rebind.

    def test_corrupt_storage_is_never_reset(self):
        store.save(policy(), [A,B])
        valid = store.load([A,B])
        duplicate = deepcopy(valid)
        duplicate['policies'].append(policy())
        cases = [b'private-secret', b'\xff', b'[]', b'null', b'{}',
                 b'{"schema_version":1,"revision":0,"revision":1,"policies":[]}',
                 b'{"schema_version":1,"revision":NaN,"policies":[]}', json.dumps(duplicate).encode(),
                 json.dumps(dict(valid, api_key='private-secret')).encode(),
                 json.dumps(dict(valid, revision=True)).encode(),
                 json.dumps(dict(valid, schema_version=2)).encode(),
                 b'x'*(store.MAX_FILE_BYTES+1)]
        for raw in cases:
            self.path.write_bytes(raw)
            for action in (lambda: store.load([A,B]), lambda: store.save(policy('new'), [A,B]),
                           lambda: store.update('policy-1', policy(), [A,B], expected_revision=1)):
                with self.assertRaises(ValueError) as caught: action()
                self.assertNotIn('private-secret', str(caught.exception))
                self.assertEqual(self.path.read_bytes(), raw)

    def test_atomic_failure_leaves_old_bytes_and_revision(self):
        store.save(policy(), [A,B])
        before = self.path.read_bytes()
        with patch('pathlib.Path.replace', side_effect=OSError('private-secret')):
            with self.assertRaisesRegex(ValueError, '^Could not save LLM policy configuration.$'):
                store.update('policy-1', policy(name='Changed'), [A,B], expected_revision=1)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.directory.glob('*.tmp')), [])
        self.assertEqual(store.load([A,B])['revision'], 1)

    def test_readers_see_old_complete_document_until_atomic_replacement(self):
        store.save(policy(), [A,B])
        original = store.load([A,B])
        replace = Path.replace
        def inspect(path, target):
            self.assertEqual(store.load([A,B]), original)
            return replace(path, target)
        with patch('pathlib.Path.replace', new=inspect):
            store.save(policy('second'), [A,B])
        self.assertEqual(store.load([A,B])['revision'], 2)

    def test_unreadable_special_and_symlink_files_fail_safely(self):
        self.directory.mkdir()
        target = self.root/'untouched'
        target.write_bytes(b'private-secret')
        self.path.symlink_to(target)
        with self.assertRaises(ValueError): store.load([A,B])
        with self.assertRaises(ValueError): store.save(policy(), [A,B])
        self.assertEqual(target.read_bytes(), b'private-secret')
        self.path.unlink()
        os.mkfifo(self.path)
        with self.assertRaises(ValueError): store.load([A,B])
        self.path.unlink()
        with patch.object(store.os, 'open', side_effect=PermissionError('private-secret')):
            for action in (lambda: store.load([A,B]), lambda: store.save(policy(), [A,B])):
                with self.assertRaises(ValueError) as caught: action()
                self.assertNotIn('private-secret', str(caught.exception))
        (self.directory/store.LOCK_FILENAME).unlink(missing_ok=True)
        (self.directory/store.LOCK_FILENAME).symlink_to(target)
        with self.assertRaises(ValueError): store.save(policy(), [A,B])
        self.assertEqual(target.read_bytes(), b'private-secret')

    def test_threaded_creates_do_not_lose_updates(self):
        barrier = threading.Barrier(5)
        results = []
        def create(index):
            try:
                barrier.wait(5)
                results.append(store.save(policy('p-'+str(index)), [A,B]))
            except Exception as error: results.append(error)
        workers = [threading.Thread(target=create, args=(i,)) for i in range(4)]
        for worker in workers: worker.start()
        barrier.wait(5)
        for worker in workers:
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(len(results), 4)
        self.assertTrue(all(type(row) is dict for row in results))
        final = store.load([A,B])
        self.assertEqual(final['revision'], 4)
        self.assertEqual([row['id'] for row in final['policies']], ['p-0','p-1','p-2','p-3'])

    def test_process_creates_merge_and_concurrent_edits_conflict(self):
        context = multiprocessing.get_context('spawn')
        for updating in (False, True):
            if updating: store.save(policy(), [A,B])
            revision = store.load([A,B])['revision'] if updating else None
            barrier = context.Barrier(3)
            results = context.Queue()
            workers = [context.Process(target=concurrent_writer,
                       args=(str(self.directory), barrier, results, 'p-'+str(i), revision)) for i in range(2)]
            try:
                for worker in workers: worker.start()
                barrier.wait(10)
                received = [results.get(timeout=10) for _ in workers]
                for worker in workers:
                    worker.join(10)
                    self.assertEqual(worker.exitcode, 0)
                self.assertEqual(sorted(received), ['rejected','saved'] if updating else ['saved','saved'])
            finally:
                for worker in workers:
                    if worker.is_alive(): worker.terminate(); worker.join(5)
                results.close(); results.join_thread()
        final = store.load([A,B])
        self.assertEqual(final['revision'], 4)
        self.assertEqual([row['id'] for row in final['policies']], ['p-0','p-1','policy-1'])

    def test_limits_and_separate_standard_files_remain_unchanged(self):
        self.directory.mkdir()
        originals = {'yes-man.json': b'{"api_key":"private-secret","profiles":{"Qwen":{}}}',
                     'yes-man-execution-mode.json': b'{"execution_mode":"standard"}',
                     'mcp-servers.json': b'{"tool_permissions":{"private":"unchanged"}}',
                     'yes-man-tools.json': b'{"search_enabled":true}',
                     'yes_man_prompt.txt': b'personality', 'history.json': b'[]'}
        for name, raw in originals.items(): (self.directory/name).write_bytes(raw)
        store.save(policy(), [A,B])
        before = self.path.read_bytes()
        with patch.object(store, 'MAX_FILE_BYTES', len(before)):
            with self.assertRaises(ValueError): store.save(policy('second'), [A,B])
        self.assertEqual(self.path.read_bytes(), before)
        store.update('policy-1', policy(name='Changed'), [A,B], expected_revision=1)
        self.assertNotIn('private-secret', self.path.read_text())
        self.assertNotIn('Qwen', self.path.read_text())
        for name, raw in originals.items(): self.assertEqual((self.directory/name).read_bytes(), raw)


if __name__ == '__main__': unittest.main()
