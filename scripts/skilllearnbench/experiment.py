"""SkillLearnBench: learn on seed instances, freeze Skills, test all instances.

Existing handlers use module:function, called with (job, environment).
No method implementation or execution adapter is modified.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
import fcntl
import hashlib
import importlib
import json
import math
from pathlib import Path
import shutil
import time
import tomllib
from excutor.executor_adapter.storage import tree_hashes, write_json
from set_up.environment import load_environment, redact, secret_values
ROOT = Path(__file__).resolve().parents[2]
TRAINING_METHODS = ('skillpatch', 'skillopt', 'trace2skill', 'evoskill')
METHODS = (*TRAINING_METHODS, 'no-skill', 'skillaligner')


def method_name(value):
    return {'noskill':'no-skill', 'no_skill':'no-skill'}.get(value,value)


def read(path):
    return json.loads(Path(path).read_text())


def handler(entry):
    module, name = entry.split(':', 1)
    import sys
    if str(ROOT) in sys.path:
        sys.path.remove(str(ROOT))
    sys.path.insert(0,str(ROOT))
    function = getattr(importlib.import_module(module), name)
    if not callable(function):
        raise ValueError(f'Not callable: {entry}')
    return function


def build_plan(path, names=(), methods=METHODS, concurrency=2, baseline_workers=2):
    methods=tuple(method_name(value) for value in methods)
    path = Path(path).resolve()
    with path.open('rb') as stream:
        cfg = tomllib.load(stream)
    if concurrency < 1 or baseline_workers < 1 or not methods or len(set(methods)) != len(methods) or set(methods)-set(METHODS):
        raise ValueError('Distinct supported methods and positive concurrency required')
    needs_skills=any(method!='no-skill' for method in methods)
    for key in ('tasks_dir', 'skills_dir'):
        cfg[key] = str((path.parent/cfg[key]).resolve(strict=key=='tasks_dir' or needs_skills))
    tasks, seen, families = [], set(), set()
    for doc in sorted(Path(cfg['tasks_dir']).glob('*/*/instruction.md')):
        task, family = doc.parent, doc.parent.parent.name
        if task.name in seen:
            raise ValueError(f'Duplicate instance ID: {task.name}')
        seen.add(task.name)
        families.add(family)
        if names and family not in names:
            continue
        for name in ('task.toml', 'environment/Dockerfile', 'tests/test.sh'):
            if not (task/name).is_file():
                raise ValueError(f'Missing input: {task/name}')
        pack = Path(cfg['skills_dir'])/family if needs_skills else None
        if pack is not None and not list(pack.glob('*/SKILL.md')):
            raise ValueError(f'Missing reference Skill pack: {pack}')
        with (task/'task.toml').open('rb') as stream:
            meta = tomllib.load(stream)
        tasks.append({'id':task.name, 'family':family, 'task_dir':str(task), 'skills_dir':str(pack) if pack else None,
                      'task_hashes':tree_hashes(task), 'skill_hashes':tree_hashes(pack) if pack else {},
                      'required_environment':meta.get('environment',{}).get('required_env',[])})
    if not tasks or len(set(names)) != len(names) or set(names)-families:
        raise ValueError('Select distinct task families; all their instances are included')
    train = []
    for family in sorted({task['family'] for task in tasks}):
        seed = family + '-1'
        if seed not in {task['id'] for task in tasks if task['family'] == family}:
            raise ValueError('Missing official seed instance: ' + seed)
        train.append(seed)
    splits = {'train': train, 'validation': list(train), 'test': [task['id'] for task in tasks]}
    for key,default in (('execution_config','execution.toml'),('optimizer_config','optimizer.toml'),('skillopt_config','skillopt.yaml')):
        cfg[key]=str((path.parent/cfg.get(key,str(ROOT/'configs/skilllearnbench'/default))).resolve(strict=True))
    cfg['evoskill_config']=str((path.parent/cfg.get('evoskill_config',str(ROOT/'configs/skilllearnbench/evoskill.toml'))).resolve(strict='evoskill' in methods))
    protected={}
    roots=('scripts/skilllearnbench','method_input_adapters','excutor','prompts','method/skillpatch',
           'method/skillopt/skillopt','method/trace2skill','method/skillaligner','method/evoskill/src')
    files=[file for root in roots for file in (ROOT/root).rglob('*.py') if '__pycache__' not in file.parts]
    files += [ROOT/'scripts/skillsbench/experiment.py']
    verifier_limits_path = ROOT/'configs/skilllearnbench/verifier-timeouts.toml'
    from .verifier_limits import load_verifier_timeouts
    verifier_timeouts = load_verifier_timeouts(verifier_limits_path)
    files.append(verifier_limits_path)
    files += list((ROOT/'configs').glob('skillpatch*.toml'))
    files += list((ROOT/'method/skillopt/configs').rglob('*.yaml'))
    files += [Path(cfg[key]) for key in ('execution_config','optimizer_config','skillopt_config')]
    if 'evoskill' in methods:
        files.append(Path(cfg['evoskill_config']))
    for file in files:
        protected[str(file)]=hashlib.sha256(file.read_bytes()).hexdigest()
    return {'protocol':'skilllearnbench-seed-all-instances-v2', 'config':cfg,'implementation_hashes':protected,
            'config_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'orchestrator_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'tasks':tasks, 'methods':list(methods), 'concurrency':concurrency,
            'baseline_workers':baseline_workers, 'verifier_timeout_overrides':verifier_timeouts,
            'splits':splits, 'counts':{key:len(value) for key,value in splits.items()},
            'policy':{'baseline':'shared references on seed instances only; with reference Skills',
                      'initialization':'original family pack independently for each family/method',
                      'validation':'reuse training seed instances; no independent validation set',
                      'evaluation':'freeze each family Skill pack; evaluate all instances including seeds',
                      'test_feedback':'never used for training, candidate selection or Skill updates',
                      'no_skill':'test only; no reference collection, learning, Skill or guide injection',
                      'skillaligner':'no training; per-instance public-query adaptation of frozen family reference Skills; no outcome feedback',
                      'accuracy':'mean of per-family instance pass rates; complete results required',
                      'failures':'block missing references; infrastructure error is not zero score',
                      'budgets':'native task.toml except explicit verifier_timeout_overrides; no added agent timeout, step or token limit'}}


@contextmanager
def exclusive(output):
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.with_suffix(output.suffix+'.lock').open('a') as stream:
        try:
            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another scheduler owns this output') from None
        yield


def verify(record):
    if record['status']=='completed' and tree_hashes(Path(record['archive'])) != record['archive_hashes']:
        raise ValueError('Completed archive changed')


def verify_frozen(record):
    if tree_hashes(Path(record['skill_pack'])) != record['skill_hashes']:
        raise ValueError('Frozen Skill pack changed')


def freeze_skill(record, destination, *, method, family, train_id):
    """Copy a method's unique final pack before exposing any test feedback."""
    verify(record)
    source = Path(record['skill_pack']).resolve(strict=True)
    archive = Path(record['archive']).resolve(strict=True)
    if not source.is_relative_to(archive) or not list(source.glob('*/SKILL.md')):
        raise ValueError('Method must export a final Skill pack inside its archive')
    if any(path.is_symlink() for path in source.rglob('*')):
        raise ValueError('Frozen Skill packs cannot contain symlinks')
    binding = {'method':method, 'family':family, 'train_id':train_id if method in TRAINING_METHODS else None,
               'initialization_instance':train_id,
               'validation_ids':[] if method=='skillaligner' else [train_id],
               'training':method in TRAINING_METHODS, 'source_archive':str(archive),
               'source_archive_hashes':record['archive_hashes'],
               'skill_pack':str(destination/'pack'), 'skill_hashes':tree_hashes(source)}
    receipt = destination/'frozen.json'
    if receipt.exists():
        if read(receipt) != binding:
            raise ValueError('Frozen Skill belongs to different training outputs')
        verify_frozen(binding)
        return binding
    destination.mkdir(parents=True,exist_ok=False)
    shutil.copytree(source,destination/'pack')
    verify_frozen(binding)
    write_json(receipt,binding)
    return binding


