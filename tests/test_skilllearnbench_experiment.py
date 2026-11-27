from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts.skilllearnbench import experiment as exp


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        executor_patch=patch.object(exp, "ProcessPoolExecutor", ThreadPoolExecutor)
        executor_patch.start()
        self.addCleanup(executor_patch.stop)
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for family,count in [('alpha',2),('beta',3)]:
            for index in range(1,count+1):
                task=self.root/'tasks'/family/f'{family}-{index}'
                for name,text in {'instruction.md':'Public goal',
                                  'task.toml':'[environment]\nrequired_env=[]\n',
                                  'environment/Dockerfile':'FROM fixture',
                                  'tests/test.sh':'official verifier'}.items():
                    path=task/name
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_text(text)
            skill=self.root/'skills'/family/'reference'/'SKILL.md'
            skill.parent.mkdir(parents=True)
            skill.write_text('Original '+family)
        self.cfg=self.root/'experiment.toml'
        self.cfg.write_text('tasks_dir="tasks"\nskills_dir="skills"\n[handlers]\n'
                            'baseline="fixture:baseline"\nskillopt="fixture:skillopt"\ntest="fixture:test"\n')
        self.plan=exp.build_plan(self.cfg,methods=('skillopt',),concurrency=2)
        self.env={key:'fixture' for key in ('EXECUTION_MODEL','EXECUTION_API_KEY','EXECUTION_BASE_URL',
                                          'METHOD_MODEL','METHOD_API_KEY','METHOD_BASE_URL')}
        self.calls=[]

    def fake(self,job,environment):
        phase=job['phase']
        if phase!='test':
            self.assertIn(job['id'],self.plan['splits']['train'])
            self.assertEqual(job.get('validation_ids',[job['id']]),[job['id']])
        if phase=='skillopt':
            self.assertEqual(len([x for x in self.calls if x[0]=='baseline']),2)
            self.assertEqual(Path(job['skills_dir'],'reference/SKILL.md').read_text(),'Original '+job['family'])
            self.assertEqual(job['baseline']['status'],'completed')
        if phase=='test':
            self.assertEqual(len([x for x in self.calls if x[0]=='skillopt']),2)
            self.assertEqual(Path(job['skills_dir'],'reference/SKILL.md').read_text(),'Learned '+job['family'])
            exp.verify_frozen(job['frozen_skill'])
        self.calls.append((phase,job['id']))
        archive=Path(job['output'])/'execution'
        archive.mkdir()
        (archive/'official-result.json').write_text('{"reward":1}')
        result={'status':'completed','score':1.0,'archive':str(archive)}
        if phase=='skillopt':
            pack=archive/'final-pack'/'reference'
            pack.mkdir(parents=True)
            (pack/'SKILL.md').write_text('Learned '+job['family'])
            result['skill_pack']=str(pack.parent)
        return result

    def run_plan(self,output,**kwargs):
        with patch.object(exp,'handler',return_value=self.fake):
            return exp.run(self.plan,output,self.env,**kwargs)

    def test_seed_training_validation_and_all_instance_test(self):
        self.assertEqual(self.plan['counts'],{'train':2,'validation':2,'test':5})
        self.assertEqual(self.plan['splits']['train'],['alpha-1','beta-1'])
        self.assertEqual(self.plan['splits']['validation'],self.plan['splits']['train'])
        self.assertTrue(set(self.plan['splits']['train'])<=set(self.plan['splits']['test']))
        self.assertEqual(exp.build_plan(self.cfg,names=('alpha',),methods=('skillopt',))['counts']['test'],2)
        with self.assertRaises(ValueError):
            exp.build_plan(self.cfg,names=('alpha-2',))

    def test_missing_seed_rejected(self):
        (self.root/'tasks/alpha/alpha-1/instruction.md').unlink()
        with self.assertRaisesRegex(ValueError,'Missing official seed'):
            exp.build_plan(self.cfg,methods=('skillopt',))

    def test_training_barrier_frozen_family_test_and_resume(self):
        out=self.root/'run'
        state=self.run_plan(out)
        self.assertEqual(state['status'],'completed')
        self.assertEqual(len(self.calls),9)
        self.assertEqual(len(state['baselines']),2)
        self.assertEqual(len(state['methods']),2)
        self.assertEqual(len(state['tests']),5)
        self.assertEqual(len(state['frozen_skills']),2)
        self.assertEqual({i for phase,i in self.calls if phase=='skillopt'}, {'alpha-1','beta-1'})
        self.assertEqual(self.run_plan(out,resume=True)['status'],'completed')
        self.assertEqual(len(self.calls),9)
        summary=exp.read(out/'summary.json')['skillopt']
        self.assertEqual(summary['scored'],5)
        self.assertEqual(summary['accuracy'],1.0)

    def test_macro_accuracy_is_not_micro_accuracy(self):
        state={'tests':{'skillopt/'+t['id']:{'status':'completed','score':float(t['family']=='alpha')}
                        for t in self.plan['tasks']}}
        result=exp.summarize(self.plan,state)['skillopt']
        self.assertEqual(result['accuracy'],0.5)
        self.assertNotEqual(result['accuracy'],2/5)
        state['tests']['skillopt/beta-3']={'status':'failed'}
        self.assertIsNone(exp.summarize(self.plan,state)['skillopt']['accuracy'])

    def test_archive_mutation_rejected_on_resume(self):
        out=self.root/'run'
        state=self.run_plan(out)
        archive=Path(state['baselines']['alpha-1']['archive'])
        (archive/'official-result.json').write_text('changed')
        with self.assertRaises(ValueError):
            self.run_plan(out,resume=True)

    def test_frozen_skill_mutation_rejected_on_resume(self):
        out=self.root/'run'
        state=self.run_plan(out)
        pack=Path(state['frozen_skills']['skillopt/alpha']['skill_pack'])
        (pack/'reference/SKILL.md').write_text('Test feedback must not edit this')
        with self.assertRaisesRegex(ValueError,'Frozen Skill pack changed'):
            self.run_plan(out,resume=True)

    def test_training_output_without_final_pack_is_rejected(self):
        job={'output':str(self.root/'missing-pack'),'phase':'skillopt'}
        def missing(job,environment):
            archive=Path(job['output'])/'archive'
            archive.mkdir()
            return {'status':'completed','score':1.0,'archive':str(archive)}
        with patch.object(exp,'handler',return_value=missing):
            result=exp.invoke('fixture',job,self.env)
        self.assertEqual(result['status'],'failed')

    def test_infrastructure_failure_holds_all_tests_until_training_is_complete(self):
        def failing(job,environment):
            if job['phase']=='baseline' and job['id']=='alpha-1':
                raise RuntimeError('Infrastructure unavailable')
            if job['phase']=='skillopt':
                # Only one reference succeeded in this scenario.
                archive=Path(job['output'])/'execution'
                pack=archive/'final-pack'/'reference'
                pack.mkdir(parents=True)
                (pack/'SKILL.md').write_text('Learned beta')
                return {'status':'completed','score':0.5,'archive':str(archive),'skill_pack':str(pack.parent)}
            if job['phase']=='test':
                self.assertEqual(job['family'],'beta')
                archive=Path(job['output'])/'execution'
                archive.mkdir()
                return {'status':'completed','score':0.5,'archive':str(archive)}
            return self.fake(job,environment)
        with patch.object(exp,'handler',return_value=failing):
            state=exp.run(self.plan,self.root/'failure',self.env)
        self.assertEqual(state['status'],'waiting_training')
        self.assertEqual(state['methods']['skillopt/alpha-1']['status'],'blocked')
        self.assertEqual(state['tests'],{})
        self.assertIn('skillopt/alpha-1',state['missing_training'])
        self.assertNotIn('score',state['baselines']['alpha-1'])
        self.assertFalse((self.root/'failure/summary.json').exists())

    def test_failed_optimizer_cannot_test_other_successful_families(self):
        def failing(job,environment):
            if job['phase']=='skillopt' and job['id']=='alpha-1':
                raise RuntimeError('Codex runtime could not start')
            return self.fake(job,environment)
        with patch.object(exp,'handler',return_value=failing):
            state=exp.run(self.plan,self.root/'optimizer-failure',self.env)
        self.assertEqual(state['status'],'waiting_training')
        self.assertEqual(state['methods']['skillopt/alpha-1']['status'],'failed')
        self.assertEqual(state['tests'],{})
        self.assertFalse(any(phase=='test' for phase,_ in self.calls))

    def test_coordinator_hold_delays_tests_until_training_and_freezing_are_verified(self):
        output=self.root/'held'
        gate=self.root/'testing.hold.json'
        gate.write_text('waiting for bootstrap retry')
        def release(_):
            state=exp.read(output/'result.json')
            self.assertEqual(state['phase'],'waiting_test_gate')
            self.assertEqual(state['tests'],{})
            self.assertEqual(len(state['frozen_skills']),2)
            self.assertTrue(all(row['status']=='completed' for row in state['methods'].values()))
            self.assertFalse(any(phase=='test' for phase,_ in self.calls))
            gate.unlink()
        with patch.object(exp,'handler',return_value=self.fake),patch.object(exp.time,'sleep',side_effect=release):
            state=exp.run(self.plan,output,self.env,test_gate=gate)
        self.assertEqual(state['status'],'completed')
        self.assertEqual(len(state['tests']),5)

    def test_missing_handler_fails_before_output(self):
        plan=copy.deepcopy(self.plan)
        del plan['config']['handlers']['test']
        out=self.root/'missing'
        with patch.object(exp,'handler',return_value=self.fake),self.assertRaises(ValueError):
            exp.run(plan,out,self.env)
        self.assertFalse(out.exists())

    def test_incomplete_stage_is_not_overwritten(self):
        out=self.root/'stage'
        out.mkdir()
        (out/'evidence').write_text('keep')
        result=exp.invoke('unused',{'output':str(out)},self.env)
        self.assertEqual(result['status'],'failed')
        self.assertEqual((out/'evidence').read_text(),'keep')

    def test_real_process_scheduler_and_frozen_model_identity(self):
        import os
        from concurrent.futures import ProcessPoolExecutor
        plan=copy.deepcopy(self.plan)
        plan['config']['handlers']={key:'scripts.skilllearnbench._test_worker:offline_handler'
                                    for key in ('baseline','skillopt','test')}
        with patch.object(exp,'ProcessPoolExecutor',ProcessPoolExecutor):
            state=exp.run(plan,self.root/'processes',self.env)
        self.assertEqual(state['status'],'completed',state)
        self.assertTrue(all(r['worker_pid']!=os.getpid() for r in state['baselines'].values()))
        changed={**self.env,'EXECUTION_MODEL':'changed'}
        with patch.object(exp,'ProcessPoolExecutor',ProcessPoolExecutor),self.assertRaises(ValueError):
            exp.run(plan,self.root/'processes',changed,resume=True)

    def test_completed_stage_recovered_after_lost_parent_update(self):
        job={'output':str(self.root/'checkpoint'),'phase':'baseline','id':'alpha-1','family':'alpha'}
        with patch.object(exp,'handler',return_value=self.fake):
            first=exp.invoke('fixture',job,self.env)
            second=exp.invoke('fixture',job,self.env)
        self.assertEqual(first,second)
        self.assertEqual(len(self.calls),1)


if __name__=='__main__':
    unittest.main()
