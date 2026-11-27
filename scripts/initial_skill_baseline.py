"""Evaluate unchanged ALFWorld initial Skill beside an existing frozen experiment.

The original six-method plan, scheduler and source files stay unchanged. This
companion waits for a baseline slot and writes standard per-method artifacts.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys
import time

from scripts.alfworld.experiment import exclusive
from scripts.alfworld.protocol import ROOT,read,save,sha,verify
from scripts.alfworld.runtime import evaluate
from set_up.environment import load_environment,redact,secret_values


NAME='initial-skill'


def now():
    return datetime.now(timezone.utc).isoformat()


def slot_available(state,limit):
    """Original scheduler keeps priority over its own unstarted baselines."""
    rows=state['methods'].values()
    return (not any(row['status']=='pending' for row in rows)
            and sum(row['status']=='running' for row in rows)<limit)


def binding_for(output,environment):
    plan=verify(output,environment)
    initial=output/'inputs/initial_skill/SKILL.md'
    if sha(initial)!=plan['initial_skill']['sha256']:
        raise ValueError('Frozen initial Skill no longer matches its source receipt')
    tasks=read(output/'inputs/test.json')
    if not tasks or any(task['split']!='test' for task in tasks):
        raise ValueError('Initial Skill baseline requires the same frozen test split')
    import tomllib
    with (output/'inputs/experiment.toml').open('rb') as stream:
        execution=tomllib.load(stream)['execution']
    binding={'method':NAME,'source_plan':str(output/'plan.json'),
        'source_plan_sha256':sha(output/'plan.json'),
        'implementation_sha256':sha(Path(__file__)),
        'initial_skill':str(initial),'initial_skill_sha256':sha(initial),
        'test_ids':[task['id'] for task in tasks],
        'workers':execution['workers'],'baseline_workers':execution['baseline_workers'],
        'task_retries':execution['task_retries'],
        'training':False,'validation':False,'adaptation':False,'patches':False,
        'models':plan['models'],'endpoints':plan['endpoints']}
    return plan,tasks,initial,binding


def comparison(output,plan):
    rows={}
    state=read(output/'run-status.json') if (output/'run-status.json').exists() else {'methods':{}}
    for method in [*plan['methods'],NAME]:
        path=output/'methods'/method/'result.json'
        if path.exists():
            result=read(path)
            rows[method]={key:result.get(key) for key in
                          ('status','count','successes','success_rate','mean_score')}
            rows[method]['result_path']=str(path)
        elif method==NAME:
            path=output/'initial-skill-status.json'
            rows[method]={'status':read(path)['status'] if path.exists() else 'pending'}
        else:
            rows[method]={'status':state['methods'].get(method,{}).get('status','pending')}
    save(output/'comparison-with-initial-skill.json',{
        'updated_at':now(),'source_plan_sha256':sha(output/'plan.json'),
        'test_count':plan['counts']['test'],'methods':rows})


def run(output,environment,*,prepare_only=False):
    output=Path(output).resolve(strict=True)
    folder=output/'methods'/NAME
    folder.mkdir(parents=True,exist_ok=True)
    with exclusive(output/'.initial-skill.lock'):
        plan,tasks,initial,binding=binding_for(output,environment)
        path=folder/'binding.json'
        if path.exists() and read(path)!=binding:
            raise ValueError('Initial Skill companion inputs changed; use a new experiment plan')
        save(path,binding)
        state={'status':'prepared' if prepare_only else 'waiting_for_slot','method':NAME,
               'test_total':len(tasks),'test_workers':binding['workers'],
               'output':str(folder),'training':False,'initial_skill_sha256':binding['initial_skill_sha256']}
        def checkpoint():
            save(output/'initial-skill-status.json',state)
            comparison(output,plan)
        checkpoint()
        if prepare_only:
            return state
        required=('EXECUTION_MODEL','EXECUTION_API_KEY','EXECUTION_BASE_URL')
        missing=[key for key in required if not environment.get(key)]
        if missing:
            raise ValueError('Missing execution environment: '+', '.join(missing))
        try:
            print('Initial Skill baseline queued; test count='+str(len(tasks)),flush=True)
            while True:
                scheduler=read(output/'run-status.json')
                if slot_available(scheduler,binding['baseline_workers']):
                    break
                time.sleep(5)
            # Check again after waiting: no changed models, code or frozen data.
            _,_,_,checked=binding_for(output,environment)
            if checked!=binding:
                raise ValueError('Initial baseline inputs changed while waiting')
            state.update(status='running',started_at=now())
            checkpoint()
            print('Initial Skill baseline started',flush=True)
            save(folder/'selected.json',{'skill':str(initial),'training':False,
                'policy':'unchanged frozen initial Skill; no adaptation, learning or patches'})
            text=initial.read_text(encoding='utf-8')
            result=evaluate(tasks,text,folder/'test',environment,
                            workers=binding['workers'],retries=binding['task_retries'])
            if sha(initial)!=binding['initial_skill_sha256']:
                raise ValueError('Initial Skill changed during evaluation')
            result={**result,'method':NAME,'initial_skill_sha256':binding['initial_skill_sha256'],
                    'training':False,'policy':'unchanged initial Skill; same frozen test tasks and execution settings'}
            save(folder/'test-summary.json',result)
            save(folder/'result.json',result)
            state.update(status='completed',finished_at=now(),completed=result['count'],
                         successes=result['successes'],success_rate=result['success_rate'])
            checkpoint()
            return result
        except BaseException as error:
            state.update(status='interrupted' if isinstance(error,KeyboardInterrupt) else 'failed',
                         error=redact(str(error),secret_values(environment)),finished_at=now())
            checkpoint()
            raise


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,default=ROOT/'.env.scienceworld')
    parser.add_argument('--prepare-only',action='store_true')
    args=parser.parse_args(argv)
    environment=load_environment(args.env_file)
    try:
        result=run(args.plan,environment,prepare_only=args.prepare_only)
        print('Status: '+result['status'],flush=True)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError,ValueError,RuntimeError) as error:
        print(redact(str(error),secret_values(environment)),file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