def invoke(entry, job, environment):
    try:
        folder=Path(job['output']).resolve()
        if (folder/'stage-result.json').is_file():
            if read(folder/'job.json')!=job:
                raise ValueError('Completed stage belongs to different inputs')
            result=read(folder/'stage-result.json')
            verify(result)
            return result
        folder.mkdir(parents=True,exist_ok=False)
        write_json(folder/'job.json',job)
        from .budgets import method_budgets
        with method_budgets(folder):
            result=handler(entry)(job,dict(environment))
        scores=result.get('candidate_scores',[result.get('score')])
        if result.get('status')!='completed' or (job.get('phase')!='initialize' and
                (not scores or any(type(score) not in (int,float) or not math.isfinite(score) or not 0<=score<=1 for score in scores))):
            raise ValueError('An official finite score in [0,1] is required')
        archive=Path(result['archive']).resolve(strict=True)
        if not archive.is_dir() or archive==folder or archive.is_relative_to(folder) is False:
            raise ValueError('Archive must be a dedicated subdirectory of the stage output')
        result={**result,'archive':str(archive),'archive_hashes':tree_hashes(archive)}
        if job.get('phase') in TRAINING_METHODS or job.get('phase')=='initialize':
            pack = Path(result.get('skill_pack','')).resolve(strict=True)
            if not pack.is_relative_to(archive) or not list(pack.glob('*/SKILL.md')):
                raise ValueError('Training must export a unique final family Skill pack')
        write_json(folder/'stage-result.json',result)
        return result
    except Exception as error:
        return {'status':'failed','error':redact(f'{type(error).__name__}: {error}',secret_values(environment))}


