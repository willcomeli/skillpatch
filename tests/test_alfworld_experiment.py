"""Protect split isolation, initialization and scored checkpoint semantics."""
import json
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from scripts.alfworld import protocol, runtime, methods


class AlfWorldExperimentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.alfworld = self.root / 'alfworld'
        (self.alfworld / 'configs').mkdir(parents=True)
        (self.alfworld / 'configs/base_config.yaml').write_text('env: {type: AlfredTWEnv}\n')
        for split in ('train', 'valid_seen', 'valid_unseen', 'valid_train'):
            for index in range(96):
                folder = self.data / 'json_2.1.1' / split / f'task-{index}'
                folder.mkdir(parents=True)
                (folder / 'game.tw-pddl').write_text(json.dumps(
                    {'solvable': True, 'walkthrough': ['PRIVATE_SOLUTION']}))
                (folder / 'traj_data.json').write_text(json.dumps(
                    {'task_type': list(protocol.eviskill_builder().TASK_TYPES)[index // 16], 'plan': 'PRIVATE_EXPERT_PLAN'}))
        self.environment = {'ALFWORLD_DATA': str(self.data), 'ALFWORLD_PATH': str(self.alfworld),
                            'EXECUTION_MODEL': 'execution-fixture', 'METHOD_MODEL': 'method-fixture',
                            'EXECUTION_BASE_URL': 'https://execution.invalid/v1',
                            'METHOD_BASE_URL': 'https://method.invalid/v1'}
        self.output = self.root / 'experiment'

    def prepare(self, **kwargs):
        return protocol.prepare(self.output, self.environment, **kwargs)

    def test_eviskill_splits_shared_donor_and_no_private_solution_exports(self):
        plan = self.prepare()
        self.assertEqual(plan['counts'], {'train': 96, 'val': 48, 'test': 96})
        self.assertEqual(plan['profile'], 'full')
        initial = self.output / 'inputs/initial_skill/SKILL.md'
        self.assertEqual(initial.read_bytes(), protocol.INITIAL.read_bytes())
        entries = protocol.read(self.output / 'inputs/manifest.json')
        self.assertEqual(len({row['id'] for row in entries}), 240)
        self.assertEqual(len({row['task_ref']['gamefile'] for row in entries}), 240)
        exported = json.dumps(entries)
        self.assertNotIn('valid_train', exported)
        self.assertNotIn('PRIVATE_SOLUTION', exported)
        self.assertNotIn('PRIVATE_EXPERT_PLAN', exported)
        from method_input_adapters.execution import load_tasks
        self.assertEqual(len(load_tasks(self.output / 'inputs/manifest.json')), 240)
        self.assertTrue(protocol.verify(self.output, self.environment))

    def test_explicit_subset_cannot_be_reported_as_full(self):
        plan = self.prepare(limits={'train': 1, 'val': 1, 'test': 1})
        self.assertEqual(plan['profile'], 'subset')
        self.assertEqual(plan['counts'], {'train': 1, 'val': 1, 'test': 1})

    def test_script_execution_policy_preserves_environment_and_retry_settings(self):
        self.prepare()
        import tomllib
        for name in ('execution.toml', 'no-skill.toml'):
            config = tomllib.loads((self.output / 'inputs' / name).read_text())
            self.assertIs(config['agent']['max_tokens'], False)
            self.assertNotIn('timeout_sec', config['runtime'])
            self.assertEqual(config['runtime']['runner_options']['max_steps'], 2147483647)
            effective = runtime.execution_config(self.output / 'inputs' / name, self.environment)
            self.assertIsNone(effective.max_tokens)
            self.assertIsNone(effective.timeout_sec)
            self.assertEqual(config['agent']['max_retries'], 3)
        self.assertEqual((self.output / 'inputs/environment.yaml').read_bytes(),
                         (self.alfworld / 'configs/base_config.yaml').read_bytes())

    def test_method_bridge_passes_same_policy_to_unchanged_executor(self):
        self.prepare()
        entry = protocol.read(self.output / 'inputs/train.json')[0]
        folder = self.output / 'bridge'
        source = self.root / 'fixture-result.json'
        state = {'status': 'completed', 'task_results': [str(source)]}
        with patch('excutor.runner_common.launcher.run_native', return_value=state) as run:
            self.assertEqual(runtime.ExperimentBridge(self.environment).run(entry, 'skill', folder), source)
        config = run.call_args.args[0]
        self.assertIsNone(config.timeout_sec)
        self.assertIsNone(config.max_tokens)
        self.assertEqual(config.runner_options['max_steps'], 2147483647)
        self.assertEqual(config.max_retries, 3)

    def test_unsolvable_games_excluded_and_missing_split_rejected(self):
        game = next((self.data / 'json_2.1.1/train').rglob('game.tw-pddl'))
        game.write_text('{"solvable":false}')
        self.assertEqual(len(protocol.discover_full(self.data)['train']), 95)
        with self.assertRaises(ValueError):
            protocol.discover(self.root / 'missing')

    def test_existing_plan_and_changed_initial_or_models_cannot_resume(self):
        self.prepare()
        with self.assertRaises(ValueError):
            self.prepare()
        with self.assertRaises(ValueError):
            protocol.verify(self.output, {**self.environment, 'EXECUTION_MODEL': 'different'})
        with self.assertRaises(ValueError):
            protocol.verify(self.output, {**self.environment, 'METHOD_BASE_URL': 'https://different.invalid/v1'})
        (self.output / 'inputs/initial_skill/SKILL.md').write_text('modified')
        with self.assertRaises(ValueError):
            protocol.verify(self.output, self.environment)

    def archive(self, path, entry, *, score=0.0):
        protocol.save(path, {'dataset': 'alfworld', 'task_id': entry['id'],
            'gamefile': entry['task_ref']['gamefile'], 'instruction': 'Put an apple on a table.',
            'success': score == 1, 'score': score, 'steps': 1,
            'trajectory': [{'step': 0, 'observation': 'An apple.', 'action': 'look',
                            'next_observation': 'An apple.', 'score': score, 'done': True}]})
        return path

    def test_scored_failure_is_valid_cached_result_and_changed_skill_rejected(self):
        self.prepare()
        entry = protocol.read(self.output / 'inputs/train.json')[0]
        calls = []
        def native(config, folder, environment, **kwargs):
            self.assertIsNone(config.timeout_sec)
            self.assertIsNone(config.max_tokens)
            self.assertEqual(config.runner_options['max_steps'], 2147483647)
            calls.append(config)
            source = self.archive(folder / 'tasks/task_000001.json', entry)
            state = {'status': 'completed', 'task_results': [str(source)], 'errors': []}
            protocol.save(folder / 'result.json', state)
            return state
        target = self.output / 'checkpoints/task'
        with patch('excutor.runner_common.launcher.run_native', side_effect=native):
            first = runtime.execute(entry, 'same skill', target, self.environment)
            self.assertEqual(first, runtime.execute(entry, 'same skill', target, self.environment))
            with self.assertRaises(ValueError):
                runtime.execute(entry, 'different skill', target, self.environment)
        self.assertEqual(len(calls), 1)
        self.assertFalse(protocol.read(first)['success'])
        Path(first).write_text('{}')
        with self.assertRaises(ValueError):
            runtime.execute(entry, 'same skill', target, self.environment)

    def test_infrastructure_failure_is_not_cached_as_zero(self):
        self.prepare()
        entry = protocol.read(self.output / 'inputs/train.json')[0]
        folder = self.output / 'broken'
        with patch('excutor.runner_common.launcher.run_native', return_value={
                   'status': 'failed', 'errors': ['Unauthorized'], 'task_results': []}):
            with self.assertRaises(RuntimeError):
                runtime.execute(entry, 'skill', folder, self.environment)
        self.assertFalse((folder / 'completed.json').exists())

    def test_no_skill_delivers_none_and_evaluates_only_held_out_test(self):
        self.prepare()
        with patch('scripts.alfworld.methods.evaluate', return_value={'status': 'completed'}) as evaluate:
            methods.run('no-skill', self.output, self.environment)
        entries, skill, *_ = evaluate.call_args.args
        self.assertIsNone(skill)
        self.assertEqual({entry['split'] for entry in entries}, {'test'})

    def test_learned_method_final_test_does_not_receive_training_or_validation(self):
        self.prepare()
        selected = str(self.output / 'inputs/initial_skill/SKILL.md')
        with patch('scripts.alfworld.methods.skillopt', return_value={'skill': selected}), \
             patch('scripts.alfworld.methods.evaluate', return_value={'status': 'completed'}) as evaluate:
            methods.run('skillopt', self.output, self.environment)
        self.assertEqual({entry['split'] for entry in evaluate.call_args.args[0]}, {'test'})

    def test_skillpatch_freezes_generated_patch_without_validation(self):
        self.prepare()
        original = methods.initial_skill(self.output)
        item = SimpleNamespace(context_id='initial', text=original)
        candidate = SimpleNamespace(patch_id='patch-1', when_to_use='fixture',
            how_to_interpret='fixture', target=SimpleNamespace(
                skill_ref='initial', quote=original, scope='fixture'))
        source = SimpleNamespace(context=SimpleNamespace(items=[item]))
        stage_results = [({'status': 'completed'}, self.root / 'diagnosis'),
                         ({'status': 'generated', 'patch_path': str(self.root / 'patch.json')},
                          self.root / 'generation')]
        with ExitStack() as mocks:
            mocks.enter_context(patch('scripts.alfworld.methods.collect',
                return_value={'rows': [{'id': 'train-fixture', 'source': str(self.root / 'trace.json')}]}))
            mocks.enter_context(patch('scripts.alfworld.methods.stage', side_effect=stage_results))
            mocks.enter_context(patch('set_up.appworld_experiments.issue_ids', return_value=['issue-1']))
            mocks.enter_context(patch('method.skillpatch.patch_generation.source.load_patch',
                                     return_value=(candidate, source, None)))
            mocks.enter_context(patch('method.skillpatch.patch_consolidation.source.bind_target',
                                     return_value={'target_id': 'target-1'}))
            sidecars = mocks.enter_context(patch('excutor.excutor_runners.patch_sidecars.write_sidecars'))
            mocks.enter_context(patch('scripts.alfworld.methods.evaluate',
                                     side_effect=AssertionError('SkillPatch must not evaluate validation')))
            mocks.enter_context(patch('scripts.alfworld.methods.partitions',
                                     side_effect=AssertionError('SkillPatch must not read validation')))
            selected = methods.skillpatch(self.output, self.environment)
        self.assertEqual(Path(selected['patch_dir']), self.output / 'methods/skillpatch/candidate')
        sidecars.assert_called_once()
        self.assertFalse((self.output / 'methods/skillpatch/selection.json').exists())

    def test_boundary_pipeline_delivers_merged_note_example_with_frozen_prompts(self):
        from excutor.excutor_runners.patch_sidecars import load_sidecars
        self.prepare(workers=10, skillpatch_induction='boundary-aware')
        self.assertEqual(methods.execution_options(self.output)['workers'], 10)
        protocol.verify(self.output, self.environment)
        original = methods.initial_skill(self.output)
        target = SimpleNamespace(skill_ref='initial', quote=original, scope='whole_skill')
        source = SimpleNamespace(context=SimpleNamespace(items=[
            SimpleNamespace(context_id='initial', text=original)]))
        patches = [SimpleNamespace(patch_id=f'patch-{i}', note='note', example='example', target=target)
                   for i in range(2)]
        def staged(folder, operation, allowed):
            path = Path(folder) / 'attempt-000001'
            return operation(path), path
        def generation(diagnostic, issue, config, path, environment, **kwargs):
            self.assertEqual(kwargs['induction'], 'boundary-aware')
            prompts = config.induction_prompts(environment)
            self.assertTrue(all(p.is_relative_to(self.output / 'inputs') for p in prompts.values()))
            return {'status': 'generated', 'patch_path': str(path / 'generation/patch.json')}
        def consolidate(existing, incoming, skill_key, config, path, environment, **kwargs):
            resolved = config.proposal_config(environment, patch_format='note_example_v1')
            self.assertEqual(resolved.prompt_path,
                             self.output / 'inputs/boundary_aware/patch_consolidation.md')
            protocol.save(path / 'proposal/proposal.json', {'proposal': {
                'action': 'merge', 'note': 'merged note', 'example': 'merged example'}})
            return {'status': 'proposed'}
        with ExitStack() as mocks:
            mocks.enter_context(patch('scripts.alfworld.methods.collect', return_value={'rows': [
                {'id': f'train-{i}', 'source': 'fixture.json'} for i in range(2)]}))
            mocks.enter_context(patch('scripts.alfworld.methods.stage', side_effect=staged))
            mocks.enter_context(patch('method.skillpatch.patch_diagnosis.discovery.run_discovery',
                                     return_value={'status': 'completed'}))
            mocks.enter_context(patch('set_up.appworld_experiments.issue_ids', return_value=['issue']))
            mocks.enter_context(patch('method.skillpatch.patch_generation.pipeline.run_stage2',
                                     side_effect=generation))
            mocks.enter_context(patch('method.skillpatch.patch_generation.source.load_patch',
                                     side_effect=[(p, source, None) for p in patches]))
            mocks.enter_context(patch('method.skillpatch.patch_consolidation.source.bind_target',
                                     return_value={'target_id': 'sha256:fixture'}))
            mocks.enter_context(patch('method.skillpatch.patch_consolidation.pipeline.run_consolidation',
                                     side_effect=consolidate))
            selected = methods.skillpatch(self.output, self.environment)
        pack = Path(selected['patch_dir'])
        manifest = load_sidecars(pack)
        self.assertEqual(manifest['schema_version'], 2)
        self.assertEqual(len(manifest['entries']), 1)
        self.assertEqual(manifest['entries'][0]['note'], 'merged note')
        self.assertEqual((pack / 'SKILL.md').read_text(), original)

    def test_stage_retains_failed_attempt_and_reuses_only_successful_result(self):
        root = self.root / 'stage'
        def fail(path):
            protocol.save(path / 'result.json', {'status': 'failed'})
            return {'status': 'failed'}
        with self.assertRaises(RuntimeError):
            runtime.stage(root, fail, {'completed'})
        self.assertFalse((root / 'completed.json').exists())
        def success(path):
            protocol.save(path / 'result.json', {'status': 'completed'})
            return {'status': 'completed'}
        result, path = runtime.stage(root, success, {'completed'})
        self.assertEqual(path.name, 'attempt-000002')
        with patch('builtins.print'):
            self.assertEqual(runtime.stage(root, lambda p: self.fail('should not rerun'), {'completed'})[0], result)
        protocol.save(path / 'result.json', {'status': 'modified'})
        with self.assertRaises(ValueError):
            runtime.stage(root, success, {'completed'})

    def test_evoskill_workspace_symlink_recorded_but_delivered_skill_symlink_rejected(self):
        def operation(path):
            (path / '.claude/skills').mkdir(parents=True)
            (path / '.agents').mkdir()
            (path / '.agents/skills').symlink_to('../.claude/skills', target_is_directory=True)
            protocol.save(path / 'result.json', {'status': 'completed'})
            return {'status': 'completed'}
        root = self.root / 'workspace-stage'
        result, path = runtime.stage(root, operation, {'completed'})
        self.assertEqual(runtime.stage(root, operation, {'completed'})[0], result)
        with self.assertRaises(ValueError):
            runtime.skill_hashes(path)


if __name__ == '__main__':
    unittest.main()
