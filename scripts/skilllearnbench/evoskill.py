"""Original EvoSkill loop with SkillLearnBench archive and whole-pack execution I/O."""
import asyncio
from contextlib import contextmanager
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import tomllib
from uuid import uuid4

from excutor.executor_adapter.storage import tree_hashes, write_json
from . import bindings


def check_dependencies():
    from method_input_adapters.evoskill.upstream import load_module
    load_module('harness.sdk_config').set_sdk('codex')
    load_module('loop')
    load_module('agent_profiles.skill_proposer.skill_proposer')
    load_module('agent_profiles.skill_generator.skill_generator')
    import openai_codex_sdk
    if not shutil.which('codex'):
        raise ValueError('EvoSkill requires the same Codex CLI used for ALFWorld')


def seed_entries(job):
    """Distinct role IDs reference the exact same physical training seed."""
    return [{'id':job['id']+'::'+split,'split':split,'task_type':job['family'],
             'task_ref':{'task_id':job['id'],'task_family':job['family']},
             'task_dir':job['task_dir']} for split in ('train','val')]


def create_adapter(job, request, workspace, output, environment, *, score_mode):
    from method_input_adapters.evoskill.adapter import SharedExecutionAdapter, snapshot_skills, archive_trace
    from method_input_adapters.evoskill.upstream import load_module
    trace_from_archive=bindings.bind(archive_trace,load_archive=bindings.load_archive)

    class SkillLearnBenchAdapter(SharedExecutionAdapter):
        def _run(self, question):
            entry=self.tasks[question]
            folder=self.output/('execution-'+uuid4().hex)
            folder.mkdir()
            pack=folder/'skills'
            hashes=snapshot_skills(self.workspace,pack)
            start=time.monotonic()
            source=bindings.execute(replace(request,skills_dir=pack),folder/'run',environment)
            trace,archive=trace_from_archive(source,model=self.model,
                duration_ms=int((time.monotonic()-start)*1000))
            if archive.task_id!=job['id']:
                raise ValueError('EvoSkill executed a different seed instance')
            if tree_hashes(pack)!=hashes:
                raise ValueError('Executor changed the EvoSkill candidate pack')
            value=float(archive.success) if self.score_mode=='hard' else archive.score
            self._receipts[trace.output.final_answer]=(question,value)
            write_json(folder/'trace.json',trace.model_dump(mode='json'))
            write_json(folder/'receipt.json',{'task':entry,'source':str(source),
                'score':value,'score_mode':self.score_mode,'skill_hashes':hashes})
            return trace

    # A family job has one seed; family jobs already run in separate scheduler
    # processes. Keep its environment calls serial, as with the existing methods.
    return SkillLearnBenchAdapter(seed_entries(job),None,workspace,output,
        model=environment['EXECUTION_MODEL'],score_mode=score_mode,concurrency=1)


@contextmanager
def method_transport(environment, output):
    """Bind SDK/CLI to the configured method gateway, isolated from other runs."""
    import openai_codex_sdk
    home=output/'codex-home'
    home.mkdir(mode=0o700)
    (home/'config.toml').write_text('model_provider = "skilllearnbench_method"\n\n'
        '[model_providers.skilllearnbench_method]\nname = "SkillLearnBench method gateway"\n'
        'base_url = '+json.dumps(environment['METHOD_BASE_URL'])+'\n'
        'env_key = "METHOD_API_KEY"\nwire_api = "responses"\n',encoding='utf-8')
    transport={**environment,'CODEX_HOME':str(home),
               'OPENAI_API_KEY':environment['METHOD_API_KEY'],
               'OPENAI_BASE_URL':environment['METHOD_BASE_URL']}
    original=openai_codex_sdk.Codex
    class MethodCodex(original):
        def __init__(self, options=None):
            super().__init__({**(options or {}),'api_key':environment['METHOD_API_KEY'],
                'base_url':environment['METHOD_BASE_URL'],'env':transport,
                'codex_path_override':shutil.which('codex')})
    previous={key:os.environ.get(key) for key in ('OPENAI_API_KEY','OPENAI_BASE_URL')}
    openai_codex_sdk.Codex=MethodCodex
    os.environ.update({key:transport[key] for key in previous})
    try:
        yield
    finally:
        openai_codex_sdk.Codex=original
        for key,value in previous.items():
            if value is None:
                os.environ.pop(key,None)
            else:
                os.environ[key]=value


def optimize(job, baseline, request, output, environment, optimizer):
    from method_input_adapters.evoskill.upstream import load_module
    check_dependencies()
    workspace=output/'program'
    shutil.copytree(request.skills_dir,workspace/'.claude/skills')
    (workspace/'.gitignore').write_text('.evoskill/\n.cache/\n.agents/\n',encoding='utf-8')
    for args in (['init','-q'],['config','user.name','SkillLearnBench experiment'],
                 ['config','user.email','skilllearnbench@localhost'],['add','.'],
                 ['commit','-qm','Initialize original family Skill pack']):
        subprocess.run(['git','-C',str(workspace),*args],check=True,capture_output=True)
    with Path(job['evoskill_config']).open('rb') as stream:
        values=tomllib.load(stream)['evoskill'].copy()
    score_mode=values.pop('score_mode')
    config=load_module('loop.config').LoopConfig(**values,evolution_mode='skill_only',concurrency=1)
    write_json(output/'seed-manifest.json',seed_entries(job))
    with method_transport(environment,output):
        harness,schemas=load_module('harness'),load_module('schemas')
        proposer=load_module('agent_profiles.skill_proposer.skill_proposer')
        generator=load_module('agent_profiles.skill_generator.skill_generator')
        agents=load_module('loop').LoopAgents(base=None,
            skill_proposer=harness.Agent(lambda:proposer.get_skill_proposer_options(
                model=optimizer.model,project_root=str(workspace)),schemas.SkillProposerResponse),
            skill_generator=harness.Agent(lambda:generator.get_skill_generator_options(
                model=optimizer.model,project_root=str(workspace)),schemas.ToolGeneratorResponse),
            prompt_proposer=None,prompt_generator=None)
        adapter=create_adapter(job,request,workspace,output/'executions',environment,score_mode=score_mode)
        manager=load_module('registry').ProgramManager(cwd=workspace)
        loop=adapter.build_loop(config,agents,manager,task_constraints=(
            'SkillLearnBench seed task, shared for training and validation. '
            'The executor delivers the complete Skill pack and resources in the task Docker environment.\n'
            +(request.task_dir/'instruction.md').read_text(encoding='utf-8')))
        outcome=asyncio.run(loop.run())
        manager.switch_to(outcome.best_program)
    final=output/'candidate_pack'
    shutil.copytree(workspace/'.claude/skills',final)
    if not list(final.glob('*/SKILL.md')):
        raise ValueError('EvoSkill did not export a nonempty final Skill pack')
    candidate=bindings.execute(replace(request,skills_dir=final),output/'source_replay',environment)
    return {'status':'completed','candidate_pack':str(final),'loop':asdict(outcome),
        'comparison':bindings.comparison(baseline,candidate),
        'candidate_policy':'upstream validation frontier; validation reuses the training seed; test absent from the loop'}
