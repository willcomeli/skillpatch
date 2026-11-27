"""Orchestration bindings to the existing execution entrypoint."""
from dataclasses import replace
from pathlib import Path
import math
import tomllib
from excutor.executor_adapter.registry import get_execution_adapter
from excutor.executor_adapter.storage import hash_manifest, tree_hashes
from excutor.excutor_runners.benchflow import BenchFlowBackend
from excutor.excutors import Executor
from set_up.config import load_config

ROOT = Path(__file__).resolve().parents[2]


def reference_pack(job):
    """Stage native Skill directory names without changing any Skill bytes."""
    import shutil
    from types import SimpleNamespace
    from prompts.prompt_augmenters.skill_invocation import expected_skills
    from excutor.executor_adapter.storage import write_json
    source=Path(job['skills_dir'])
    if any(p.is_symlink() for p in source.rglob('*')):
        raise ValueError('Skill packs must not contain symlinks')
    mapping={}
    for skill in expected_skills(SimpleNamespace(skills_dir=source)):
        old=Path(skill['relative_path']).parts[0]
        name=skill['name']
        if name in {'.','..'}:
            raise ValueError('Unsafe Skill directory name')
        mapping[old]=name
    if len(set(mapping.values()))!=len(mapping):
        raise ValueError('Skill names collide after directory normalization')
    if all(left==right for left,right in mapping.items()):
        return source
    target=Path(job['output'])/'reference-pack'
    target.mkdir(parents=True,exist_ok=False)
    for entry in source.iterdir():
        destination=target/mapping.get(entry.name,entry.name)
        if entry.is_dir():
            shutil.copytree(entry,destination)
        else:
            shutil.copy2(entry,destination)
    write_json(Path(job['output'])/'skill-directory-mapping.json',{
        'source':str(source),'mapping':mapping,'content_policy':'directory names only; every file byte preserved'})
    return target


def request_for(job, environment):
    config = Path(job.get('execution_config', ROOT/'configs/skilllearnbench/execution.toml'))
    request, _ = load_config(config)
    task = Path(job['task_dir'])
    with (task/'task.toml').open('rb') as stream:
        native = tomllib.load(stream)
    timeout = native.get('environment', {}).get('build_timeout_sec', 1800)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('Invalid native build timeout')
    testing = job.get('phase') == 'test'
    no_skill = testing and job.get('method') == 'no-skill'
    if no_skill and (job.get('skills_dir') is not None or job.get('frozen_skill') is not None):
        raise ValueError('No Skill must not receive a Skill pack')
    return replace(request, benchmark='skilllearnbench', task_dir=task,
                   skills_dir=None if no_skill else (Path(job['skills_dir']) if testing else reference_pack(job)),
                   skill_mode='no-skill' if no_skill else 'with-skill',
                   skill_condition='baseline' if no_skill else ('learned-frozen' if testing else 'reference-explicit'),
                   explicit_skill_read=not no_skill,
                   model='openai/'+environment['EXECUTION_MODEL'].removeprefix('openai/'),
                   sandbox_setup_timeout=math.ceil(timeout), agent_idle_timeout=0)


def execution_environment(environment):
    env = dict(environment)
    env['BENCHFLOW_PROVIDER_API_KEY'] = environment['EXECUTION_API_KEY']
    env['BENCHFLOW_PROVIDER_BASE_URL'] = environment['EXECUTION_BASE_URL']
    return env


def run_reference(job, environment):
    request = request_for(job, environment)
    output = Path(job['output'])/'execution'
    result = Executor(get_execution_adapter('skilllearnbench'), BenchFlowBackend()).run(
        request, output, execution_environment(environment),
        expected_skill_digest=hash_manifest(tree_hashes(request.skills_dir)))
    from .scoring import usable_scored_execution
    if not usable_scored_execution(result):
        raise ValueError(f'Reference execution {result.status}: {output}/result.json')
    feedback = result.feedback
    if feedback.status != 'scored' or feedback.issues:
        raise ValueError('Official verifier feedback is unavailable or invalid')
    return {'status':'completed', 'archive':str(output), 'score':feedback.metrics.get('reward')}


