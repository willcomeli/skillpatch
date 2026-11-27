"""Publish a verified recovered reference and reopen only its blocked work."""
from pathlib import Path

from excutor.executor_adapter.storage import write_json
from scripts.skilllearnbench.experiment import TRAINING_METHODS, read, verify

TASK = 'nlp-paper-reproduction-1'


def publish(output, record, receipts):
    from scripts.skilllearnbench.bindings import load_archive
    output, receipts = Path(output), Path(receipts)
    verify(record)
    archive = load_archive(Path(record['archive']))
    if record['status'] != 'completed' or archive.task_id != TASK or archive.score != record['score']:
        raise ValueError('Recovered reference identity or score is invalid')
    plan = read(output/'plan.json')
    task = next(row for row in plan['tasks'] if row['id'] == TASK)
    job = read(Path(record['archive']).parent/'job.json')
    for key in ('id', 'family', 'task_dir', 'skills_dir', 'task_hashes', 'skill_hashes'):
        if job[key] != task[key]:
            raise ValueError('Recovered reference differs from frozen task: '+key)
    path = output/'shared/references.json'
    rows = read(path)
    if rows[TASK] == record:
        return rows
    if rows[TASK]['status'] != 'failed':
        raise ValueError('Refusing to replace an existing valid reference')
    receipts.mkdir(parents=True, exist_ok=True)
    before = receipts/'references.before.json'
    if before.exists():
        raise ValueError('Reference replacement receipt already exists')
    write_json(before, rows)
    rows[TASK] = record
    write_json(path, rows)
    write_json(receipts/'reference-published.json', {
        'task': TASK, 'record': record, 'previous_status': 'failed',
        'policy': 'verified completed rerun; all other references unchanged',
    })
    return rows


def needs_recovery(method, state):
    return (method in TRAINING_METHODS and
            state.get('methods', {}).get(method+'/'+TASK, {}).get('status') == 'blocked')


def prepare_method(output, method, record, receipts):
    """Call only after the original worker exits and releases its output lock."""
    output, receipts = Path(output), Path(receipts)
    folder = output/'methods'/method
    path = folder/'result.json'
    state = read(path)
    if not needs_recovery(method, state):
        return False
    if state['status'] == 'running':
        raise ValueError('Cannot edit state owned by a running method')
    verify(record)
    if record['status'] != 'completed':
        raise ValueError('Recovery requires a valid completed reference')
    if (folder/method/TASK).exists():
        raise ValueError('Blocked task unexpectedly has existing method work')
    plan = read(output/'plan.json')
    family = next(row['family'] for row in plan['tasks'] if row['id'] == TASK)
    test_ids = [row['id'] for row in plan['tasks'] if row['family'] == family]
    for task_id in test_ids:
        key = method+'/'+task_id
        if key in state['tests'] and state['tests'][key]['status'] != 'blocked':
            raise ValueError('Refusing to replace already executed test: '+key)
    receipts.mkdir(parents=True, exist_ok=False)
    write_json(receipts/'result.before.json', state)
    manifest = folder/'trajectory_manifest.json'
    if manifest.exists():
        write_json(receipts/'trajectory_manifest.before.json', read(manifest))
    state['baselines'][TASK] = record
    del state['methods'][method+'/'+TASK]
    for task_id in test_ids:
        state['tests'].pop(method+'/'+task_id, None)
    state['status'] = 'interrupted'
    state['reference_recovery'] = {'task': TASK, 'reference_archive': record['archive'],
        'receipt': str(receipts), 'policy': 'resume only missing optimization and blocked family tests'}
    write_json(path, state)
    write_json(manifest, state['baselines'])
    write_json(receipts/'prepared.json', {'task': TASK, 'method': method,
        'reference': record, 'test_ids': test_ids, 'resume': True})
    return True
