"""Evaluate unchanged human-authored Skills beside a frozen SkillLearnBench run."""
import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import shutil
import sys
import time

from excutor.executor_adapter.storage import tree_hashes, write_json
from scripts.skilllearnbench.experiment import (exclusive, invoke, read, summarize,
                                               verify, verify_frozen, verify_inputs)
from scripts.skilllearnbench.handlers import reference_pack
from set_up.environment import load_environment, redact, secret_values

NAME = 'gold-skill'
ROOT = Path(__file__).resolve().parents[1]


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def bundle_hashes(directory):
    files = [path for path in directory.rglob('*') if '__pycache__' not in path.parts]
    if any(path.is_symlink() for path in files):
        raise ValueError('Budget bundle must contain copied files, not symlinks')
    return {path.relative_to(directory).as_posix(): sha(path) for path in files if path.is_file()}


def slot_available(state, limit):
    rows = list(state['methods'].values())
    # The adopting scheduler reserves a baseline's slot during recovery and
    # inspection, including while supplemental training workers are running.
    occupied = {'running', 'recovering', 'recovering_training', 'repairing_tests',
                'recovery_needs_inspection', 'training_recovery_needs_inspection'}
    return (not any(row['status'] == 'pending' for row in rows)
            and sum(row['status'] in occupied for row in rows) < limit)


def bind_inputs(output, environment, execution_config=None, backend_bundle=None):
    plan = read(output/'plan.json')
    verify_inputs(plan)
    identity = {name: environment.get(name) for name in plan['runtime_identity']}
    if identity != plan['runtime_identity']:
        raise ValueError('Models or endpoints differ from the frozen experiment')
    if (len({task['id'] for task in plan['tasks']}) != len(plan['tasks'])
            or [task['id'] for task in plan['tasks']] != plan['splits']['test']):
        raise ValueError('Gold must evaluate the exact full frozen test split')
    config = Path(execution_config or plan['config']['execution_config']).resolve(strict=True)
    bundle = Path(backend_bundle).resolve(strict=True) if backend_bundle else None
    # Only the standalone budget wrapper files are copied into this bundle.
    hashes = bundle_hashes(bundle) if bundle else None
    binding = {
        'method': NAME, 'source_plan': str(output/'plan.json'),
        'source_plan_sha256': sha(output/'plan.json'), 'implementation_sha256': sha(__file__),
        'test_ids': plan['splits']['test'], 'families': sorted({t['family'] for t in plan['tasks']}),
        'initial_packs': {t['family']: {'source': t['skills_dir'], 'hashes': t['skill_hashes']}
                          for t in plan['tasks']},
        'training': False, 'validation': False, 'adaptation': False, 'patches': False,
        'concurrency': plan['concurrency'], 'baseline_workers': plan['baseline_workers'],
        'execution_config': str(config), 'execution_config_sha256': sha(config),
        'backend_bundle': str(bundle) if bundle else None, 'backend_bundle_hashes': hashes,
        'runtime_identity': identity,
        'policy': 'unchanged human-authored Skill files; native directory-name normalization only',
    }
    return plan, binding


def freeze_gold(plan, folder):
    frozen = {}
    families = {task['family']: task for task in plan['tasks']}
    for family, task in sorted(families.items()):
        destination = folder/'frozen_skills'/family
        receipt = destination/'frozen.json'
        if receipt.exists():
            row = read(receipt)
            if (row['method'] != NAME or row['family'] != family
                    or row['source_hashes'] != task['skill_hashes']):
                raise ValueError('Existing Gold pack belongs to different inputs')
            verify_frozen(row)
        else:
            destination.mkdir(parents=True, exist_ok=False)
            original = Path(task['skills_dir'])
            normalized = reference_pack({'skills_dir': str(original),
                                         'output': str(destination/'directory-layout')})
            shutil.copytree(normalized, destination/'pack')
            row = {'method': NAME, 'family': family, 'skill_pack': str(destination/'pack'),
                   'skill_hashes': tree_hashes(destination/'pack'), 'source': str(original),
                   'source_hashes': task['skill_hashes'], 'training': False,
                   'validation_ids': [], 'adaptation': False}
            verify_frozen(row)
            write_json(receipt, row)
        frozen[NAME+'/'+family] = row
    return frozen


def comparison(output, plan):
    scheduler = read(output/'run-status.json')
    rows = {}
    for method in [*plan['methods'], NAME]:
        path = output/'methods'/method/'summary.json'
        if path.exists():
            rows[method] = {**read(path)[method], 'summary_path': str(path)}
        elif method == NAME:
            state_path = output/'gold-skill-status.json'
            rows[method] = {'status': read(state_path)['status'] if state_path.exists() else 'pending'}
        else:
            rows[method] = {'status': scheduler['methods'].get(method, {}).get('status', 'pending')}
    write_json(output/'comparison-with-gold-skill.json', {
        'updated_at': now(), 'source_plan_sha256': sha(output/'plan.json'),
        'test_total': len(plan['tasks']), 'methods': rows})