def prepare_reference(job, environment):
    """Real adapter + Executor snapshot validation, without backend execution."""
    request = request_for(job, environment)
    result = Executor(get_execution_adapter('skilllearnbench'), BenchFlowBackend()).run(
        request, Path(job['output'])/'execution', execution_environment(environment),
        prepare_only=True, expected_skill_digest=hash_manifest(tree_hashes(request.skills_dir)))
    if result.status != 'prepared':
        raise ValueError(f'Reference preparation {result.status}: {result.errors}')
    return result


def run_method(job,environment):
    import json
    from types import SimpleNamespace
    from set_up.optimizer_config import resolve_optimizer
    from excutor.executor_adapter.storage import tree_hashes
    from .bindings import install_diagnosis
    from .methods import optimize_skillpatch,optimize_pack
    from .validation_source import load_request
    install_diagnosis()
    baseline=Path(job['baseline']['archive'])
    if tree_hashes(baseline)!=job['baseline']['archive_hashes']:
        raise ValueError('Shared reference archive changed')
    raw=json.loads((baseline/'result.json').read_text())
    # Replay the pinned original Harbor source: prepared snapshots already carry
    # .skilllearnbench adaptation metadata and must not be adapted a second time.
    request=replace(load_request(baseline/'request.json'),skills_dir=Path(raw['prepared']['skills_dir']))
    native=SimpleNamespace(model=environment['EXECUTION_MODEL'],api_key_env='EXECUTION_API_KEY',
                           base_url_env='EXECUTION_BASE_URL',base_url=environment['EXECUTION_BASE_URL'])
    optimizer=resolve_optimizer(Path(job.get('optimizer_config',ROOT/'configs/skilllearnbench/optimizer.toml')),native,environment)
    environment=execution_environment(environment)
    environment[optimizer.base_url_env]=optimizer.base_url
    output=Path(job['output'])/'method-outputs'
    output.mkdir(parents=True,exist_ok=False)
    method=job['phase']
    from contextlib import redirect_stdout,redirect_stderr
    with (output/'run.log').open('w') as log,redirect_stdout(log),redirect_stderr(log):
        if method=='skillpatch':
            result=optimize_skillpatch(baseline,request,output,environment,optimizer)
        elif method=='evoskill':
            from .evoskill import optimize
            result=optimize(job,baseline,request,output,environment,optimizer)
        else:
            result=optimize_pack(method,baseline,request,output,environment,optimizer,
                                 Path(job.get('skillopt_config',ROOT/'configs/skilllearnbench/skillopt.yaml')))
    if tree_hashes(baseline)!=job['baseline']['archive_hashes']:
        raise ValueError('Method changed shared reference archive')
    from excutor.executor_adapter.storage import write_json
    from set_up.environment import redact,redact_artifacts,secret_values
    write_json(output/'method-result.json',redact(result,secret_values(environment)))
    redact_artifacts(output,secret_values(environment))
    if result.get('status')!='completed':
        raise ValueError(f'Method {method} did not complete')
    source_pack=Path(result['candidate_pack']).resolve(strict=True)
    if not source_pack.is_relative_to(output.resolve()):
        raise ValueError('Final Skill pack must belong to this training archive')
    # Normalize directory names once before freezing, never during testing.
    final_pack=reference_pack({'skills_dir':str(source_pack),'output':str(output/'final-layout')})
    comparisons=([result['comparison']] if 'comparison' in result else
                 [row['comparison'] for row in result.get('issues',[]) if 'comparison' in row])
    if not comparisons:
        raise ValueError('Method produced no official source replay comparison')
    return {'status':'completed','archive':str(output),
            'skill_pack':str(final_pack),
            'score':comparisons[0]['candidate_score'] if len(comparisons)==1 else None,
            'comparisons':comparisons,'candidate_scores':[row['candidate_score'] for row in comparisons],
            'candidate_policy':result.get('candidate_policy','single selected Skill pack')}


