"""Run frozen ScienceWorld baseline optimization and held-out evaluation."""
import argparse
from dataclasses import replace
import fcntl
import json
from pathlib import Path
import shutil
import time
import tomllib

from excutor.executor_adapter.storage import jsonable, now, sha256_file, tree_hashes, write_json
from method.baseline_artifacts import skill_text
from method.skillopt.recovery import initial_validation_sources, positive_epochs
from method_input_adapters.archive import read_json
from method_input_adapters.chat_compat import api_model_name
from method_input_adapters.execution import SharedExecutorBridge
from set_up.environment import load_environment, redact, secret_values
from set_up.native_config import load_native_config
from set_up.scienceworld_evaluation import (execution_plan, execution_settings, freeze, index_tasks,
                                          run_phase, variant, verified_training_sources)
from set_up.scienceworld_trajectories import load_manifest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs/scienceworld"
METHODS = ("skillopt", "trace2skill")


def execution_toml(config):
    def literal(value):
        return json.dumps(value, ensure_ascii=False)
    sections = {
        "task": {"benchmark": config.benchmark, "path": str(config.tasks_path),
                 "skill_mode": "with-skill", "skill_path": str(config.skill_path)},
        "agent": {"name": "native", "model": config.model, "api_key_env": config.api_key_env,
                  "base_url_env": config.base_url_env, "temperature": config.temperature,
                  "max_tokens": config.max_tokens, "max_retries": config.max_retries},
        "runtime": {"backend": "eviskill", "timeout_sec": config.timeout_sec},
        "runtime.runner_options": config.runner_options,
        "output": {"root": str(config.output_root)},
    }
    if config.base_url:
        sections["agent"]["base_url"] = config.base_url
    return "\n\n".join("[" + section + "]\n" + "\n".join(k + " = " + literal(v) for k, v in values.items())
                        for section, values in sections.items()) + "\n"


def verify_plan(output):
    plan = read_json(output / "plan.json")
    for name, digest in plan["source_files"].items():
        if sha256_file(Path(name)) != digest:
            raise ValueError("Frozen ScienceWorld baseline input changed: " + name)
    if tree_hashes(output / "inputs") != plan["input_hashes"]:
        raise ValueError("Baseline input snapshot changed")
    load_manifest(output / "inputs/trajectory_manifest.json")
    return plan


