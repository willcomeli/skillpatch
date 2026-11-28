"""Orchestrate k=1/3 with existing multi-rollout boundary induction and Stage3."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import shutil
import time
from zoneinfo import ZoneInfo

from excutor.executor_adapter.storage import tree_hashes, write_json
from harness.agent_client import AgentClient
from method.skillpatch.config import load_stage_agent_config
from method.skillpatch.multi_rollout import analyze_and_generate
from set_up.environment import load_environment, redact, secret_values
from .experiment import ROOT, exclusive, invoke, verify, verify_frozen, verify_inputs


def read(path):
    return json.loads(Path(path).read_text())


def timestamp():
    return datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds')


def run_execution(job, environment, folder, entry):
    """Keep valid zeros; retry only executions rejected by the native scorer."""
    folder = Path(folder)
    receipt = folder / 'completed.json'
    if receipt.exists():
        result = read(receipt)
        verify(result)
        return result
    for number in range(1, 4):
        attempt = folder / f'attempt-{number:03d}'
        if (attempt / 'failure.json').exists():
            continue
        result = invoke(entry, {**job, 'output': str(attempt)}, environment)
        if result['status'] == 'completed':
            write_json(receipt, result)
            return result
        write_json(attempt / 'failure.json', result)
        time.sleep(5 * number)
    raise RuntimeError('Native execution failed after three retained attempts: ' + str(folder))


def collect_job(task, root, environment):
    root = Path(root)
    records = []
    for number in (1, 2, 3):
        job = {**task, 'phase': 'baseline', 'benchmark': 'skilllearnbench',
               'execution_config': str(root / 'inputs/execution.toml')}
        record = run_execution(job, environment,
            root / 'shared' / task['id'] / f'round-{number}',
            'scripts.skilllearnbench.handlers:run_reference')
        records.append(record)
        if number == 1:
            write_json(root / 'shared' / task['id'] / 'round-1.json', record)
    write_json(root / 'shared' / task['id'] / 'three-rounds.json', records)
    return records


def render_supplements(original, proposal, output):
    """Deliver family-wide guidance alongside byte-identical original resources."""
    shutil.copytree(original, output)
    guidance = output / 'skillpatch-guidance'
    if guidance.exists():
        raise ValueError('Reserved guidance Skill name collides with original pack')
    guidance.mkdir()
    text = ('---\nname: skillpatch-guidance\ndescription: Supplementary guidance for '
            'using the original task-provided Skills.\n---\n\n'
            '# SkillPatch supplementary guidance\n\n'
            'Read this together with the original Skills. Each supplement applies '
            'to its stated conditions and original instruction.\n')
    for index, patch in enumerate(proposal['patches'], 1):
        # Retain every proposed entry; do not select by status or score.
        text += f'\n## Supplement {index}\n'
        if patch.get('target') is not None:
            text += '\nOriginal target: ' + json.dumps(patch['target'], ensure_ascii=False) + '\n'
        text += '\n### When to use\n' + str(patch.get('when_to_use') or '')
        text += '\n\n### How to interpret\n' + str(patch.get('how_to_interpret') or '') + '\n'
    (guidance / 'SKILL.md').write_text(text)
    for name, checksum in tree_hashes(original).items():
        if tree_hashes(output).get(name) != checksum:
            raise ValueError('Original Skill resource changed during delivery')


def train_job(task, rounds, root, environment):
    root = Path(root)
    variant = f'k{rounds}'
    folder = root / variant / 'training' / task['id']
    done = folder / 'completed.json'
    if done.exists():
        record = read(done)
        verify_frozen(record)
        return record
    folder.mkdir(parents=True, exist_ok=True)
    first = read(root / 'shared' / task['id'] / 'round-1.json')
    records = [first] if rounds == 1 else read(root / 'shared' / task['id'] / 'three-rounds.json')
    for record in records:
        if not Path(record['archive']).resolve().is_relative_to(root / 'shared'):
            raise ValueError('This experiment accepts only its own freshly collected trajectories')
        verify(record)
    raw = read(Path(first['archive']) / 'result.json')
    original = Path(raw['prepared']['skills_dir'])
    manifest = folder / 'rollouts.json'
    write_json(manifest, {'task_id': task['id'], 'skill': str(original),
        'rounds': [{'round': i, 'archive': record['archive'],
                    'result': read(Path(record['archive']) / 'result.json')}
                   for i, record in enumerate(records, 1)]})
    _, config = load_stage_agent_config(root / 'inputs/evolution.toml', 'stage1', environment=environment)
    import method.skillpatch.multi_rollout as existing_method
    existing_method.PROMPTS = root / 'inputs/prompts'
    result = analyze_and_generate([manifest, Path(task['task_dir']) / 'instruction.md'],
        config.agent, folder / 'method', environment, boundary_aware=True, resume=True)
    if result['status'] != 'completed':
        raise RuntimeError('Method transport failed: ' + str(result.get('errors')))
    index = folder / 'stage3-input.json'
    write_json(index, {'original_skills': str(original), 'sources': [result],
                      'task_id': task['id'], 'training_rounds': rounds})
    stage3 = folder / 'stage3'
    report = stage3 / 'result.json'
    if report.exists() and read(report).get('status') != 'completed':
        history = folder / 'stage3-attempts'
        history.mkdir(exist_ok=True)
        stage3.rename(history / f'{len(list(history.iterdir()))+1:03d}')
    if not report.exists():
        _, config = load_stage_agent_config(root / 'inputs/evolution.toml', 'stage3', environment=environment)
        outcome = AgentClient().run(replace(config.agent, timeout_sec=None),
            (root / 'inputs/prompts/multi_rollout_consolidation.md').read_text(),
            [index], stage3, environment, progress=print)
        if outcome.status != 'completed':
            raise RuntimeError('Stage3 transport failed: ' + str(outcome.errors))
    proposal = read(read(report)['report_path'])
    write_json(folder / 'stage3.json', proposal)
    pack = folder / 'frozen-pack'
    if pack.exists():
        raise ValueError('Unreceipted frozen pack requires inspection: ' + str(pack))
    render_supplements(original, proposal, pack)
    frozen = {'skill_pack': str(pack), 'skill_hashes': tree_hashes(pack),
              'family': task['family'], 'train_id': task['id'], 'rounds': rounds,
              'boundary_case_mode': 'offline model reasoning', 'stage3': True}
    write_json(done, frozen)
    return frozen


def test_job(task, frozen, variant, root, environment):
    root = Path(root)
    job = {**task, 'benchmark': 'skilllearnbench', 'phase': 'test', 'method': 'skillpatch',
           'skills_dir': frozen['skill_pack'], 'frozen_skill': frozen,
           'execution_config': str(root / 'inputs/execution.toml')}
    return run_execution(job, environment, root / variant / 'test' / task['id'],
                         'scripts.skilllearnbench.handlers:run_test')


def pool_phase(function, jobs, workers, state, key, save):
    errors = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(function, *args): name for name, args in jobs}
        for future in as_completed(futures):
            name = futures[future]
            try:
                state[key][name] = future.result()
            except Exception as error:
                errors[name] = str(error)
                state.setdefault('errors', {})[key + '/' + name] = str(error)
            save()
            print(timestamp(), key, name, 'failed' if name in errors else 'completed', flush=True)
    if errors:
        raise RuntimeError(f'{len(errors)} jobs failed in {key}; valid completed jobs retained')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--env-file', type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    environment = load_environment(args.env_file)
    plan = read(root / 'plan.json')
    for name, value in plan['runtime_identity'].items():
        if environment.get(name) != value:
            raise ValueError('Model identity changed: ' + name)
    verify_inputs(plan)
    state = read(root / 'status.json')
    def save():
        state['updated_at'] = timestamp()
        write_json(root / 'status.json', redact(state, secret_values(environment)))
    seeds = [task for task in plan['tasks'] if task['id'] in plan['splits']['train']]
    with exclusive(root / 'experiment'):
        try:
            state.update(status='running', phase='collect_k3')
            save()
            jobs = [(t['id'], (t, str(root), environment)) for t in seeds if t['id'] not in state['collection']]
            pool_phase(collect_job, jobs, plan['concurrency'], state, 'collection', save)
            for rounds in (1, 3):
                variant = f'k{rounds}'
                state['phase'] = variant + '_training'
                save()
                jobs = [(variant + '/' + t['id'], (t, rounds, str(root), environment)) for t in seeds
                        if variant + '/' + t['id'] not in state['training']]
                pool_phase(train_job, jobs, 2, state, 'training', save)
                # Freeze all twenty family packs before exposing test feedback.
                assert all(variant + '/' + t['id'] in state['training'] for t in seeds)
            for variant in ('k1', 'k3'):
                state['phase'] = variant + '_test'
                save()
                by_family = {row['family']: row for key, row in state['training'].items() if key.startswith(variant + '/')}
                jobs = [(variant + '/' + t['id'], (t, by_family[t['family']], variant, str(root), environment))
                        for t in plan['tasks'] if variant + '/' + t['id'] not in state['tests']]
                pool_phase(test_job, jobs, plan['concurrency'], state, 'tests', save)
            state.update(status='completed', phase='finished')
            save()
        except BaseException as error:
            state.update(status='failed', error=redact(str(error), secret_values(environment)))
            save()
            raise


if __name__ == '__main__':
    main()