def run_test(job, environment):
    """Execute one instance; SkillAligner adapts public input without outcome feedback."""
    from .experiment import verify_frozen
    from .bindings import execute, load_archive
    frozen=job['frozen_skill']
    if job['method']=='no-skill':
        if frozen is not None or job['skills_dir'] is not None:
            raise ValueError('No Skill must not receive a frozen Skill pack')
        request=request_for(job,environment)
        output=execute(request,Path(job['output'])/'execution',execution_environment(environment))
        archive=load_archive(output)
        if archive.task_id!=job['id']:
            raise ValueError('Test result belongs to a different instance')
        return {'status':'completed','archive':str(output),'score':archive.score,
                'family':job['family'],'skill_hashes':None,'skill_mode':'no-skill'}
    if frozen['family']!=job['family'] or frozen['method']!=job['method']:
        raise ValueError('Frozen Skill belongs to another task family or method')
    if Path(job['skills_dir']).resolve()!=Path(frozen['skill_pack']).resolve():
        raise ValueError('Test must use the exact frozen Skill pack')
    verify_frozen(frozen)
    request=request_for(job,environment)
    if job['method']=='skillaligner':
        from .skillaligner import adapt_request
        request=adapt_request(job,request,environment)
    output=execute(request,Path(job['output'])/'execution',execution_environment(environment))
    archive=load_archive(output)
    if archive.task_id!=job['id']:
        raise ValueError('Test result belongs to a different instance')
    verify_frozen(frozen)
    return {'status':'completed','archive':str(output),'score':archive.score,
            'family':job['family'],'skill_hashes':frozen['skill_hashes']}


def initialize_skillaligner(job, environment):
    """Freeze original family Skills only; no reference rollout or training."""
    import shutil
    from excutor.executor_adapter.storage import write_json
    archive=Path(job['output'])/'initial-skills'
    archive.mkdir()
    source=reference_pack(job)
    pack=archive/'pack'
    shutil.copytree(source,pack)
    write_json(archive/'initialization.json',{'family':job['family'],'source':job['skills_dir'],
        'source_hashes':tree_hashes(Path(job['skills_dir'])),'training':False,'validation':False,
        'implementation':'existing independent SkillAligner paper reproduction, as in ALFWorld'})
    return {'status':'completed','archive':str(archive),'skill_pack':str(pack),'training':False}


def check_dependencies(methods):
    """Check each upstream in a fresh process; their generic package names clash."""
    import subprocess
    import sys
    for method in methods:
        if method=='no-skill':
            continue
        process=subprocess.run([sys.executable,'-m','scripts.skilllearnbench.check_method',method],
            cwd=ROOT,text=True,capture_output=True)
        if process.returncode:
            raise ValueError('Dependency check failed for '+method+': '+(process.stderr or process.stdout)[-2500:])


def _check_dependencies(methods):
    """Import real selected entrypoints before collecting any paid reference."""
    from .bindings import install_diagnosis
    install_diagnosis()
    if 'skillopt' in methods:
        from skillopt.engine.trainer import ReflACTTrainer
        from method_input_adapters.skillopt.adapter import SharedExecutionAdapter
    if 'trace2skill' in methods:
        from method_input_adapters.trace2skill.upstream import activate
        activate()
        from skill_evolver.parallel_success_evolving_agent import CombinedParallelSkillEvolver
    if 'skillpatch' in methods:
        from method.skillpatch.patch_diagnosis.discovery import run_discovery
        from method.skillpatch.patch_generation.pipeline import run_stage2
        from method.skillpatch.patch_validation.skillsbench_patch_validation.pipeline import run_validation
    if 'evoskill' in methods:
        from .evoskill import check_dependencies as check_evoskill
        check_evoskill()
    if 'skillaligner' in methods:
        from method.skillaligner import adapt, render_guide
        from openai import OpenAI
