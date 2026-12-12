"""Dataset-first v3 CLI, isolated from old experiments' frozen shared CLI source."""
import argparse
from datetime import datetime, timezone
import fcntl
from pathlib import Path
import sys

from .experiment import ROOT, prepare, evolve, evaluate, verify_plan, settings, resolve
from .store import atomic_write, encode, read_json


def now():
    return datetime.now(timezone.utc).isoformat()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m method.skillpatchv3")
    datasets = parser.add_subparsers(dest="benchmark", required=True)
    for benchmark in ("scienceworld", "appworld"):
        stages = datasets.add_parser(benchmark).add_subparsers(dest="phase", required=True)
        for phase in ("prepare", "evolve", "evaluate", "experiment"):
            p = stages.add_parser(phase)
            p.add_argument("--config", type=Path, default=ROOT / "configs" / benchmark / "skillpatchv3.toml")
            p.add_argument("--trajectory-manifest", type=Path)
            p.add_argument("--test-manifest", type=Path)
            p.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / ".experiment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = {"method": "skillpatchv3", "benchmark": args.benchmark, "phase": args.phase,
                 "status": "running", "started_at": now(), "test_feedback_used_for_optimization": False}
        try:
            if args.phase in {"prepare", "experiment"}:
                plan = prepare(args.config, args.trajectory_manifest, output, args.test_manifest)
            else:
                plan = verify_plan(output)
            if plan["benchmark"] != args.benchmark:
                raise ValueError("CLI dataset differs from the frozen v3 plan")
            state.update(execution_model=plan["execution_model"], method_model=plan["method_model"],
                         execution_token_policy=plan["execution_token_policy"],
                         same_budget_as_original_tests=plan["same_budget_as_original_tests"])
            atomic_write(output / "result.json", encode(state))
            if args.phase == "prepare":
                state.update(status="prepared", training_tasks=plan["scored_training_tasks"], test_tasks=plan["test_tasks"])
            else:
                if args.phase in {"evolve", "experiment"}:
                    state.update(phase="optimization")
                    atomic_write(output / "result.json", encode(state))
                    final_receipt = output / "optimization/final/experiment_receipt.json"
                    optimized = read_json(output / "optimization/result.json") if final_receipt.exists() else evolve(output)
                    state["optimization"] = optimized
                if args.phase in {"evaluate", "experiment"}:
                    state.update(phase="evaluation")
                    atomic_write(output / "result.json", encode(state))
                    evaluated = evaluate(output)
                    state.update(evaluation=evaluated["summary"], status=evaluated["status"])
                else:
                    state["status"] = "completed"
            state["finished_at"] = now()
            atomic_write(output / "result.json", encode(state))
            print(encode(state).decode(), flush=True)
            return 0 if state["status"] in {"prepared", "completed"} else 2
        except KeyboardInterrupt:
            state.update(status="cancelled", finished_at=now())
            atomic_write(output / "result.json", encode(state))
            return 130
        except Exception as error:
            # Errors themselves may contain historical task content. Store a safe
            # public diagnostic and preserve detailed per-call logs separately.
            from set_up.environment import load_environment, redact, secret_values
            try:
                if (output / "plan.json").exists():
                    plan = read_json(output / "plan.json")
                    paths = [Path(plan["execution_env_file"]), Path(plan["method_env_file"])]
                else:
                    cfg = settings(args.config)
                    paths = [resolve(args.config, cfg.models.execution_env_file),
                             resolve(args.config, cfg.models.method_env_file)]
                environment = {**load_environment(paths[0]), **load_environment(paths[1])}
                message = redact(f"{type(error).__name__}: {error}", secret_values(environment))
            except Exception:
                message = f"{type(error).__name__}: v3 failed before a valid frozen plan was available"
            state.update(status="needs_attention", error=message, finished_at=now())
            atomic_write(output / "result.json", encode(state))
            print(message, file=sys.stderr, flush=True)
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
