"""Experiment-only process scheduling and bounded, ordered I/O parallelism."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import time

from .protocol import ROOT, save


def ordered_map(function, values, workers):
    values = list(values)
    if workers == 1:
        return [function(value) for value in values]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(function, values))


@contextmanager
def shared_collection_lock(output):
    """Two methods may share initial traces, but never write them concurrently."""
    import fcntl
    with (Path(output) / '.shared-train.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def run_baselines(output, methods, environment, command, *, workers):
    if type(workers) is not int or workers < 1:
        raise ValueError('baseline_workers must be positive')
    output = Path(output)
    state_path = output / 'run-status.json'
    state = {'status': 'running', 'baseline_workers': workers,
             'methods': {name: {'status': 'pending'} for name in methods}}
    pending, active, failure = list(methods), {}, 0
    def now():
        return datetime.now(timezone.utc).isoformat()
    try:
        while pending or active:
            while pending and len(active) < workers and not failure:
                method = pending.pop(0)
                folder = output / 'methods' / method
                folder.mkdir(parents=True, exist_ok=True)
                log = (folder / 'run.log').open('a')
                try:
                    process = subprocess.Popen(command(method), cwd=ROOT,
                        env={**environment, 'PYTHONUNBUFFERED': '1'},
                        stdout=log, stderr=subprocess.STDOUT)
                except BaseException:
                    log.close()
                    raise
                active[method] = (process, log)
                state['methods'][method] = {'status': 'running', 'pid': process.pid,
                    'started_at': now(), 'log': str(folder / 'run.log')}
                save(state_path, state)
                print('Started baseline: ' + method + ' pid=' + str(process.pid), flush=True)
            for method, (process, log) in list(active.items()):
                code = process.poll()
                if code is None:
                    continue
                log.close()
                del active[method]
                state['methods'][method].update(status='completed' if code == 0 else 'failed',
                                               exit_code=code, finished_at=now())
                if code:
                    failure = failure or code
                save(state_path, state)
            if failure and not active:
                for name in pending:
                    state['methods'][name]['status'] = 'not_started_after_failure'
                break
            if active:
                time.sleep(0.2)
        state['status'] = 'failed' if failure else 'completed'
        save(state_path, state)
        return failure
    except BaseException:
        for process, log in active.values():
            if process.poll() is None:
                process.terminate()
            log.close()
        for process, _ in active.values():
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        state['status'] = 'interrupted'
        save(state_path, state)
        raise
