"""Reproduce lifecycle blockers and verify the pending gate survives them.

These tests intentionally establish what the EXISTING writers do, including
lost updates. They do not claim production binding or transactional recovery.
All files are temporary; no model, GUI, or live tool operation is performed.
"""
from copy import deepcopy
import json
from unittest.mock import Mock, patch
import unittest

import yes_man
import yes_man_ui
import yes_man_llm_identity as identity
import test_yes_man_llm_identity as fixtures


class IdentityLifecycleAuditTests(unittest.TestCase):
    setUp = fixtures.LlmIdentityTests.setUp
    reserve = fixtures.LlmIdentityTests.reserve

    def assert_unavailable(self, identifier):
        with self.assertRaises(ValueError): identity.resolve(identifier)
        self.assertEqual(identity.available_ids(), [])

    def test_create_and_save_as_copy_do_not_inherit_reservation(self):
        original = self.reserve()
        yes_man.save_profile('Copy', dict(self.connection))
        copied = self.reserve('Copy', revision=1)
        self.assertNotEqual(copied, original)
        saved = yes_man._profile_document()['profiles']
        self.assertEqual({key: saved['One'][key] for key in yes_man.CONNECTION_FIELDS}, saved['Copy'])
        self.assertNotIn('id', saved['Copy'])
        self.assert_unavailable(original)
        self.assert_unavailable(copied)

    def test_ui_save_edits_standard_profile_without_promoting_identity(self):
        identifier = self.reserve()
        before = self.path.read_bytes()
        nav = Mock()
        nav.message = ''
        nav.menu.side_effect = [4, 9]  # Model field, then existing Save action.
        nav.text.return_value = 'Edited model'
        yes_man_ui.configure(nav)
        profile = yes_man._profile_document()['profiles']['One']
        self.assertEqual(profile['model'], 'Edited model')
        self.assertEqual(profile['api_key'], self.connection['api_key'])
        self.assertEqual(yes_man.active_profile(), 'One')
        self.assertEqual(self.path.read_bytes(), before)
        self.assert_unavailable(identifier)

    def test_programmatic_unnamed_save_and_select_are_separate_writers(self):
        identifier = self.reserve()
        before = self.path.read_bytes()
        original_profiles = deepcopy(yes_man._profile_document()['profiles'])
        yes_man.save(dict(self.connection, model='Unnamed connection'))
        self.assertEqual(yes_man.active_profile(), '')
        self.assertEqual(yes_man.settings()['model'], 'Unnamed connection')
        self.assertEqual(yes_man._profile_document()['profiles'], original_profiles)
        yes_man.select_profile('Two')
        self.assertEqual(yes_man.active_profile(), 'Two')
        self.assertEqual(yes_man.settings()['model'], self.connection['model'])
        self.assertEqual(self.path.read_bytes(), before)
        self.assert_unavailable(identifier)

    def test_naive_record_tag_is_removed_by_current_profile_edit(self):
        identifier = self.reserve()
        document = yes_man._profile_document()
        document['profiles']['One']['_audit_identity_marker'] = identifier
        self.source.write_text(json.dumps(document))
        yes_man.save_profile('One', dict(self.connection, model='Edited'), overwrite=True)
        self.assertNotIn('_audit_identity_marker', yes_man._profile_document()['profiles']['One'])
        self.assert_unavailable(identifier)

    def test_all_three_writers_can_overwrite_an_intervening_profile_edit(self):
        identifier = self.reserve()
        atomic = yes_man.atomic_json
        writers = {
            'create-or-overwrite': lambda: yes_man.save_profile('New', dict(self.connection)),
            'unnamed-save': lambda: yes_man.save(dict(self.connection, model='Unnamed')),
            'selection': lambda: yes_man.select_profile('One'),
        }
        for label, writer in writers.items():
            with self.subTest(writer=label):
                self.source.write_text(json.dumps(self.document))
                observed = []
                def intervening_edit(path, snapshot):
                    # Deterministically enter the read -> atomic replace window.
                    with patch.object(yes_man, 'atomic_json', atomic):
                        yes_man.save_profile('Two', dict(self.connection, model='Concurrent edit'), overwrite=True)
                    observed.append(yes_man._profile_document()['profiles']['Two']['model'])
                    atomic(path, snapshot)
                with patch.object(yes_man, 'atomic_json', side_effect=intervening_edit): writer()
                self.assertEqual(observed, ['Concurrent edit'])
                # This is the demonstrated defect, not a desired binding rule.
                self.assertEqual(yes_man._profile_document()['profiles']['Two']['model'], self.connection['model'])
                self.assert_unavailable(identifier)

    def test_stale_selection_can_restore_a_deleted_record_but_not_bind_it(self):
        identifier = self.reserve()
        atomic = yes_man.atomic_json
        def delete_before_replace(path, snapshot):
            latest = yes_man._profile_document()
            del latest['profiles']['Two']
            self.source.write_text(json.dumps(latest))
            self.assertNotIn('Two', yes_man._profile_document()['profiles'])
            atomic(path, snapshot)
        with patch.object(yes_man, 'atomic_json', side_effect=delete_before_replace):
            yes_man.select_profile('One')
        self.assertIn('Two', yes_man._profile_document()['profiles'])
        self.assert_unavailable(identifier)

    def test_external_rename_delete_and_same_name_restore_do_not_resolve(self):
        identifier = self.reserve()
        original = self.source.read_bytes()
        document = deepcopy(self.document)
        document['profiles']['Renamed'] = document['profiles'].pop('One')
        self.source.write_text(json.dumps(document))
        self.assert_unavailable(identifier)
        del document['profiles']['Renamed']
        self.source.write_text(json.dumps(document))
        self.assert_unavailable(identifier)
        self.source.write_bytes(original)
        self.assert_unavailable(identifier)

    def test_pending_registry_committed_then_profile_write_fails(self):
        identifier = self.reserve()
        source_before = self.source.read_bytes()
        registry_before = self.path.read_bytes()
        with patch.object(yes_man, 'atomic_json', side_effect=OSError('Injected failure')):
            with self.assertRaises(OSError):
                yes_man.save_profile('One', dict(self.connection, model='Changed'), overwrite=True)
        self.assertEqual(self.source.read_bytes(), source_before)
        self.assertEqual(self.path.read_bytes(), registry_before)
        self.assert_unavailable(identifier)

    def test_profile_write_committed_then_registry_write_fails(self):
        identifier = self.reserve()
        registry_before = self.path.read_bytes()
        yes_man.save_profile('One', dict(self.connection, model='Committed edit'), overwrite=True)
        source_after = self.source.read_bytes()
        with patch.object(identity, 'atomic_json', side_effect=OSError('Injected failure')):
            with self.assertRaises(ValueError): self.reserve('Two', revision=1)
        self.assertEqual(self.source.read_bytes(), source_after)
        self.assertEqual(yes_man.settings()['model'], 'Committed edit')
        self.assertEqual(self.path.read_bytes(), registry_before)
        self.assert_unavailable(identifier)

    def test_missing_corrupt_and_half_promoted_registry_never_resolves(self):
        identifier = self.reserve()
        original = identity.load()
        self.path.unlink()
        self.assert_unavailable(identifier)
        self.path.write_bytes(b'corrupt')
        with self.assertRaises(ValueError): identity.resolve(identifier)
        with self.assertRaises(ValueError): identity.available_ids()
        # A hypothetical first-file promotion cannot create a trusted binding.
        original['identities'][0]['state'] = 'bound'
        self.path.write_text(json.dumps(original))
        with self.assertRaises(ValueError): identity.resolve(identifier)
        with self.assertRaises(ValueError): identity.available_ids()


if __name__ == '__main__': unittest.main()
