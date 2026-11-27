"""Independent environment processes and task-bound, scored checkpoints."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
import hashlib
import json
import os
import time

from .protocol import read, save, sha


def skill_hashes(folder):
    folder = Path(folder)
    if any(p.is_symlink() for p in folder.rglob('*')):
        raise ValueError('Skill snapshots cannot contain symlinks')
    return {p.relative_to(folder).as_posix(): sha(p) for p in sorted(folder.rglob('*')) if p.is_file()}


def artifact_hashes(folder):
    """Record method workspace symlinks without traversing them as Skill files.

    EvoSkill's official Codex transport creates .agents/skills -> .claude/skills.
    This is method workspace metadata, not a symlink in a delivered Skill pack.
    """
    folder = Path(folder)
    result = {}
    for path in sorted(folder.rglob('*')):
        relative = path.relative_to(folder).as_posix()
        if path.is_symlink():
            result[relative] = {'symlink': os.readlink(path)}
        elif path.is_file():
            result[relative] = sha(path)
    return result


def transient(error):
    text = str(error).lower()
    return any(value in text for value in ('timeout', 'timed out', 'connection reset',
               'connection refused', 'remote end closed', 'temporarily unavailable',
               'http error 429', 'http error 500', 'http error 502', 'http error 503', 'http error 504'))


def execution_config(path, environment):
    """Configure this experiment without changing the repository's executor."""
    from set_up.native_config import load_native_config
    config = load_native_config(Path(path), environment)
    if config.benchmark != 'alfworld':
        raise ValueError('This execution policy is only for ALFWorld')
    # TOML has no null. Supply None through the existing Python configuration API.
    return replace(config, max_tokens=None, timeout_sec=None)


class ExperimentBridge:
    """Method I/O bridge using the same experiment policy as final evaluation."""
    def __init__(self, environment):
        self.environment = dict(environment)

    def run(self, entry, skill_content, output, *, skill_dir=None, skill_pack=None):
        from excutor.runner_common.launcher import run_native
        if skill_pack is not None:
            raise ValueError('Native Skill packs must be explicitly rendered as text')
        if skill_dir is not None:
            from method_input_adapters.evoskill.adapter import native_skill_text
            skill_content = native_skill_text(skill_dir)
        output = Path(output).resolve()
        output.mkdir(parents=True, exist_ok=False)
        save(output / 'tasks.json', [entry['task_ref']])
        skill_path = output / 'SKILL.md'
        skill_path.write_text(skill_content, encoding='utf-8')
        config = replace(execution_config(entry['config'], self.environment),
                         tasks_path=output / 'tasks.json', skill_path=skill_path)
        state = run_native(config, output / 'execution', self.environment)
        if state['status'] != 'completed' or len(state['task_results']) != 1:
            raise ValueError(f'Shared execution failed: {state["status"]}; see {output / "execution/result.json"}')
        return Path(state['task_results'][0])