def prepare(args, execution_env, optimizer_env):
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / ".preparation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (output / "plan.json").exists():
            plan = verify_plan(output)
            if args.source_plan and Path(plan["source_plan"]) != args.source_plan.resolve():
                raise ValueError("The frozen source selection changed")
            token_limit = getattr(args, "execution_max_tokens", None)
            if token_limit is not None and load_native_config(output / "inputs/execution.toml").max_tokens != token_limit:
                raise ValueError("Frozen execution token limit differs; use a new output directory")
            requested = getattr(args, "skillopt_epochs", None)
            if requested is not None:
                import yaml
                frozen_epochs = yaml.safe_load((output / "inputs/skillopt.yaml").read_text())["train"]["num_epochs"]
                if positive_epochs(requested) != frozen_epochs:
                    raise ValueError("Frozen epoch count differs; use a new output directory")
            reuse = getattr(args, "reuse_initial_validation", None)
            if reuse and str(reuse.resolve()) != plan.get("initial_validation_source"):
                raise ValueError("Frozen initial-validation source changed")
            return plan
        if args.source_plan is None:
            raise ValueError("First preparation requires --source-plan from the original ScienceWorld Stage1")
        config = load_native_config(args.config, execution_env)
        token_limit = getattr(args, "execution_max_tokens", None)
        if token_limit is None:
            token_limit = config.max_tokens
        if type(token_limit) is not int or token_limit < 0:
            raise ValueError("Execution max tokens must be nonnegative; 0 omits the API limit")
        with args.baseline_config.open("rb") as stream:
            settings = tomllib.load(stream)
        requested_epochs = getattr(args, "skillopt_epochs", None)
        epochs = positive_epochs(requested_epochs if requested_epochs is not None
                                 else settings["skillopt"]["train"]["num_epochs"])
        settings["skillopt"]["train"]["num_epochs"] = epochs
        if config.benchmark != "scienceworld" or config.skill_path is None:
            raise ValueError("Expected the original ScienceWorld execution config")
        source_plan = args.source_plan.expanduser().resolve(strict=True)
        source = read_json(source_plan)
        rows = [r for r in source["rows"] if r.get("trajectory")]
        archives = {r["task_id"]: Path(r["trajectory"]).resolve(strict=True) for r in rows}
        if len(archives) != len(rows) or not archives:
            raise ValueError("Expected one original scored training trajectory per task")
        refs, baseline = verified_training_sources(archives, config, sha256_file(config.skill_path))
        train = index_tasks(read_json(config.tasks_path), "train")
        validation = index_tasks(read_json(args.validation_manifest), "val")
        tests = index_tasks(read_json(args.test_manifest), "test")
        sets = [{variant(r) for r in items.values()} for items in (train, validation, tests)]
        if any(sets[a] & sets[b] for a, b in ((0, 1), (0, 2), (1, 2))):
            raise ValueError("ScienceWorld train, validation and test variants overlap")
        if any(train.get(k) != v for k, v in refs.items()):
            raise ValueError("Original trajectory references differ from the configured training split")
        optimizer_model = api_model_name(optimizer_env.get("METHOD_MODEL", ""))
        if not optimizer_model or not optimizer_env.get("METHOD_API_KEY") or not optimizer_env.get("METHOD_BASE_URL"):
            raise ValueError("Configured method model and credentials are required")
        if not execution_env.get(config.api_key_env):
            raise ValueError("Configured execution credentials are required")
        inputs = output / "inputs"
        inputs.mkdir(exist_ok=False)
        shutil.copyfile(args.baseline_config, inputs / "baselines.toml")
        skill = inputs / "initial_skill/SKILL.md"
        skill.parent.mkdir()
        shutil.copyfile(config.skill_path, skill)
        train_refs = [ref for key, ref in train.items() if key in refs]
        write_json(inputs / "train_tasks.json", train_refs)
        write_json(inputs / "validation_tasks.json", list(validation.values()))
        write_json(inputs / "test_tasks.json", list(tests.values()))
        actual = replace(config, max_tokens=token_limit, tasks_path=inputs / "train_tasks.json", skill_path=skill,
                         output_root=output, runner_options={**config.runner_options, "server_port_start": settings["ports"]["skillopt_dev"]})
        frozen_config = inputs / "execution.toml"
        frozen_config.write_text(execution_toml(actual))
        if load_native_config(frozen_config) != actual:
            raise ValueError("Execution snapshot does not round-trip")
        source_files = {}
        def pin(path):
            path = Path(path).resolve(strict=True)
            source_files[str(path)] = sha256_file(path)
        for path in (source_plan, args.config, config.skill_path, config.tasks_path,
                     args.validation_manifest, args.test_manifest, args.baseline_config, skill, frozen_config):
            pin(path)
        for name in ("set_up/scienceworld_baselines.py", "set_up/scienceworld_trajectories.py",
                     "set_up/scienceworld_evaluation.py", "set_up/native_config.py", "method/skillopt/adapter.py",
                     "method/skillopt/pipeline.py", "method/skillopt/recovery.py", "method/trace2skill/pipeline.py",
                     "method/trace2skill/upstream.py", "excutor/runner_common/launcher.py",
                     "excutor/scienceworld_runners/runner.py", "excutor/scienceworld_runners/agent.py",
                     "prompts/execution/scienceworld_action.md"):
            pin(ROOT / name)
        if args.reference_evaluation:
            reference = args.reference_evaluation.resolve(strict=True)
            if read_json(reference / "test_plan.json") != execution_plan(actual, tests, execution_env, sha256_file(skill)):
                raise ValueError("Execution endpoint, model, budget or tasks differ from the original ScienceWorld test")
            pin(reference / "test_plan.json")
            pin(reference / "test_tasks.json")
        for path in archives.values():
            pin(path)
            for name in ("config.json", "input/SKILL.md", "input/tasks.json"):
                pin(path.parent.parent / name)
        cohort = {"schema_version": 1, "benchmark": "scienceworld",
                  "original_training_root": str(source_plan.parent.parent),
                  "initial_skill": {"path": str(skill), "sha256": sha256_file(skill)},
                  "execution_settings": execution_settings(actual),
                  "source_execution_settings": execution_settings(config),
                  "execution_endpoint": config.base_url or execution_env.get(config.base_url_env),
                  "tasks": train_refs,
                  "rows": [{"task_id": key, "source": str(archives[key]),
                            "sha256": baseline[key]["sha256"], "success": baseline[key]["success"],
                            "score": baseline[key]["score"]} for key in refs],
                  "source_files": source_files}
        write_json(inputs / "trajectory_manifest.json", cohort)
        entries = [{"id": ref["task_id"], "split": ref["split"], "task_ref": ref,
                    "task_type": ref["task"], "config": str(frozen_config)}
                   for ref in train_refs + list(validation.values())]
        write_json(inputs / "method_tasks.json", entries)
        reuse_source = getattr(args, "reuse_initial_validation", None)
        reuse = None
        if reuse_source:
            reuse = initial_validation_sources(
                reuse_source, [entry for entry in entries if entry["split"] == "val"],
                actual, skill, execution_env)
            write_json(inputs / "validation_reuse.json", reuse)
            pin(Path(reuse["source"]) / "plan.json")
            for row in reuse["results"].values():
                path = Path(row["archive"])
                for source in (path, path.parent.parent / "config.json", path.parent.parent / "input/tasks.json"):
                    pin(source)
        optimizer = {"model": optimizer_model, "api_key_env": "METHOD_API_KEY", "base_url_env": "METHOD_BASE_URL",
                     "base_url": optimizer_env["METHOD_BASE_URL"], "trace2skill_max_tokens": settings["trace2skill"]["max_output_tokens"]}
        write_json(inputs / "optimizer.json", optimizer)
        settings["skillopt"]["train"]["batch_size"] = len(refs)
        (inputs / "skillopt.yaml").write_text("\n".join(
            section + ":\n" + "\n".join("  " + key + ": " + json.dumps(value)
                                         for key, value in values.items())
            for section, values in settings["skillopt"].items()) + "\n")
        plan = {"schema_version": 1, "benchmark": "scienceworld", "created_at": now(),
                "source_plan": str(source_plan), "configured_training_tasks": len(train),
                "scored_training_tasks": len(refs), "training_successes": sum(r["success"] for r in baseline.values()),
                "missing_training_task_ids": [key for key in train if key not in refs],
                "validation_tasks": len(validation), "test_tasks": len(tests),
                "execution_model": config.model, "method_model": optimizer_model,
                "execution_max_tokens": actual.max_tokens,
                "execution_token_limit_mode": "server_default" if actual.max_tokens == 0 else "explicit",
                "training_source_max_tokens": config.max_tokens,
                "execution_budget_changed_from_sources": actual.max_tokens != config.max_tokens,
                "base_skill_version": sha256_file(skill), "source_files": source_files,
                "input_hashes": tree_hashes(inputs), "test_feedback_used_for_optimization": False,
                "protocol": "One shared scored train cohort; SkillOpt upstream dev gate; Trace2Skill success+failure text analysis",
                "skillopt_protocol": f"{epochs} epoch(s), complete source batch, upstream gate; slow/meta disabled",
                "skillopt_epochs": epochs, "initial_validation_source": reuse["source"] if reuse else None,
                "initial_validation_scores_reused": len(reuse["results"]) if reuse else 0,
                "ports": settings["ports"]}
        freeze(output / "plan.json", plan)
        verify_plan(output)
        return plan


