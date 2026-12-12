"""AppWorld source validation and CLI workflow over shared SkillPatch batches.

Stage 1 publishes the index. This module consumes it without re-diagnosing or
replaying tasks; the method implementation lives under method/skillpatch.
"""

from dataclasses import dataclass
import fcntl
import json
from pathlib import Path
import sys

from excutor.executor_adapter.storage import jsonable, now, sha256_file, write_json
from method.skillpatch.artifacts import freeze
from method.skillpatch.patch_consolidation.batch import batch_consolidation
from method.skillpatch.patch_consolidation.config import load_consolidation_config
from method.skillpatch.patch_generation.batch import batch_generation, generation_prompts
from method.skillpatch.patch_generation.config import load_stage2_config
from method.skillpatch.patch_generation.models import INDUCTIONS, NOTE_EXAMPLE_FORMAT
from method.skillpatch.patch_generation.source import load_diagnosis
from method_input_adapters.archive import read_json
from method_input_adapters.skillpatch import build_diagnosis_context
from set_up.appworld_trajectories import load_manifest
from set_up.environment import load_environment, redact, secret_values

ROOT = Path(__file__).resolve().parents[1]
SKILL_KEY = "appworld_initial"


@dataclass(frozen=True)
class EvolutionSources:
    index_path: Path
    index_sha256: str
    manifest_path: Path
    manifest_sha256: str
    manifest: dict
    jobs: dict
    replay_sources: list

    @property
    def base_skill(self):
        return Path(self.manifest["initial_skill"]["path"]).resolve(strict=True)


def load_sources(source_plan):
    """Bind indexed issues and the complete replay cohort to frozen train inputs."""
    index_path = Path(source_plan).expanduser().resolve(strict=True)
    index = read_json(index_path)
    if (index.get("schema_version") != 1 or index.get("benchmark") != "appworld"
            or index.get("status") != "validated" or not isinstance(index.get("issues"), list)):
        raise ValueError("Expected a validated AppWorld Stage 1 issues.json")
    if not index["issues"]:
        raise ValueError("The Stage 1 index contains no anchored issues to generate")
    manifest_path = Path(index["trajectory_manifest"]).expanduser().resolve(strict=True)
    manifest_digest = sha256_file(manifest_path)
    if manifest_digest != index.get("manifest_sha256"):
        raise ValueError("The frozen training manifest differs from the Stage 1 index")
    manifest = load_manifest(manifest_path)
    base_version = manifest["initial_skill"]["sha256"]
    if index.get("base_skill_version") != base_version:
        raise ValueError("The Stage 1 index refers to a different initial Skill")

    eligible = {}
    for row in manifest["rows"]:
        if not row["success"] and build_diagnosis_context(Path(row["source"])).evolution_eligibility == "eligible":
            eligible[row["task_id"]] = row
    replay_sources = [
        {"task_id": row["task_id"], "archive_path": row["source"], "sha256": row["sha256"]}
        for row in eligible.values()
    ]
    # A failed task with no justified local patch must remain in both methods'
    # replay cohort. Do not derive this list from generated patches or issues.
    if index.get("replay_sources") != replay_sources:
        raise ValueError("The replay sources must cover the same frozen eligible training failures")

    archives, jobs = {}, {}
    for row in index["issues"]:
        if not isinstance(row, dict):
            raise ValueError("Every Stage 1 issue must be an indexed object")
        task_id, issue_id = row.get("task_id"), row.get("issue_id")
        if (not isinstance(task_id, str) or not isinstance(issue_id, str)
                or task_id not in eligible or not issue_id):
            raise ValueError("Every issue must identify an eligible failed training task")
        key = task_id, issue_id
        if key in jobs:
            raise ValueError(f"Duplicate Stage 1 issue: {key}")
        directory = Path(row["diagnosis_dir"]).expanduser().resolve(strict=True)
        if directory not in archives:
            archives[directory] = load_diagnosis(directory)
        archive = archives[directory]
        source = archive.select(issue_id)
        if (archive.context.benchmark != "appworld" or archive.context.task_id != task_id
                or archive.run_dir.resolve() != Path(eligible[task_id]["source"]).resolve()
                or source.conflict.target is None or source.conflict.target.version != base_version
                or row.get("diagnosis_files") != archive.file_hashes):
            raise ValueError(f"Stage 1 diagnosis differs from its frozen task, target or files: {key}")
        jobs[key] = archive
    return EvolutionSources(index_path, sha256_file(index_path), manifest_path, manifest_digest,
                            manifest, jobs, replay_sources)


