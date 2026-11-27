"""Collect k independent fixed-Skill rollouts per seed, then run SkillPatch."""
import argparse
from dataclasses import replace
from pathlib import Path
import shutil
import tomllib

from excutor.executor_adapter.registry import get_execution_adapter
from excutor.executor_adapter.storage import jsonable, write_json
from excutor.excutor_runners.benchflow import BenchFlowBackend
from excutor.excutors import Executor
from method.skillpatch.config import load_stage_agent_config
from method.skillpatch.multi_rollout import analyze_and_generate
from set_up.environment import load_environment
from .handlers import ROOT, execution_environment, request_for


def collect(request, rounds, output, environment, *, executor=None):
    """Snapshot once; each round starts a new Executor run with those bytes."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    skill = output / 'skill'
    shutil.copytree(request.skills_dir, skill)
    request = replace(request, skills_dir=skill)
    executor = executor or Executor(get_execution_adapter('skilllearnbench'), BenchFlowBackend())
    records = []
    manifest = output / 'rollouts.json'
    write_json(manifest, {'skill': str(skill), 'rounds': records})
    for index in range(1, rounds + 1):
        archive = output / 'rollouts' / f'{index:06d}'
        # No score/status/eligibility gate: every returned execution is retained.
        result = executor.run(request, archive, execution_environment(environment))
        records.append({'round': index, 'archive': str(archive), 'result': jsonable(result)})
        write_json(manifest, {'skill': str(skill), 'rounds': records})
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT/'configs/skilllearnbench/experiment.toml')
    parser.add_argument('--agent-config', type=Path, default=ROOT/'configs/agents/evolution.toml')
    parser.add_argument('--execution-config', type=Path, default=ROOT/'configs/skilllearnbench/execution.toml')
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rounds', '-k', type=int, default=3)
    parser.add_argument('--tasks', nargs='*', help='Task families; omitted means all seed tasks')
    parser.add_argument('--collect-only', action='store_true')
    parser.add_argument('--manifest', type=Path, help='Analyze existing rollouts instead of collecting')
    args = parser.parse_args(argv)
    environment = load_environment(args.env_file)
    stage = None
    if not args.collect_only or args.manifest:
        _, stage = load_stage_agent_config(args.agent_config, 'stage1', environment=environment)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    if args.manifest:
        analyze_and_generate([args.manifest.resolve()], stage.agent, output/'method', environment)
        return
    if args.rounds < 1:
        parser.error('--rounds must be positive')
    with args.config.open('rb') as stream:
        cfg = tomllib.load(stream)
    tasks = (args.config.parent / cfg['tasks_dir']).resolve()
    skills = (args.config.parent / cfg['skills_dir']).resolve()
    results = []
    for instruction in sorted(tasks.glob('*/*/instruction.md')):
        task = instruction.parent
        family = task.parent.name
        if task.name != family + '-1' or (args.tasks and family not in args.tasks):
            continue
        folder = output / task.name
        job = {'task_dir': str(task), 'skills_dir': str(skills/family),
               'execution_config': str(args.execution_config.resolve()), 'output': str(folder/'input')}
        request = request_for(job, environment)
        manifest = collect(request, args.rounds, folder, environment)
        record = {'task': task.name, 'manifest': str(manifest)}
        if not args.collect_only:
            record['method'] = analyze_and_generate([manifest, instruction.resolve()],
                                                    stage.agent, folder/'method', environment)
        results.append(record)
        write_json(output/'result.json', {'tasks': results})
    write_json(output/'result.json', {'tasks': results})


if __name__ == '__main__':
    main()
