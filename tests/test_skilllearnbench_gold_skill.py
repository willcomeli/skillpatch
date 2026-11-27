"""Gold control tests use synthetic tasks only, with no paid or Docker calls."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import skilllearnbench_gold_skill as gold
from scripts.skilllearnbench import experiment as exp
from excutor.executor_adapter.storage import tree_hashes, write_json
from tests import test_skilllearnbench_experiment as fixtures


class GoldBaselineTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.OrchestrationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        for family in ['alpha', 'beta']:
            (fixture.root/'skills'/family/'reference/SKILL.md').write_text(
                '---\nname: reference\ndescription: Original skill\n---\nOriginal '+family)
        self.plan = exp.build_plan(fixture.cfg, methods=('skillopt',), concurrency=1, baseline_workers=2)
        self.env = fixture.env
        self.plan['runtime_identity'] = {name: self.env[name] for name in self.env if name != 'METHOD_API_KEY' and name != 'EXECUTION_API_KEY'}
        self.output = fixture.root/'gold-run'
        self.output.mkdir()
        write_json(self.output/'plan.json', self.plan)
        write_json(self.output/'run-status.json', {'status': 'running', 'methods': {'skillopt': {'status': 'completed'}}})
        self.calls = []
        self.original = (self.output/'plan.json').read_bytes()
        self.original_skills = tree_hashes(fixture.root/'skills')

    def _testing(self, job, environment):
        self.assertEqual(job['phase'], 'test')
        self.assertEqual(job['method'], 'gold-skill')
        self.assertEqual(Path(job['skills_dir'], 'reference/SKILL.md').read_bytes(),
                         Path(self.fixture.root/'skills'/job['family']/'reference/SKILL.md').read_bytes())
        self.assertFalse(job['frozen_skill']['training'])
        self.assertEqual(job['frozen_skill']['validation_ids'], [])
        self.calls.append(job['id'])
        score = float(job['family'] == 'alpha')
        archive = Path(job['output'])/'execution'
        archive.mkdir()
        write_json(archive/'official-score.json', {'reward': score})
        return {'status': 'completed', 'archive': str(archive), 'score': score}

    def execute(self, **kwargs):
        with patch('concurrent.futures.ProcessPoolExecutor', ThreadPoolExecutor), \
             patch.object(exp, 'handler', return_value=self._testing):
            return gold.run(self.output, self.env, **kwargs)

    def test_exact_gold_complete_split_macro_score_and_no_learning(self):
        result = self.execute()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.calls, self.plan['splits']['test'])
        summary = exp.read(self.output/'methods/gold-skill/summary.json')['gold-skill']
        self.assertEqual(summary['accuracy'], 0.5)
        self.assertEqual(summary['scored'], 5)
        self.assertEqual((self.output/'plan.json').read_bytes(), self.original)
        self.assertEqual(tree_hashes(self.fixture.root/'skills'), self.original_skills)
        state = exp.read(self.output/'methods/gold-skill/result.json')
        self.assertEqual(state['methods'], {})
        self.assertEqual(state['baselines'], {})
        compared = exp.read(self.output/'comparison-with-gold-skill.json')
        self.assertEqual(compared['methods']['gold-skill']['accuracy'], 0.5)

    def test_preparation_never_calls_model_or_executor(self):
        with patch.object(gold, 'invoke', side_effect=AssertionError('No execution')):
            status = gold.run(self.output, self.env, prepare_only=True)
        self.assertEqual(status['status'], 'prepared')
        self.assertEqual(status['scored'], 0)
        self.assertEqual(len(exp.read(self.output/'methods/gold-skill/result.json')['frozen_skills']), 2)

    def test_waiting_does_not_steal_pending_main_baseline_slot(self):
        write_json(self.output/'run-status.json', {'methods': {'skillopt': {'status': 'pending'}}})
        def release(seconds):
            self.assertEqual(seconds, 5)
            self.assertEqual(self.calls, [])
            write_json(self.output/'run-status.json', {'methods': {'skillopt': {'status': 'running'}}})
        with patch.object(gold.time, 'sleep', side_effect=release) as sleep:
            self.execute()
        sleep.assert_called_once()
        self.assertFalse(gold.slot_available({'methods': {'a': {'status': 'running'}, 'b': {'status': 'running'}}}, 2))

    def test_completed_instances_are_verified_and_not_executed_again(self):
        self.execute()
        self.execute()
        self.assertEqual(len(self.calls), 5)
        archive = exp.read(self.output/'methods/gold-skill/result.json')['tests']['gold-skill/alpha-1']['archive']
        Path(archive, 'official-score.json').write_text('tampered')
        with self.assertRaises(ValueError):
            self.execute()

    def test_recovery_keeps_its_baseline_slot(self):
        for status in ['recovering', 'recovering_training', 'repairing_tests',
                       'recovery_needs_inspection', 'training_recovery_needs_inspection']:
            with self.subTest(status=status):
                self.assertFalse(gold.slot_available({'methods': {
                    'evoskill': {'status': status},
                    'skillaligner': {'status': 'running'}}}, 2))
        self.assertTrue(gold.slot_available({'methods': {
            'trace2skill': {'status': 'access_retry_needs_inspection'},
            'evoskill': {'status': 'training_recovery_needs_inspection'},
            'skillaligner': {'status': 'completed'}}}, 2))

    def test_changed_frozen_gold_is_rejected(self):
        gold.run(self.output, self.env, prepare_only=True)
        Path(self.output/'methods/gold-skill/frozen_skills/alpha/pack/reference/SKILL.md').write_text('changed')
        with patch.object(gold, 'invoke') as invoke, self.assertRaises(ValueError):
            gold.run(self.output, self.env)
        invoke.assert_not_called()

    def test_invalid_score_never_becomes_zero_or_full_accuracy(self):
        original = self._testing
        def invalid(job, environment):
            result = original(job, environment)
            if job['id'] == 'alpha-1':
                result['score'] = float('nan')
            return result
        with patch('concurrent.futures.ProcessPoolExecutor', ThreadPoolExecutor), \
             patch.object(exp, 'handler', return_value=invalid):
            result = gold.run(self.output, self.env)
        self.assertEqual(result['status'], 'completed_with_errors')
        summary = exp.read(self.output/'methods/gold-skill/summary.json')['gold-skill']
        self.assertIsNone(summary['accuracy'])
        self.assertEqual(summary['scored'], 4)

    def test_compiled_bytecode_does_not_change_budget_binding(self):
        bundle = self.fixture.root/'budget-bundle'
        bundle.mkdir()
        (bundle/'launcher.py').write_text('# copied source')
        before = gold.bundle_hashes(bundle)
        (bundle/'__pycache__').mkdir()
        (bundle/'__pycache__/launcher.pyc').write_bytes(b'compiled')
        self.assertEqual(gold.bundle_hashes(bundle), before)


if __name__ == '__main__':
    unittest.main()
