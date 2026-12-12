"""Shared AppWorld Stage 1 diagnosis over a frozen training manifest."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
from pathlib import Path
import shutil

from excutor.executor_adapter.storage import jsonable, now, sha256_file, write_json
from method.skillpatch.config import load_discovery_config
from method.skillpatch.patch_diagnosis import discovery
from method.skillpatch.patch_generation.source import load_diagnosis
from method_input_adapters.archive import read_json
from method_input_adapters.skillpatch import build_diagnosis_context
from set_up.appworld_experiments import snapshot_agent
from set_up.appworld_trajectories import load_manifest
from set_up.environment import load_environment, redact, secret_values

ROOT = Path(__file__).resolve().parents[1]


def freeze(path, value):
    if path.exists():
        if read_json(path) != value:
            raise ValueError(f"Frozen Stage 1 settings or index changed: {path}")
    else:
        write_json(path, value)


def validated_archive(directory, row, config, prompt_digest):
    archive = load_diagnosis(directory)
    if (archive.context.benchmark != "appworld" or archive.context.task_id != row["task_id"]
            or archive.run_dir.resolve() != Path(row["source"]).resolve()
            or sha256_file(Path(row["source"])) != row["sha256"]
            or sha256_file(directory / "prompt.md") != prompt_digest
            or read_json(directory / "config.json")["agent"] != jsonable(config.agent)):
        raise ValueError(f"Diagnosis differs from the frozen task, Agent or prompt: {directory}")
    return archive


def diagnose_training(manifest_path, config_path, output, environment, *,
                      workers=2, prepare_only=False, client=None):
    """Diagnose eligible failures, validate anchors/evidence and publish one shared index.

    Repeating the command reuses valid completed reports. A failed/invalid attempt
    is preserved and a new attempt is created; a published index is immutable.
    """
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    manifest_path = Path(manifest_path).expanduser().resolve(strict=True)
    config_path = Path(config_path).expanduser().resolve(strict=True)
    output = Path(output).expanduser().resolve()
    shared = manifest_path.parent
    if output.is_relative_to(shared) or shared.is_relative_to(output):
        raise ValueError("Stage 1 output must be separate from the frozen training archive")
    manifest = load_manifest(manifest_path)
    config = load_discovery_config(config_path, environment=environment)
    manifest_digest = sha256_file(manifest_path)
    prompt_digest = sha256_file(config.prompt_path)
    secrets = secret_values(environment)
    failures = [row for row in manifest["rows"] if not row["success"]]
    eligible, excluded = [], []
    for row in failures:
        context = build_diagnosis_context(Path(row["source"]))
        if context.evolution_eligibility == "eligible":
            eligible.append(row)
        else:
            excluded.append({"task_id": row["task_id"], "reason": context.eligibility_reason})
    plan = {"schema_version": 1, "benchmark": "appworld",
            "trajectory_manifest": str(manifest_path), "manifest_sha256": manifest_digest,
            "base_skill_version": manifest["initial_skill"]["sha256"],
            "config_path": str(config_path), "config_sha256": sha256_file(config_path),
            "agent": jsonable(config.agent), "prompt_sha256": prompt_digest,
            "sources": eligible, "excluded": excluded}
    if redact(plan, secrets) != plan:
        raise ValueError("Known credentials appear in the Stage 1 plan")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (output / ".diagnosis.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        freeze(output / "plan.json", plan)
        inputs = output / "input"
        inputs.mkdir(exist_ok=True)
        saved_manifest = inputs / "trajectory_manifest.json"
        if not saved_manifest.exists():
            shutil.copyfile(manifest_path, saved_manifest)
        if sha256_file(saved_manifest) != manifest_digest:
            raise ValueError("Saved training manifest changed")
        agent_path = inputs / "agent/agent.toml"
        if not agent_path.exists():
            snapshot_agent(config, agent_path.parent)
        config = load_discovery_config(agent_path)
        if jsonable(config.agent) != plan["agent"] or sha256_file(config.prompt_path) != prompt_digest:
            raise ValueError("Saved Stage 1 Agent or prompt changed")
        published = (output / "issues.json").exists()
        state = {"schema_version": 1, "benchmark": "appworld", "status": "running",
                 "started_at": now(), "trajectory_manifest": str(manifest_path),
                 "training_tasks": len(manifest["rows"]), "successes_skipped": len(manifest["rows"]) - len(failures),
                 "failed_tasks": len(failures), "eligible_tasks": len(eligible), "excluded": excluded,
                 "prepare_only": prepare_only, "completed_tasks": 0, "issue_count": 0,
                 "tasks": [{"task_id": row["task_id"], "status": "pending"} for row in eligible]}

        def save():
            state["updated_at"] = now()
            write_json(output / "result.json", redact(state, secrets))

        def diagnose_one(row):
            folder = output / "tasks" / row["task_id"]
            attempts = sorted(folder.glob("attempt-*"))
            latest = attempts[-1] if attempts else None
            record = {"task_id": row["task_id"], "source": row["source"]}
            try:
                archive = None
                if latest is not None and (latest / "result.json").is_file():
                    if read_json(latest / "result.json")["status"] == "completed":
                        try:
                            archive = validated_archive(latest, row, config, prompt_digest)
                        except ValueError:
                            if published:
                                raise
                if archive is None:
                    if published:
                        raise ValueError("Published Stage 1 index cannot start new diagnosis attempts")
                    number = int(attempts[-1].name.split("-")[-1]) + 1 if attempts else 1
                    latest = folder / f"attempt-{number:04d}"
                    record["diagnosis_dir"] = str(latest)
                    print(f"[{row['task_id']}] Stage 1: {latest.name}", flush=True)
                    result = discovery.run_discovery(Path(row["source"]), config, latest, environment,
                                           prepare_only=prepare_only, client=client,
                                           progress=lambda message: print(f"[{row['task_id']}] {message}", flush=True))
                    if result["status"] == "cancelled":
                        raise KeyboardInterrupt
                    if prepare_only and result["status"] == "prepared":
                        return {**record, "status": "prepared"}
                    if result["status"] != "completed":
                        raise ValueError(f"Stage 1 session did not complete; see {latest / 'result.json'}")
                    archive = validated_archive(latest, row, config, prompt_digest)
                record["diagnosis_dir"] = str(latest)
                ids = [issue_id for issue_id in archive.issue_ids
                       if archive.select(issue_id).conflict.target is not None]
                issues = [{"task_id": row["task_id"], "issue_id": issue_id,
                           "diagnosis_dir": str(latest), "diagnosis_files": archive.file_hashes}
                          for issue_id in ids]
                print(f"[{row['task_id']}] Validated: {len(issues)} anchored issues", flush=True)
                return {**record, "status": "completed", "report_validation": "passed",
                        "issue_ids": ids, "issues": issues,
                        "unanchored_findings": len(archive.issue_ids) - len(ids)}
            except Exception as error:
                return {**record, "status": "failed",
                        "error": redact(f"{type(error).__name__}: {error}", secrets)}

        save()
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(diagnose_one, row): index for index, row in enumerate(eligible)}
                for future in as_completed(futures):
                    state["tasks"][futures[future]] = future.result()
                    state["completed_tasks"] = sum(row["status"] == "completed" for row in state["tasks"])
                    state["issue_count"] = sum(len(row.get("issues", [])) for row in state["tasks"])
                    save()
            if sha256_file(manifest_path) != manifest_digest or load_manifest(manifest_path) != manifest:
                raise ValueError("Frozen training inputs changed during diagnosis")
            if any(row["status"] == "failed" for row in state["tasks"]):
                state["status"] = "incomplete"
            elif prepare_only:
                state["status"] = "prepared"
            else:
                index = {"schema_version": 1, "benchmark": "appworld", "status": "validated",
                         "trajectory_manifest": str(manifest_path), "manifest_sha256": manifest_digest,
                         "base_skill_version": plan["base_skill_version"],
                         "issues": [issue for row in state["tasks"] for issue in row.get("issues", [])],
                         "replay_sources": [{"task_id": row["task_id"], "archive_path": row["source"],
                                             "sha256": row["sha256"]} for row in eligible]}
                freeze(output / "issues.json", index)
                state.update(status="completed", issues_path=str(output / "issues.json"))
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
    parser.add_argument("--trajectory-manifest", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=ROOT / "configs/appworld/evolution.toml")
    parser.add_argument("--env-file", type=Path, default=ROOT / "configs/appworld/appworld.env")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--prepare-only", action="store_true")
    parser.set_defaults(handler=run_command)


def run_command(args):
    environment = {}
    try:
        environment = load_environment(args.env_file)
        result = diagnose_training(args.trajectory_manifest, args.config, args.output, environment,
                                   workers=args.workers, prepare_only=args.prepare_only)
        print(json_dump(result, environment), flush=True)
        return 0 if result["status"] in {"completed", "prepared"} else 2
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(redact(f"error: {error}", secret_values(environment)), flush=True)
        return 2


def json_dump(value, environment):
    import json
    return json.dumps(redact(value, secret_values(environment)), ensure_ascii=False, indent=2)
