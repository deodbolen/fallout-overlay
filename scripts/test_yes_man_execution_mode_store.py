"""Isolated mode storage, atomic failure, concurrent writers, and legacy safety."""
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import yes_man_execution_mode_store as store


def _compare_save_worker(directory, ready, results):
    """Spawn-safe separate-process stale edit: both start with Standard cached."""
    store.config_dir=lambda:Path(directory)
    try:
        ready.wait(10)
        store.save({'execution_mode':'policy'},expected={'execution_mode':'standard'})
        results.put('saved')
    except ValueError:
        results.put('conflict')
    except Exception:
        results.put('unexpected failure')


class ExecutionModeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.directory=Path(self.temp.name)/'config'
        patched=patch.object(store,'config_dir',return_value=self.directory)
        patched.start(); self.addCleanup(patched.stop)

    def test_missing_legacy_installation_defaults_without_creating_files(self):
        self.assertEqual(store.load(),{'execution_mode':'standard'})
        self.assertFalse(self.directory.exists())

    def test_standard_policy_round_trip_private_files_and_independent_values(self):
        for mode in ('standard','policy','standard'):
            original={'execution_mode':mode}
            result=store.save(original)
            result['execution_mode']='unrelated'
            self.assertEqual(original,{'execution_mode':mode})
            self.assertEqual(store.load(),original)
            self.assertEqual((self.directory/store.FILENAME).stat().st_mode & 0o777,0o600)
            self.assertEqual((self.directory/store.LOCK_FILENAME).stat().st_mode & 0o777,0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777,0o700)
        (self.directory/store.FILENAME).chmod(0o666)
        (self.directory/store.LOCK_FILENAME).chmod(0o666)
        store.save({'execution_mode':'policy'})
        for filename in (store.FILENAME,store.LOCK_FILENAME):
            self.assertEqual((self.directory/filename).stat().st_mode & 0o777,0o600)

    def test_invalid_saves_reject_before_io_and_never_echo_credentials(self):
        for document in ({'execution_mode':None},{'execution_mode':'POLICY'},
                         {'execution_mode':'policy','api_key':'private-value'},None,[],
                         {'execution_mode':'Bearer private-value'}):
            with self.subTest(document=repr(document)):
                with self.assertRaises(ValueError) as caught: store.save(document)
                self.assertNotIn('private-value',str(caught.exception))
                self.assertFalse(self.directory.exists())
        with self.assertRaises(ValueError): store.save({'execution_mode':'policy'},expected=None)
        self.assertFalse(self.directory.exists())

    def test_corrupted_or_unsupported_present_configuration_never_defaults_or_overwrites(self):
        self.directory.mkdir()
        path=self.directory/store.FILENAME
        cases=(b'invalid private-value',b'\xff',b'null',b'[]',b'false',b'{"execution_mode":null}',
               b'{"execution_mode":"unknown"}',b'{"execution_mode":"policy","api_key":"private-value"}',
               b'{"execution_mode":"standard","execution_mode":"policy"}',b'{"execution_mode":NaN}',
               b'x'*(store.MAX_FILE_BYTES+1))
        for raw in cases:
            with self.subTest(raw=raw[:50]):
                path.write_bytes(raw)
                for action in (store.load,lambda:store.save({'execution_mode':'standard'})):
                    with self.assertRaises(ValueError) as caught: action()
                    self.assertNotIn('private-value',str(caught.exception))
                    self.assertEqual(path.read_bytes(),raw)
        path.write_text('{}')
        self.assertEqual(store.load(),{'execution_mode':'standard'})

    def test_unreadable_files_and_write_failures_have_sanitized_errors(self):
        store.save({'execution_mode':'standard'})
        with patch.object(store.os,'open',side_effect=PermissionError('private-value')):
            for action in (store.load,lambda:store.save({'execution_mode':'policy'})):
                with self.assertRaises(ValueError) as caught: action()
                self.assertNotIn('private-value',str(caught.exception))
        self.assertEqual(store.load(),{'execution_mode':'standard'})

    def test_special_files_and_symlinks_fail_closed_without_touching_targets(self):
        import os
        self.directory.mkdir()
        outside=Path(self.temp.name)/'other-private-file'
        original=b'{"api_key":"private-value"}'
        outside.write_bytes(original); outside.chmod(0o644)
        path=self.directory/store.FILENAME; path.symlink_to(outside)
        for action in (store.load,lambda:store.save({'execution_mode':'policy'})):
            with self.assertRaises(ValueError): action()
        self.assertEqual(outside.read_bytes(),original)
        self.assertTrue(path.is_symlink())
        path.unlink(); os.mkfifo(path)
        with self.assertRaises(ValueError): store.load()
        path.unlink()
        lock=self.directory/store.LOCK_FILENAME; lock.unlink(missing_ok=True); lock.symlink_to(outside)
        with self.assertRaises(ValueError): store.save({'execution_mode':'policy'})
        self.assertEqual(outside.read_bytes(),original)
        self.assertEqual(outside.stat().st_mode & 0o777,0o644)
        self.assertFalse(path.exists())

    def test_atomic_replacement_has_private_temp_and_complete_old_or_new_values(self):
        store.save({'execution_mode':'standard'})
        replace=Path.replace; seen=[]
        def checked_replace(temp,target):
            self.assertEqual(temp.parent,target.parent)
            self.assertEqual(temp.stat().st_mode & 0o777,0o600)
            self.assertEqual(json.loads(temp.read_text()),{'execution_mode':'policy'})
            self.assertEqual(store.load(),{'execution_mode':'standard'})
            seen.append(temp)
            return replace(temp,target)
        with patch.object(Path,'replace',checked_replace): store.save({'execution_mode':'policy'})
        self.assertEqual(len(seen),1)
        self.assertEqual(store.load(),{'execution_mode':'policy'})
        self.assertEqual(list(self.directory.glob('*.tmp')),[])

    def test_failed_replace_preserves_previous_bytes_and_cleans_temp(self):
        store.save({'execution_mode':'standard'})
        path=self.directory/store.FILENAME; before=path.read_bytes()
        with patch.object(Path,'replace',side_effect=OSError('private-value')):
            with self.assertRaises(ValueError) as caught: store.save({'execution_mode':'policy'})
        self.assertNotIn('private-value',str(caught.exception))
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(list(self.directory.glob('*.tmp')),[])

    def test_expected_value_rejects_stale_update_without_automatic_retry(self):
        previous=store.load()
        store.save({'execution_mode':'policy'},expected=previous)
        path=self.directory/store.FILENAME; before=path.read_bytes()
        with self.assertRaisesRegex(ValueError,'changed; reload'):
            store.save({'execution_mode':'standard'},expected=previous)
        self.assertEqual(path.read_bytes(),before)

    def test_concurrent_thread_writes_are_serialized_and_readers_never_see_partial_json(self):
        store.save({'execution_mode':'standard'})
        atomic=store.atomic_json; count_lock=threading.Lock(); active=[0]; peak=[0]
        errors=[]; results=[]; stop=threading.Event(); start=threading.Barrier(5)
        def slow_atomic(path,document):
            with count_lock:
                active[0]+=1; peak[0]=max(peak[0],active[0])
            try:
                time.sleep(.01)
                atomic(path,document)
            finally:
                with count_lock: active[0]-=1
        def writer(mode):
            try:
                start.wait(5)
                results.append(store.save({'execution_mode':mode}))
            except Exception as error: errors.append(type(error).__name__)
        def reader():
            try:
                while not stop.is_set():
                    self.assertIn(store.load()['execution_mode'],('standard','policy'))
                    stop.wait(.001)
            except Exception as error: errors.append(type(error).__name__)
        reader_thread=threading.Thread(target=reader)
        workers=[threading.Thread(target=writer,args=(mode,)) for mode in ('policy','standard')*2]
        with patch.object(store,'atomic_json',side_effect=slow_atomic):
            reader_thread.start()
            for worker in workers: worker.start()
            start.wait(5)
            for worker in workers: worker.join(5); self.assertFalse(worker.is_alive())
            stop.set(); reader_thread.join(5)
        self.assertEqual(errors,[])
        self.assertEqual(peak[0],1)
        self.assertEqual(len(results),4)
        self.assertEqual(list(self.directory.glob('*.tmp')),[])

    def test_separate_process_stale_edits_cannot_both_commit(self):
        store.save({'execution_mode':'standard'})
        context=multiprocessing.get_context('spawn')
        ready=context.Barrier(3); results=context.Queue()
        workers=[context.Process(target=_compare_save_worker,args=(str(self.directory),ready,results)) for _ in range(2)]
        try:
            for worker in workers: worker.start()
            ready.wait(10)
            received=[results.get(timeout=10) for _ in workers]
            for worker in workers: worker.join(10); self.assertEqual(worker.exitcode,0)
            self.assertEqual(sorted(received),['conflict','saved'])
            self.assertEqual(store.load(),{'execution_mode':'policy'})
        finally:
            for worker in workers:
                if worker.is_alive(): worker.terminate(); worker.join(5)
            results.close(); results.join_thread()

    def test_profiles_credentials_permissions_and_history_are_byte_for_byte_unchanged(self):
        self.directory.mkdir()
        originals={'yes-man.json':b'{ "model": "legacy", "api_key": "private-value", "profiles": {} }\n',
                   'mcp-servers.json':b'{"schema_version":1,"servers":[],"private":"keep"}\n',
                   'yes-man-tools.json':b'{"search_enabled":false,"search_url":""}',
                   'settings.json':b'{"see_mcp_response":true}',
                   'chat-history.json':b'[{"role":"user","content":"keep history"}]',
                   'personality.txt':b'Keep personality exactly.\n'}
        for name,data in originals.items(): (self.directory/name).write_bytes(data)
        for mode in ('policy','standard'):
            store.save({'execution_mode':mode})
            self.assertEqual(store.load(),{'execution_mode':mode})
            for name,data in originals.items(): self.assertEqual((self.directory/name).read_bytes(),data)
        self.assertEqual(set(json.loads((self.directory/store.FILENAME).read_text())),{'execution_mode'})
        self.assertNotIn('private-value',(self.directory/store.FILENAME).read_text())

    def test_saved_policy_is_not_consulted_by_existing_standard_reply(self):
        import yes_man
        store.save({'execution_mode':'policy'})
        with patch.object(store,'load',side_effect=AssertionError('No live mode selection allowed')), \
             patch('yes_man._completion',return_value={'content':'Existing Standard answer'}) as complete:
            config=dict(yes_man.DEFAULT,model='legacy',search_enabled=False)
            before=deepcopy(config)
            self.assertEqual(yes_man.reply(config,[{'role':'user','content':'Hi'}]),'Existing Standard answer')
            self.assertEqual(config,before)
            complete.assert_called_once()


if __name__=='__main__': unittest.main()
