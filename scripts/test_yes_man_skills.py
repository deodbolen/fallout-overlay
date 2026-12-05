"""Read-only local skill parsing/discovery; no model, MCP, or network calls."""
from dataclasses import FrozenInstanceError
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yes_man_skills as skills


class SkillLoaderTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'skills'; self.root.mkdir()

    def write(self, folder='example', header='name: example\ndescription: A useful procedure.', body='\n# Procedure\n\nKeep **literal** Markdown 日本語.\n'):
        directory=self.root/folder; directory.mkdir(exist_ok=True)
        path=directory/'SKILL.md'
        path.write_text('---\n'+header+'\n---\n'+body,encoding='utf-8')
        return directory,path,body

    def test_valid_parse_preserves_body_unicode_and_immutable_metadata_without_writes(self):
        directory,path,body=self.write()
        before=path.read_bytes(); contents=sorted(self.root.rglob('*'))
        loaded=skills.load_skill(directory,trusted_root=self.root)
        self.assertEqual(loaded.name,'example')
        self.assertEqual(loaded.description,'A useful procedure.')
        self.assertEqual(loaded.instructions,body)
        self.assertEqual(loaded.path,path.resolve())
        with self.assertRaises(FrozenInstanceError): loaded.name='changed'
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(sorted(self.root.rglob('*')),contents)

    def test_quoted_strings_comments_and_crlf_frontmatter(self):
        cases=[('name: "example"\ndescription: "A procedure: with punctuation." # comment','A procedure: with punctuation.'),
               ("# comment\nname: example\n\ndescription: 'Operator''s procedure.'", "Operator's procedure."),
               ('name: example # identifier\ndescription: Plain description # comment','Plain description')]
        for header,description in cases:
            directory,path,_=self.write(header=header)
            path.write_bytes(path.read_bytes().replace(b'\n',b'\r\n'))
            self.assertEqual(skills.load_skill(directory,trusted_root=self.root).description,description)

    def test_missing_metadata_invalid_names_and_empty_body_rejected(self):
        for header in ('name: example','description: Description','name: example\ndescription:',
                       'name: BAD_NAME\ndescription: Description',
                       'name: '+('a'*65)+'\ndescription: Description',
                       'name: example\ndescription: '+('a'*1025)):
            with self.subTest(header=header[:60]):
                directory,_,_=self.write(header=header)
                with self.assertRaises(ValueError): skills.load_skill(directory,trusted_root=self.root)
        directory,_,_=self.write(body='\n \t\n')
        with self.assertRaisesRegex(ValueError,'instructions'): skills.load_skill(directory,trusted_root=self.root)

    def test_malformed_or_unsupported_frontmatter_fails_explicitly(self):
        for header in ('name: example\nname: duplicate\ndescription: Description',
                       'name example\ndescription: Description',
                       'name: example\ndescription: [item]',
                       'name: example\ndescription: !!python/object:malicious {}',
                       'name: example\ndescription: &anchor Description',
                       'name: example\ndescription: *anchor',
                       'name: example\ndescription: >\n  Description',
                       'name: example\ndescription: true',
                       'name: example\ndescription: 123',
                       'name: example\ndescription: Description: invalid',
                       'name: example\ndescription: "unterminated',
                       "name: example\ndescription: 'unterminated",
                       'name: example\ndescription: "Description" garbage',
                       'name: example\ndescription: Description\ncommand: execute'):
            with self.subTest(header=header):
                directory,_,_=self.write(header=header)
                with self.assertRaises(ValueError): skills.load_skill(directory,trusted_root=self.root)
        directory,path,_=self.write()
        for content in ('name: example\n---\nBody','---\nname: example\nBody'):
            path.write_text(content)
            with self.assertRaisesRegex(ValueError,'frontmatter'): skills.load_skill(directory,trusted_root=self.root)

    def test_deterministic_nonrecursive_discovery_and_duplicate_names(self):
        self.write('z-directory','name: z-skill\ndescription: Last.')
        self.write('a-directory','name: a-skill\ndescription: First.')
        (self.root/'README.md').write_text('Not a skill')
        nested=self.root/'ignored'/'nested'; nested.mkdir(parents=True)
        (nested/'SKILL.md').write_text('Invalid nested file is not discovered')
        first=skills.discover(self.root)
        self.assertEqual([record.name for record in first],['a-skill','z-skill'])
        self.assertEqual(skills.discover(self.root),first)
        self.assertIsNot(skills.discover(self.root),first)
        self.write('duplicate','name: a-skill\ndescription: Duplicate.')
        with self.assertRaisesRegex(ValueError,'Duplicate skill name'): skills.discover(self.root)

    def test_oversized_invalid_utf8_and_controls_are_rejected(self):
        directory,path,_=self.write()
        path.write_bytes(b'x'*(skills.MAX_FILE_BYTES+1))
        with self.assertRaisesRegex(ValueError,'64 KiB'): skills.load_skill(directory,trusted_root=self.root)
        path.write_bytes(b'---\nname: example\ndescription: Test\n---\n\xff')
        with self.assertRaisesRegex(ValueError,'UTF-8'): skills.load_skill(directory,trusted_root=self.root)
        self.write(body='Body\x1b[31m')
        with self.assertRaisesRegex(ValueError,'control'): skills.load_skill(directory,trusted_root=self.root)

    def test_exact_size_limit_is_readable_and_growth_after_stat_is_bounded(self):
        directory,path,_=self.write(body='Body\n')
        data=path.read_bytes(); path.write_bytes(data+b'x'*(skills.MAX_FILE_BYTES-len(data)))
        self.assertEqual(len(path.read_bytes()),skills.MAX_FILE_BYTES)
        self.assertTrue(skills.load_skill(directory,trusted_root=self.root).instructions.startswith('Body'))
        path.write_bytes(path.read_bytes()+b'x')
        actual=os.fstat
        def small_stat(fd):
            info=actual(fd)
            class Snapshot:
                st_mode=info.st_mode
                st_size=1
            return Snapshot()
        with patch.object(skills.os,'fstat',side_effect=small_stat):
            with self.assertRaisesRegex(ValueError,'64 KiB'): skills.load_skill(directory,trusted_root=self.root)

    def test_symlinks_outside_root_missing_files_and_special_files(self):
        directory,path,_=self.write()
        outside=Path(self.temp.name)/'outside'; outside.mkdir()
        (outside/'SKILL.md').write_text('Outside content must never load')
        with self.assertRaisesRegex(ValueError,'trusted root'): skills.load_skill(outside,trusted_root=self.root)
        link=self.root/'linked'; link.symlink_to(outside,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'Symbolic'): skills.discover(self.root)
        with self.assertRaisesRegex(ValueError,'Symbolic'): skills.load_skill(link,trusted_root=self.root)
        link.unlink(); path.unlink(); path.symlink_to(outside/'SKILL.md')
        with self.assertRaisesRegex(ValueError,'trusted local file'): skills.load_skill(directory,trusted_root=self.root)
        path.unlink(); os.mkfifo(path)
        with self.assertRaisesRegex(ValueError,'regular'): skills.load_skill(directory,trusted_root=self.root)
        path.unlink()
        with self.assertRaises(ValueError): skills.load_skill(directory,trusted_root=self.root)

    def test_missing_directory_is_empty_without_creation_and_limits_fail_closed(self):
        missing=self.root/'missing'
        self.assertEqual(skills.discover(missing),[])
        self.assertFalse(missing.exists())
        self.write()
        with patch.object(skills,'MAX_SKILLS',0):
            with self.assertRaisesRegex(ValueError,'Too many skills'): skills.discover(self.root)
        with patch.object(skills,'MAX_DIRECTORY_ENTRIES',0):
            with self.assertRaisesRegex(ValueError,'Too many entries'): skills.discover(self.root)

    def test_directory_swapped_for_symlink_during_load_cannot_escape_root(self):
        directory,_,_=self.write()
        outside=Path(self.temp.name)/'outside'; outside.mkdir()
        (outside/'SKILL.md').write_text('Outside content must never be read')
        original_open=os.open
        def swap(path,flags,*args,**kwargs):
            if path==directory.name and 'dir_fd' in kwargs:
                directory.rename(self.root/'original')
                directory.symlink_to(outside,target_is_directory=True)
            return original_open(path,flags,*args,**kwargs)
        with patch.object(skills.os,'open',side_effect=swap), \
             patch.object(skills,'_parse',side_effect=AssertionError('Outside content was read')):
            with self.assertRaisesRegex(ValueError,'trusted local file'):
                skills.load_skill(directory,trusted_root=self.root)

    def test_instructions_are_returned_as_text_never_executed(self):
        marker=Path(self.temp.name)/'must-not-exist'
        body=f'\n```sh\ntouch {marker}\n```\n$(echo not-executed)\n'
        directory,_,_=self.write(body=body)
        with patch('os.system',side_effect=AssertionError('No shell execution')):
            self.assertEqual(skills.load_skill(directory,trusted_root=self.root).instructions,body)
        self.assertFalse(marker.exists())

    def test_bundled_dailyroll_skill_has_the_required_read_only_workflow(self):
        loaded=skills.discover()
        self.assertEqual([record.name for record in loaded],['dailyroll-profile-series'])
        skill=loaded[0]; instructions=skill.instructions
        self.assertEqual(skill.path,skills.DEFAULT_DIRECTORY/'dailyroll-profile-series'/'SKILL.md')
        for required in ('dailyroll_list_profiles','actual profile ID','dailyroll_list_series','profileId',
                         '`dailyroll_get_profile` does not exist','If the profile is missing, stop',
                         'not an empty','Never modify DailyRoll data','Never invent tool names',
                         'registered','permissions','approval'):
            self.assertIn(required,instructions)
        self.assertLess(instructions.index('Call `dailyroll_list_profiles`'),instructions.index('Extract the actual profile ID'))
        self.assertLess(instructions.index('Extract the actual profile ID'),instructions.index('Call `dailyroll_list_series`'))


if __name__=='__main__': unittest.main()
