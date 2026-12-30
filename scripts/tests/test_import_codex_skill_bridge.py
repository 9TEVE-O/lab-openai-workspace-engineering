"""Offline tests for the Codex project skill importer. No external services."""
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from import_codex_skill_bridge import EXPECTED, ImportErrorSafe, import_bridge


def make_zip(target, missing=None, malicious=None, body_metadata=False, executable=False, names=EXPECTED):
    with ZipFile(target, 'w') as z:
        for name in sorted(names):
            if name == missing:
                continue
            data = f'---\nname: {name}\ndescription: "Use for {name}."\n---\n\nInstructions\n'
            if body_metadata and name == 'engineering-closure':
                # Required keys appear after an empty frontmatter block: must fail.
                data = f'---\n---\nname: {name}\ndescription: body text\n'
            z.writestr(f'private-bundle/skills/{name}/SKILL.md', data)
            if executable and name == 'engineering-closure':
                helper = ZipInfo(f'private-bundle/skills/{name}/scripts/run.sh')
                helper.create_system = 3
                helper.external_attr = (stat.S_IFREG | 0o755) << 16
                z.writestr(helper, '#!/bin/sh\nexit 0\n')
            z.writestr(f'private-bundle/skills/{name}/references/example.md', 'Example')
        if malicious:
            if malicious == 'symlink':
                i = ZipInfo('private-bundle/skills/role-evaluation/scripts/malicious')
                i.create_system = 3
                i.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(i, '../../../../../secret')
            else:
                z.writestr(malicious, 'bad')


class ImporterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        self.archive = Path(self.temp.name) / 'bridge.zip'
        make_zip(self.archive)

    def test_dry_run_does_not_write(self):
        data = import_bridge(self.archive, self.root, 'dry-run')
        self.assertEqual(data['status'], 'dry_run')
        self.assertFalse((self.root / '.agents').exists())

    def test_install_and_readback(self):
        data = import_bridge(self.archive, self.root, 'install')
        self.assertTrue(data['all_six_present'])
        self.assertEqual(len(list((self.root / '.agents' / 'skills').glob('*/SKILL.md'))), 6)
        confirm = import_bridge(self.archive, self.root, 'verify')
        self.assertTrue(all(v == 'unchanged' for v in confirm['skills'].values()))

    def test_conflict_preflight_prevents_partial_write(self):
        existing = self.root / '.agents' / 'skills' / 'role-evaluation'
        existing.mkdir(parents=True)
        (existing / 'SKILL.md').write_text('not the supplied skill')
        with self.assertRaisesRegex(ImportErrorSafe, 'refusing overwrite'):
            import_bridge(self.archive, self.root, 'install')
        self.assertFalse((self.root / '.agents' / 'skills' / 'engineering-closure').exists())

    def test_missing_skill_is_rejected(self):
        make_zip(self.archive, missing='verified-deliverable')
        with self.assertRaisesRegex(ImportErrorSafe, 'Skill mismatch'):
            import_bridge(self.archive, self.root, 'install')

    def test_path_traversal_is_rejected(self):
        make_zip(self.archive, malicious='../escape')
        with self.assertRaisesRegex(ImportErrorSafe, 'Unsafe'):
            import_bridge(self.archive, self.root, 'install')

    def test_symlink_archive_member_is_rejected(self):
        make_zip(self.archive, malicious='symlink')
        with self.assertRaisesRegex(ImportErrorSafe, 'symbolic link'):
            import_bridge(self.archive, self.root, 'install')

    def test_verify_absent_fails(self):
        with self.assertRaisesRegex(ImportErrorSafe, 'Missing installed'):
            import_bridge(self.archive, self.root, 'verify')

    def test_tampering_detected(self):
        import_bridge(self.archive, self.root, 'install')
        file = self.root / '.agents' / 'skills' / 'role-evaluation' / 'SKILL.md'
        file.write_text(file.read_text() + 'changed')
        with self.assertRaisesRegex(ImportErrorSafe, 'refusing overwrite'):
            import_bridge(self.archive, self.root, 'verify')


    def test_body_metadata_does_not_count_as_frontmatter(self):
        make_zip(self.archive, body_metadata=True)
        with self.assertRaisesRegex(ImportErrorSafe, 'Invalid manifest frontmatter'):
            import_bridge(self.archive, self.root, 'install')
        self.assertFalse((self.root / '.agents').exists())

    def test_executable_helper_permissions_preserved_and_checked(self):
        make_zip(self.archive, executable=True)
        import_bridge(self.archive, self.root, 'install')
        helper = self.root / '.agents' / 'skills' / 'engineering-closure' / 'scripts' / 'run.sh'
        self.assertEqual(stat.S_IMODE(helper.stat().st_mode) & 0o111, 0o111)
        import_bridge(self.archive, self.root, 'verify')
        helper.chmod(0o644)
        with self.assertRaisesRegex(ImportErrorSafe, 'executable permissions differ'):
            import_bridge(self.archive, self.root, 'verify')


    def test_eight_skill_package_installs_and_verifies(self):
        names = EXPECTED | {'depth-before-expansion', 'make-it-a-skill'}
        make_zip(self.archive, names=names, executable=True)
        dry = import_bridge(self.archive, self.root, 'dry-run')
        self.assertEqual(set(dry['skills']), names)
        self.assertFalse((self.root / '.agents').exists())
        install = import_bridge(self.archive, self.root, 'install')
        self.assertEqual(set(install['skills']), names)
        self.assertTrue(install['all_six_present'])
        self.assertTrue(install['all_skills_present'])
        self.assertEqual(install['skill_count'], 8)
        self.assertEqual(len(list((self.root / '.agents' / 'skills').glob('*/SKILL.md'))), 8)
        verify = import_bridge(self.archive, self.root, 'verify')
        self.assertTrue(all(v == 'unchanged' for v in verify['skills'].values()))
        repeated = import_bridge(self.archive, self.root, 'install')
        self.assertTrue(all(v == 'unchanged' for v in repeated['skills'].values()))

    def test_extend_legacy_install_without_overwriting(self):
        import_bridge(self.archive, self.root, 'install')
        existing = self.root / '.agents' / 'skills' / 'engineering-closure' / 'SKILL.md'
        before = existing.read_bytes(), existing.stat().st_mtime_ns
        extras = {'depth-before-expansion', 'make-it-a-skill'}
        make_zip(self.archive, names=EXPECTED | extras)
        result = import_bridge(self.archive, self.root, 'install')
        self.assertEqual({k for k, v in result['skills'].items() if v == 'install'}, extras)
        self.assertEqual((existing.read_bytes(), existing.stat().st_mtime_ns), before)
        self.assertTrue(import_bridge(self.archive, self.root, 'verify')['all_skills_present'])

    def test_partial_eight_skill_bundle_rejected(self):
        make_zip(self.archive, names=EXPECTED | {'depth-before-expansion'})
        with self.assertRaises(ImportErrorSafe):
            import_bridge(self.archive, self.root, 'install')
        self.assertFalse((self.root / '.agents').exists())

    def test_unknown_skill_in_current_bundle_rejected(self):
        make_zip(self.archive, names=EXPECTED | {
            'depth-before-expansion', 'make-it-a-skill', 'unexpected-skill'})
        with self.assertRaisesRegex(ImportErrorSafe, 'Unexpected skill'):
            import_bridge(self.archive, self.root, 'install')
        self.assertFalse((self.root / '.agents').exists())

    def test_conflicting_legacy_install_blocks_extension(self):
        import_bridge(self.archive, self.root, 'install')
        existing = self.root / '.agents' / 'skills' / 'engineering-closure' / 'SKILL.md'
        existing.write_text('modified locally')
        extras = {'depth-before-expansion', 'make-it-a-skill'}
        make_zip(self.archive, names=EXPECTED | extras)
        with self.assertRaisesRegex(ImportErrorSafe, 'refusing overwrite'):
            import_bridge(self.archive, self.root, 'install')
        self.assertEqual(existing.read_text(), 'modified locally')
        self.assertTrue(all(not (self.root / '.agents' / 'skills' / x).exists()
                            for x in extras))


if __name__ == '__main__':
    unittest.main()