class ScienceWorldBridge(SharedExecutorBridge):
    """Preserve every valid score and resume only matching unscored rollouts."""
    def __init__(self, environment, *, resume=False, attempts=3, initial_validation=None):
        super().__init__(environment)
        if type(attempts) is not int or attempts < 1:
            raise ValueError("Rollout attempts must be positive")
        self.resume, self.attempts = resume, attempts
        self.initial_validation = initial_validation or {}

    def run(self, entry, skill_content, output, *, skill_dir=None):
        from excutor.executor_adapter.storage import json_digest
        from method.skillopt.recovery import native_archive
        output = Path(output)
        expected = skill_text(skill_dir) if skill_dir else skill_content
        request = {"task": entry, "skill_digest": json_digest(expected)}
        if entry.get("config"):
            config = load_native_config(Path(entry["config"]), self.environment)
            request["execution_digest"] = json_digest({
                "settings": execution_settings(config),
                "endpoint": config.base_url or self.environment.get(config.base_url_env),
                "stream": self.environment.get("EXECUTION_STREAM", "false")})
        if output.exists() and not self.resume:
            raise ValueError("Rollout already exists; explicit optimization resume is required")
        output.mkdir(parents=True, exist_ok=True)
        receipt = output / "request.json"
        if receipt.exists():
            if read_json(receipt) != request:
                raise ValueError("Saved rollout Skill, task or execution settings changed")
        else:
            if list(output.glob("attempt-*")):
                raise ValueError("Legacy rollout has no request receipt; import its initial validation into a new run")
            write_json(receipt, request)
        previous = sorted(output.glob("attempt-*"))
        if self.resume:
            for attempt in previous:
                archive = native_archive(attempt / "execution", entry, expected, self.environment)
                if archive is not None:
                    return archive
        if output.parent.name == "selection_eval_baseline-executions":
            reused = self.initial_validation.get(entry.get("id"))
            if reused:
                path = Path(reused["archive"])
                if sha256_file(path) != reused["sha256"]:
                    raise ValueError("Imported initial validation score changed")
                if native_archive(path.parent.parent, entry, expected, self.environment) != path:
                    raise ValueError("Imported initial validation is no longer valid")
                write_json(output / "reused.json", reused)
                return path
        last = None
        start = max((int(p.name.split("-")[-1]) for p in previous), default=0)
        for number in range(start + 1, start + self.attempts + 1):
            attempt = output / f"attempt-{number:04d}"
            try:
                return super().run(entry, skill_content, attempt, skill_dir=skill_dir)
            except ValueError as error:
                state_path = attempt / "execution/result.json"
                state = read_json(state_path) if state_path.exists() else {}
                text = str(state.get("errors", error)).lower()
                retryable = any(s in text for s in (
                    "modelactionbudgetexceeded", "incompletemodelresponse", "timeout", "connection",
                    "http request failed: 5", "http request failed: 429"))
                write_json(attempt / "unscored.json", {"error": str(error), "retryable": retryable})
                if not retryable:
                    raise
                last = error
                if number < start + self.attempts:
                    time.sleep(1)
        raise ValueError(f"{self.attempts} unscored ScienceWorld attempts; scores and original budget preserved: {last}")