def execute(entry, skill, folder, environment, *, patch_dir=None, retries=2):
    from excutor.runner_common.launcher import run_native
    from method_input_adapters.archive import load_archive
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if sha(entry['task_ref']['gamefile']) != entry['game_sha256']:
        raise ValueError('ALFWorld game changed since preparation: ' + entry['id'])
    binding = {'task': entry, 'config_sha256': sha(entry['config']),
               'skill_sha256': hashlib.sha256((skill or '').encode()).hexdigest(),
               'no_skill': skill is None,
               'patch_hashes': skill_hashes(patch_dir) if patch_dir else None}
    if (folder / 'binding.json').exists() and read(folder / 'binding.json') != binding:
        raise ValueError('Task/skill/config differs from its checkpoint: ' + str(folder))
    save(folder / 'binding.json', binding)
    completed = folder / 'completed.json'
    if completed.exists():
        receipt = read(completed)
        if sha(receipt['source']) != receipt['sha256']:
            raise ValueError('Completed task archive changed')
        load_archive(receipt['source'])
        return receipt['source']
    for old in sorted(folder.glob('attempt-*/execution/result.json')):
        state = read(old)
        if state.get('status') == 'completed' and len(state.get('task_results', [])) == 1:
            source = state['task_results'][0]
            load_archive(source)
            save(completed, {'source': source, 'sha256': sha(source)})
            return source
    failure_count = len(list(folder.glob('attempt-*/error.json')))
    while True:
        if failure_count > retries:
            raise RuntimeError('Infrastructure retry budget exhausted: ' + str(folder))
        attempt = folder / f'attempt-{len(list(folder.glob("attempt-*"))) + 1:06d}'
        attempt.mkdir()
        save(attempt / 'tasks.json', [entry['task_ref']])
        path = attempt / 'SKILL.md'
        path.write_text(skill or '', encoding='utf-8')
        config = replace(execution_config(entry['config'], environment),
                         tasks_path=attempt / 'tasks.json', skill_path=path if skill is not None else None)
        try:
            state = run_native(config, attempt / 'execution', environment,
                               patch_skill_dir=Path(patch_dir) if patch_dir else None)
            if state['status'] == 'cancelled':
                raise KeyboardInterrupt
            if state['status'] != 'completed' or len(state['task_results']) != 1:
                raise RuntimeError(json.dumps(state.get('errors', state)))
            source = state['task_results'][0]
            load_archive(source)
            save(completed, {'source': source, 'sha256': sha(source)})
            return source
        except Exception as error:
            # Never turn infrastructure or invalid official feedback into a score.
            from set_up.environment import redact, secret_values
            save(attempt / 'error.json', {'type': type(error).__name__,
                 'error': redact(str(error), secret_values(environment)), 'retryable': transient(error)})
            if not transient(error):
                raise
            failure_count += 1
            time.sleep(min(2 ** failure_count, 8))


def _job(arguments):
    entry, skill, folder, environment, patch_dir, retries = arguments
    return execute(entry, skill, folder, environment, patch_dir=patch_dir, retries=retries)


def evaluate(entries, skill, output, environment, *, workers=1, retries=2, patch_dir=None):
    from method_input_adapters.archive import load_archive
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    jobs = [(entry, skill, str(output / entry['id']), environment, patch_dir, retries) for entry in entries]
    results = {}
    if workers == 1:
        for index, job in enumerate(jobs, 1):
            results[job[0]['id']] = _job(job)
            print(f'[{index}/{len(jobs)}] {job[0]["id"]}', flush=True)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_job, job): job[0]['id'] for job in jobs}
            for index, future in enumerate(as_completed(futures), 1):
                task = futures[future]
                results[task] = future.result()
                print(f'[{index}/{len(jobs)}] {task}', flush=True)
    rows = []
    for entry in entries:
        source = results[entry['id']]
        record = load_archive(source)
        rows.append({'id': entry['id'], 'source': source,
                     'success': record.success, 'score': record.score})
    if not rows:
        raise ValueError('Cannot summarize an empty evaluation split')
    summary = {'status': 'completed', 'count': len(rows),
               'successes': sum(bool(row['success']) for row in rows),
               'success_rate': sum(bool(row['success']) for row in rows) / len(rows),
               'mean_score': sum(row['score'] for row in rows) / len(rows), 'rows': rows}
    save(output / 'summary.json', summary)
    return summary


def stage(folder, operation, allowed):
    """Resume only validated completed stages; retain failed attempts."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / 'completed.json'
    if receipt.exists():
        result = read(receipt)
        result_path = Path(result['path']) / 'result.json'
        if (sha(result_path) != result['result_sha256'] or
                artifact_hashes(result['path']) != result['artifact_hashes']):
            raise ValueError('Method-stage artifacts were modified')
        return read(result_path), Path(result['path'])
    attempt = folder / f'attempt-{len(list(folder.glob("attempt-*"))) + 1:06d}'
    result = operation(attempt)
    if result['status'] not in allowed:
        raise RuntimeError(f'Method stage failed: {attempt} ({result["status"]})')
    save(receipt, {'path': str(attempt), 'result_sha256': sha(attempt / 'result.json'),
                   'artifact_hashes': artifact_hashes(attempt)})
    return result, attempt
