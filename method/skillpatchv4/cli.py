"""Shared CLI registration and direct python -m method.skillpatchv4 entry."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import fcntl
from .config import ROOT, settings, resolve
from .artifacts import atomic_write, encode


def add_command(commands, benchmark):
    parser = commands.add_parser('skillpatchv4', help='Cross-rollout localization and one-pass contrastive calibration')
    add_phases(parser, benchmark)


def add_phases(parser, benchmark):
    phases = parser.add_subparsers(dest='v4_phase', required=True)
    for phase in ['prepare', 'evolve', 'evaluate', 'experiment']:
        command = phases.add_parser(phase)
        command.add_argument('--config', type=Path, default=ROOT / 'configs' / benchmark / 'skillpatchv4.toml')
        command.add_argument('--trajectory-manifest', type=Path)
        command.add_argument('--test-manifest', type=Path)
        command.add_argument('--output', type=Path, required=True)
        command.set_defaults(handler=run, v4_benchmark=benchmark)


def run(args):
    from set_up.environment import load_environment, redact, secret_values
    from .experiment import prepare, verify_plan, evolve, evaluate
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.v4.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = {'method': 'skillpatchv4', 'benchmark': args.v4_benchmark,
            'phase': args.v4_phase, 'started_at': datetime.now(timezone.utc).isoformat(),
            'status': 'running', 'test_feedback_used_for_optimization': False}
        environment = {}
        try:
            cfg = settings(args.config)
            if cfg.benchmark != args.v4_benchmark:
                raise ValueError('CLI dataset differs from configuration')
            for env_file in (cfg.models.execution_env_file, cfg.models.method_env_file):
                environment.update(load_environment(resolve(args.config, env_file)))
            if args.v4_phase == 'evaluate':
                plan = verify_plan(output)
            else:
                plan = prepare(args.config, args.trajectory_manifest, output, args.test_manifest)
            if plan['benchmark'] != args.v4_benchmark:
                raise ValueError('Frozen plan belongs to another dataset')
            atomic_write(output / 'result.json', encode(status))
            if args.v4_phase in {'evolve', 'experiment'}:
                status['phase'] = 'optimization'
                atomic_write(output / 'result.json', encode(status))
                status['optimization'] = evolve(output)
            if args.v4_phase in {'evaluate', 'experiment'}:
                status['phase'] = 'evaluation'
                atomic_write(output / 'result.json', encode(status))
                result = evaluate(output)
                status['evaluation'] = result['summary']
                status['status'] = result['status']
            else:
                status['status'] = 'prepared' if args.v4_phase == 'prepare' else 'completed'
        except KeyboardInterrupt:
            status['status'] = 'cancelled'
        except Exception as error:
            status.update(status='needs_attention', error=redact(f'{type(error).__name__}: {error}', secret_values(environment)))
        status['finished_at'] = datetime.now(timezone.utc).isoformat()
        atomic_write(output / 'result.json', encode(status))
        print(encode(status).decode(), flush=True)
        return 0 if status['status'] in {'prepared', 'completed'} else 130 if status['status'] == 'cancelled' else 2


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m method.skillpatchv4')
    datasets = parser.add_subparsers(dest='benchmark', required=True)
    for benchmark in ['scienceworld', 'appworld']:
        add_phases(datasets.add_parser(benchmark), benchmark)
    return run(parser.parse_args(argv))
