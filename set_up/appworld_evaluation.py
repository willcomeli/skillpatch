"""Evaluate frozen AppWorld Skills on test_normal, resume and compare frozen methods."""

from dataclasses import replace
import fcntl
import json
from pathlib import Path
import sys
import time

from excutor.executor_adapter.storage import now, write_json
from excutor.runner_common import launcher
from method_input_adapters.archive import read_json
from set_up import appworld_evaluation_inputs as inputs_api
from set_up.environment import load_environment, redact, secret_values

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = ("vanilla", "standard", "boundary-aware")
BASELINES = ("skillopt", "trace2skill")


def summary(rows, total):
    count = len(rows)
    successes = sum(row["success"] for row in rows)
    return {"expected": total, "scored": count, "success": successes,
            "success_rate": successes / count if count else None,
            "mean_score": sum(row["score"] for row in rows) / count if count else None,
            "coverage": count / total}


def transient_failure(message):
    text = message.lower()
    return any(token in text for token in ("http request failed: 408", "http request failed: 429",
               "http request failed: 5", "timeout", "timed out", "connection", "remoteappworld call",
               "remote appworld call", "eof", "temporarily unavailable"))


def evaluate(manifest_path, test_manifest, output, environment, *, stage3_run=None, baseline_run=None,
             server_port_start=24800, attempts=3, prepare_only=False):
    if type(attempts) is not int or attempts < 1:
        raise ValueError("attempts must be a positive integer")
    output = Path(output).expanduser().resolve()
    protected = [Path(manifest_path).expanduser().resolve(strict=True).parent]
    if stage3_run:
        protected.append(Path(stage3_run).expanduser().resolve(strict=True))
    if baseline_run:
        protected.append(Path(baseline_run).expanduser().resolve(strict=True))
    if any(output.is_relative_to(path) or path.is_relative_to(output) for path in protected):
        raise ValueError("Evaluation output must be separate from training and Stage 3 inputs")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / ".evaluation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inputs = inputs_api.prepare_inputs(manifest_path, test_manifest, stage3_run, output,
                                          server_port_start, environment, baseline_run=baseline_run)
        if not prepare_only and not environment.get(inputs.config.api_key_env):
            raise ValueError(f"Missing credential environment variable: {inputs.config.api_key_env}")
        # Validate every existing receipt before spending on any missing task.
        rows = {}
        for ref in inputs.tasks:
            saved = inputs_api.verified_task(ref, inputs)
            if saved is not None:
                rows[ref["task_id"]] = saved
        if prepare_only and (output / "result.json").exists():
            previous = read_json(output / "result.json")
            if previous.get("status") == "completed":
                return {**previous, "status": "prepared", "verified_saved_status": "completed"}
        state = {"schema_version": 1, "benchmark": "appworld", "variant": inputs.plan["variant"],
                 "status": "prepared" if prepare_only else "running", "started_at": now(),
                 "phase": "test", "split": "test_normal", "total": len(inputs.tasks),
                 "completed": len(rows), "patch_count": inputs.plan["patch_count"],
                 "execution_model": inputs.config.model, "server_port_start": server_port_start,
                 "test_feedback_used_for_optimization": False, "unscored_tasks": []}
        secrets = secret_values(environment)

        def save():
            ordered = [rows[ref["task_id"]] for ref in inputs.tasks if ref["task_id"] in rows]
            state.update(completed=len(ordered), summary=summary(ordered, len(inputs.tasks)), updated_at=now())
            write_json(output / "tasks.json", ordered)
            write_json(output / "result.json", redact(state, secrets))
            print(f"[{state['variant']}] {state['status']}: {len(ordered)}/{len(inputs.tasks)} scored, "
                  f"{state['summary']['success']} successful", flush=True)

        save()
        if prepare_only:
            return state
        try:
            for ref in inputs.tasks:
                if ref["task_id"] in rows:
                    continue
                inputs.verify()
                state["current_task"] = ref["task_id"]
                save()
                folder = output / "tasks" / ref["task_id"]
                folder.mkdir(parents=True, exist_ok=True)
                error = None
                retryable = False
                for retry in range(attempts):
                    existing = sorted(folder.glob("attempt-*"))
                    number = int(existing[-1].name.split("-")[-1]) + 1 if existing else 1
                    attempt = folder / f"attempt-{number:04d}"
                    attempt.mkdir(mode=0o700)
                    write_json(attempt / "tasks.json", [ref])
                    config = replace(inputs.config, tasks_path=attempt / "tasks.json")
                    options = {"patch_skill_dir": inputs.patch_dir} if inputs.patch_dir else {}
                    execution = launcher.run_native(config, attempt / "execution", environment, **options)
                    inputs.verify()
                    if execution["status"] == "cancelled":
                        raise KeyboardInterrupt
                    if (execution["status"] == "completed" and not execution.get("errors")
                            and len(execution["task_results"]) == 1):
                        path = Path(execution["task_results"][0])
                        # Valid official failures are terminal scored results, just like successes.
                        row = inputs_api.validate_task(path, ref, inputs)
                        write_json(folder / "verified.json", row)
                        rows[ref["task_id"]] = row
                        error = None
                        break
                    error = f"{execution['status']}: {execution.get('errors', [])}; see {attempt / 'execution/result.json'}"
                    retryable = transient_failure(error)
                    write_json(attempt / "unscored.json", {"error": redact(error, secrets), "retryable": retryable})
                    if not retryable or retry + 1 == attempts:
                        break
                    state["status"] = "waiting_retry"
                    save()
                    time.sleep(min(2 ** retry, 10))
                    state["status"] = "running"
                if error is not None:
                    state["unscored_tasks"].append({"task_id": ref["task_id"], "retryable": retryable,
                                                    "error": redact(error, secrets)})
                save()
            inputs.verify()
            state.update(status="completed" if len(rows) == len(inputs.tasks) else "incomplete", phase="finished")
        except KeyboardInterrupt:
            state["status"] = "cancelled"
        except Exception as error:
            state.update(status="failed", error=redact(f"{type(error).__name__}: {error}", secrets))
        finally:
            state["finished_at"] = now()
            state.pop("current_task", None)
            save()
        return state


