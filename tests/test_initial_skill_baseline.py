"""Initial Skill control uses frozen test input without touching training or the plan."""
import unittest
from unittest.mock import patch

from scripts import initial_skill_baseline as initial
from scripts.alfworld import protocol
from tests import test_alfworld_experiment as fixtures


class InitialSkillBaselineTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.AlfWorldExperimentTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.plan=self.fixture.prepare()
        self.output=self.fixture.output
        self.environment={**self.fixture.environment,'EXECUTION_API_KEY':'fixture'}
        protocol.save(self.output/'run-status.json',{'status':'running','methods':{
            name:{'status':'completed'} for name in self.plan['methods']}})

    def test_uses_exact_initial_test_split_and_no_training_or_adaptation(self):
        before=(self.output/'plan.json').read_bytes()
        text=(self.output/'inputs/initial_skill/SKILL.md').read_text()
        summary={'status':'completed','count':2,'successes':1,'success_rate':0.5,'mean_score':0.5,'rows':[]}
        with patch.object(initial,'evaluate',return_value=summary) as evaluate, \
             patch('scripts.alfworld.methods.collect',side_effect=AssertionError('No training')):
            result=initial.run(self.output,self.environment)
        tasks,skill,path,environment=evaluate.call_args.args
        self.assertEqual(skill,text)
        self.assertEqual(tasks,protocol.read(self.output/'inputs/test.json'))
        self.assertEqual({task['split'] for task in tasks},{'test'})
        self.assertEqual(path,self.output/'methods/initial-skill/test')
        self.assertEqual(evaluate.call_args.kwargs,{'workers':2,'retries':2})
        self.assertEqual((self.output/'plan.json').read_bytes(),before)
        self.assertEqual(result['successes'],1)
        self.assertFalse(result['training'])
        compared=protocol.read(self.output/'comparison-with-initial-skill.json')
        self.assertEqual(compared['methods']['initial-skill']['success_rate'],0.5)

    def test_prepare_only_does_not_request_models(self):
        with patch.object(initial,'evaluate',side_effect=AssertionError('No execution')):
            state=initial.run(self.output,self.environment,prepare_only=True)
        self.assertEqual(state['status'],'prepared')
        self.assertFalse((self.output/'methods/initial-skill/result.json').exists())

    def test_waits_for_original_scheduler_slot_before_evaluation(self):
        state=protocol.read(self.output/'run-status.json')
        names=list(state['methods'])[:2]
        for name in names: state['methods'][name]['status']='running'
        protocol.save(self.output/'run-status.json',state)
        def release(seconds):
            self.assertEqual(seconds,5)
            state['methods'][names[0]]['status']='completed'
            protocol.save(self.output/'run-status.json',state)
        summary={'status':'completed','count':2,'successes':2,'success_rate':1.0,'mean_score':1.0,'rows':[]}
        with patch.object(initial.time,'sleep',side_effect=release) as sleep, \
             patch.object(initial,'evaluate',return_value=summary):
            initial.run(self.output,self.environment)
        sleep.assert_called_once()

    def test_slot_respects_pending_original_methods(self):
        self.assertFalse(initial.slot_available({'methods':{'a':{'status':'pending'}}},2))
        self.assertFalse(initial.slot_available({'methods':{'a':{'status':'running'},'b':{'status':'running'}}},2))
        self.assertTrue(initial.slot_available({'methods':{'a':{'status':'running'},'b':{'status':'completed'}}},2))

    def test_changed_initial_rejected_before_execution(self):
        (self.output/'inputs/initial_skill/SKILL.md').write_text('changed')
        with patch.object(initial,'evaluate') as evaluate:
            with self.assertRaises(ValueError): initial.run(self.output,self.environment)
        evaluate.assert_not_called()


if __name__=='__main__':
    unittest.main()
