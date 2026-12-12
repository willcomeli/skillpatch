"""Import verified original-Skill reference runs into a NEW prepared experiment.

No models or environments are invoked. Old diagnoses and patches are never imported.
Usage: python -m method.skillpatchv4.reference_import --source OLD --output NEW
"""
import argparse
import fcntl
import json
from pathlib import Path

from .artifacts import read_json, write_once
from .execution import file_hash, load_saved_native_config
from .experiment import runtime, effective_native
from .schemas import digest


def import_references(source, output):
    source, output = Path(source).resolve(strict=True), Path(output).resolve(strict=True)
    if source == output or source.is_relative_to(output) or output.is_relative_to(source):
        raise ValueError('Reference import requires separate experiments')
    with (output / '.v4.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (output / 'optimization/evidence_protocol.json').exists():
            raise ValueError('Import references before starting evolution')
        plan, run, guard = runtime(output)
        old_plan = read_json(source / 'plan.json')
        if old_plan['benchmark'] != plan['benchmark'] or old_plan['execution_settings'] != plan['execution_settings']:
            raise ValueError('Historical reference execution settings differ')
        rendered = (output / 'inputs/initial_skill/SKILL.md').read_bytes().decode('utf-8')
        original = source / 'inputs/initial_skill/SKILL.md'
        if file_hash(original) != old_plan['input_hashes']['initial_skill/SKILL.md'] or original.read_bytes() != rendered.encode():
            raise ValueError('Historical original Skill differs')
        entries = []
        for request in sorted((source / 'optimization/executions').glob('*/request.json')):
            identity = read_json(request)
            if not identity['run_key'].startswith('reference/'):
                continue
            task_id = identity['task_id']
            if task_id not in run.execution.tasks or identity['skill_sha256'] != digest(rendered):
                raise ValueError('Reference is outside frozen original-Skill training tasks')
            receipt_path = request.parent / 'verified.json'
            if not receipt_path.exists():
                continue
            receipt = read_json(receipt_path)
            archive = Path(receipt['archive']).resolve(strict=True)
            if archive.parent.parent.parent != request.parent.resolve() or receipt['task_id'] != task_id:
                raise ValueError('Reference archive is not bound to its execution')
            for path, sha in receipt['protected_files'].items():
                if file_hash(path) != sha:
                    raise ValueError('Historical reference provenance changed: ' + path)
            if file_hash(archive) != receipt['archive_sha256']:
                raise ValueError('Historical reference trajectory changed')
            state = read_json(archive.parent.parent / 'result.json')
            if state['status'] != 'completed' or state.get('errors') or state['task_results'] != [str(archive)]:
                raise ValueError('Historical reference has no unique completed official result')
            actual = load_saved_native_config(archive.parent.parent / 'config.json')
            if effective_native(actual, run.execution.environment) != plan['execution_settings']:
                raise ValueError('Historical reference config differs from declared execution settings')
            trace = run.execution._validate(archive, task_id, rendered, imported=True)
            if trace.success != receipt['success'] or trace.score != receipt['score']:
                raise ValueError('Historical official result differs from its receipt')
            key = digest(json.dumps(identity, sort_keys=True))[7:]
            destination = run.execution.output / key
            verified = {**run.execution._receipt(trace), 'imported_from': str(request.parent)}
            for path in (request, receipt_path, source / 'plan.json', original):
                verified['protected_files'][str(path)] = file_hash(path)
            entries.append((destination, identity, verified))
        # Validate the entire import before publishing any cache entries.
        for destination, identity, receipt in entries:
            write_once(destination / 'request.json', identity)
            write_once(destination / 'verified.json', receipt)
        write_once(output / 'optimization/reference_import.json', {
            'source': str(source), 'source_plan_sha256': file_hash(source / 'plan.json'),
            'target_plan_sha256': file_hash(output / 'plan.json'),
            'run_keys': [identity['run_key'] for _, identity, _ in entries]})
        guard(force=True)
        return len(entries)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({'imported_reference_runs': import_references(args.source, args.output)}))
