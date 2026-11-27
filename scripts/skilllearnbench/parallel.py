"""Shared seed collection followed by independent baseline processes, each with a task pool."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import time

from excutor.executor_adapter.storage import write_json
from set_up.environment import redact, secret_values
from .experiment import (ROOT, TRAINING_METHODS, exclusive, invoke, preflight, read,
                         verify, verify_frozen, verify_inputs)


def require_complete_references(plan,records):
    """Only a complete, verified scored set can unlock optimization (score zero is valid)."""
    required=set(plan['splits']['train'])
    valid={key for key,value in records.items() if value.get('status')=='completed'}
    missing=sorted(required-valid)
    if missing:
        raise ValueError(f'Reference barrier: {len(required)-len(missing)}/{len(required)} valid; missing/failed: {missing}')
    for key in required:
        verify(records[key])
    return len(required)


def collect_references(plan, output, environment, save):
    """Collect each seed once; no method can mutate another method's reference."""
    target=output/'shared'/'references.json'
    records=read(target) if target.exists() else {}
    for record in records.values():
        verify(record)
    jobs=[]
    settings={key:plan['config'][key] for key in ('execution_config','optimizer_config','skillopt_config','evoskill_config')}
    for task in plan['tasks']:
        if task['id'] not in plan['splits']['train'] or records.get(task['id'],{}).get('status')=='completed':
            continue
        folder=output/'shared'/'train'/task['id']
        if folder.exists():
            attempts=output/'shared'/'retries'/task['id']
            attempts.mkdir(parents=True,exist_ok=True)
            index=1
            while (attempts/f'attempt-{index:03d}').exists():index+=1
            folder=attempts/f'attempt-{index:03d}'
        jobs.append({**task,'benchmark':'skilllearnbench','phase':'baseline','baseline':None,
            'output':str(folder),'policy':plan['policy'],
            'train_ids':[task['id']],'validation_ids':[task['id']],**settings})
    target.parent.mkdir(parents=True,exist_ok=True)
    with ProcessPoolExecutor(max_workers=plan['concurrency']) as pool:
        futures={pool.submit(invoke,plan['config']['handlers']['baseline'],job,environment):job['id'] for job in jobs}
        for future in as_completed(futures):
            key=futures[future]
            if key in records:
                history=output/'shared'/'reference-history'/key
                history.mkdir(parents=True,exist_ok=True)
                write_json(history/(str(time.time_ns())+'.json'),records[key])
            records[key]=future.result()
            write_json(target,records)
            save(len(records),len(plan['splits']['train']))
            print('Reference',key,records[key]['status'],flush=True)
    write_json(target,records)
    return records


def schedule(plan, output, environment, env_file, state, save, *, resume=False):
    """At most baseline_workers children, each using concurrency task processes."""
    pending=[method for method in plan['methods'] if state['methods'][method]['status']=='pending']
    active={}
    def now(): return datetime.now(timezone.utc).isoformat()
    try:
        while pending or active:
            while pending and len(active)<plan['baseline_workers']:
                method=pending.pop(0)
                command=[sys.executable,'-m','scripts.skilllearnbench.worker','--plan',str(output/'plan.json'),
                         '--method',method,'--env-file',str(Path(env_file).resolve())]
                if resume and (output/'methods'/method/'plan.json').exists():
                    command.append('--resume')
                log_path=output/'logs'/(method+'.log')
                log_path.parent.mkdir(parents=True,exist_ok=True)
                log=log_path.open('a')
                try:
                    process=subprocess.Popen(command,cwd=ROOT,env={**environment,'PYTHONUNBUFFERED':'1'},
                        stdout=log,stderr=subprocess.STDOUT)
                except BaseException:
                    log.close()
                    raise
                active[method]=(process,log)
                state['methods'][method]={'status':'running','pid':process.pid,'started_at':now(),
                    'log':str(log_path),'output':str(output/'methods'/method),'task_workers':plan['concurrency']}
                save()
                print('Started baseline',method,'pid='+str(process.pid),flush=True)
            for method,(process,log) in list(active.items()):
                code=process.poll()
                if code is None:
                    continue
                log.close()
                del active[method]
                state['methods'][method].update(status='completed' if code==0 else 'failed',
                                                exit_code=code,finished_at=now())
                save()
            if active:
                time.sleep(0.2)
        state['status']='completed' if all(row['status']=='completed' for row in state['methods'].values()) else 'completed_with_errors'
        save()
    except BaseException:
        for process,log in active.values():
            if process.poll() is None:
                process.terminate()
            log.close()
        for process,_ in active.values():
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired: process.kill(); process.wait()
        state['status']='interrupted'
        save()
        raise
    return state


def run_parallel(plan, output, environment, env_file, *, resume=False):
    output=Path(output).resolve()
    with exclusive(output):
        preflight(plan,environment)
        verify_inputs(plan)
        identity={key:environment.get(key) for key in ('EXECUTION_MODEL','EXECUTION_BASE_URL',
                  'METHOD_MODEL','METHOD_BASE_URL','SKILLPATCH_HARNESS')}
        frozen={**plan,'runtime_identity':identity}
        if resume:
            if read(output/'plan.json')!=frozen:
                raise ValueError('Frozen scheduler plan or models changed')
            state=read(output/'run-status.json')
            for method,row in state['methods'].items():
                if row['status'] in ('completed','failed'):
                    result_path=output/'methods'/method/'result.json'
                    if result_path.exists():
                        result=read(result_path)
                        for group in ('baselines','methods','tests'):
                            for record in result[group].values():
                                verify(record)
                        for record in result['frozen_skills'].values():
                            verify_frozen(record)
                    elif row['status']=='completed':
                        raise ValueError('Completed baseline has no result: '+method)
                if row['status']=='running':
                    row['status']='pending'
        else:
            output.mkdir(parents=True,exist_ok=False)
            write_json(output/'plan.json',frozen)
            state={'status':'running','phase':'references','baseline_workers':plan['baseline_workers'],
                   'task_workers':plan['concurrency'],'methods':{method:{'status':'pending'} for method in plan['methods']}}
        def save(): write_json(output/'run-status.json',redact(state,secret_values(environment)))
        save()
        if any(method in TRAINING_METHODS for method in plan['methods']):
            def progress(completed,total):
                state['reference_progress']={'recorded':completed,'total':len(plan['splits']['train'])}
                save()
            records=collect_references(plan,output,environment,progress)
            required=set(plan['splits']['train'])
            valid={key for key,row in records.items() if row.get('status')=='completed'}
            state['reference_progress']={'recorded':len(required&set(records)),'valid':len(required&valid),'total':len(required)}
            if required-valid:
                state.update(status='waiting_references',phase='references',missing_references=sorted(required-valid))
                save()
                return state
            require_complete_references(plan,records)
        state.update(status='running',phase='baselines')
        save()
        state=schedule(plan,output,environment,env_file,state,save,resume=resume)
        summaries={}
        for method in plan['methods']:
            path=output/'methods'/method/'summary.json'
            if path.exists(): summaries[method]=read(path)[method]
        write_json(output/'summary.json',summaries)
        return state
