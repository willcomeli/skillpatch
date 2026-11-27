"""Opt-in native BenchFlow retries for an already running, pinned experiment.

Loaded by the dedicated BenchFlow interpreter only. Method/executor source and
frozen input hashes stay unchanged; superseded attempts remain in the archive.
"""
from functools import wraps
import hashlib
import json
from pathlib import Path
import re
import sys


def write(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def retain_final_attempt(run, task_dir, result, backend):
    """Keep the native final attempt where the single-result adapter expects it."""
    job = Path(run._jobs_dir) / run._job_name
    name = result.rollout_name
    pattern = re.compile(re.escape(task_dir.name) + r'__[0-9a-f]{8}')
    if not name or not pattern.fullmatch(name):
        raise ValueError('Native retry returned an unidentified final attempt')
    final = job / name
    if not (final / 'result.json').is_file():
        raise ValueError('Native final attempt has no result artifact')
    attempts = []
    for folder in sorted(job.iterdir()):
        if not folder.is_dir() or not pattern.fullmatch(folder.name):
            continue
        raw = json.loads((folder / 'result.json').read_text())
        if raw.get('task_name') != task_dir.name:
            raise ValueError('Retry artifact task identity changed')
        row = {'rollout_name': folder.name, 'final': folder == final,
               'result_sha256': hashlib.sha256((folder / 'result.json').read_bytes()).hexdigest()}
        if folder != final:
            destination = backend / 'retry-history' / job.name / folder.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                raise ValueError('Retry history already exists')
            folder.rename(destination)
            row['archive'] = str(destination)
        else:
            row['archive'] = str(folder)
        attempts.append(row)
    write(backend / 'retry-attempts.json', {'max_retries': 5, 'attempts': attempts,
                                          'final_rollout_name': name})


def install(evaluation_class, config):
    original = evaluation_class._run_task

    @wraps(original)
    async def run(self, task_dir):
        result = await original(self, task_dir)
        retain_final_attempt(self, Path(task_dir), result, config.parent)
        return result

    evaluation_class._run_task = run


def bootstrap(policy_path):
    # A .pth import runs in other commands too; do nothing outside these exact
    # explicitly authorized experiment outputs and CLI config arguments.
    if '--config' not in sys.argv or 'eval' not in sys.argv or 'run' not in sys.argv:
        return
    index = sys.argv.index('--config') + 1
    if index >= len(sys.argv):
        return
    config = Path(sys.argv[index]).resolve()
    policy = json.loads(Path(policy_path).read_text())
    if not any(config.is_relative_to(Path(root).resolve()) for root in policy['outputs']):
        return
    if config.name != 'config.json' or config.parent.name != 'backend':
        return
    if policy['max_retries'] != 5:
        raise ValueError('Expected the user-authorized five retries')
    raw = json.loads(config.read_text())
    if len(raw.get('include', [])) != 1 or raw.get('concurrency') != 1:
        raise ValueError('Retry policy requires one isolated task')
    from benchflow.evaluation import Evaluation
    install(Evaluation, config)
    previous = raw.get('max_retries')
    raw['max_retries'] = 5
    write(config, raw)
    write(config.parent / 'retry-policy.json', {
        'max_retries': 5, 'maximum_attempts': 6, 'previous_max_retries': previous,
        'classification': 'native BenchFlow RetryConfig; no task-score retries',
        'implementation_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'policy': str(policy_path),
    })
