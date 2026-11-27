"""Note/Example delivery can bind original code resources without rewriting them."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from excutor.executor_adapter.storage import sha256_file
from excutor.excutor_runners.patch_sidecars import load_sidecars, write_sidecars


class TextResourceSidecarTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'SKILL.md').write_text('Read the measurement helper.\n')
        self.code = self.root / 'measure-cls.ts'
        self.code.write_text('// 测量布局偏移\nconst cls = metrics.CumulativeLayoutShift || 0;\n')
        self.entry = dict(entry_id='P1', target=dict(relative_path=self.code.name,
            scope='substep', quote='const cls = metrics.CumulativeLayoutShift || 0;',
            version=sha256_file(self.code)), note='Check metric availability before accepting zero.',
            example='A missing metric is unavailable rather than a measured zero.')

    def test_note_example_code_target_round_trips_and_preserves_originals(self):
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        write_sidecars(self.root, [self.entry], schema_version=2)
        self.assertEqual(load_sidecars(self.root)['entries'], [self.entry])
        for name, content in before.items():
            self.assertEqual((self.root / name).read_bytes(), content)
        self.assertIn('measure-cls.ts', (self.root / 'SKILL_PATCHES.md').read_text())

    def test_legacy_interpretation_schema_still_requires_markdown(self):
        entry = dict(entry_id='P1', target=self.entry['target'],
                     when_to_use='A metric is missing.', how_to_interpret='Do not accept zero.')
        with self.assertRaisesRegex(ValueError, 'Markdown'):
            write_sidecars(self.root, [entry], schema_version=1)

    def test_code_targets_keep_version_and_unique_quote_binding(self):
        for change in ('version', 'quote'):
            entry = deepcopy(self.entry)
            entry['target'][change] = 'stale or absent'
            with self.subTest(change=change), self.assertRaises(ValueError):
                write_sidecars(self.root, [entry], schema_version=2)
        self.code.write_text(self.code.read_text() * 2)
        entry = deepcopy(self.entry)
        entry['target']['version'] = sha256_file(self.code)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            write_sidecars(self.root, [entry], schema_version=2)

    def test_binary_and_escaping_resource_targets_are_rejected(self):
        self.code.write_bytes(b'const cls = metrics.CumulativeLayoutShift || 0;\n\xff')
        entry = deepcopy(self.entry)
        entry['target']['version'] = sha256_file(self.code)
        with self.assertRaises(UnicodeDecodeError):
            write_sidecars(self.root, [entry], schema_version=2)
        entry['target']['relative_path'] = '../measure-cls.ts'
        with self.assertRaisesRegex(ValueError, 'canonical'):
            write_sidecars(self.root, [entry], schema_version=2)
        entry['target']['relative_path'] = self.code.name
        entry['target']['scope'] = 'whole_skill'
        with self.assertRaisesRegex(ValueError, 'root SKILL.md'):
            write_sidecars(self.root, [entry], schema_version=2)


if __name__ == '__main__':
    unittest.main()