def freeze_final(output, method):
    final = output / method / "final"
    if (final / "receipt.json").exists():
        receipt = read_json(final / "receipt.json")
        if tree_hashes(final / "skill") != receipt["skill_file_hashes"]:
            raise ValueError("Frozen final baseline Skill changed")
        if (final / "delivered_skill.md").read_text() != skill_text(final / "skill"):
            raise ValueError("Delivered baseline text differs from the selected full Skill")
        for name, digest in receipt["source_files"].items():
            if sha256_file(Path(name)) != digest:
                raise ValueError("Frozen baseline selection source changed")
        return final
    optimization = output / method / "optimization"
    sources = {str(output / "plan.json"): sha256_file(output / "plan.json")}
    if method == "skillopt":
        files = {"SKILL.md": optimization / "best_skill.md"}
        sources[str(optimization / "history.json")] = sha256_file(optimization / "history.json")
    else:
        result = read_json(optimization / "result.json")
        if result.get("status") != "completed":
            raise ValueError("Trace2Skill optimization did not complete")
        source = optimization / "skill"
        skill_text(source)
        files = {p.relative_to(source).as_posix(): p for p in source.rglob("*") if p.is_file()}
        sources[str(optimization / "result.json")] = sha256_file(optimization / "result.json")
    destination = final / "skill"
    destination.mkdir(parents=True, exist_ok=False)
    for name, source in files.items():
        sources[str(source)] = sha256_file(source)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    (final / "delivered_skill.md").write_text(skill_text(destination))
    write_json(final / "receipt.json", {"schema_version": 1, "status": "frozen", "method": method,
               "benchmark": "scienceworld", "source_files": sources,
               "skill_file_hashes": tree_hashes(destination), "test_feedback_used_for_optimization": False,
               "selection": "upstream best_skill.md" if method == "skillopt" else "completed upstream evolution"})
    return freeze_final(output, method)


