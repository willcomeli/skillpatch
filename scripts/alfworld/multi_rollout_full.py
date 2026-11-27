"""Full ALFWorld protocol: joint rollouts, boundary induction, Stage3, frozen test."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
import json
import multiprocessing
import os
from pathlib import Path
import shutil

from excutor.executor_adapter.storage import write_json
from excutor.runner_common.launcher import run_native
from harness.agent_client import AgentClient
from method.skillpatch.config import load_stage_agent_config
from method.skillpatch.multi_rollout import analyze_and_generate, PROMPTS
from scripts.alfworld.protocol import discover
from scripts.alfworld.runtime import execution_config
from set_up.environment import load_environment

ROOT = Path(__file__).resolve().parents[2]


def execute_task(row, skill, folder, environment, split):
    os.environ['ALFWORLD_DATA'] = environment['ALFWORLD_DATA']
    folder.mkdir(parents=True, exist_ok=True)
    execution = folder/'execution'
    receipt = execution/'result.json'
    if receipt.exists():
        saved = json.loads(receipt.read_text())
        if saved.get('status') == 'completed':
            return saved
    if execution.exists():
        attempts = folder/'attempts'
        attempts.mkdir(exist_ok=True)
        execution.rename(attempts/f'execution-{len(list(attempts.iterdir()))+1:06d}')
    tasks = folder/'tasks.json'
    write_json(tasks, [row['task_ref']])
    base = execution_config(ROOT/'configs/alfworld/execution.toml', environment)
    config = replace(base, tasks_path=tasks, skill_path=skill,
                     runner_options={**base.runner_options, 'initialize_full_env': False,
                                     'alfworld_split': split})
    return run_native(config, folder/'execution', environment)


def train_job(row, root, rounds, environment):
    folder = root/'training'/row['id']
    skill = root/'inputs/SKILL.md'
    records = []
    manifest = folder/'rollouts.json'
    for index in range(1, rounds+1):
        run = folder/'rollouts'/f'{index:06d}'
        result = execute_task(row, skill, run, environment, 'train')
        records.append({'round': index, 'archive': str(run/'execution'), 'result': result})
        write_json(manifest, {'skill': str(skill), 'task': row['task_ref'], 'rounds': records})
    _, agent = load_stage_agent_config(root/'inputs/evolution.toml', 'stage1', environment=environment)
    result = analyze_and_generate([manifest, skill], agent.agent, folder/'method',
                                  environment, boundary_aware=True, resume=True)
    return {'task': row['id'], **result, 'manifest': str(manifest)}


def test_job(row, root, environment, condition):
    skill = root/('inputs/SKILL.md' if condition == 'initial' else 'frozen/SKILL.md')
    return execute_task(row, skill, root/'test'/condition/row['id'], environment, 'eval_out_of_distribution')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rounds', type=int, default=2)
    parser.add_argument('--workers', type=int, default=10)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args(argv)
    environment = load_environment(args.env_file)
    environment.setdefault('ALFWORLD_DATA', str(ROOT.parent/'datasets/alfworld-data'))
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=args.resume)
    (root/'inputs').mkdir(exist_ok=args.resume)
    if not args.resume:
        shutil.copyfile(ROOT/'method/eviskill/skills/alfworld_initial.md', root/'inputs/SKILL.md')
    # Keep prompt paths valid by making them absolute in the saved agent config.
    config = (ROOT/'configs/agents/evolution.toml').read_text().replace('../../prompts/', str(ROOT/'prompts')+'/')
    if not args.resume:
        (root/'inputs/evolution.toml').write_text(config)
    cohorts = (json.loads((root/'plan.json').read_text())['cohorts'] if args.resume
               else discover(Path(environment['ALFWORLD_DATA'])))
    if args.resume:
        args.rounds = json.loads((root/'plan.json').read_text())['rounds']
    if not args.resume:
        write_json(root/'plan.json', {'rounds': args.rounds, 'workers': args.workers,
        'induction': 'boundary-aware', 'stage3': True, 'cohorts': cohorts,
        'counts': {k:len(v) for k,v in cohorts.items()},
        'protocol': 'existing EviSkill seed42 train96/val48/full valid_unseen; no val selection'})
    state = (json.loads((root/'status.json').read_text()) if args.resume else
             {'training': {}, 'tests': {}})
    state.update(status='running', phase='training', workers=args.workers)
    state.setdefault('worker_history', []).append({'workers':args.workers, 'resume':args.resume})
    def save():
        write_json(root/'status.json', state)
    save()
    try:
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('spawn')) as pool:
            futures = {pool.submit(train_job, row, root, args.rounds, environment): row['id'] for row in cohorts['train']
                       if state['training'].get(row['id'], {}).get('status') != 'completed'}
            for future in as_completed(futures):
                key = futures[future]
                state['training'][key] = future.result()
                save()
                print('training', len(state['training']), '/', len(futures), key, flush=True)
        if any(row['status'] != 'completed' for row in state['training'].values()):
            state.update(status='failed', phase='training_transport_error')
            save()
            return
        state['phase'] = 'stage3'
        save()
        index = root/'stage3-input.json'
        write_json(index, {'skill': str(root/'inputs/SKILL.md'),
                          'sources': [state['training'][row['id']] for row in cohorts['train']]})
        _, agent = load_stage_agent_config(root/'inputs/evolution.toml', 'stage3', environment=environment)
        if (root/'stage3').exists():
            history = root/'stage3-attempts'
            history.mkdir(exist_ok=True)
            (root/'stage3').rename(history/f'{len(list(history.iterdir()))+1:06d}')
        result = AgentClient().run(replace(agent.agent, timeout_sec=None),
            (PROMPTS/'multi_rollout_consolidation.md').read_text(), [index, root/'inputs/SKILL.md'],
            root/'stage3', environment, progress=print)
        if result.status != 'completed':
            state.update(status=result.status, errors=result.errors)
            save()
            return
        shutil.copyfile(result.report_path, root/'stage3.json')
        proposal = json.loads((root/'stage3.json').read_text())
        (root/'frozen').mkdir(exist_ok=True)
        # Keep the original body and append the unfiltered final supplements.
        text = (root/'inputs/SKILL.md').read_text()+'\n\n# SkillPatch supplements\n'
        for patch in proposal['patches']:
            text += '\n## When to use\n'+str(patch.get('when_to_use') or '')+'\n\n## How to interpret\n'+str(patch.get('how_to_interpret') or '')+'\n'
        (root/'frozen/SKILL.md').write_text(text)
        shutil.copyfile(root/'stage3.json', root/'frozen/patches.json')
        state['phase'] = 'test'
        save()
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('spawn')) as pool:
            futures = {pool.submit(test_job, row, root, environment, condition): condition+'/'+row['id']
                       for condition in ('initial', 'skillpatch') for row in cohorts['test']
                       if state['tests'].get(condition+'/'+row['id'], {}).get('status') != 'completed'}
            for future in as_completed(futures):
                key = futures[future]
                state['tests'][key] = future.result()
                save()
                print('test', len(state['tests']), '/', len(futures), key, flush=True)
        summary = {}
        for condition in ('initial', 'skillpatch'):
            tasks = []
            for key, batch in state['tests'].items():
                if key.startswith(condition+'/'):
                    tasks += [json.loads(Path(path).read_text()) for path in batch.get('task_results', [])]
            summary[condition] = {'expected': len(cohorts['test']), 'recorded': len(tasks),
                'successes': sum(task.get('success') is True for task in tasks),
                'success_rate': sum(task.get('success') is True for task in tasks)/len(tasks) if tasks else None}
        write_json(root/'summary.json', summary)
        complete = all(batch.get('status') == 'completed' for batch in state['tests'].values())
        state.update(status='completed' if complete else 'completed_with_errors', phase='finished')
        save()
    except BaseException as error:
        from set_up.environment import redact, secret_values
        state.update(status='failed', error=redact(str(error), secret_values(environment)))
        save()
        raise


if __name__ == '__main__':
    main()
