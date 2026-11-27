"""Real child-process scheduling checks without Docker or model requests."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.skilllearnbench import parallel, worker
from scripts.skilllearnbench.experiment import read
from excutor.executor_adapter.storage import tree_hashes, write_json


class ParallelTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name)

    def test_two_baselines_each_run_two_tasks_and_fill_slots(self):
        script=self.root/'fixture.py'
        events=self.root/'events.jsonl'
        script.write_text('''from concurrent.futures import ThreadPoolExecutor
import json,sys,time
from pathlib import Path
path,name=sys.argv[1:]
def emit(kind,task=None):
 with Path(path).open('a') as stream:
  stream.write(json.dumps(dict(kind=kind,name=name,task=task,time=time.time()))+'\\n')
def task(index):
 emit('task_start',index)
 time.sleep(0.15)
 emit('task_end',index)
emit('start')
with ThreadPoolExecutor(max_workers=2) as pool:
 list(pool.map(task,range(4)))
emit('end')
''')
        plan={'methods':['skillpatch','skillopt','trace2skill','evoskill'],
              'baseline_workers':2,'concurrency':2}
        state={'methods':{name:{'status':'pending'} for name in plan['methods']}}
        original=subprocess.Popen
        commands=[]
        def spawn(command,**kwargs):
            commands.append(command)
            name=command[command.index('--method')+1]
            return original([sys.executable,str(script),str(events),name],**kwargs)
        with patch.object(parallel.subprocess,'Popen',side_effect=spawn):
            result=parallel.schedule(plan,self.root,dict(os.environ),self.root/'env',state,lambda:None)
        rows=sorted([json.loads(line) for line in events.read_text().splitlines()],key=lambda row:row['time'])
        active=set()
        maximum=0
        task_active={name:0 for name in plan['methods']}
        task_maximum=dict(task_active)
        for row in rows:
            name=row['name']
            if row['kind']=='start': active.add(name)
            if row['kind']=='end': active.remove(name)
            if row['kind']=='task_start': task_active[name]+=1
            if row['kind']=='task_end': task_active[name]-=1
            maximum=max(maximum,len(active))
            task_maximum[name]=max(task_maximum[name],task_active[name])
        self.assertEqual(maximum,2)
        self.assertEqual(set(task_maximum.values()),{2})
        self.assertEqual(result['status'],'completed')
        self.assertEqual(len(commands),4)
        self.assertTrue(all(row['status']=='completed' for row in state['methods'].values()))

    def test_resume_only_existing_workers_and_preserve_completed_failure(self):
        methods=['skillpatch','skillopt','trace2skill','evoskill']
        (self.root/'methods/skillpatch').mkdir(parents=True)
        write_json(self.root/'methods/skillpatch/plan.json',{})
        state={'methods':{method:{'status':'pending'} for method in methods}}
        state['methods']['trace2skill']['status']='completed'
        state['methods']['evoskill']['status']='failed'
        commands=[]
        class Finished:
            pid=1
            def poll(self): return 0
        def spawn(command,**kwargs):
            commands.append(command)
            return Finished()
        with patch.object(parallel.subprocess,'Popen',side_effect=spawn):
            parallel.schedule({'methods':methods,'baseline_workers':2,'concurrency':2},
                self.root,dict(os.environ),self.root/'env',state,lambda:None,resume=True)
        self.assertEqual(len(commands),2)
        self.assertIn('--resume',commands[0])
        self.assertNotIn('--resume',commands[1])
        self.assertEqual(state['status'],'completed_with_errors')

    def test_shared_references_collect_once_and_verify_on_resume(self):
        plan={'concurrency':2,'splits':{'train':['a-1','b-1']},
              'tasks':[{'id':name} for name in ('a-1','a-2','b-1','b-2')],
              'policy':{},'config':{key:'fixture' for key in (
                  'execution_config','optimizer_config','skillopt_config','evoskill_config')}}
        plan['config']['handlers']={'baseline':'fixture:reference'}
        calls=[]
        def invoke(entry,job,environment):
            calls.append(job['id'])
            archive=Path(job['output'])
            archive.mkdir(parents=True)
            (archive/'result.txt').write_text('evidence')
            return {'status':'completed','archive':str(archive),'archive_hashes':tree_hashes(archive)}
        with patch.object(parallel,'ProcessPoolExecutor',ThreadPoolExecutor), \
             patch.object(parallel,'invoke',side_effect=invoke):
            records=parallel.collect_references(plan,self.root,{},lambda done,total:None)
            self.assertEqual(set(records),{'a-1','b-1'})
            parallel.collect_references(plan,self.root,{},lambda done,total:None)
            self.assertEqual(sorted(calls),['a-1','b-1'])
            (Path(records['a-1']['archive'])/'result.txt').write_text('changed')
            with self.assertRaisesRegex(ValueError,'Completed archive changed'):
                parallel.collect_references(plan,self.root,{},lambda done,total:None)

    def test_completed_worker_archives_verified_before_resume(self):
        plan={'methods':['no-skill'],'baseline_workers':2,'concurrency':2}
        identity={key:None for key in ('EXECUTION_MODEL','EXECUTION_BASE_URL',
                  'METHOD_MODEL','METHOD_BASE_URL','SKILLPATCH_HARNESS')}
        write_json(self.root/'plan.json',{**plan,'runtime_identity':identity})
        write_json(self.root/'run-status.json',{'methods':{'no-skill':{'status':'completed'}}})
        archive=self.root/'evidence'
        archive.mkdir()
        (archive/'result.txt').write_text('before')
        record={'status':'completed','archive':str(archive),'archive_hashes':tree_hashes(archive)}
        write_json(self.root/'methods/no-skill/result.json',
                   {'baselines':{},'methods':{},'tests':{'no-skill/a-1':record},'frozen_skills':{}})
        (archive/'result.txt').write_text('after')
        with patch.object(parallel,'preflight'),patch.object(parallel,'verify_inputs'):
            with self.assertRaisesRegex(ValueError,'Completed archive changed'):
                parallel.run_parallel(plan,self.root,{},self.root/'env',resume=True)

    def test_worker_reuses_shared_references_in_its_own_output(self):
        plan={'methods':['skillpatch','no-skill'],'splits':{'train':['a-1']}}
        archive=self.root/'evidence';archive.mkdir()
        (archive/'result.txt').write_text('official scored zero is valid')
        record={'status':'completed','score':0.0,'archive':str(archive),'archive_hashes':tree_hashes(archive)}
        write_json(self.root/'plan.json',plan)
        write_json(self.root/'shared/references.json',{'a-1':record})
        with patch.object(worker,'verify_inputs'),patch.object(worker,'load_environment',return_value={}), \
             patch.object(worker,'run',return_value={'status':'completed'}) as run:
            self.assertEqual(worker.main(['--plan',str(self.root/'plan.json'),'--method','skillpatch',
                                          '--env-file',str(self.root/'env')]),0)
        args,kwargs=run.call_args
        self.assertEqual(args[0]['methods'],['skillpatch'])
        self.assertEqual(args[1],self.root/'methods/skillpatch')
        self.assertEqual(kwargs['shared_baselines'],read(self.root/'shared/references.json'))


if __name__=='__main__':
    unittest.main()
