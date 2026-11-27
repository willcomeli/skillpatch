"""Prepare six baselines or explicitly run them on frozen ALFWorld splits."""
import argparse
from contextlib import contextmanager
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .protocol import METHODS, ROOT, prepare, read, save, verify


@contextmanager
def exclusive(path):
    import fcntl
    with Path(path).open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another ALFWorld baseline is using this plan') from None
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def check_method(method):
    """Real dependency imports in an isolated process, without model requests."""
    for module in ('alfworld', 'textworld', 'torch', 'yaml'):
        importlib.import_module(module)
    if method == 'skillopt':
        from skillopt.engine.trainer import ReflACTTrainer
        from method_input_adapters.skillopt.training import train
    elif method == 'trace2skill':
        from method_input_adapters.trace2skill.upstream import activate
        activate()
        importlib.import_module('analysis.run_error_analysis_llm')
        importlib.import_module('analysis.run_success_analysis_llm')
        importlib.import_module('skill_evolver.parallel_success_evolving_agent')
    elif method == 'evoskill':
        from method_input_adapters.evoskill.upstream import load_module
        load_module('harness.sdk_config').set_sdk('codex')
        load_module('loop')
        load_module('agent_profiles.skill_proposer.skill_proposer')
        load_module('agent_profiles.skill_generator.skill_generator')
        from openai_codex_sdk import Codex
        # Validate all transport field names without starting a request/process.
        client = Codex({'api_key': 'dependency-check', 'base_url': 'https://example.invalid/v1',
                        'codex_path_override': shutil.which('codex')})
        if not shutil.which('codex'):
            raise ValueError('EvoSkill method agents require Codex CLI on PATH')
        if client._options.base_url != 'https://example.invalid/v1':
            raise ValueError('Codex SDK did not preserve the method endpoint')
    elif method == 'skillaligner':
        importlib.import_module('method_input_adapters.skillaligner.adapter')
        importlib.import_module('openai')
    elif method == 'skillpatch':
        importlib.import_module('method.skillpatch.patch_diagnosis.discovery')
        importlib.import_module('method.skillpatch.patch_generation.pipeline')
        importlib.import_module('method.skillpatch.patch_consolidation.pipeline')
        if not shutil.which('codex'):
            raise ValueError('The selected SkillPatch Codex harness is not installed')
    return {'method': method, 'status': 'ready', 'scope': 'imports and interfaces only; no live model call'}


def readiness(methods, environment):
    rows = []
    for method in methods:
        process = subprocess.run([sys.executable, '-m', 'scripts.alfworld.experiment',
                                  'check-method', '--method', method], cwd=ROOT,
                                 text=True, capture_output=True)
        row = {'method': method, 'dependencies_ready': process.returncode == 0}
        if process.returncode:
            row['dependency_error'] = (process.stderr or process.stdout)[-2200:]
        keys = ['EXECUTION_MODEL', 'EXECUTION_API_KEY', 'EXECUTION_BASE_URL']
        if method not in {'no-skill', 'skillaligner'}:
            keys += ['METHOD_MODEL', 'METHOD_API_KEY', 'METHOD_BASE_URL']
        row['missing_environment'] = [key for key in keys if not environment.get(key)]
        row['ready'] = row['dependencies_ready'] and not row['missing_environment']
        rows.append(row)
    return rows


def selected_methods(raw):
    methods = METHODS if raw is None or raw == ['all'] else tuple(raw)
    if not methods or len(set(methods)) != len(methods) or any(method not in METHODS for method in methods):
        raise ValueError('Select distinct methods from: ' + ', '.join(METHODS))
    return methods


def nonnegative(value):
    value = int(value)
    if value < 0:
        raise argparse.ArgumentTypeError('Task limits must be nonnegative; zero means all')
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare', help='Freeze full data/initial Skill and check six baselines, no model calls')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--env-file', type=Path)
    p.add_argument('--methods', nargs='+')
    p.add_argument('--workers', type=int, help='Environment task concurrency')
    p.add_argument('--skillpatch-induction', choices=('standard', 'boundary-aware'), default='standard')
    for split in ('train', 'val', 'test'):
        p.add_argument('--' + split + '-limit', type=nonnegative, default=0)
    p = sub.add_parser('run', help='Explicitly start selected baselines on a prepared plan')
    p.add_argument('--plan', type=Path, required=True)
    p.add_argument('--env-file', type=Path)
    p.add_argument('--methods', nargs='+')
    p = sub.add_parser('worker')
    p.add_argument('--plan', type=Path, required=True)
    p.add_argument('--env-file', type=Path)
    p.add_argument('--method', choices=METHODS, required=True)
    p = sub.add_parser('check-method')
    p.add_argument('--method', choices=METHODS, required=True)
    args = parser.parse_args(argv)
    if args.command == 'check-method':
        print(json.dumps(check_method(args.method)))
        return 0
    from set_up.environment import load_environment, redact, secret_values
    environment = load_environment(args.env_file)
    try:
        if args.command == 'prepare':
            methods = selected_methods(args.methods)
            plan = prepare(args.output, environment, methods=methods,
                           limits={split: getattr(args, split + '_limit') for split in ('train', 'val', 'test')},
                           workers=args.workers, skillpatch_induction=args.skillpatch_induction)
            checks = readiness(methods, environment)
            save(args.output / 'readiness.json', redact({'baselines': checks,
                 'all_ready': all(row['ready'] for row in checks),
                 'live_method_smoke_tested': False}, secret_values(environment)))
            print(json.dumps({'output': str(args.output.resolve()), 'counts': plan['counts'],
                              'methods': list(methods), 'readiness': checks}, indent=2))
            return 0 if all(row['dependencies_ready'] for row in checks) else 2
        output = args.plan.resolve()
        plan = verify(output, environment)
        if args.command == 'worker':
            if args.method not in plan['methods']:
                raise ValueError('Method not selected in the frozen plan')
            checks = readiness([args.method], environment)
            if not checks[0]['ready']:
                raise ValueError('Baseline preflight failed: ' + json.dumps(checks))
            with exclusive(output / ('.' + args.method + '.lock')):
                from .methods import run
                result = run(args.method, output, environment)
                save(output / 'methods' / args.method / 'result.json', result)
            return 0
        methods = selected_methods(args.methods or plan['methods'])
        if any(method not in plan['methods'] for method in methods):
            raise ValueError('Prepare a new plan to add baselines')
        from .parallel import run_baselines
        from .methods import settings
        def command(method):
            result = [sys.executable, '-m', 'scripts.alfworld.experiment', 'worker',
                      '--plan', str(output), '--method', method]
            if args.env_file:
                result += ['--env-file', str(args.env_file.resolve())]
            return result
        with exclusive(output / '.scheduler.lock'):
            return run_baselines(output, methods, environment, command,
                                 workers=settings(output)['execution']['baseline_workers'])
    except (OSError, ValueError, RuntimeError) as error:
        print(redact(str(error), secret_values(environment)), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