def inspect_run(output):
    """Read-only verification for comparisons; never initialize or execute a run."""
    output = Path(output).expanduser().resolve(strict=True)
    plan = read_json(output / "plan.json")
    config = inputs_api.native_config(output / "input/config.json")
    bank = launcher.FileSkillBank(config.skill_path)
    patch_dir = output / "input/skill" if plan["variant"] in {"standard", "boundary-aware"} else None
    if patch_dir:
        bank = inputs_api.PatchedSkillBank(bank, patch_dir)
    inputs = inputs_api.EvaluationInputs(output, config, plan["tasks"], bank, patch_dir, plan)
    inputs.verify()
    rows = {}
    for ref in inputs.tasks:
        row = inputs_api.verified_task(ref, inputs)
        if row is not None:
            rows[ref["task_id"]] = row
    return plan, read_json(output / "result.json"), rows


def compare(runs, output):
    if len(runs) < 2 or set(runs) - set(VARIANTS + BASELINES):
        raise ValueError("Compare at least two supported frozen evaluations")
    inspected = {name: inspect_run(folder) for name, folder in runs.items()}
    reference = inspected.get("vanilla", next(iter(inspected.values())))[0]
    common_keys = ("benchmark", "split", "tasks", "trajectory_manifest_sha256", "base_skill_version",
                   "execution_settings", "execution_stream", "executor_code_sha256", "test_feedback_used_for_optimization")
    for name, (plan, _, _) in inspected.items():
        if plan["variant"] != name or any(plan[key] != reference[key] for key in common_keys):
            raise ValueError("Methods must share test tasks, original Skill, model, endpoint and execution budgets")
    tasks = reference["tasks"]
    paired_ids = [ref["task_id"] for ref in tasks
                  if all(ref["task_id"] in rows for _, _, rows in inspected.values())]
    methods = {name: {**summary(list(rows.values()), len(tasks)), "status": state["status"]}
               for name, (_, state, rows) in inspected.items()}
    differences = {}
    order = [name for name in VARIANTS + BASELINES if name in runs]
    pairs = [(left, right) for index, left in enumerate(order) for right in order[:index]]
    for left, right in pairs:
        lhs, rhs = inspected[left][2], inspected[right][2]
        differences[f"{left}_vs_{right}"] = {
            "paired": len(paired_ids),
            "wins": sum(lhs[key]["score"] > rhs[key]["score"] for key in paired_ids),
            "losses": sum(lhs[key]["score"] < rhs[key]["score"] for key in paired_ids),
            "ties": sum(lhs[key]["score"] == rhs[key]["score"] for key in paired_ids),
            "mean_score_delta": (sum(lhs[key]["score"] - rhs[key]["score"] for key in paired_ids) / len(paired_ids)
                                 if paired_ids else None),
        }
    complete = len(paired_ids) == len(tasks) and all(state["status"] == "completed"
                                                   for _, state, _ in inspected.values())
    report = {"schema_version": 1, "benchmark": "appworld", "split": "test_normal",
              "status": "completed" if complete else "incomplete", "expected": len(tasks),
              "paired": len(paired_ids), "methods": methods, "differences": differences,
              "rows": [{"task_id": key, **{name: rows[key] for name, (_, _, rows) in inspected.items()}}
                       for key in paired_ids], "test_feedback_used_for_optimization": False, "updated_at": now()}
    write_json(Path(output).expanduser().resolve(), report)
    return report