def run(output, environment, *, execution_config=None, backend_bundle=None, prepare_only=False):
    output = Path(output).resolve(strict=True)
    folder = output/'methods'/NAME
    with exclusive(output/'.gold-skill'):
        plan, binding = bind_inputs(output, environment, execution_config, backend_bundle)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder/'binding.json'
        if path.exists() and read(path) != binding:
            raise ValueError('Frozen Gold baseline inputs changed')
        write_json(path, binding)
        frozen = freeze_gold(plan, folder)
        state_path = folder/'result.json'
        if state_path.exists():
            state = read(state_path)
            if state['frozen_skills'] != frozen:
                raise ValueError('Frozen Gold packs changed')
            for record in state['tests'].values():
                verify(record)
        else:
            state = {'status': 'prepared', 'phase': 'test', 'baselines': {}, 'methods': {},
                     'frozen_skills': frozen, 'tests': {}, 'training': False, 'adaptation': False}
        status = {'status': 'prepared' if prepare_only else 'waiting_for_slot', 'method': NAME,
                  'test_total': len(plan['tasks']), 'task_workers': binding['concurrency'],
                  'baseline_workers': binding['baseline_workers'], 'training': False,
                  'validation': False, 'adaptation': False, 'output': str(folder)}

        def checkpoint():
            status['recorded'] = len(state['tests'])
            status['scored'] = sum(row['status'] == 'completed' for row in state['tests'].values())
            status['updated_at'] = now()
            write_json(state_path, state)
            write_json(output/'gold-skill-status.json', status)
            comparison(output, plan)

        checkpoint()
        if prepare_only:
            return status
        required = {'EXECUTION_MODEL', 'EXECUTION_API_KEY', 'EXECUTION_BASE_URL'}
        required.update(name for task in plan['tasks'] for name in task['required_environment'])
        if missing := sorted(name for name in required if not environment.get(name)):
            raise ValueError('Missing execution environment: '+', '.join(missing))
        try:
            print('Gold Skill queued: '+str(len(plan['tasks']))+' test instances', flush=True)
            while not slot_available(read(output/'run-status.json'), binding['baseline_workers']):
                time.sleep(5)
            _, checked = bind_inputs(output, environment, execution_config, backend_bundle)
            if checked != binding:
                raise ValueError('Gold inputs changed while waiting')
            state['status'] = 'running'
            status.update(status='running', started_at=now())
            checkpoint()
            from concurrent.futures import ProcessPoolExecutor
            with ProcessPoolExecutor(max_workers=binding['concurrency']) as pool:
                # One current instance per task worker; retain original test order.
                pending = []
                for task in plan['tasks']:
                    key = NAME+'/'+task['id']
                    if key in state['tests']:
                        continue
                    row = frozen[NAME+'/'+task['family']]
                    verify_frozen(row)
                    job = {**task, 'benchmark': 'skilllearnbench', 'phase': 'test', 'method': NAME,
                           'skills_dir': row['skill_pack'], 'frozen_skill': row,
                           'output': str(folder/'test'/task['id']), 'policy': plan['policy'],
                           'execution_config': binding['execution_config'],
                           **{key: plan['config'][key] for key in ('optimizer_config','skillopt_config','evoskill_config')}}
                    pending.append((key, job))
                for offset in range(0, len(pending), binding['concurrency']):
                    batch = pending[offset:offset+binding['concurrency']]
                    futures = [(key, pool.submit(invoke, plan['config']['handlers']['test'], job, environment))
                               for key, job in batch]
                    for key, future in futures:
                        state['tests'][key] = future.result()
                        checkpoint()
                        print(key, state['tests'][key]['status'], flush=True)
            verify_inputs(plan)
            for row in frozen.values():
                verify_frozen(row)
            state['status'] = ('completed' if all(row['status'] == 'completed' for row in state['tests'].values())
                               else 'completed_with_errors')
            write_json(folder/'summary.json', summarize({**plan, 'methods': [NAME]}, state))
            status.update(status=state['status'], finished_at=now())
            checkpoint()
            return status
        except BaseException as error:
            state['status'] = 'interrupted' if isinstance(error, KeyboardInterrupt) else 'failed'
            status.update(status=state['status'], error=redact(str(error), secret_values(environment)),
                          finished_at=now())
            checkpoint()
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True, help='Existing experiment output directory')
    parser.add_argument('--env-file', type=Path, default=ROOT/'.env.scienceworld')
    parser.add_argument('--execution-config', type=Path)
    parser.add_argument('--backend-bundle', type=Path)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = run(args.plan, load_environment(args.env_file), execution_config=args.execution_config,
                     backend_bundle=args.backend_bundle, prepare_only=args.prepare_only)
        print('Status:', result['status'], flush=True)
        return 0 if result['status'] in {'prepared', 'completed'} else 2
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
