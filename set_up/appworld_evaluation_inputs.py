"""Freeze AppWorld final-evaluation inputs and verify scored task receipts."""

from dataclasses import dataclass, replace
from pathlib import Path
import shutil

from excutor.appworld_runners.manifests import load_official_appworld_split
from excutor.executor_adapter.storage import jsonable, sha256_file, tree_hashes, write_json
from excutor.excutor_runners.patch_sidecars import load_sidecars
from excutor.patch_delivery.skill_bank import PatchedSkillBank
from excutor.runner_common.launcher import FileSkillBank
from method.skillpatch.artifacts import freeze
from method.baseline_artifacts import load_bundle as load_baseline_bundle, skill_text as baseline_skill_text
from method.skillpatch.patch_generation.source import load_patch
from method_input_adapters.archive import load_archive, read_json
from set_up.appworld_trajectories import load_manifest
from set_up.environment import redact, secret_values
from set_up.native_config import NativeRunConfig

ROOT = Path(__file__).resolve().parents[1]
EXECUTOR_FILES = ("excutor/runner_common/launcher.py", "excutor/appworld_runners/runner.py",
                  "excutor/appworld_runners/agent.py", "excutor/appworld_runners/prompts.py",
                  "excutor/appworld_runners/appworld_official_react.txt")


def native_config(path):
    raw = read_json(path)
    for key in ("tasks_path", "skill_path", "output_root"):
        if raw.get(key) is not None:
            raw[key] = Path(raw[key])
    return NativeRunConfig(**raw)


def execution_settings(config):
    values = jsonable(config)
    settings = {key: value for key, value in values.items()
                if key not in {"tasks_path", "skill_path", "output_root"}}
    settings["runner_options"] = {key: value for key, value in settings["runner_options"].items()
                                  if key != "server_port_start"}
    return settings


def pin(path, sources):
    path = Path(path).resolve(strict=True)
    sources[str(path)] = sha256_file(path)
    return path


def stage3_bundle(stage3, manifest, source_files):
    stage3 = Path(stage3).expanduser().resolve(strict=True)
    receipt = read_json(pin(stage3 / "bundle_receipt.json", source_files))
    plan_path = pin(stage3 / "plan.json", source_files)
    result_path = pin(stage3 / "result.json", source_files)
    plan = read_json(plan_path)
    workflow = read_json(pin(stage3.parent / "plan.json", source_files))
    bundle = stage3 / "candidate_skill"
    version = manifest["initial_skill"]["sha256"]
    if (receipt.get("status") != "candidate" or read_json(result_path).get("status") != "completed"
            or receipt.get("stage3_plan_sha256") != sha256_file(plan_path)
            or receipt.get("stage3_result_sha256") != sha256_file(result_path)
            or receipt.get("file_hashes") != tree_hashes(bundle)
            or receipt.get("base_skill_version") != version or plan.get("skill_key") != "appworld_initial"
            or workflow.get("benchmark") != "appworld" or workflow.get("base_skill_version") != version
            or workflow.get("manifest_sha256") != source_files[manifest["_path"]]):
        raise ValueError("Stage 3 receipt, Skill bundle or training provenance changed")
    induction = workflow.get("induction")
    if induction not in {"standard", "boundary-aware"}:
        raise ValueError("Unknown Stage 3 induction strategy")
    sidecars = load_sidecars(bundle)
    expected_schema = 2 if induction == "boundary-aware" else 1
    if (sidecars is None or sidecars["schema_version"] != expected_schema
            or len(sidecars["entries"]) != receipt.get("entry_count")
            or sha256_file(bundle / "SKILL.md") != version):
        raise ValueError("Stage 3 bundle has the wrong patch format or initial Skill")
    for file in bundle.iterdir():
        pin(file, source_files)
    candidates_path = pin(plan["stage2_manifest"], source_files)
    candidates = read_json(candidates_path)
    if (sha256_file(candidates_path) != plan.get("stage2_manifest_sha256")
            or len(candidates) != receipt.get("source_candidate_count")):
        raise ValueError("Stage 3 candidate index differs from its receipt")
    recorded = {Path(path).resolve() for group in receipt["selections"] for path in group["source_patch_paths"]}
    if recorded != {Path(row["patch_path"]).resolve() for row in candidates}:
        raise ValueError("Stage 3 did not account for every frozen candidate")
    train = {row["task_id"]: row for row in manifest["rows"]}
    for row in candidates:
        patch, source, episode = load_patch(Path(row["patch_path"]))
        original = train.get(row["task_id"])
        if (original is None or original["success"] or source.run_dir.resolve() != Path(original["source"]).resolve()
                or (source.context.task_id, patch.conflict_id, patch.patch_id)
                != (row["task_id"], row["issue_id"], row["patch_id"]) or patch.target.version != version):
            raise ValueError("Stage 3 patch is not bound to its failed training source")
        for file in (Path(row["patch_path"]), episode / "result.json", episode / "generation/response.json"):
            pin(file, source_files)
        for relative in workflow["issues"]:
            if relative["task_id"] == row["task_id"] and relative["issue_id"] == row["issue_id"]:
                if relative["diagnosis_files"] != {
                        name: sha256_file(source.diagnosis_dir / name) for name in relative["diagnosis_files"]}:
                    raise ValueError("The source diagnosis changed since generation")
                for name in relative["diagnosis_files"]:
                    pin(source.diagnosis_dir / name, source_files)
    return bundle, induction, len(sidecars["entries"])