def preflight(plan, environment):
    entries=plan['config'].get('handlers',{})
    training=[method for method in plan['methods'] if method in TRAINING_METHODS]
    entries_needed=[*(['baseline'] if training else []),*training,'test',*(['initialize'] if 'skillaligner' in plan['methods'] else [])]
    for name in entries_needed:
        if not entries.get(name):
            raise ValueError(f'Missing existing entrypoint: handlers.{name}')
        handler(entries[name])
    required={'EXECUTION_MODEL','EXECUTION_API_KEY','EXECUTION_BASE_URL'}
    if training:
        required.update(('METHOD_MODEL','METHOD_API_KEY','METHOD_BASE_URL'))
    required.update(n for t in plan['tasks'] for n in t['required_environment'])
    if missing:=sorted(n for n in required if not environment.get(n)):
        raise ValueError(f'Missing environment variables: {missing}')
    if ('scripts.skilllearnbench.handlers:run_method' in (entries[name] for name in entries_needed)
            or 'scripts.skilllearnbench.handlers:initialize_skillaligner' in (entries[name] for name in entries_needed)):
        from .handlers import check_dependencies
        check_dependencies(plan['methods'])


def verify_inputs(plan):
    for file,checksum in plan.get('implementation_hashes',{}).items():
        if hashlib.sha256(Path(file).read_bytes()).hexdigest()!=checksum:
            raise ValueError('Pinned implementation/configuration changed: '+file)
    for task in plan['tasks']:
        if tree_hashes(Path(task['task_dir'])) != task['task_hashes'] or (task['skills_dir'] is not None and tree_hashes(Path(task['skills_dir'])) != task['skill_hashes']):
            raise ValueError('Original task or Skill pack changed')


def summarize(plan, state):
    """Official macro accuracy; missing results never become zero scores."""
    summary = {}
    for method in plan['methods']:
        by_family = {}
        for family in sorted({task['family'] for task in plan['tasks']}):
            tasks = [task for task in plan['tasks'] if task['family'] == family]
            rows = [state['tests'][method+'/'+task['id']] for task in tasks]
            scored = [row for row in rows if row['status'] == 'completed']
            by_family[family] = {'total':len(tasks), 'scored':len(scored),
                'accuracy':sum(row['score'] for row in scored)/len(tasks) if len(scored)==len(tasks) else None}
        rows = [state['tests'][method+'/'+task['id']] for task in plan['tasks']]
        rates = [row['accuracy'] for row in by_family.values()]
        summary[method] = {'total':len(rows), 'scored':sum(row['status']=='completed' for row in rows),
            'failed_or_blocked':sum(row['status']!='completed' for row in rows),
            'accuracy':sum(rates)/len(rates) if all(rate is not None for rate in rates) else None,
            'aggregation':'mean of per-family pass rates across all test instances, including seeds',
            'families':by_family}
    return summary


