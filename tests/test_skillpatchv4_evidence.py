"""Evidence must survive actual localization/induction calls and cache boundaries."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.test_skillpatchv4 import FakeRuntime, FakeExecutor, trace
from tests import test_skillpatchv4_adapters as adapters
from tests.test_skillpatchv4_adapters import REF, RAW, write
from method.skillpatchv4.schemas import TraceFeedback, FeedbackCheck, Alignment, ReferenceSelection, digest
from method.skillpatchv4.skill import parse_skill
from method.skillpatchv4.pipeline import evolve_skill
from method.skillpatchv4.execution import read_native_trace, NativeTaskExecutor, file_hash
from method.skillpatchv4.localization import localize_failures, compact_trace
from method.skillpatchv4.feedback import trace_feedback
from excutor.appworld_runners.feedback import training_checks


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.skill = parse_skill('# Core\n\n1. Inspect and verify.\n', 'skill')

    def test_all_reruns_diagnosis_and_checks_reach_all_induction_stages(self):
        class Runtime(FakeRuntime):
            def ask(self, role, materials, model):
                value = super().ask(role, materials, model)
                if role == 'localize':
                    return value.model_copy(update={'note': 'Inspect the mismatched set, not elapsed time.',
                        'uncertainty': ('Cross-task reference has different requirements.',)})
                return value
        feedback = TraceFeedback(availability='checks', checks=(FeedbackCheck(
            check_id='duration', description='Duration is sufficient', passed=True),))
        original = trace().model_copy(update={'feedback': feedback})
        runtime = Runtime(FakeExecutor(reference=(False, False)))
        evolve_skill(self.skill, [original, trace('s', True)], runtime, self.root)
        locate = next(m for role, m in runtime.calls if role == 'localize')
        self.assertEqual([t['success'] for t in locate['reruns']], [False, False])
        self.assertEqual(len({t['trace_id'] for t in locate['reruns']}), 2)
        for role in ('induce_patch', 'propose_cases', 'calibrate_patch'):
            materials = next(m for name, m in runtime.calls if name == role)
            pair = materials['evidence']['pairs'][0]
            self.assertEqual(len(pair['reruns']), 2)
            self.assertEqual(pair['original']['feedback']['checks'][0]['check_id'], 'duration')
            self.assertIn('mismatched set', pair['diagnosis']['note'])
            self.assertTrue(pair['diagnosis']['uncertainty'])
            self.assertEqual(pair['references'][0]['task_id'], 's')
            self.assertEqual(materials['evidence']['skill_context'], self.skill.raw_text)

    def test_failed_then_successful_reruns_both_survive(self):
        runtime = FakeRuntime(FakeExecutor(reference=(False, True)))
        bundles = localize_failures(self.skill, [trace()], runtime, self.root)
        self.assertEqual([t.success for t in bundles[0].pairs[0].reruns], [False, True])
        self.assertEqual(bundles[0].source_task_ids, ('f',))

    def test_reference_typo_retries_with_exact_source_ids(self):
        runtime = FakeRuntime(FakeExecutor(reference=(False, False)));ask = runtime.ask
        successful = trace('s', True)
        def recover(role, materials, model):
            result = ask(role, materials, model)
            if role == 'select_references' and 'validation_feedback' not in materials:
                return ReferenceSelection(trace_ids=('t_typo',))
            return result
        runtime.ask = recover
        bundles = localize_failures(self.skill, [trace(), successful], runtime, self.root)
        self.assertEqual(bundles[0].pairs[0].references[0].trace_id, successful.trace_id)
        calls = [m for role, m in runtime.calls if role == 'select_references']
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]['reruns'], calls[1]['reruns'])
        self.assertIn(successful.trace_id, calls[1]['validation_feedback'])

    def test_repeated_invalid_reference_selection_stops(self):
        runtime = FakeRuntime(FakeExecutor(reference=(False, False)));ask = runtime.ask
        def bad(role, materials, model):
            result = ask(role, materials, model)
            return ReferenceSelection(trace_ids=('invented',)) if role == 'select_references' else result
        runtime.ask = bad
        with self.assertRaisesRegex(ValueError, 'Reference selector'):
            localize_failures(self.skill, [trace(), trace('s', True)], runtime, self.root)
        self.assertEqual(len(list(self.root.glob('*/reference_validation_error-*.json'))), 3)
        self.assertFalse(list(self.root.glob('*/alignment.json')))

    def test_citations_are_bound_to_supplied_trace_and_check(self):
        for field, value in [('feedback_refs', [{'trace_id': 't_f', 'check_id': 'invented'}]),
                             ('evidence_windows', [{'trace_id': 'unknown', 'bounds': [1, 1]}])]:
            with self.subTest(field=field), TemporaryDirectory() as folder:
                runtime = FakeRuntime()
                ask = runtime.ask
                def bad(role, materials, model):
                    result = ask(role, materials, model)
                    return Alignment.model_validate({**result.model_dump(), field: value}) if role == 'localize' else result
                runtime.ask = bad
                with self.assertRaises(ValueError):
                    localize_failures(self.skill, [trace()], runtime, Path(folder))
                self.assertFalse(list(Path(folder).glob('*/alignment.json')))
                self.assertEqual(len(list(Path(folder).glob('*/alignment_validation_error-*.json'))), 3)

    def test_invalid_check_id_is_corrected_by_model_with_original_evidence(self):
        feedback = TraceFeedback(availability='checks', checks=(FeedbackCheck(
            check_id='check_exact', description='Song set matches', passed=False),))
        original = trace().model_copy(update={'feedback': feedback})
        runtime = FakeRuntime();ask = runtime.ask
        def recover(role, materials, model):
            result = ask(role, materials, model)
            if role == 'localize':
                check_id = 'check_exact' if 'validation_feedback' in materials else 'check_exct'
                return Alignment.model_validate({**result.model_dump(), 'feedback_refs': [
                    {'trace_id': original.trace_id, 'check_id': check_id}]})
            return result
        runtime.ask = recover
        bundles = localize_failures(self.skill, [original], runtime, self.root)
        self.assertEqual(bundles[0].pairs[0].diagnosis.feedback_refs[0].check_id, 'check_exact')
        calls = [m for role, m in runtime.calls if role == 'localize']
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]['failed'], calls[1]['failed'])
        self.assertEqual(calls[0]['reruns'], calls[1]['reruns'])
        self.assertIn('check_exct', calls[1]['validation_feedback'])
        self.assertIn('check_exact', calls[1]['validation_feedback'])
        saved = json.loads(next(self.root.glob('*/alignment_validation_error-*.json')).read_text())
        self.assertEqual(saved['alignment']['feedback_refs'][0]['check_id'], 'check_exct')

    def test_invalid_primary_window_is_not_published(self):
        runtime = FakeRuntime();ask = runtime.ask
        def bad(role, materials, model):
            result = ask(role, materials, model)
            return result.model_copy(update={'fail_window': (1, 9999)}) if role == 'localize' else result
        runtime.ask = bad
        with self.assertRaisesRegex(ValueError, 'outside'):
            localize_failures(self.skill, [trace()], runtime, self.root)
        self.assertFalse(list(self.root.glob('*/alignment.json')))

    def test_native_step_scores_nulls_and_execution_flags_survive(self):
        raw = {'dataset': 'scienceworld', 'task_id': 'train_a', 'instruction': 'Inspect',
            'success': False, 'score': .4, 'steps': 2, 'max_steps': 2, 'retrieved_memory_text': RAW,
            'trajectory': [{'action': 'look', 'observation': 'before', 'next_observation': 'after',
                'score_before': None, 'score_after': .4, 'score_delta': None, 'done': False, 'bad_step': False},
                {'action': 'wait', 'observation': 'after', 'next_observation': 'unchanged',
                'score_before': .4, 'score_after': .4, 'score_delta': 0., 'done': False}]}
        path = self.root / 'tasks/task.json';write(path, raw)
        result = read_native_trace(path, 'scienceworld', 's', RAW, task_ref={'task_id': 'train_a', 'split': 'train'})
        self.assertIsNone(result.steps[0].score_before)
        self.assertEqual(result.steps[0].score_after, .4)
        self.assertIsNone(result.steps[0].score_delta)
        self.assertEqual(result.steps[1].score_delta, 0.)
        self.assertEqual(result.steps[0].observation_before, 'before')
        self.assertEqual(result.termination_reason, 'step_limit')
        self.assertFalse(result.steps[0].bad_step)

    def test_training_report_loads_descriptions_without_hidden_values(self):
        archive = self.root / 'tasks/task.json'
        report = self.root / 'appworld_runtime/experiments/outputs/run/tasks/task_a/evaluation/report.md'
        report.parent.mkdir(parents=True)
        report.write_text('>> Passed Requirement\nDuration is sufficient.\n'
            '── Fails ──\n>> Failed Requirement\nSong set matches.\n```python\nSECRET_CODE\n```\nAssertionError SECRET_TARGET')
        raw = {'dataset': 'appworld', 'task_id': 'task_a', 'success': False,
               'evaluation_summary': {'num_tests': 2, 'passed_tests': 1, 'failed_tests': 1}}
        write(archive, raw)
        value = trace_feedback(raw, archive, 'train')
        self.assertEqual(len(value.checks), 2)
        self.assertNotIn('SECRET', value.model_dump_json())
        self.assertEqual(value.source_sha256, file_hash(report))
        # Test data is never read, even if a detailed report is present beside it.
        self.assertEqual(trace_feedback(raw, archive, 'test_normal').availability, 'unavailable')
        raw['evaluation_summary']['passed_tests'] = 2
        with self.assertRaises(ValueError): trace_feedback(raw, archive, 'train')

    def test_stable_check_ids_do_not_depend_on_status_order_or_traceback(self):
        a = training_checks({'passes': [{'requirement': 'Duration  is sufficient'}],
            'failures': [{'requirement': 'Song set matches', 'trace': 'HIDDEN'}]})
        b = training_checks({'passes': [{'requirement': 'Song set matches'}],
            'failures': [{'requirement': 'Duration is sufficient', 'trace': 'OTHER HIDDEN'}]})
        self.assertEqual([r['check_id'] for r in a], [r['check_id'] for r in b])
        self.assertNotIn('HIDDEN', json.dumps(a + b))

    def test_cropping_keeps_score_and_marks_missing_middle(self):
        t = trace();s = t.steps[0].model_copy(update={'observation': 'START' + 'x' * 300 + 'END',
                                                   'score_delta': .3})
        result = compact_trace(t.model_copy(update={'steps': (s,)}), 100)['steps'][0]
        self.assertTrue(result['observation_truncated'])
        self.assertIn('START', result['observation']);self.assertIn('END', result['observation'])
        self.assertEqual(result['score_delta'], .3)

    def test_legacy_bundle_and_changed_source_evidence_are_not_reused(self):
        write(self.root / 'localization/bundles.json', [])
        with self.assertRaisesRegex(ValueError, 'Legacy'):
            evolve_skill(self.skill, [trace()], FakeRuntime(), self.root)
        (self.root / 'localization/bundles.json').unlink()
        runtime = FakeRuntime();evolve_skill(self.skill, [trace()], runtime, self.root)
        with self.assertRaisesRegex(ValueError, 'Immutable'):
            evolve_skill(self.skill, [trace().model_copy(update={'score': .3})], runtime, self.root)

    def test_test_trajectories_are_rejected_before_localization(self):
        runtime = FakeRuntime()
        with self.assertRaisesRegex(ValueError, 'training'):
            localize_failures(self.skill, [trace().model_copy(update={'split': 'test'})], runtime, self.root)
        self.assertEqual(runtime.execution.calls, [])


class ReferenceImportTests(unittest.TestCase):
    config = adapters.V4AdapterTests.config
    fake_execution = adapters.V4AdapterTests.fake_execution
    def test_import_reuses_verified_failure_without_model_or_environment(self):
        from method.skillpatchv4.reference_import import import_references
        from method.skillpatchv4.experiment import effective_native
        with TemporaryDirectory() as folder:
            root = Path(folder);old = root / 'old';new = root / 'new'
            original = old / 'inputs/initial_skill/SKILL.md';original.parent.mkdir(parents=True);original.write_text(RAW)
            target_skill = new / 'inputs/initial_skill/SKILL.md';target_skill.parent.mkdir(parents=True);target_skill.write_text(RAW)
            cfg = self.config(root)
            executor = NativeTaskExecutor(cfg, [REF], {}, old / 'optimization/executions', 'skill')
            key = 'reference/' + REF['task_id'] + '/01'
            with patch('excutor.runner_common.launcher.run_native', side_effect=self.fake_execution):
                expected = executor.run_task(REF['task_id'], RAW, run_key=key)
            plan = {'benchmark': 'appworld', 'execution_settings': effective_native(cfg, {}),
                    'input_hashes': {'initial_skill/SKILL.md': file_hash(original)}}
            write(old / 'plan.json', plan);write(new / 'plan.json', plan)
            target = NativeTaskExecutor(cfg, [REF], {}, new / 'optimization/executions', 'skill')
            runtime = SimpleNamespace(execution=target)
            with patch('method.skillpatchv4.reference_import.runtime', return_value=(plan, runtime, lambda **_: None)), \
                 patch('excutor.runner_common.launcher.run_native', side_effect=AssertionError('must not execute')):
                self.assertEqual(import_references(old, new), 1)
                actual = target.run_task(REF['task_id'], RAW, run_key=key)
                self.assertEqual(actual, expected)
                source_state = Path(expected.source_path).parent.parent / 'result.json'
                source_state.write_text('{}')
                with self.assertRaises(ValueError): target.run_task(REF['task_id'], RAW, run_key=key)


if __name__ == '__main__':
    unittest.main()
