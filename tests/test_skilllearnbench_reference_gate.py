"""No optimizer may run with a missing or unscored seed reference."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts.skilllearnbench import parallel


class ReferenceGateTests(unittest.TestCase):
    def test_zero_scores_are_valid_but_all_twenty_are_required(self):
        plan={'splits':{'train':[str(i) for i in range(20)]}}
        rows={str(i):{'status':'completed','score':0.0} for i in range(20)}
        with patch.object(parallel,'verify') as verify:
            self.assertEqual(parallel.require_complete_references(plan,rows),20)
            self.assertEqual(verify.call_count,20)
        rows['7']={'status':'failed'}
        with self.assertRaisesRegex(ValueError,'19/20'):
            parallel.require_complete_references(plan,rows)

    def test_failed_collection_never_schedules_any_method(self):
        plan={'methods':['skillopt'],'baseline_workers':2,'concurrency':5,'splits':{'train':['a','b']}}
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'run'
            with patch.object(parallel,'preflight'),patch.object(parallel,'verify_inputs'),\
                 patch.object(parallel,'collect_references',return_value={'a':{'status':'completed'},'b':{'status':'failed'}}),\
                 patch.object(parallel,'schedule',side_effect=AssertionError('Optimizer must not start')):
                state=parallel.run_parallel(plan,output,{},Path(folder)/'env')
            self.assertEqual(state['status'],'waiting_references')
            self.assertEqual(state['phase'],'references')
            self.assertEqual(state['missing_references'],['b'])
            self.assertEqual(state['methods']['skillopt']['status'],'pending')

    def test_worker_cannot_bypass_an_incomplete_reference_gate(self):
        from scripts.skilllearnbench import worker
        from excutor.executor_adapter.storage import write_json
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            write_json(root/'plan.json',{'methods':['skillopt'],'splits':{'train':['a','b']}})
            write_json(root/'shared/references.json',{'a':{'status':'completed'},'b':{'status':'failed'}})
            with patch('time.sleep',side_effect=RuntimeError('waiting')),patch.object(worker,'run') as run:
                with self.assertRaisesRegex(RuntimeError,'waiting'):
                    worker.main(['--plan',str(root/'plan.json'),'--method','skillopt','--env-file',str(root/'env')])
            run.assert_not_called()



if __name__=='__main__':
    unittest.main()
