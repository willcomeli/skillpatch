"""Synthetic native archives; no model, container, learning or verifier execution."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from tests import test_diagnosis_adapter as fixtures
from scripts.skilllearnbench import bindings,handlers
from excutor.executor_adapter.models import RunRequest
from excutor.executor_adapter.storage import jsonable,tree_hashes
from scripts.skilllearnbench.scoring import usable_scored_execution


class BindingTests(unittest.TestCase):
    def setUp(self):
        fixture=fixtures.DiscoveryContextTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        (fixture.task/'task.md').rename(fixture.task/'instruction.md')
        fixture.result['benchmark']='skilllearnbench'
        fixture.result['prepared']['benchmark']='skilllearnbench'
        fixture.result['prepared']['task_document']=str(fixture.task/'instruction.md')
        fixture.refresh_hashes()
        manifest=json.loads(fixture.manifest_path.read_text());manifest['benchmark']='skilllearnbench'
        fixture.manifest_path.write_text(json.dumps(manifest))
        bindings.install_diagnosis()

    def test_native_identity_and_private_exporters(self):
        source=self.fixture.root
        archive=bindings.load_archive(source)
        self.assertEqual(archive.benchmark,'skilllearnbench')
        self.assertEqual(archive.n_turns,1)
        self.assertNotIn('ORACLE_BODY_MUST_NOT_ENTER_CONTEXT',archive.instruction)
        self.assertEqual(archive.conversation[-1]['role'],'system')
        from method_input_adapters.skillopt import results as original
        original_loader=original.load_archive
        rows=bindings.export_skillopt([source],source.parent/'export-skillopt')
        self.assertEqual(rows[0]['benchmark'],'skilllearnbench')
        self.assertIs(original.load_archive,original_loader)
        from method_input_adapters.trace2skill.results import export_results
        rows=bindings.bind(export_results,load_archive=bindings.load_archive)([source],source.parent/'export-trace')
        self.assertEqual(rows[0]['benchmark'],'skilllearnbench')
        text=Path(rows[0]['log_path']).read_text()
        self.assertNotIn('ORACLE_BODY_MUST_NOT_ENTER_CONTEXT',text)
        self.assertIn('Official verifier feedback',text)

    def test_changed_input_rejected(self):
        (self.fixture.task/'instruction.md').write_text('tampered')
        with self.assertRaises(ValueError):
            bindings.load_archive(self.fixture.root)

    def deadline_fixture(self, reward=0):
        raw = self.fixture.result
        message = 'Agent prompt exceeded wall-clock budget 600s'
        info = {'reason': 'wall_clock_timeout', 'timeout_sec': 600.0,
                'terminal_trajectory_complete': False}
        errors = [{'category': 'agent', 'code': 'timeout', 'message': message},
                  {'category': 'agent', 'code': 'agent_timeout_info', 'message': json.dumps(info)}]
        raw.update(status='timeout', errors=errors)
        raw['execution'].update(status='timeout', trajectory_complete=False, errors=errors)
        raw['execution']['summary'].update(error=message, agent_timeout_info=info)
        raw['feedback'].update(metrics={'reward': reward}, passed=reward == 1)
        self.fixture.save_result()
        return raw

    def test_scored_deadlines_enter_methods_with_original_score_and_evidence(self):
        for reward in (0, 1):
            with self.subTest(reward=reward):
                self.deadline_fixture(reward)
                before = tree_hashes(self.fixture.root)
                archive = bindings.load_archive(self.fixture.root)
                self.assertEqual(archive.score, reward)
                self.assertEqual(archive.success, reward == 1)
                self.assertEqual(archive.n_turns, 1)
                context = bindings.SkillLearnBenchDiagnosisAdapter().build_diagnosis_context(self.fixture.root)
                self.assertEqual(context.evolution_eligibility, 'eligible' if reward == 0 else 'succeeded')
                self.assertEqual(context.task_succeeded, reward == 1)
                self.assertTrue(any('Native agent deadline' in item for item in context.limitations))
                self.assertEqual(tree_hashes(self.fixture.root), before)

    def test_scored_deadline_is_exported_to_skillopt_and_trace2skill(self):
        self.deadline_fixture()
        source = self.fixture.root
        rows = bindings.export_skillopt([source], source.parent/'timeout-skillopt')
        self.assertEqual(rows[0]['benchmark'], 'skilllearnbench')
        from method_input_adapters.trace2skill.results import export_results
        rows = bindings.bind(export_results, load_archive=bindings.load_archive)(
            [source], source.parent/'timeout-trace')
        self.assertIn('Official verifier feedback', Path(rows[0]['log_path']).read_text())

    def test_scored_deadline_reference_and_replay_are_accepted(self):
        raw = self.deadline_fixture()
        result = SimpleNamespace(**raw)
        # Use real feedback dataclasses, as returned by the unchanged Executor.
        from method.skillpatch.patch_validation.skillsbench_patch_validation.records import load_execution
        result = bindings.bind(load_execution, usable_execution=usable_scored_execution)(self.fixture.root)
        request = SimpleNamespace(skills_dir=self.fixture.skills)
        env = {'EXECUTION_API_KEY': 'fixture', 'EXECUTION_BASE_URL': 'https://fixture.invalid'}
        with patch.object(handlers, 'request_for', return_value=request), \
             patch.object(handlers.Executor, 'run', return_value=result):
            record = handlers.run_reference({'output': str(self.fixture.root.parent)}, env)
        self.assertEqual(record['score'], 0)
        with patch.object(bindings.Executor, 'run', return_value=result):
            self.assertEqual(bindings.execute(request, self.fixture.root, env), self.fixture.root)

    def test_scored_deadlines_do_not_hide_infrastructure_or_verifier_errors(self):
        import copy
        raw = self.deadline_fixture()
        for failure in ('http503', 'verifier', 'missing_score', 'nan_score', 'idle_timeout'):
            bad = copy.deepcopy(raw)
            if failure == 'http503':
                bad['errors'].append({'category': 'agent', 'code': 'infra_failure', 'message': 'HTTP 503'})
            elif failure == 'verifier':
                bad['feedback'].update(status='error')
                bad['execution']['summary']['verifier_error'] = 'timed out'
            elif failure == 'missing_score':
                bad['feedback']['metrics'] = {}
            elif failure == 'nan_score':
                bad['feedback']['metrics']['reward'] = float('nan')
            else:
                bad['execution']['summary']['idle_timeout_info'] = {'timeout_sec': 600}
            with self.subTest(failure=failure):
                self.assertFalse(usable_scored_execution(bad))

    def test_native_diagnosis_registered(self):
        from method_input_adapters.skillpatch import build_diagnosis_context
        context=build_diagnosis_context(self.fixture.root)
        self.assertEqual(context.benchmark,'skilllearnbench')
        self.assertEqual(context.task_id,'demo')
        self.assertNotIn('ORACLE_BODY_MUST_NOT_ENTER_CONTEXT','\n'.join(i.text for i in context.items))

    def test_all_method_handlers_dispatch_existing_orchestration(self):
        import shutil
        from scripts.skilllearnbench import methods
        source=self.fixture.root
        request=RunRequest('skilllearnbench',self.fixture.task,'openhands','fixture',('bench',),
                           skills_dir=self.fixture.skills,agent_idle_timeout=0)
        (source/'request.json').write_text(json.dumps(jsonable(request)))
        env={name:'fixture' for name in ('EXECUTION_MODEL','EXECUTION_API_KEY','EXECUTION_BASE_URL','METHOD_MODEL','METHOD_API_KEY','METHOD_BASE_URL')}
        opt=SimpleNamespace(base_url_env='METHOD_BASE_URL',base_url='https://method.invalid')
        def trained_pack(*args):
            output=args[3]
            pack=output/'candidate_pack'
            shutil.copytree(self.fixture.skills,pack)
            return {'status':'completed','candidate_pack':str(pack),'comparison':{'candidate_score':0.5}}
        def trained_patches(*args):
            output=args[2]
            pack=output/'candidate_pack'
            shutil.copytree(self.fixture.skills,pack)
            return {'status':'completed','candidate_pack':str(pack),'issues':[
                {'comparison':{'candidate_score':0.5}},{'comparison':{'candidate_score':1.0}}]}
        for method in ('skillopt','trace2skill','skillpatch'):
            job={'phase':method,'output':str(source.parent/method),
                 'baseline':{'archive':str(source),'archive_hashes':tree_hashes(source)}}
            with patch('set_up.optimizer_config.resolve_optimizer',return_value=opt),\
                 patch.object(methods,'optimize_pack',side_effect=trained_pack) as pack,\
                 patch.object(methods,'optimize_skillpatch',side_effect=trained_patches) as skillpatch:
                result=handlers.run_method(job,env)
                self.assertEqual(result['status'],'completed')
                self.assertEqual(skillpatch.call_count,1 if method=='skillpatch' else 0)
                self.assertEqual(pack.call_count,0 if method=='skillpatch' else 1)
                self.assertEqual(result['score'],None if method=='skillpatch' else 0.5)
                self.assertEqual(result['candidate_scores'],[0.5,1.0] if method=='skillpatch' else [0.5])
                self.assertEqual(tree_hashes(Path(result['skill_pack'])),tree_hashes(self.fixture.skills))

    def test_directory_mapping_preserves_every_file_byte(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'original';skill=source/'old'
            skill.mkdir(parents=True)
            (skill/'SKILL.md').write_text('---\nname: declared_name\ndescription: invalid YAML: accepted scalar name\n---\nOriginal body')
            (skill/'helper.py').write_text('original helper')
            original=tree_hashes(source)
            target=handlers.reference_pack({'skills_dir':str(source),'output':str(root/'stage')})
            self.assertEqual(tree_hashes(source),original)
            self.assertEqual(tree_hashes(target),{name.replace('old/','declared_name/',1):value for name,value in original.items()})

    def test_multiple_patches_coexist_without_selection_or_instruction_changes(self):
        from scripts.skilllearnbench.methods import deploy_training_patches
        from method.skillpatch.patch_diagnosis.models import SkillTarget
        from method.skillpatch.patch_generation.models import SkillPatch
        from excutor.executor_adapter.storage import sha256_file
        from excutor.excutor_runners.patch_sidecars import load_sidecars
        source=self.fixture.skills
        original=tree_hashes(source)
        instruction=source/'pack/SKILL.md'
        target=SkillTarget('substep','pack/SKILL.md','skill-ref','Do the required check.',
                           'pack/SKILL.md',sha256_file(instruction),str(instruction))
        patches=[SkillPatch('p'+str(i),'run','digest','issue'+str(i),'conflict',1,target,
                            'Condition '+str(i),'Interpretation '+str(i)) for i in (1,2)]
        output=self.fixture.root.parent/'multi-patch'
        output.mkdir()
        with patch('method.skillpatch.patch_generation.source.load_patch',
                   side_effect=[(p,None,None) for p in patches]):
            final=deploy_training_patches(SimpleNamespace(skills_dir=source),['p1.json','p2.json'],output)
        entries=load_sidecars(final/'pack')['entries']
        self.assertEqual([entry['entry_id'] for entry in entries],['p1','p2'])
        self.assertEqual([entry['how_to_interpret'] for entry in entries],
                         ['Interpretation 1','Interpretation 2'])
        self.assertEqual(tree_hashes(source),original)
        self.assertTrue(all(tree_hashes(final)[name]==value for name,value in original.items()))

    def test_test_handler_loads_exact_frozen_family_pack(self):
        source=self.fixture.root
        frozen={'family':'demo-family','method':'skillopt','skill_pack':str(self.fixture.skills),
                'skill_hashes':tree_hashes(self.fixture.skills)}
        job={'id':'demo','family':'demo-family','method':'skillopt','phase':'test',
             'skills_dir':str(self.fixture.skills),'frozen_skill':frozen,'output':str(source.parent/'test-instance')}
        request=SimpleNamespace(skills_dir=self.fixture.skills)
        env={'EXECUTION_API_KEY':'fixture','EXECUTION_BASE_URL':'https://fixture.invalid'}
        with patch.object(handlers,'request_for',return_value=request),\
             patch.object(bindings,'execute',return_value=source) as execute,\
             patch.object(bindings,'load_archive',return_value=SimpleNamespace(task_id='demo',score=1.0)),\
             patch.object(handlers,'run_method',side_effect=AssertionError('No training during testing')):
            result=handlers.run_test(job,env)
        self.assertEqual(result['score'],1.0)
        self.assertIs(execute.call_args.args[0],request)
        changed={**job,'family':'another-family'}
        with self.assertRaisesRegex(ValueError,'another task family'):
            handlers.run_test(changed,env)


if __name__=='__main__':
    unittest.main()


def offline_handler(job,environment):
    """Synthetic process-isolation probe, never a benchmark result."""
    import os
    if job['phase'] not in {'baseline','test'} and job['baseline']['status']!='completed':
        raise ValueError('Missing collection barrier')
    folder=Path(job['output'])/'synthetic-execution';folder.mkdir()
    (folder/'fixture.json').write_text(json.dumps({'synthetic':True,'pid':os.getpid()}))
    result={'status':'completed','score':0.5,'archive':str(folder),'worker_pid':os.getpid()}
    if job['phase'] not in {'baseline','test'}:
        import shutil
        pack=folder/'final-pack'
        shutil.copytree(job['skills_dir'],pack)
        result['skill_pack']=str(pack)
    return result