def configure_parser(parser):
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--trajectory-manifest", type=Path, help="Frozen shared unpatched train manifest")
    sources.add_argument("--training", type=Path, help="Legacy independent-candidate replay training directory")
    parser.add_argument("--experiment", type=Path, help="Legacy training experiment directory")
    skill = parser.add_mutually_exclusive_group()
    skill.add_argument("--stage3-run", type=Path, help="Final Stage 3 directory; omit for Vanilla")
    skill.add_argument("--baseline-run", type=Path, help="Frozen full baseline Skill export with receipt.json")
    parser.add_argument("--test-manifest", type=Path, default=ROOT / "configs/appworld/test_tasks.json")
    parser.add_argument("--env-file", type=Path, default=ROOT / "configs/appworld/appworld.env")
    parser.add_argument("--server-port-start", type=int, default=24800)
    parser.add_argument("--attempts", type=int, default=3, help="Attempts for unscored transient execution errors")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.set_defaults(handler=run_command)


def run_command(args):
    environment = {}
    try:
        environment = load_environment(args.env_file)
        if args.training:
            if not args.experiment or args.stage3_run or args.baseline_run:
                raise ValueError("Legacy --training requires --experiment and cannot use --stage3-run")
            from set_up.appworld_patch_test import evaluate as legacy_evaluate
            result = legacy_evaluate(args.training, args.experiment, args.output, environment,
                                     prepare_only=args.prepare_only)
        else:
            if args.experiment:
                raise ValueError("--experiment belongs to legacy --training mode")
            result = evaluate(args.trajectory_manifest, args.test_manifest, args.output, environment,
                              stage3_run=args.stage3_run, baseline_run=args.baseline_run, server_port_start=args.server_port_start,
                              attempts=args.attempts, prepare_only=args.prepare_only)
        print(json.dumps(redact(result, secret_values(environment)), ensure_ascii=False, indent=2), flush=True)
        return 130 if result["status"] == "cancelled" else 0 if result["status"] in {"prepared", "completed"} else 2
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(redact(f"error: {error}", secret_values(environment)), file=sys.stderr)
        return 2


def configure_compare_parser(parser):
    for name in VARIANTS + BASELINES:
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.set_defaults(handler=run_compare)


def run_compare(args):
    try:
        runs = {name: getattr(args, name.replace("-", "_")) for name in VARIANTS + BASELINES
                if getattr(args, name.replace("-", "_")) is not None}
        result = compare(runs, args.output)
        print(json.dumps({key: result[key] for key in ("status", "expected", "paired", "methods", "differences")},
                         ensure_ascii=False, indent=2), flush=True)
        return 0 if result["status"] == "completed" else 2
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
