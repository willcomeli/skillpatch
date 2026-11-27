"""Six-baseline protocols and real adapter interfaces; no live model or Docker calls."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.skilllearnbench import experiment as exp, handlers, bindings
from excutor.executor_adapter.models import RunRequest
from excutor.executor_adapter.storage import tree_hashes
from tests import test_skilllearnbench_experiment as orchestration
from tests import test_skilllearnbench_bindings as native_fixtures


class BaselineProtocolTests(unittest.TestCase):
    def setUp(self):
        fixture=orchestration.OrchestrationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        self.root=fixture.root
        self.execution_env={key:'fixture' for key in ('EXECUTION_MODEL','EXECUTION_API_KEY','EXECUTION_BASE_URL')}

    def test_six_methods_and_no_skill_aliases(self):
        self.assertEqual(set(exp.METHODS),{'skillpatch','skillopt','trace2skill','evoskill','no-skill','skillaligner'})
        plan=exp.build_plan(self.fixture.cfg,methods=('noskill',))
        self.assertEqual(plan['methods'],['no-skill'])
        with self.assertRaises(ValueError):
            exp.build_plan(self.fixture.cfg,methods=('noskill','no-skill'))

    def test_no_skill_needs_no_reference_skills_training_or_method_credentials(self):
        cfg=self.root/'no-skill.toml'
        cfg.write_text('tasks_dir="tasks"\nskills_dir="absent-skills"\n[handlers]\ntest="fixture:test"\n')
        plan=exp.build_plan(cfg,methods=('no-skill',))
        self.assertTrue(all(task['skills_dir'] is None for task in plan['tasks']))
        calls=[]
        def testing(job,environment):
            self.assertEqual(job['phase'],'test')
            self.assertIsNone(job['skills_dir'])
            self.assertIsNone(job['frozen_skill'])
            calls.append(job['id'])
            archive=Path(job['output'])/'archive'
            archive.mkdir()
            return {'status':'completed','score':1.0,'archive':str(archive)}
        with patch.object(exp,'handler',return_value=testing):
            state=exp.run(plan,self.root/'no-skill',self.execution_env)
        self.assertEqual(state['status'],'completed')
        self.assertEqual(len(calls),5)
        self.assertEqual(state['baselines'],{})
        self.assertEqual(state['methods'],{})
        self.assertEqual(state['frozen_skills'],{})

    def test_skillaligner_initialization_does_not_collect_reference_rollouts(self):
        cfg=self.root/'aligner.toml'
        cfg.write_text('tasks_dir="tasks"\nskills_dir="skills"\n[handlers]\ninitialize="fixture:init"\ntest="fixture:test"\n')
        plan=exp.build_plan(cfg,methods=('skillaligner',))
        calls=[]
        def dispatch(job,environment):
            calls.append(job['phase'])
            archive=Path(job['output'])/'archive'
            archive.mkdir()
            if job['phase']=='initialize':
                pack=archive/'pack'
                shutil.copytree(job['skills_dir'],pack)
                return {'status':'completed','archive':str(archive),'skill_pack':str(pack),'training':False}
            self.assertEqual(job['phase'],'test')
            self.assertEqual(calls.count('initialize'),2)
            exp.verify_frozen(job['frozen_skill'])
            return {'status':'completed','archive':str(archive),'score':0.5}
        with patch.object(exp,'handler',return_value=dispatch):
            state=exp.run(plan,self.root/'skillaligner',self.execution_env)
        self.assertEqual(state['status'],'completed')
        self.assertEqual(state['baselines'],{})
        self.assertEqual(calls.count('initialize'),2)
        self.assertEqual(calls.count('test'),5)
        self.assertTrue(all(not record['training'] for record in state['frozen_skills'].values()))

    def test_no_skill_request_cannot_inject_teacher_pack_or_read_prompt(self):
        task=self.root/'tasks/alpha/alpha-2'
        original=RunRequest('skilllearnbench',task,'openhands','fixture',('bench',))
        job={'method':'no-skill','phase':'test','task_dir':str(task),'skills_dir':None,'frozen_skill':None}
        with patch.object(handlers,'load_config',return_value=(original,None)),\
             patch.object(handlers,'reference_pack',side_effect=AssertionError('No teacher Skill access')):
            request=handlers.request_for(job,self.execution_env)
        self.assertIsNone(request.skills_dir)
        self.assertEqual(request.skill_mode,'no-skill')
        self.assertFalse(request.explicit_skill_read)
        with self.assertRaises(ValueError),patch.object(handlers,'load_config',return_value=(original,None)):
            handlers.request_for({**job,'skills_dir':'teacher-pack'},self.execution_env)

    def test_all_method_launcher_files_exist(self):
        directory=exp.ROOT/'scripts/skilllearnbench'
        for method in exp.METHODS:
            launcher=(directory/(method+'.sh')).read_text()
            self.assertIn('--methods '+method,launcher)
            self.assertIn('experiment.sh',launcher)

    def test_dependency_checks_isolate_an_unrelated_src_namespace(self):
        import sys
        from types import ModuleType
        unrelated=ModuleType('src')
        unrelated.__file__=None
        with patch.dict(sys.modules,{'src':unrelated}):
            handlers.check_dependencies(('evoskill','skillaligner'))
            self.assertIs(sys.modules['src'],unrelated)


class NativeBaselineTests(unittest.TestCase):
    def setUp(self):
        fixture=native_fixtures.BindingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture.fixture

    def test_evoskill_uses_whole_pack_and_same_seed_for_train_and_val(self):
        from scripts.skilllearnbench.evoskill import create_adapter,seed_entries
        root=self.fixture.root.parent
        workspace=root/'evo-program'
        shutil.copytree(self.fixture.skills,workspace/'.claude/skills')
        job={'id':'demo','family':'demo-family','task_dir':str(self.fixture.task)}
        request=RunRequest('skilllearnbench',self.fixture.task,'openhands','fixture',('bench',),skills_dir=self.fixture.skills)
        calls=[]
        def execution(request,output,environment):
            calls.append(tree_hashes(request.skills_dir))
            return self.fixture.root
        with patch.object(bindings,'execute',side_effect=execution):
            adapter=create_adapter(job,request,workspace,root/'evo-executions',{'EXECUTION_MODEL':'fixture'},score_mode='soft')
            train,val,test=adapter.data()
            self.assertEqual(test,[])
            self.assertEqual([entry['task_ref']['task_id'] for entry in seed_entries(job)],['demo','demo'])
            trace=asyncio.run(adapter.run('demo::train'))
            score=adapter.scorer('demo::train',trace.output.final_answer,'official_executor_feedback')
        self.assertEqual(score,bindings.load_archive(self.fixture.root).score)
        self.assertIn('pack/scripts/check.py',calls[0])
        self.assertEqual(len(train['demo-family']),1)
        self.assertEqual(len(val),1)

    def test_evoskill_original_loop_uses_seed_feedback_and_never_test(self):
        from scripts.skilllearnbench.evoskill import create_adapter
        from method_input_adapters.evoskill.upstream import load_module
        from contextlib import redirect_stdout
        import io,subprocess
        root=self.fixture.root.parent
        workspace=root/'loop-program'
        shutil.copytree(self.fixture.skills,workspace/'.claude/skills')
        (workspace/'.gitignore').write_text('.evoskill/\n.cache/\n.agents/\n')
        for args in (['init','-q'],['config','user.name','Fixture'],['config','user.email','fixture@example.invalid'],
                     ['add','.'],['commit','-qm','Fixture Skills']):
            subprocess.run(['git','-C',str(workspace),*args],check=True,capture_output=True)
        job={'id':'demo','family':'demo-family','task_dir':str(self.fixture.task)}
        request=RunRequest('skilllearnbench',self.fixture.task,'openhands','fixture',('bench',),skills_dir=self.fixture.skills)
        native=bindings.load_archive(self.fixture.root)
        active={'score':0.0}
        calls=[]
        def execute(request,output,environment):
            active['score']=float((request.skills_dir/'verify/SKILL.md').exists())
            calls.append(active['score'])
            return self.fixture.root
        def archive(source):
            return replace(native,success=active['score']==1,score=active['score'])
        schemas=load_module('schemas')
        harness=load_module('harness')
        upstream=load_module('loop')
        def trace(output):
            return harness.AgentTrace(duration_ms=0,total_cost_usd=0,num_turns=1,
                usage={},result=str(output),is_error=False,output=output,messages=[])
        class Proposer:
            async def run(inner,question):
                return trace(schemas.SkillProposerResponse(proposed_skill='Verify input.',justification='Seed failed.'))
        class Generator:
            async def run(inner,question):
                path=workspace/'.claude/skills/verify/SKILL.md'
                path.parent.mkdir(parents=True)
                path.write_text('---\nname: verify\ndescription: Verify input\n---\nVerify input.')
                return trace(schemas.ToolGeneratorResponse(generated_skill='verify',reasoning='Fixture'))
        with patch.object(bindings,'execute',side_effect=execute),patch.object(bindings,'load_archive',side_effect=archive):
            adapter=create_adapter(job,request,workspace,root/'loop-executions',{'EXECUTION_MODEL':'fixture'},score_mode='hard')
            agents=upstream.LoopAgents(base=None,skill_proposer=Proposer(),skill_generator=Generator(),
                                      prompt_proposer=None,prompt_generator=None)
            manager=load_module('registry').ProgramManager(cwd=workspace)
            loop=adapter.build_loop(upstream.LoopConfig(max_iterations=1,samples_per_category=1,concurrency=1),agents,manager)
            with redirect_stdout(io.StringIO()):
                outcome=asyncio.run(loop.run())
        self.assertEqual(outcome.best_score,1.0)
        self.assertEqual(calls,[0.0,0.0,1.0])
        self.assertEqual(adapter.data()[2],[])

    def test_skillaligner_uses_execution_model_public_query_and_frozen_family_only(self):
        from scripts.skilllearnbench.skillaligner import adapt_request,public_inputs
        source=self.fixture.skills
        hashes=tree_hashes(source)
        job={'family':'demo-family','output':str(self.fixture.root.parent/'aligner-test'),
             'frozen_skill':{'skill_hashes':hashes}}
        Path(job['output']).mkdir()
        request=RunRequest('skilllearnbench',self.fixture.task,'openhands','fixture',('bench',),skills_dir=source)
        guide={'Primary':['Do public task.'],'Checks':[],'Avoid':[],'Fallback':[]}
        env={'EXECUTION_MODEL':'execution-fixture','EXECUTION_API_KEY':'fixture-key','EXECUTION_BASE_URL':'https://fixture.invalid',
             'METHOD_MODEL':'must-not-be-used'}
        query,spec,skills=public_inputs(job,request)
        self.assertNotIn('ORACLE_BODY_MUST_NOT_ENTER_CONTEXT',query+spec+json.dumps(skills))
        with patch('openai.OpenAI'),patch('method.skillaligner.adapt',return_value=guide) as adapt:
            changed=adapt_request(job,request,env)
        self.assertEqual(adapt.call_args.kwargs['model'],'execution-fixture')
        self.assertEqual(tree_hashes(source),hashes)
        self.assertEqual([p.parent.name for p in changed.skills_dir.glob('*/SKILL.md')],['execution-guide'])
        self.assertTrue((changed.skills_dir/'pack/scripts/check.py').is_file())
        self.assertIn('Do public task.',(changed.skills_dir/'execution-guide/SKILL.md').read_text())

    def test_evoskill_transport_is_isolated_and_restores_sdk(self):
        import openai_codex_sdk
        from scripts.skilllearnbench.evoskill import method_transport
        original=openai_codex_sdk.Codex
        env={'METHOD_API_KEY':'fixture-key','METHOD_BASE_URL':'https://method.invalid/v1'}
        root=self.fixture.root.parent/'transport'
        root.mkdir()
        with method_transport(env,root):
            client=openai_codex_sdk.Codex({})
            self.assertEqual(client._options.env['CODEX_HOME'],str(root/'codex-home'))
            self.assertEqual(client._options.base_url,env['METHOD_BASE_URL'])
            self.assertIn('https://method.invalid/v1',(root/'codex-home/config.toml').read_text())
        self.assertIs(openai_codex_sdk.Codex,original)


if __name__=='__main__':
    unittest.main()