@dataclass
class EvaluationInputs:
    output: Path
    config: NativeRunConfig
    tasks: list
    bank: object
    patch_dir: Path | None
    plan: dict

    def verify(self):
        for name, digest in self.plan["source_files"].items():
            if sha256_file(Path(name)) != digest:
                raise ValueError(f"Frozen evaluation source changed: {name}")
        if (tree_hashes(self.output / "input") != read_json(self.output / "input_hashes.json")
                or tree_hashes(self.output / "input/skill") != self.plan["skill_file_hashes"]
                or read_json(self.output / "input/tasks.json") != self.tasks):
            raise ValueError("Frozen evaluation instructions changed")

    @property
    def expected_text(self):
        return self.bank.format_for_prompt({})


def prepare_inputs(manifest_path, test_manifest, stage3, output, port, environment, *, baseline_run=None):
    manifest_path = Path(manifest_path).expanduser().resolve(strict=True)
    test_manifest = Path(test_manifest).expanduser().resolve(strict=True)
    output = Path(output).expanduser().resolve()
    if type(port) is not int or not 1 <= port <= 65000:
        raise ValueError("server_port_start must be an integer in [1, 65000]")
    manifest = load_manifest(manifest_path)
    manifest["_path"] = str(manifest_path)
    source_files = {}
    pin(manifest_path, source_files)
    config_path = pin(manifest["execution_config"]["path"], source_files)
    base_skill = pin(manifest["initial_skill"]["path"], source_files)
    config = native_config(config_path)
    if (config.benchmark != "appworld" or not config.base_url
            or config.runner_options.get("parallel_workers", 1) != 1):
        raise ValueError("Expected a frozen single-worker AppWorld execution config with an endpoint")
    tests = read_json(pin(test_manifest, source_files))
    data = config.runner_options["data_dir"]
    official = load_official_appworld_split(data, "test_normal")
    if not tests or tests != official:
        raise ValueError("The test manifest must match the complete official test_normal split in order")
    test_ids = {row["task_id"] for row in tests}
    test_families = {row["task_family"] for row in tests}
    for split in ("train", "dev"):
        forbidden = load_official_appworld_split(data, split)
        if (test_ids & {row["task_id"] for row in forbidden}
                or test_families & {row["task_family"] for row in forbidden}):
            raise ValueError("Test tasks and scenarios must be disjoint from train/dev")
    if stage3 is not None and baseline_run is not None:
        raise ValueError("Choose a Stage3 patch bundle or a full baseline Skill")
    protected = [manifest_path.parent]
    bundle, variant, patch_count = None, "vanilla", 0
    if stage3 is not None:
        stage3 = Path(stage3).expanduser().resolve(strict=True)
        protected.append(stage3)
        bundle, variant, patch_count = stage3_bundle(stage3, manifest, source_files)
    if baseline_run is not None:
        baseline_run = Path(baseline_run).expanduser().resolve(strict=True)
        protected.append(baseline_run)
        bundle, baseline_receipt = load_baseline_bundle(baseline_run, manifest_path)
        variant = baseline_receipt["method"]
        source_files.update(baseline_receipt["source_files"])
        pin(baseline_run / "receipt.json", source_files)
        for file in bundle.rglob("*"):
            if file.is_file():
                pin(file, source_files)
    if any(output.is_relative_to(path) or path.is_relative_to(output) for path in protected):
        raise ValueError("Evaluation output must be separate from training and Stage 3 inputs")
    inputs = output / "input"
    skill = inputs / "skill"
    actual = replace(config, tasks_path=inputs / "tasks.json", skill_path=(inputs / "delivered/SKILL.md" if baseline_run else skill / "SKILL.md"), output_root=output,
                     runner_options={**config.runner_options, "server_port_start": port})
    code_hashes = {name: sha256_file(ROOT / name) for name in EXECUTOR_FILES}
    for name in EXECUTOR_FILES:
        pin(ROOT / name, source_files)
    plan = {
        "schema_version": 1, "benchmark": "appworld", "variant": variant, "split": "test_normal",
        "trajectory_manifest": str(manifest_path), "trajectory_manifest_sha256": sha256_file(manifest_path),
        "base_skill_version": manifest["initial_skill"]["sha256"], "stage3_run": str(stage3) if stage3 else None,
        "patch_count": patch_count, "execution_settings": execution_settings(actual),
        "skill_file_hashes": tree_hashes(bundle) if bundle else {"SKILL.md": sha256_file(base_skill)},
        "execution_stream": str(environment.get("EXECUTION_STREAM", "false")).lower() in {"true", "1", "yes"},
        "executor_code_sha256": code_hashes, "server_port_start": port, "tasks": tests,
        "source_files": source_files, "test_feedback_used_for_optimization": False,
    }
    if baseline_run is not None:
        plan.update(baseline_run=str(baseline_run), skill_kind="baseline")
    if redact(plan, secret_values(environment)) != plan:
        raise ValueError("Known credentials appear in the evaluation plan")
    if (output / "plan.json").exists():
        freeze(output / "plan.json", plan)
    else:
        if inputs.exists():
            raise ValueError("Incomplete input snapshot exists; preserve it and select a new output directory")
        skill.mkdir(parents=True)
        if baseline_run is not None:
            shutil.copytree(bundle, skill, dirs_exist_ok=True)
            delivered = inputs / "delivered/SKILL.md"
            delivered.parent.mkdir()
            delivered.write_text(baseline_skill_text(skill), encoding="utf-8")
        elif bundle:
            for file in bundle.iterdir():
                shutil.copyfile(file, skill / file.name)
        else:
            shutil.copyfile(base_skill, skill / "SKILL.md")
        write_json(inputs / "tasks.json", tests)
        write_json(inputs / "config.json", actual)
        write_json(output / "input_hashes.json", tree_hashes(inputs))
        freeze(output / "plan.json", plan)
    saved_config = native_config(inputs / "config.json")
    if saved_config != actual:
        raise ValueError("Frozen evaluation executor differs from its planned settings")
    bank = FileSkillBank(actual.skill_path)
    patched = skill if stage3 is not None else None
    if patched:
        bank = PatchedSkillBank(bank, patched)
    state = EvaluationInputs(output, actual, tests, bank, patched, plan)
    state.verify()
    return state


