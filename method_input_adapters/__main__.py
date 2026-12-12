"""Small, explicit command line for method adapters and baseline training."""

import argparse
import json
from pathlib import Path


def add_commands(commands):
    export = commands.add_parser("export-skill", help="Freeze a selected final baseline Skill")
    export.set_defaults(handler=run_command, baseline_action="export-skill")
    export.add_argument("--experiment", required=True, type=Path)
    export.add_argument("--method", required=True, choices=("skillopt", "trace2skill"))
    export.add_argument("--trajectory-manifest", required=True, type=Path)
    export.add_argument("--output", required=True, type=Path)
    for name in ('skillopt-export', 'trace2skill-export'):
        sub = commands.add_parser(name)
        sub.set_defaults(handler=run_command, baseline_action=name)
        sub.add_argument('sources', nargs='+', type=Path)
        sub.add_argument('--output', required=True, type=Path)
    for name in ('skillopt-train', 'trace2skill-evolve'):
        sub = commands.add_parser(name)
        sub.set_defaults(handler=run_command, baseline_action=name)
        sub.add_argument('--output', required=True, type=Path)
        sub.add_argument('--env-file', type=Path)
        sub.add_argument('--model', default='deepseek-flash')
        sub.add_argument('--api-key-env', default='DEEPSEEK_API_KEY')
        sub.add_argument('--base-url-env', default='DEEPSEEK_BASE_URL')
        if name == 'skillopt-train':
            sub.add_argument('--manifest', required=True, type=Path)
            sub.add_argument('--initial-skill', required=True, type=Path)
            sub.add_argument('--config', type=Path)
            sub.add_argument('--frozen-trajectory-manifest', type=Path,
                             help='Reuse verified AppWorld trajectories for the initial training rollout')
        else:
            sub.add_argument('sources', nargs='+', type=Path)
            sub.add_argument('--initial-skill-dir', required=True, type=Path)
            sub.add_argument('--validation-manifest', type=Path)
            sub.add_argument('--max-output-tokens', type=int, default=32768)


def run_command(args):
    if args.baseline_action == "export-skill":
        from method.baseline_artifacts import export_skill
        result = export_skill(args.experiment, args.method, args.trajectory_manifest, args.output)
        print(json.dumps({"output": str(args.output.resolve()), "method": result["method"],
                          "status": result["status"]}, ensure_ascii=False))
        return 0
    if args.baseline_action.endswith('-export'):
        if args.baseline_action == 'skillopt-export':
            from method.skillopt.results import export_results
        else:
            from method.trace2skill.results import export_results
        rows = export_results(args.sources, args.output)
        print(json.dumps({'output': str(args.output.resolve()), 'tasks': len(rows)}, ensure_ascii=False))
        return 0
    from set_up.environment import load_environment
    environment = load_environment(args.env_file)
    options = dict(model=args.model, api_key_env=args.api_key_env, base_url_env=args.base_url_env)
    if args.baseline_action == 'skillopt-train':
        from method.skillopt.pipeline import train
        train(args.manifest, args.initial_skill, args.output, environment, config=args.config,
              frozen_trajectory_manifest=args.frozen_trajectory_manifest, **options)
    else:
        from method.trace2skill.pipeline import evolve
        evolve(args.sources, args.initial_skill_dir, args.output, environment,
               validation_manifest=args.validation_manifest, max_output_tokens=args.max_output_tokens, **options)
    print(f'Output: {args.output.resolve()}')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='method-input-adapters')
    add_commands(parser.add_subparsers(dest='baseline_action', required=True))
    return run_command(parser.parse_args(argv))


if __name__ == '__main__':
    raise SystemExit(main())
