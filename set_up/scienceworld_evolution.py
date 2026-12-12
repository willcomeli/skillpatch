"""ScienceWorld source validation and CLI workflow over shared SkillPatch batches."""

from concurrent.futures import ThreadPoolExecutor
import fcntl
from pathlib import Path

from excutor.executor_adapter.storage import json_digest, jsonable, sha256_file
from method.skillpatch.artifacts import next_attempt
from method.skillpatch.config import load_discovery_config
from method.skillpatch.patch_consolidation.batch import batch_consolidation as consolidate_batch
from method.skillpatch.patch_generation.batch import batch_generation, generation_prompts
from method.skillpatch.patch_consolidation.config import load_consolidation_config
from method.skillpatch.patch_diagnosis.discovery import run_discovery
from method.skillpatch.patch_generation.config import load_stage2_config
from method.skillpatch.patch_generation.models import INDUCTIONS, NOTE_EXAMPLE_FORMAT
from method.skillpatch.patch_generation.source import load_diagnosis
from method_input_adapters.archive import load_archive, read_json
from set_up.native_config import load_native_config
from set_up.scienceworld_evaluation import freeze, index_tasks, variant, verified_training_sources


SKILL_KEY = "scienceworld_initial"


def load_sources(source_plan):
    """Load a Stage 1 issue index, including the historical Stage 2 plan format."""
    plan = read_json(source_plan)
    issues = plan.get("issues") if isinstance(plan, dict) else None
    if not isinstance(issues, list) or not issues:
        raise ValueError("The source plan must list Stage 1 issues")
    archives, jobs, replay_sources = {}, {}, {}
    for row in issues:
        diagnosis = Path(row["diagnosis_dir"]).expanduser().resolve(strict=True)
        if diagnosis not in archives:
            archives[diagnosis] = load_diagnosis(diagnosis)
        archive = archives[diagnosis]
        task_id, issue_id = row["task_id"], row["issue_id"]
        key = task_id, issue_id
        source = archive.select(issue_id)
        if (archive.context.benchmark != "scienceworld" or archive.context.task_id != task_id
                or key in jobs or source.conflict.target is None
                or ("diagnosis_files" in row and row["diagnosis_files"] != archive.file_hashes)):
            raise ValueError(f"Invalid or duplicate anchored ScienceWorld issue: {key}")
        jobs[key] = archive
        if task_id not in replay_sources:
            path = archive.run_dir.resolve(strict=True)
            replay_sources[task_id] = {"task_id": task_id, "archive_path": str(path), "sha256": sha256_file(path)}
        elif Path(replay_sources[task_id]["archive_path"]) != archive.run_dir.resolve(strict=True):
            raise ValueError(f"Conflicting source trajectories for {task_id}")
    sources = list(replay_sources.values())
    if "replay_sources" in plan and plan["replay_sources"] != sources:
        raise ValueError("The frozen issue sources differ from the original trajectories")
    return jobs, sources


def diagnose_training(output, train_runs, config_path, evolution_config, test_manifest, evolution_env, execution_env, *,
                      workers, client=None):
    """Publish one validated Stage 1 issue index for both induction strategies."""
    config = load_native_config(config_path, execution_env)
    if config.benchmark != "scienceworld" or config.skill_path is None:
        raise ValueError("Expected a ScienceWorld execution config with the original Skill")
    base_version = sha256_file(config.skill_path)
    output = output.expanduser().resolve()
    archives = {}
    for root in train_runs:
        root = root.expanduser().resolve(strict=True)
        if output.is_relative_to(root):
            raise ValueError("Diagnosis output must be outside the training run")
        report = read_json(root / "result.json")
        paths = ([row["path"] for row in report["rows"]] if "rows" in report else report["task_results"])
        for raw_path in paths:
            path = Path(raw_path).expanduser().resolve(strict=True)
            if not path.is_relative_to(root):
                raise ValueError(f"Saved trajectory is outside its training run: {path}")
            archive = load_archive(path)
            if archive.task_id in archives and path != archives[archive.task_id]:
                raise ValueError(f"Select one frozen trajectory for {archive.task_id}")
            archives[archive.task_id] = path
    if not archives:
        raise ValueError("Select a training run containing scored trajectories")
    refs, baseline = verified_training_sources(archives, config, base_version)
    test = index_tasks(read_json(test_manifest), "test")
    if {variant(row) for row in refs.values()} & {variant(row) for row in test.values()}:
        raise ValueError("Training trajectories and test variants overlap")
    failed = [row for row in baseline.values() if not row["success"]]
    if not failed:
        raise ValueError("The selected training runs contain no failed tasks")

    discovery = load_discovery_config(evolution_config, environment=evolution_env)
    prompt_digest = sha256_file(discovery.prompt_path)
    agent = jsonable(discovery.agent)

    def diagnose_one(job):
        index, row = job
        path = Path(row["path"])
        folder = output / "tasks" / f"task-{index:04d}"
        attempt, state = next_attempt(folder, {"completed"}, latest_only=True)
        archive = None
        if state is not None:
            try:
                archive = load_diagnosis(attempt)
            except ValueError:
                # Preserve the malformed response and use a fresh attempt on resume.
                attempt, state = next_attempt(folder, set())
        if state is None:
            state = run_discovery(path, discovery, attempt, evolution_env, client=client)
            if state["status"] == "cancelled":
                raise KeyboardInterrupt
            if state["status"] != "completed":
                raise ValueError(f"Diagnosis failed for {row['task_id']}. See {attempt / 'result.json'}")
            try:
                archive = load_diagnosis(attempt)
            except ValueError as error:
                raise ValueError(f"Invalid diagnosis for {row['task_id']}: {attempt}: {error}") from error
        if (archive.run_dir.resolve() != path or archive.context.task_id != row["task_id"]
                or sha256_file(path) != row["sha256"]
                or sha256_file(attempt / "prompt.md") != prompt_digest
                or read_json(attempt / "config.json")["agent"] != agent):
            raise ValueError(f"Diagnosis differs from its frozen trajectory or settings: {attempt}")
        print(f"{row['task_id']}: diagnosed", flush=True)
        issues = [
            {"task_id": row["task_id"], "issue_id": issue_id, "diagnosis_dir": str(attempt),
             "diagnosis_files": archive.file_hashes}
            for issue_id in archive.issue_ids if archive.select(issue_id).conflict.target is not None
        ]
        source = {"task_id": row["task_id"], "archive_path": str(path), "sha256": row["sha256"]}
        return issues, source

    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        freeze(output / "plan.json", {"base_skill_version": base_version, "sources": failed,
                                      "agent_digest": json_digest(agent), "prompt_sha256": prompt_digest})
        with ThreadPoolExecutor(max_workers=workers) as pool:
            diagnosed = list(pool.map(diagnose_one, enumerate(failed, 1)))
        issues = [issue for task_issues, _ in diagnosed for issue in task_issues]
        manifest = output / "issues.json"
        freeze(manifest, {"issues": issues, "replay_sources": [source for task_issues, source in diagnosed if task_issues]})
    return manifest


