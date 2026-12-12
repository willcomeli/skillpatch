"""Regression coverage for the two failures observed in the first live v4 run."""
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

from method.skillpatchv4.induction import induce_patches, calibrate_once
from method.skillpatchv4.localization import evidence_materials
from method.skillpatchv4.config import LocalizationSettings
from method.skillpatchv4.schemas import (AnchorEvidence, EvidencePair, Window,
    TrajectoryStep, ProbeInput, HistoryStep, Patch, ContrastiveCase, CaseObservation, CalibrationOutput)
from method.skillpatchv4.datasets.appworld import probe


def evidence():
    def window(task, success):
        return Window(trace_id='t_' + task, task_id=task, task_query='Observe the object',
            selected_range=(1, 1), steps=(TrajectoryStep(step_idx=1, action='look', observation='object'),),
            success=success)
    return AnchorEvidence(anchor_id='c_01', anchor_text='Observe before acting.',
        pairs=(EvidencePair(failed=window('failed-task', False),
                            successful=window('successful-reference', True), reference_type='cross_task'),))


class OutputRecoveryTests(unittest.TestCase):
    def runtime(self, sources):
        runtime = SimpleNamespace(calls=[], settings=SimpleNamespace(localization=LocalizationSettings()))
        def ask(role, materials, model):
            runtime.calls.append((role, materials))
            ids = sources[min(len(runtime.calls) - 1, len(sources) - 1)]
            return model.model_validate({'patches': [{'clarification': 'Observe first.',
                'example': 'Inspect the vessel.', 'source_task_ids': ids}]})
        runtime.ask = ask
        return runtime

    def test_success_reference_as_source_is_repaired_without_silently_dropping_ids(self):
        run = self.runtime([['failed-task', 'successful-reference'], ['failed-task']])
        result = induce_patches(evidence(), run)
        self.assertEqual(result[0].source_task_ids, ('failed-task',))
        self.assertEqual(len(run.calls), 2)
        feedback = run.calls[1][1]['validation_feedback']
        self.assertEqual(feedback['allowed_source_task_ids'], ['failed-task'])
        self.assertIn('successful-reference', feedback['previous_response']['patches'][0]['source_task_ids'])

    def test_invalid_sources_stop_after_two_repairs(self):
        run = self.runtime([['successful-reference']])
        with self.assertRaisesRegex(ValueError, 'after two correction'):
            induce_patches(evidence(), run)
        self.assertEqual(len(run.calls), 3)
        self.assertEqual(run.calls[-1][1]['validation_feedback']['correction_attempt'], 2)

    def test_duplicate_sources_are_repaired(self):
        run = self.runtime([['failed-task', 'failed-task'], ['failed-task']])
        self.assertEqual(induce_patches(evidence(), run)[0].source_task_ids, ('failed-task',))
        self.assertEqual(len(run.calls), 2)

    def test_valid_request_uses_the_frozen_evidence_view(self):
        run = self.runtime([['failed-task']]); bundle = evidence()
        induce_patches(bundle, run)
        self.assertEqual(run.calls, [('induce_patch', {'evidence': evidence_materials(bundle, 1200)})])

    def test_appworld_newline_difference_preserves_exact_tool_output_and_code(self):
        output = 'Get song details.\nRequired parameter: song_id (integer).'
        code = 'if ready:\n    print(song_id)'
        data = ProbeInput(task='Inspect a song', observation=output.replace('\n', ' '),
            history=(HistoryStep(action=code, next_observation=output),))
        cfg = SimpleNamespace(runner_options={'action_history_length': 8, 'max_steps': 100})
        with patch('method.skillpatchv4.datasets.appworld.AppWorldActionAgent') as agent:
            agent.return_value.act.return_value = {'action': 'pass'}
            probe(Mock(), data, 'Core Skill', cfg)
            args, kwargs = agent.return_value.act.call_args
            self.assertEqual(args[1]['observation'], output)
            self.assertEqual(kwargs['recent_history'][0]['next_observation'], output)
            self.assertEqual(kwargs['recent_history'][0]['action'], code)

    def test_appworld_summary_cannot_replace_the_actual_tool_output(self):
        data = ProbeInput(task='Inspect a song', observation='duration: 123',
            history=(HistoryStep(action='print(duration)', next_observation='duration: 321'),))
        with patch('method.skillpatchv4.datasets.appworld.AppWorldActionAgent') as agent:
            agent.return_value.act.return_value = {'action': 'pass'}
            probe(Mock(), data, 'Core Skill', SimpleNamespace(runner_options={}))
            args, kwargs = agent.return_value.act.call_args
            self.assertEqual(args[1]['observation'], 'duration: 321')
            self.assertEqual(kwargs['recent_history'][0]['next_observation'], 'duration: 321')

    def test_appworld_calibration_uses_the_same_tool_history_as_execution(self):
        data = ProbeInput(task='Inspect a song', observation='UNSEEN PROPOSER SUMMARY',
            history=(HistoryStep(action='print(duration)', next_observation='duration: 321'),))
        case = ContrastiveCase(case_id='case1', type='INV', input=data,
            expected_behavior='Inspect the duration.', changed_condition='Another song.')
        initial = Patch(patch_id='p1', anchor_id='c_01', source_task_ids=('failed-task',),
            clarification='Observe first.', example='Inspect the vessel.')
        result = CalibrationOutput(clarification='Observe first.', example='Inspect the vessel.', rationale='Consistent.')
        run = SimpleNamespace(settings=SimpleNamespace(benchmark='appworld', localization=LocalizationSettings()),
                              ask=Mock(return_value=result))
        calibrate_once(evidence(), initial, [case],
            [CaseObservation(case_id='case1', thought='', action='print(duration)')], run)
        material = run.ask.call_args.args[1]
        self.assertEqual(material['cases'][0]['input']['observation'], 'duration: 321')
        self.assertNotIn('UNSEEN PROPOSER SUMMARY', str(material))
        self.assertEqual(case.input.observation, 'UNSEEN PROPOSER SUMMARY')
        run.ask.assert_called_once()


if __name__ == '__main__':
    unittest.main()