def add_command(commands):
    parser = commands.add_parser("baselines", help="Run SkillOpt or Trace2Skill on the original frozen ScienceWorld sources")
    parser.add_argument("--method", choices=METHODS, required=True)
    parser.add_argument("--source-plan", type=Path, help="Original Stage1 plan; required for first preparation")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=CONFIG / "execution.toml")
    parser.add_argument("--baseline-config", type=Path, default=CONFIG / "baselines.toml")
    parser.add_argument("--env-file", type=Path, default=CONFIG / "scienceworld.env")
    parser.add_argument("--optimizer-env-file", type=Path, default=CONFIG / "scienceworld_evolve.env")
    parser.add_argument("--validation-manifest", type=Path, default=ROOT / "data/scienceworld/val/items.json")
    parser.add_argument("--test-manifest", type=Path, default=ROOT / "data/scienceworld/test/items.json")
    parser.add_argument("--reference-evaluation", type=Path, help="Require the same execution plan as the original 211-task test")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--execution-max-tokens", type=int, help="Live execution output limit; 0 omits max_tokens and uses the server default. Archived train evidence stays unchanged.")
    parser.add_argument("--skillopt-epochs", type=int, help="Override SkillOpt train.num_epochs for a new run (e.g. 3 or 5)")
    parser.add_argument("--resume-optimization", action="store_true", help="Explicitly resume a SkillOpt checkpoint with unchanged frozen inputs")
    parser.add_argument("--reuse-initial-validation", type=Path, help="Reuse matching initial validation scores from a failed ScienceWorld run in a new output")
    parser.add_argument("--prepare-only", action="store_true")
    parser.set_defaults(handler=run)


