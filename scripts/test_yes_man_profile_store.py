"""Interprocess profile transactions and stale-edit guards; temporary files only."""
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import yes_man
import yes_man_ui
import yes_man_profile_store as store


def writer_process(directory, barrier, results, name, expected, create, target='One'):
    yes_man.config_dir = lambda: Path(directory)
    try:
        barrier.wait(10)
        config = dict(yes_man.DEFAULT, model=name)
        yes_man.save_profile(name if create else target, config, overwrite=not create,
                             **({} if create else {'expected': expected}))
        results.put('saved')
    except ValueError:
        results.put('conflict')
    except Exception:
        results.put('unexpected')


class ProfileTransactionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        for target in ('yes_man.config_dir', 'yes_man_tool_settings.config_dir'):
            patcher = patch(target, return_value=self.directory)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config = dict(yes_man.DEFAULT, model='Original', api_key='private-secret')
        yes_man.save_profile('One', self.config)
        yes_man.save_profile('Two', dict(self.config, model='Second'))
        self.path = self.directory/'yes-man.json'

    def revision(self): return yes_man.profile_snapshot()[1]

    def test_legacy_read_no_migration_and_explicit_write_preserves_format(self):
        legacy = dict(self.config, profiles={'One': deepcopy(self.config)}, active_profile='One', unrelated={'keep': 1})
        self.path.write_text(json.dumps(legacy))
        before = self.path.read_bytes()
        editable = yes_man.settings()
        self.assertEqual(editable, self.config)
        self.assertEqual(self.path.read_bytes(), before)
        editable['model'] = 'Changed'
        yes_man.save_profile('One', editable, overwrite=True)
        document = yes_man._profile_document()
        self.assertEqual(document['unrelated'], {'keep': 1})
        self.assertEqual(document[store.REVISION_FIELD], 1)
        self.assertEqual(document['profiles']['One']['api_key'], 'private-secret')
        self.assertNotIn('revision', document['profiles']['One'])
        self.assertNotIn('revision', json.loads(json.dumps(editable)))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.directory/'yes-man-profiles.lock').stat().st_mode & 0o777, 0o600)

    def test_cached_same_or_distinct_profile_edits_conflict_without_overwrite(self):
        for second_name in ('One', 'Two'):
            with self.subTest(target=second_name):
                revision = self.revision()
                yes_man.save_profile('One', dict(self.config, model='Newer'), overwrite=True, expected=revision)
                before = self.path.read_bytes()
                with self.assertRaisesRegex(ValueError, 'changed; reload'):
                    yes_man.save_profile(second_name, dict(self.config, model='Stale'), overwrite=True, expected=revision)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(yes_man._profile_document()['profiles']['One']['model'], 'Newer')

    def test_settings_dictionary_carries_revision_and_copy_preserves_it(self):
        editable = yes_man.settings()
        copied = editable.copy()
        self.assertEqual(copied.revision, editable.revision)
        yes_man.select_profile('One')
        editable['model'] = 'Stale'
        with self.assertRaisesRegex(ValueError, 'changed; reload'): yes_man.save(editable)
        with self.assertRaisesRegex(ValueError, 'changed; reload'):
            yes_man.save_profile('One', copied, overwrite=True)

    def test_ambiguous_bare_overwrites_fail_closed_but_create_is_compatible(self):
        before = self.path.read_bytes()
        for action in (lambda: yes_man.save(self.config),
                       lambda: yes_man.save_profile('One', self.config, overwrite=True),
                       lambda: yes_man.save_profile('Missing', self.config, overwrite=True)):
            with self.assertRaisesRegex(ValueError, 'changed; reload'): action()
            self.assertEqual(self.path.read_bytes(), before)
        yes_man.save_profile('New', self.config)
        self.assertIn('New', yes_man.profiles())

    def test_stale_rename_delete_and_selection_never_apply(self):
        stale = self.revision()
        yes_man.save_profile('One', dict(self.config, model='Newer'), overwrite=True, expected=stale)
        before = self.path.read_bytes()
        for action in (lambda: yes_man.rename_profile('One', 'Renamed', expected=stale),
                       lambda: yes_man.delete_profile('One', expected=stale),
                       lambda: yes_man.select_profile('Two', expected=stale)):
            with self.assertRaisesRegex(ValueError, 'changed; reload'): action()
            self.assertEqual(self.path.read_bytes(), before)

    def test_rename_delete_and_recreate_cannot_resurrect_from_old_snapshot(self):
        stale = self.revision()
        yes_man.rename_profile('Two', 'Renamed', expected=stale)
        self.assertEqual(yes_man.active_profile(), 'Renamed')
        yes_man.delete_profile('Renamed', expected=self.revision())
        self.assertEqual(yes_man.active_profile(), '')
        self.assertEqual(yes_man.settings()['model'], 'Second')  # Unnamed settings retained.
        with self.assertRaises(ValueError): yes_man.select_profile('Two')
        with self.assertRaises(ValueError): yes_man.select_profile('Renamed', expected=stale)
        yes_man.save_profile('Two', dict(self.config, model='Replacement'))
        before = self.path.read_bytes()
        with self.assertRaises(ValueError): yes_man.select_profile('Two', expected=stale)
        self.assertEqual(self.path.read_bytes(), before)

    def test_selection_reads_latest_and_preserves_other_profile_changes(self):
        revision = self.revision()
        yes_man.save_profile('Two', dict(self.config, model='New second'), overwrite=True, expected=revision)
        before = deepcopy(yes_man._profile_document()['profiles'])
        yes_man.select_profile('One')  # Explicit latest-state command, not a cached menu.
        self.assertEqual(yes_man._profile_document()['profiles'], before)
        self.assertEqual(yes_man.settings()['model'], 'Original')

    def test_same_values_returning_to_original_still_invalidate_revision(self):
        stale = self.revision()
        yes_man.select_profile('One')
        yes_man.select_profile('Two')
        self.assertNotEqual(self.revision(), stale)
        with self.assertRaises(ValueError): yes_man.save(self.config, expected=stale)

    def test_interprocess_creates_merge_and_edits_have_one_conflict(self):
        context = multiprocessing.get_context('spawn')
        for scenario in ('create', 'same-record', 'distinct-records'):
            create=scenario=='create'
            barrier = context.Barrier(3)
            results = context.Queue()
            revision = self.revision()
            workers = [context.Process(target=writer_process,
                args=(str(self.directory), barrier, results, name, revision, create,
                      'Two' if scenario=='distinct-records' and name=='New2' else 'One')) for name in ('New1','New2')]
            try:
                for worker in workers: worker.start()
                barrier.wait(10)
                outcomes = [results.get(timeout=10) for _ in workers]
                for worker in workers:
                    worker.join(10)
                    self.assertEqual(worker.exitcode, 0)
                self.assertEqual(sorted(outcomes), ['saved','saved'] if create else ['conflict','saved'])
            finally:
                for worker in workers:
                    if worker.is_alive(): worker.terminate(); worker.join(5)
                results.close(); results.join_thread()
        self.assertEqual(set(yes_man.profiles()), {'One','Two','New1','New2'})

    def test_precondition_is_checked_after_waiting_for_lock(self):
        entered = threading.Event(); release = threading.Event(); finished = threading.Event()
        stale = self.revision(); failures = []
        atomic = yes_man.atomic_json
        def paused_write(path, document):
            entered.set()
            if not release.wait(5): raise RuntimeError('test synchronization failed')
            atomic(path, document)
        def create():
            try: yes_man.save_profile('New', self.config)
            except Exception as error: failures.append(error)
        def stale_edit():
            try: yes_man.delete_profile('One', expected=stale)
            except Exception as error: failures.append(error)
            finally: finished.set()
        with patch.object(yes_man, 'atomic_json', side_effect=paused_write):
            first = threading.Thread(target=create); second = threading.Thread(target=stale_edit)
            first.start()
            try:
                self.assertTrue(entered.wait(5))
                second.start()
                self.assertFalse(finished.wait(.05))
            finally:
                release.set(); first.join(5)
                if second.ident is not None: second.join(5)
        self.assertFalse(first.is_alive()); self.assertFalse(second.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ValueError)
        self.assertIn('changed; reload', str(failures[0]))
        self.assertIn('One', yes_man.profiles())
        self.assertIn('New', yes_man.profiles())

    def test_atomic_failure_leaves_data_and_counter_unchanged(self):
        before = self.path.read_bytes(); revision = self.revision()
        with patch('pathlib.Path.replace', side_effect=OSError('Injected failure')):
            with self.assertRaises(OSError): yes_man.delete_profile('One', expected=revision)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.revision(), revision)
        self.assertEqual(list(self.directory.glob('*.tmp')), [])

    def test_legacy_symlink_read_preserves_existing_atomic_replace_semantics(self):
        target=self.directory/'legacy-profile-target.json'
        self.path.rename(target)
        before=target.read_bytes()
        self.path.symlink_to(target)
        editable=yes_man.settings()
        self.assertEqual(editable['model'],'Second')
        self.assertTrue(self.path.is_symlink())
        editable['model']='Edited'
        yes_man.save_profile('Two',editable,overwrite=True)
        self.assertFalse(self.path.is_symlink())
        self.assertEqual(target.read_bytes(),before)
        self.assertEqual(yes_man.settings()['model'],'Edited')

    def test_editor_rejects_changed_profile_and_keeps_newer_values(self):
        nav = Mock(); nav.message = ''; nav.text.return_value = 'Stale editor value'
        choices = iter((5,10,11))
        def menu(*args, **kwargs):
            choice = next(choices)
            if choice == 10:
                yes_man.save_profile('Two', dict(self.config, model='Concurrent edit'), overwrite=True,
                                     expected=self.revision())
            return choice
        nav.menu.side_effect = menu
        yes_man_ui.configure(nav)
        self.assertIn('changed; reload', nav.message)
        self.assertEqual(yes_man._profile_document()['profiles']['Two']['model'], 'Concurrent edit')

    def test_selection_menu_rejects_deleted_profile_instead_of_restoring(self):
        nav = Mock(); nav.message = ''
        def select(*args, **kwargs):
            yes_man.delete_profile('One', expected=self.revision())
            return 0
        nav.menu.side_effect = select
        self.assertIsNone(yes_man_ui.select_profile(nav))
        self.assertIn('changed; reload', nav.message)
        self.assertNotIn('One', yes_man.profiles())


if __name__ == '__main__': unittest.main()