def training_gaps(plan,state):
    """Every seed must export a frozen family Skill before test work starts."""
    seeds=[task for task in plan['tasks'] if task['id'] in plan['splits']['train']]
    missing=[]
    for method in plan['methods']:
        if method not in (*TRAINING_METHODS,'skillaligner'):
            continue
        for task in seeds:
            key=method+'/'+task['id']
            if state['methods'].get(key,{}).get('status')!='completed':
                missing.append(key)
            frozen=state['frozen_skills'].get(method+'/'+task['family'])
            if frozen is None:
                missing.append('frozen:'+method+'/'+task['family'])
            else:
                verify_frozen(frozen)
    return missing


def run(plan,output,environment,*,resume=False,shared_baselines=None,test_gate=None):
    output=Path(output).resolve()
    with exclusive(output):
        preflight(plan,environment)
        verify_inputs(plan)
        plan={**plan,'runtime_identity':{key:environment.get(key) for key in (
            'EXECUTION_MODEL','EXECUTION_BASE_URL','METHOD_MODEL','METHOD_BASE_URL','SKILLPATCH_HARNESS')}}
        if resume:
            if read(output/'plan.json')!=plan:
                raise ValueError('Frozen inputs or configuration changed')
            state=read(output/'result.json')
            for record in (*state['baselines'].values(),*state['methods'].values(),*state['tests'].values()):
                verify(record)
            for record in state['frozen_skills'].values():
                verify_frozen(record)
        else:
            output.mkdir(parents=True,exist_ok=False)
            write_json(output/'plan.json',plan)
            state={'status':'running','baselines':dict(shared_baselines or {}),'methods':{},'frozen_skills':{},'tests':{}}
            for record in state['baselines'].values():
                verify(record)
        def save():
            write_json(output/'result.json',redact(state,secret_values(environment)))
        state['status']='running'
        save()
        def execute_jobs(entry, jobs, target):
            with ProcessPoolExecutor(max_workers=plan['concurrency']) as pool:
                futures={pool.submit(invoke,entry,job,environment):key for key,job in jobs}
                for future in as_completed(futures):
                    key=futures[future]
                    target[key]=future.result()
                    save()
                    print(state['phase'],key,target[key]['status'],flush=True)
        seed_tasks = [task for task in plan['tasks'] if task['id'] in plan['splits']['train']]
        settings = {key:plan['config'][key] for key in ('execution_config','optimizer_config','skillopt_config','evoskill_config')}
        training=[method for method in plan['methods'] if method in TRAINING_METHODS]
        try:
            for phase in (('baseline',*training) if training else ()):
                verify_inputs(plan)
                state['phase']=phase
                target=state['baselines'] if phase=='baseline' else state['methods']
                jobs=[]
                for task in seed_tasks:
                    key=task['id'] if phase=='baseline' else phase+'/'+task['id']
                    if key in target:
                        continue
                    baseline=state['baselines'].get(task['id'])
                    if phase!='baseline' and baseline['status']!='completed':
                        target[key]={'status':'blocked','reason':'No valid shared reference'}
                        continue
                    jobs.append((key,{**task,'benchmark':'skilllearnbench','phase':phase,
                        'baseline':baseline,'output':str(output/phase/task['id']),'policy':plan['policy'],
                        'train_ids':[task['id']], 'validation_ids':[task['id']], **settings}))
                save()
                execute_jobs(plan['config']['handlers'][phase],jobs,target)
                for record in state['baselines'].values():
                    verify(record)
                if phase=='baseline':
                    write_json(output/'trajectory_manifest.json',state['baselines'])
                else:
                    for task in seed_tasks:
                        record=state['methods'][phase+'/'+task['id']]
                        if record['status']!='completed':
                            continue
                        key=phase+'/'+task['family']
                        state['frozen_skills'][key]=freeze_skill(record,output/'frozen_skills'/phase/task['family'],
                            method=phase,family=task['family'],train_id=task['id'])
                    save()
            if 'skillaligner' in plan['methods']:
                state['phase']='initialize'
                jobs=[]
                for task in seed_tasks:
                    key='skillaligner/'+task['id']
                    if key not in state['methods']:
                        jobs.append((key,{**task,'benchmark':'skilllearnbench','phase':'initialize',
                            'output':str(output/'skillaligner'/task['id']), **settings}))
                execute_jobs(plan['config']['handlers']['initialize'],jobs,state['methods'])
                for task in seed_tasks:
                    record=state['methods']['skillaligner/'+task['id']]
                    if record['status']=='completed':
                        state['frozen_skills']['skillaligner/'+task['family']]=freeze_skill(record,
                            output/'frozen_skills/skillaligner'/task['family'],method='skillaligner',
                            family=task['family'],train_id=task['id'])
                save()
            missing=training_gaps(plan,state)
            if missing:
                state.update(status='waiting_training',phase='training',missing_training=missing)
                save()
                return state
            # A coordinator can hold every method's tests until a bootstrap
            # recovery has completed and its family Skills have been frozen.
            if test_gate is not None:
                while Path(test_gate).exists():
                    state['phase']='waiting_test_gate'
                    save()
                    time.sleep(2)
                if training_gaps(plan,state):
                    raise ValueError('Training readiness changed while testing was held')
            # All method training and freezing finishes before any test feedback exists.
            state['phase']='test'
            save()
            for method in plan['methods']:
                verify_inputs(plan)
                jobs=[]
                for task in plan['tasks']:
                    key=method+'/'+task['id']
                    if key in state['tests']:
                        continue
                    frozen=state['frozen_skills'].get(method+'/'+task['family'])
                    if frozen is None and method!='no-skill':
                        state['tests'][key]={'status':'blocked','reason':'No frozen family Skill pack'}
                        continue
                    if frozen is not None:
                        verify_frozen(frozen)
                    jobs.append((key,{**task,'benchmark':'skilllearnbench','phase':'test','method':method,
                        'skills_dir':frozen['skill_pack'] if frozen else None,'frozen_skill':frozen,
                        'output':str(output/'test'/method/task['id']), 'policy':plan['policy'], **settings}))
                save()
                execute_jobs(plan['config']['handlers']['test'],jobs,state['tests'])
                for frozen in state['frozen_skills'].values():
                    verify_frozen(frozen)
            verify_inputs(plan)
            records=[*state['baselines'].values(),*state['methods'].values(),*state['tests'].values()]
            state['status']='completed' if all(r['status']=='completed' for r in records) else 'completed_with_errors'
            write_json(output/'summary.json',summarize(plan,state))
        except BaseException:
            state['status']='interrupted'
            raise
        finally:
            save()
        return state


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=ROOT/'configs/skilllearnbench/experiment.toml')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,default=ROOT/'.env.scienceworld')
    parser.add_argument('--tasks',nargs='+',default=(),help='Task family names; include every instance of each family')
    parser.add_argument('--methods',nargs='+',type=method_name,choices=METHODS,default=METHODS)
    parser.add_argument('--concurrency',type=int,default=2)
    parser.add_argument('--baseline-workers',type=int,default=2)
    parser.add_argument('--prepare-only',action='store_true')
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args(argv)
    plan=build_plan(args.config,args.tasks,args.methods,args.concurrency,args.baseline_workers)
    if args.prepare_only:
        if args.resume:
            parser.error('--prepare-only and --resume cannot be combined')
        with exclusive(args.output.resolve()):
            args.output.mkdir(parents=True,exist_ok=False)
            write_json(args.output/'plan.json',plan)
            write_json(args.output/'result.json',{'status':'prepared','live_execution_verified':False})
        print(json.dumps({'status':'prepared','tasks':len(plan['tasks']),
            'counts':plan['counts'],
            'families':len({t['family'] for t in plan['tasks']}),
            'unbound_handlers':[n for n in (*(['baseline'] if any(m in TRAINING_METHODS for m in plan['methods']) else []),
                *(m for m in plan['methods'] if m in TRAINING_METHODS),'test',
                *(['initialize'] if 'skillaligner' in plan['methods'] else [])) if not plan['config'].get('handlers',{}).get(n)]}))
        return 0
    from .parallel import run_parallel
    state=run_parallel(plan,args.output,load_environment(args.env_file),args.env_file,resume=args.resume)
    return 0 if state['status']=='completed' else 2


if __name__=='__main__':
    raise SystemExit(main())
