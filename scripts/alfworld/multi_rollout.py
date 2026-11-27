"""Run one ALFWorld training task k times with the same Skill, then analyze jointly."""
import argparse
from dataclasses import replace
import os
from pathlib import Path
import shutil

from excutor.executor_adapter.storage import write_json
from excutor.runner_common.launcher import run_native
from method.skillpatch.config import load_stage_agent_config
from method.skillpatch.multi_rollout import analyze_and_generate
from scripts.alfworld.runtime import execution_config
from set_up.environment import load_environment

ROOT = Path(__file__).resolve().parents[2]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gamefile', type=Path, required=True)
    parser.add_argument('--skill', type=Path, default=ROOT/'method/eviskill/skills/alfworld_initial.md')
    parser.add_argument('--execution-config', type=Path, default=ROOT/'configs/alfworld/execution.toml')
    parser.add_argument('--agent-config', type=Path, default=ROOT/'configs/agents/evolution.toml')
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rounds', '-k', type=int, default=2)
    parser.add_argument('--collect-only', action='store_true')
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error('--rounds must be positive')
    environment = load_environment(args.env_file)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    skill = output/'SKILL.md'
    shutil.copyfile(args.skill, skill)
    tasks = output/'tasks.json'
    write_json(tasks, [{'task_id': 'multi-rollout-train', 'gamefile': str(args.gamefile.resolve())}])
    base = execution_config(args.execution_config, environment)
    options = {**base.runner_options, 'alfworld_split': 'train'}
    config = replace(base, tasks_path=tasks, skill_path=skill, runner_options=options)
    # The native ALFWorld environment reads its data root from the process env.
    data = environment.get('ALFWORLD_DATA', str(ROOT.parent/'datasets/alfworld-data'))
    os.environ['ALFWORLD_DATA'] = data
    rounds = []
    manifest = output/'rollouts.json'
    for index in range(1, args.rounds + 1):
        folder = output/'rollouts'/f'{index:06d}'
        print(f'Collecting ALFWorld rollout {index}/{args.rounds}', flush=True)
        result = run_native(config, folder, environment)
        rounds.append({'round': index, 'archive': str(folder), 'result': result})
        write_json(manifest, {'skill': str(skill), 'task': str(tasks), 'rounds': rounds})
    if not args.collect_only:
        _, stage = load_stage_agent_config(args.agent_config, 'stage1', environment=environment)
        result = analyze_and_generate([manifest, skill, tasks], stage.agent, output/'method', environment)
        print('SkillPatch:', result['status'], flush=True)


if __name__ == '__main__':
    main()