def run(args):
    execution_env = load_environment(args.env_file)
    optimizer_env = load_environment(args.optimizer_env_file)
    environment = {**optimizer_env, **execution_env}
    for key in ("METHOD_MODEL", "METHOD_API_KEY", "METHOD_BASE_URL"):
        environment[key] = optimizer_env[key]
    secrets = secret_values(environment)
    output = args.output.expanduser().resolve()
    state = {"status": "running", "method": args.method, "started_at": now(), "phase": "prepare"}
    method_dir = output / args.method
    owns_state = False
    try:
        if getattr(args, "resume_optimization", False) and args.method != "skillopt":
            raise ValueError("Optimization resume is supported only for SkillOpt")
        if getattr(args, "skillopt_epochs", None) is not None:
            positive_epochs(args.skillopt_epochs)
        plan = prepare(args, execution_env, optimizer_env)
        optimizer = read_json(output / "inputs/optimizer.json")
        cohort = load_manifest(output / "inputs/trajectory_manifest.json")
        if (api_model_name(optimizer_env.get("METHOD_MODEL", "")) != optimizer["model"]
                or optimizer_env.get("METHOD_BASE_URL") != optimizer["base_url"]):
            raise ValueError("Frozen optimization model or endpoint changed")
        if (execution_env.get("EXECUTION_BASE_URL") != cohort["execution_endpoint"]
                and load_native_config(output / "inputs/execution.toml").base_url != cohort["execution_endpoint"]):
            raise ValueError("Frozen execution endpoint changed")
        if args.prepare_only:
            print(json.dumps({k: plan[k] for k in ("scored_training_tasks", "validation_tasks", "test_tasks", "execution_model", "method_model")}), flush=True)
            return 0
        method_dir.mkdir(exist_ok=True)
        with (method_dir / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not (method_dir / "final/receipt.json").exists():
                if (method_dir / "optimization").exists() and not getattr(args, "resume_optimization", False):
                    raise ValueError("An optimization archive already exists; preserve it, do not restart training implicitly")
                owns_state = True
                state.update(phase="optimization")
                write_json(method_dir / "result.json", state)
                inputs = output / "inputs"
                options = dict(model=plan["method_model"], api_key_env="METHOD_API_KEY", base_url_env="METHOD_BASE_URL")
                if args.method == "skillopt":
                    from method.skillopt.pipeline import train
                    train(inputs / "method_tasks.json", inputs / "initial_skill/SKILL.md", method_dir / "optimization", environment,
                          config=inputs / "skillopt.yaml", frozen_trajectory_manifest=inputs / "trajectory_manifest.json",
                          execution_bridge=ScienceWorldBridge(
                               environment, resume=getattr(args, "resume_optimization", False),
                               initial_validation=read_json(inputs / "validation_reuse.json")["results"]
                               if (inputs / "validation_reuse.json").exists() else None),
                          resume=getattr(args, "resume_optimization", False), **options)
                else:
                    from method.trace2skill.pipeline import evolve
                    manifest = load_manifest(inputs / "trajectory_manifest.json")
                    evolve([Path(row["source"]) for row in manifest["rows"]], inputs / "initial_skill", method_dir / "optimization",
                           environment, max_output_tokens=optimizer["trace2skill_max_tokens"], **options)
            verify_plan(output)
            final = freeze_final(output, args.method)
            owns_state = True
            state.update(phase="test", final_skill=str(final / "skill"))
            write_json(method_dir / "result.json", state)
            config = load_native_config(output / "inputs/execution.toml")
            tests = index_tasks(read_json(output / "inputs/test_tasks.json"), "test")
            evaluation = method_dir / "evaluation"
            evaluation.mkdir(exist_ok=True)
            freeze(evaluation / "test_plan.json", execution_plan(config, tests, environment, plan["base_skill_version"]))
            freeze(evaluation / "test_tasks.json", list(tests.values()))
            actual = replace(config, skill_path=final / "delivered_skill.md",
                             runner_options={**config.runner_options, "server_port_start": plan["ports"][args.method + "_test"]})
            status = run_phase(evaluation / "baseline/test", evaluation / "test_tasks.json", tests, actual,
                               environment, attempts=args.attempts, prepare_only=False)
            verify_plan(output)
            freeze_final(output, args.method)
            state.update(status=status, phase="finished", finished_at=now(),
                         evaluation=str(evaluation), summary=read_json(evaluation / "baseline/test/result.json")["summary"])
            write_json(method_dir / "result.json", state)
            return 0 if status == "completed" else 2
    except BlockingIOError:
        print("This baseline is already running; its existing process was preserved", file=__import__("sys").stderr)
        return 2
    except Exception as error:
        state.update(status="failed", error=redact(f"{type(error).__name__}: {error}", secrets), finished_at=now())
        if owns_state:
            write_json(method_dir / "result.json", state)
        print(state["error"], file=__import__("sys").stderr, flush=True)
        return 2