def validate_task(archive, ref, inputs):
    archive = Path(archive).resolve(strict=True)
    execution = archive.parent.parent
    attempt = execution.parent
    expected = inputs.output / "tasks" / ref["task_id"]
    if (not attempt.is_relative_to(expected) or execution.name != "execution"
            or archive != execution / "tasks/task_000001.json"):
        raise ValueError("Test receipt refers outside the managed task attempt")
    result = read_json(execution / "result.json")
    config_path = execution / "config.json"
    single = replace(inputs.config, tasks_path=attempt / "tasks.json")
    if (result.get("status") != "completed" or result.get("errors")
            or result.get("task_results") != [str(archive)]
            or read_json(config_path) != jsonable(single)
            or read_json(attempt / "tasks.json") != [ref]
            or read_json(execution / "input/tasks.json") != [ref]):
        raise ValueError("Task execution, cleanup or frozen model settings are invalid")
    saved = load_archive(archive)
    raw = read_json(archive)
    summary = raw.get("evaluation_summary")
    if (saved.benchmark != "appworld" or saved.task_id != ref["task_id"] or raw.get("split") != "test_normal"
            or raw.get("retrieved_memory_text") != inputs.expected_text
            or not isinstance(summary, dict) or "num_tests" not in summary
            or saved.score != int(saved.success)):
        raise ValueError("Task identity, delivered Skill or official score differs from the plan")
    if inputs.patch_dir:
        if raw.get("patch_deployment", {}).get("skill_digest") != inputs.bank.digest:
            raise ValueError("Executed task did not receive the frozen Stage 3 patch bundle")
    elif raw.get("patch_deployment"):
        raise ValueError("Full-Skill task unexpectedly received a patch bundle")
    return {"task_id": saved.task_id, "success": saved.success, "score": saved.score, "steps": saved.n_turns,
            "archive": str(archive), "sha256": sha256_file(archive),
            "execution_config_sha256": sha256_file(config_path),
            "execution_result_sha256": sha256_file(execution / "result.json"),
            "model_requests": result.get("model_requests", {"attempts": 0, "retries": 0})}


def verified_task(ref, inputs):
    receipt = inputs.output / "tasks" / ref["task_id"] / "verified.json"
    if not receipt.exists():
        return None
    saved = read_json(receipt)
    row = validate_task(Path(saved["archive"]), ref, inputs)
    if row != saved:
        raise ValueError("Verified test archive or its execution receipt changed")
    return row