def batch_consolidation(root, manifest, candidates, replay_sources, base_skill, config, environment, workers, *,
                        induction, client=None):
    """Keep the historical ScienceWorld API and Skill key."""
    return consolidate_batch(root, manifest, candidates, replay_sources, base_skill, config,
                             environment, workers, induction=induction, skill_key=SKILL_KEY, client=client)


def workflow_plan(source_plan, jobs, replay_sources, base_skill, stage2, stage3, environment, induction):
    patch_format = NOTE_EXAMPLE_FORMAT if induction == "boundary-aware" else None
    prompts = (*generation_prompts(stage2, environment, induction).values(),
               stage3.proposal_config(environment, patch_format=patch_format).prompt_path)
    return {
        "induction": induction, "source_plan": str(source_plan), "base_skill_version": sha256_file(base_skill),
        "issues": [{"task_id": task_id, "issue_id": issue_id, "diagnosis_dir": str(archive.diagnosis_dir),
                    "diagnosis_files": archive.file_hashes} for (task_id, issue_id), archive in jobs.items()],
        "replay_sources": replay_sources,
        "stage2_agent_digest": json_digest(jsonable(stage2.agent_config(environment).agent)),
        "stage3_agent_digest": json_digest(jsonable(stage3.agent_config(environment).agent)),
        "prompt_hashes": {path.name: sha256_file(path) for path in prompts},
    }


def evolve(output, source_plan, config_path, evolution_config, test_manifest, evolution_env, execution_env, *,
           induction, workers, client=None, stop_after="stage3", prepare_only=False):
    """Generate and optionally package candidate patches from a shared diagnosis index."""
    if induction not in INDUCTIONS:
        raise ValueError(f"Unknown induction strategy: {induction}")
    if stop_after not in {"stage2", "stage3"} or type(workers) is not int or workers < 1:
        raise ValueError("Expected stop_after=stage2/stage3 and positive workers")
    output = output.expanduser().resolve()
    source_plan = source_plan.expanduser().resolve(strict=True)
    jobs, replay_sources = load_sources(source_plan)
    config = load_native_config(config_path, execution_env)
    if config.benchmark != "scienceworld" or config.skill_path is None:
        raise ValueError("Expected a ScienceWorld execution config with the original Skill")
    base_version = sha256_file(config.skill_path)
    archives = {row["task_id"]: Path(row["archive_path"]) for row in replay_sources}
    refs, baseline = verified_training_sources(archives, config, base_version)
    test = index_tasks(read_json(test_manifest), "test")
    if any(row["success"] for row in baseline.values()):
        raise ValueError("The issue index must refer to failed training tasks")
    if {variant(row) for row in refs.values()} & {variant(row) for row in test.values()}:
        raise ValueError("Training trajectories and test variants overlap")
    if any(output.is_relative_to(archive.diagnosis_dir) or output.is_relative_to(archive.run_dir.parent.parent)
           for archive in jobs.values()):
        raise ValueError("Evolution output must be outside source diagnosis and execution archives")

    stage2 = load_stage2_config(evolution_config, environment=evolution_env)
    stage3 = load_consolidation_config(evolution_config, environment=evolution_env)
    plan_path = output / "plan.json"
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = workflow_plan(source_plan, jobs, replay_sources, config.skill_path,
                             stage2, stage3, evolution_env, induction)
        # The first Boundary-Aware release misspelled the proposer filename.
        # Reuse its frozen plan only when the file content digest still matches.
        if plan_path.is_file():
            saved = read_json(plan_path)
            old_name, new_name = "boudary_test_proposer.md", "boundary_test_proposer.md"
            expected = plan["prompt_hashes"]
            if (new_name in expected and saved.get("prompt_hashes", {}).get(old_name) == expected[new_name]
                    and new_name not in saved["prompt_hashes"]):
                expected[old_name] = expected.pop(new_name)
        freeze(plan_path, plan)
        if prepare_only:
            return output / stop_after
        manifest, candidates = batch_generation(output / "stage2", jobs, stage2, evolution_env,
                                                workers, induction=induction, client=client)
        if stop_after == "stage2":
            return output / "stage2"
        consolidation = output / "stage3"
        batch_consolidation(consolidation, manifest, candidates, replay_sources, config.skill_path, stage3,
                            evolution_env, workers, induction=induction, client=client)
    return consolidation
