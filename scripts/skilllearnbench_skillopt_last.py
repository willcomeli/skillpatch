"""Handoff a live benchmark queue; discard old SkillOpt work and run it last."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import time

from excutor.executor_adapter.storage import write_json
from scripts.skilllearnbench.experiment import exclusive, read, verify_inputs
from scripts.skilllearnbench_gold_skill import comparison
from set_up.environment import load_environment

TERMINAL = {'completed', 'completed_with_errors', 'failed', 'interrupted'}


def now():
    return datetime.now(timezone.utc).isoformat()


def next_method(methods, gold, limit=2):
    active = sum(row['status'] == 'running' for row in methods.values())
    active += gold['status'] == 'running'
    if active >= limit:
        return None
    for name, row in methods.items():
        if name != 'skillopt' and row['status'] == 'pending':
            return name
    if (methods['skillopt']['status'] == 'deferred'
            and all(row['status'] in TERMINAL for name, row in methods.items() if name != 'skillopt')
            and gold['status'] in TERMINAL):
        return 'skillopt'
    return None


def proc(pid):
    try:
        raw = Path(f'/proc/{pid}/stat').read_text()
        fields = raw[raw.rfind(')')+2:].split()
        return fields[0], fields[19]
    except FileNotFoundError:
        return None


def run(info_path):
    info = read(info_path)
    output = Path(info['output'])
    root = Path(info['repository'])
    plan = read(output/'plan.json')
    verify_inputs(plan)
    assert plan['baseline_workers'] == 2 and plan['concurrency'] == 1
    old_group = Path(info['old_scheduler_cgroup'])
    assert 'frozen 1' in (old_group/'cgroup.events').read_text()
    assert str(info['old_scheduler_pid']) in (old_group/'cgroup.procs').read_text().split()
    environment = load_environment(Path(info['env_file']))
    assert all(environment.get(key) == value for key, value in plan['runtime_identity'].items())
    handles = {}
    with exclusive(Path(info['runtime'])/'ownership'):
        state = read(output/'run-status.json')
        assert state['methods']['skillopt']['status'] == 'deferred'
        assert not (output/'methods/skillopt').exists()
        identities = {name: proc(row['pid'])[1] for name, row in state['methods'].items()
                      if row['status'] == 'running'}

        def save():
            state['updated_at'] = now()
            state['scheduler_handoff'] = str(info_path)
            write_json(output/'run-status.json', state)

        while True:
            for name, row in state['methods'].items():
                if row['status'] != 'running':
                    continue
                status = proc(row['pid'])
                handle = handles.get(name)
                code = handle[0].poll() if handle else None
                if status and status[0] != 'Z' and code is None:
                    if status[1] != identities[name]:
                        raise ValueError('Worker process identity changed: '+name)
                    continue
                result_path = output/'methods'/name/'result.json'
                result = read(result_path) if result_path.exists() else {}
                recovery = info.get('reference_recovery')
                if recovery and not row.get('reference_recovery_attempted'):
                    from scripts.skilllearnbench_reference_recovery import needs_recovery, prepare_method
                    if result.get('status') in TERMINAL and needs_recovery(name, result):
                        if handle:
                            handle[1].close()
                        prepare_method(output, name, read(Path(recovery['record_file'])),
                                       Path(info['runtime'])/'reference-recovery'/name)
                        log = Path(row['log']).open('a')
                        command = [sys.executable, '-m', 'scripts.skilllearnbench.worker',
                            '--plan', str(output/'plan.json'), '--method', name,
                            '--env-file', info['env_file'], '--resume']
                        process = subprocess.Popen(command, cwd=root,
                            env={**environment, 'PYTHONUNBUFFERED': '1'}, stdout=log,
                            stderr=subprocess.STDOUT)
                        handles[name] = process, log
                        identities[name] = proc(process.pid)[1]
                        row.update(pid=process.pid, reference_recovery_attempted=True,
                                   reference_recovery_started_at=now(), resume=True)
                        print('Resuming missing paper task and tests', name,
                              'pid='+str(process.pid), flush=True)
                        save()
                        continue
                if result.get('status') not in TERMINAL:
                    row.update(status='failed', error='Worker exited without a terminal result',
                               finished_at=now())
                else:
                    row.update(status='completed' if result['status'] == 'completed' else 'failed',
                               result_status=result['status'], finished_at=now())
                if handle:
                    handle[1].close()
                    row['exit_code'] = code
                print('Finished', name, row['status'], flush=True)
                save()
            gold = read(output/'gold-skill-status.json')
            method = next_method(state['methods'], gold, plan['baseline_workers'])
            if method:
                verify_inputs(plan)
                destination = output/'methods'/method
                if destination.exists():
                    raise ValueError('Fresh worker would reuse existing work: '+str(destination))
                log_path = output/'logs'/(method+'.log')
                log = log_path.open('a')
                command = [sys.executable, '-m', 'scripts.skilllearnbench.worker',
                           '--plan', str(output/'plan.json'), '--method', method,
                           '--env-file', info['env_file']]
                process = subprocess.Popen(command, cwd=root, env={**environment, 'PYTHONUNBUFFERED': '1'},
                                           stdout=log, stderr=subprocess.STDOUT)
                handles[method] = process, log
                identities[method] = proc(process.pid)[1]
                state['methods'][method] = {
                    'status': 'running', 'pid': process.pid, 'started_at': now(),
                    'log': str(log_path), 'output': str(destination), 'task_workers': 1,
                    'fresh_start': True, 'resume': False,
                }
                print('Started', method, 'pid='+str(process.pid), flush=True)
                save()
                continue
            if all(row['status'] in TERMINAL for row in state['methods'].values()) and gold['status'] in TERMINAL:
                state['status'] = ('completed' if all(row['status'] == 'completed'
                                                     for row in state['methods'].values())
                                   and gold['status'] == 'completed' else 'completed_with_errors')
                save()
                summaries = {}
                for name in plan['methods']:
                    path = output/'methods'/name/'summary.json'
                    if path.exists():
                        summaries[name] = read(path)[name]
                write_json(output/'summary.json', summaries)
                comparison(output, plan)
                return state
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--handoff', type=Path, required=True)
    args = parser.parse_args()
    run(args.handoff)


if __name__ == '__main__':
    main()
