import copy
from pathlib import Path
import tempfile
import unittest

from excutor.executor_adapter.storage import tree_hashes, write_json
from scripts.skilllearnbench.experiment import read
from scripts.skilllearnbench_reference_recovery import TASK, needs_recovery, prepare_method


class RecoveryTests(unittest.TestCase):
    def setup_case(self, root):
        record_folder = root/'reference'
        record_folder.mkdir()
        (record_folder/'evidence').write_text('unchanged verified trajectory')
        record = {'status': 'completed', 'archive': str(record_folder),
                  'archive_hashes': tree_hashes(record_folder), 'score': 1}
        tasks = [{'id': TASK, 'family': 'paper'},
                 {'id': 'nlp-paper-reproduction-2', 'family': 'paper'},
                 {'id': 'other-1', 'family': 'other'}]
        write_json(root/'plan.json', {'tasks': tasks})
        state = {'status': 'completed_with_errors', 'baselines': {TASK: {'status': 'failed'}},
                 'methods': {'skillpatch/'+TASK: {'status': 'blocked'},
                             'skillpatch/other-1': {'status': 'completed', 'score': 0}},
                 'tests': {'skillpatch/'+TASK: {'status': 'blocked'},
                           'skillpatch/nlp-paper-reproduction-2': {'status': 'blocked'},
                           'skillpatch/other-1': {'status': 'completed', 'score': 1}},
                 'frozen_skills': {'skillpatch/other': {'immutable': True}}}
        write_json(root/'methods/skillpatch/result.json', state)
        return record, state

    def test_reopens_only_blocked_family_and_preserves_other_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record, before = self.setup_case(root)
            self.assertTrue(prepare_method(root, 'skillpatch', record, root/'receipt'))
            after = read(root/'methods/skillpatch/result.json')
            self.assertEqual(after['baselines'][TASK], record)
            self.assertNotIn('skillpatch/'+TASK, after['methods'])
            self.assertEqual(after['methods']['skillpatch/other-1'], before['methods']['skillpatch/other-1'])
            self.assertEqual(after['tests'], {'skillpatch/other-1': before['tests']['skillpatch/other-1']})
            self.assertEqual(after['frozen_skills'], before['frozen_skills'])
            self.assertEqual(read(root/'receipt/result.before.json'), before)
            self.assertEqual(tree_hashes(Path(record['archive'])), record['archive_hashes'])

    def test_refuses_live_worker_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record, state = self.setup_case(root)
            state['status'] = 'running'
            write_json(root/'methods/skillpatch/result.json', state)
            with self.assertRaisesRegex(ValueError, 'running method'):
                prepare_method(root, 'skillpatch', record, root/'receipt')

    def test_refuses_overwriting_a_scored_test(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record, state = self.setup_case(root)
            state['tests']['skillpatch/'+TASK] = {'status': 'completed', 'score': 0}
            write_json(root/'methods/skillpatch/result.json', state)
            with self.assertRaisesRegex(ValueError, 'already executed test'):
                prepare_method(root, 'skillpatch', record, root/'receipt')
            self.assertEqual(read(root/'methods/skillpatch/result.json'), state)

    def test_refuses_tampered_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record, state = self.setup_case(root)
            (Path(record['archive'])/'evidence').write_text('tampered')
            with self.assertRaisesRegex(ValueError, 'archive changed'):
                prepare_method(root, 'skillpatch', record, root/'receipt')

    def test_does_not_reopen_completed_training(self):
        state = {'methods': {'skillpatch/'+TASK: {'status': 'completed', 'score': 0}}}
        self.assertFalse(needs_recovery('skillpatch', state))
        self.assertFalse(needs_recovery('no-skill', {'methods': {'no-skill/'+TASK: {'status': 'blocked'}}}))


if __name__ == '__main__':
    unittest.main()