def workflow_plan(sources, config_path, stage2, stage3, environment, induction):
    patch_format = NOTE_EXAMPLE_FORMAT if induction == "boundary-aware" else None
    prompts = {f"stage2.{name}": path for name, path in
               generation_prompts(stage2, environment, induction).items()}
    prompts["stage3.consolidation"] = stage3.proposal_config(environment, patch_format=patch_format).prompt_path
    return {
        "schema_version": 1, "benchmark": "appworld", "induction": induction, "skill_key": SKILL_KEY,
        "source_plan": str(sources.index_path), "source_plan_sha256": sources.index_sha256,
        "trajectory_manifest": str(sources.manifest_path), "manifest_sha256": sources.manifest_sha256,
        "base_skill": str(sources.base_skill), "base_skill_version": sources.manifest["initial_skill"]["sha256"],
        "evolution_config": str(config_path), "evolution_config_sha256": sha256_file(config_path),
        "stage2_agent": jsonable(stage2.agent_config(environment).agent),
        "stage3_agent": jsonable(stage3.proposal_config(environment, patch_format=patch_format).agent),
        "prompts": {name: {"path": str(path), "sha256": sha256_file(path)} for name, path in prompts.items()},
        "issues": [{"task_id": task_id, "issue_id": issue_id, "diagnosis_dir": str(archive.diagnosis_dir),
                    "diagnosis_files": archive.file_hashes}
                   for (task_id, issue_id), archive in sources.jobs.items()],
        "replay_sources": sources.replay_sources,
    }


def evolve(output, source_plan, evolution_config, environment, *, induction="standard", workers=2,
           stop_after="stage3", prepare_only=False, client=None):
    """Generate candidates, optionally consolidating them; never run replay/test."""
    if induction not in INDUCTIONS or stop_after not in {"stage2", "stage3"}:
        raise ValueError("Expected a known induction strategy and stop_after=stage2/stage3")
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    sources = load_sources(source_plan)
    config_path = Path(evolution_config).expanduser().resolve(strict=True)
    output = Path(output).expanduser().resolve()
    protected = [sources.index_path.parent, sources.manifest_path.parent]
    protected.extend(archive.diagnosis_dir for archive in sources.jobs.values())
    if any(output.is_relative_to(path) or path.is_relative_to(output) for path in protected):
        raise ValueError("Evolution output must be separate from the frozen Stage 1 and training archives")
    stage2 = load_stage2_config(config_path, environment=environment)
    stage3 = load_consolidation_config(config_path, environment=environment)
    plan = workflow_plan(sources, config_path, stage2, stage3, environment, induction)
    secrets = secret_values(environment)
    if redact(plan, secrets) != plan:
        raise ValueError("Known credentials appear in the evolution plan")

    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        freeze(output / "plan.json", plan)
        state = {"schema_version": 1, "benchmark": "appworld", "induction": induction, "status": "running",
                 "phase": "stage2", "started_at": now(), "stop_after": stop_after,
                 "prepare_only": prepare_only, "issue_count": len(sources.jobs),
                 "replay_task_count": len(sources.replay_sources), "candidate_count": 0}

        def save():
            state["updated_at"] = now()
            write_json(output / "result.json", redact(state, secrets))

        save()
        try:
            if prepare_only:
                state.update(status="prepared", phase="prepared")
            else:
                manifest, candidates = batch_generation(output / "stage2", sources.jobs, stage2, environment,
                                                        workers, induction=induction, client=client)
                state.update(candidate_count=len(candidates), candidates_path=str(manifest), phase="source_check")
                current = load_sources(sources.index_path)
                if (current.index_sha256 != sources.index_sha256
                        or current.manifest_sha256 != sources.manifest_sha256):
                    raise ValueError("Frozen training or Stage 1 inputs changed during generation")
                if stop_after == "stage3":
                    state["phase"] = "stage3"
                    save()
                    batch_consolidation(output / "stage3", manifest, candidates, sources.replay_sources,
                                        sources.base_skill, stage3, environment, workers,
                                        induction=induction, skill_key=SKILL_KEY, client=client)
                    current = load_sources(sources.index_path)
                    if (current.index_sha256 != sources.index_sha256
                            or current.manifest_sha256 != sources.manifest_sha256):
                        raise ValueError("Frozen inputs changed during consolidation")
                    state["candidate_skill"] = str(output / "stage3/candidate_skill")
                state.update(status="completed", phase="finished")
        except KeyboardInterrupt:
            state["status"] = "cancelled"
            raise
        except Exception as error:
            state.update(status="failed", error=redact(f"{type(error).__name__}: {error}", secrets))
            raise
        finally:
            state["finished_at"] = now()
            save()
    return state


def configure_parser(parser):
    parser.add_argument("--issues", type=Path, required=True, help="Validated shared Stage 1 issues.json")
    parser.add_argument("--evolution-config", type=Path, default=ROOT / "configs/appworld/evolution.toml")
    parser.add_argument("--evolution-env-file", "--env-file", dest="env_file", type=Path,
                        default=ROOT / "configs/appworld/appworld.env")
    parser.add_argument("--induction", choices=INDUCTIONS, default="standard")
    parser.add_argument("--stop-after", choices=("stage2", "stage3"), default="stage3",
                        help="Stop after candidate generation or continue to consolidation")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true",
                        help="Validate inputs and freeze the plan without model requests")
    parser.set_defaults(handler=run_command)


def run_command(args):
    environment = {}
    try:
        environment = load_environment(args.env_file)
        result = evolve(args.output, args.issues, args.evolution_config, environment,
                        induction=args.induction, workers=args.workers, stop_after=args.stop_after,
                        prepare_only=args.prepare_only)
        print(json.dumps(redact(result, secret_values(environment)), ensure_ascii=False, indent=2), flush=True)
        return 0 if result["status"] in {"completed", "prepared"} else 2
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(redact(f"error: {error}", secret_values(environment)), file=sys.stderr)
        return 2
