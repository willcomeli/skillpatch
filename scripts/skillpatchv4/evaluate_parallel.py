"""Evaluate a frozen v4 Skill with isolated environment workers."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
from pathlib import Path
import socket
import sys
from threading import Event, Lock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from method.skillpatchv4.artifacts import atomic_write, encode, read_json, write_once
from method.skillpatchv4.execution import NativeTaskExecutor, UnscoredExecutionError, file_hash
from method.skillpatchv4.experiment import runtime
from method.skillpatchv4.schemas import SkillDocument
from method.skillpatchv4.skill import strip_patches
from set_up.environment import redact, secret_values


def load_final(output):
    plan, run, guard = runtime(output)
    final = output / "optimization/final"
    receipt = read_json(final / "receipt.json")
    paths = {
        "plan_sha256": output / "plan.json",
        "skill_sha256": final / "skill/SKILL.md",
        "patches_sha256": final / "patches.json",
        "provenance_sha256": final / "provenance.json",
        "result_sha256": output / "optimization/result.json",
    }
    for key, path in paths.items():
        if file_hash(path) != receipt[key]:
            raise ValueError("Frozen final result changed: " + str(path))
    skill = SkillDocument.model_validate(read_json(output / "inputs/skill.json"))
    rendered = paths["skill_sha256"].read_bytes().decode("utf-8")
    if strip_patches(rendered) != skill.raw_text or receipt["core_sha256"] != skill.checksum:
        raise ValueError("Final Skill modified the original Core")
    receipt_hash = file_hash(final / "receipt.json")

    def check(force=False):
        guard(force=force)
        if file_hash(final / "receipt.json") != receipt_hash or file_hash(paths["skill_sha256"]) != receipt["skill_sha256"]:
            raise ValueError("Final Skill changed during parallel evaluation")

    return plan, run, skill.skill_id, rendered, receipt_hash, check


def run_evaluation(output, workers=4, port_start=None):
    output = Path(output).expanduser().resolve(strict=True)
    if workers < 1:
        raise ValueError("workers must be positive")
    with (output / ".v4.lock").open("a") as experiment_lock:
        fcntl.flock(experiment_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan, run, skill_id, rendered, receipt_hash, check = load_final(output)
        tasks = read_json(output / "inputs/test_tasks.json")
        worker_count = min(workers, len(tasks))
        first_port = run.settings.execution.test_port if port_start is None else port_start
        ports = [first_port + index * 10 for index in range(worker_count)]
        if not ports or ports[0] < 1024 or ports[-1] > 65535:
            raise ValueError("Invalid parallel environment port range")
        for port in ports:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", port))
        evaluation = output / "evaluation"
        write_once(evaluation / "plan.json", {
            "mode": "parallel", "workers": worker_count, "ports": ports,
            "final_receipt_sha256": receipt_hash, "tasks": tasks,
            "execution_settings": plan["execution_settings"],
        })
        rows, missing = {}, set()
        state_lock, stopped = Lock(), Event()
        secrets = secret_values(run.execution.environment)
        overall = read_json(output / "result.json")
        overall.update(phase="evaluation", status="running",
                       evaluation_started_at=datetime.now(timezone.utc).isoformat())
        atomic_write(output / "result.json", encode(overall))

        def guard():
            if stopped.is_set():
                raise InterruptedError("Parallel evaluation interrupted")
            check()

        def save(status, error=None):
            ordered = [rows[task["task_id"]] for task in tasks if task["task_id"] in rows]
            summary = {
                "expected": len(tasks), "scored": len(ordered),
                "success": sum(row["success"] for row in ordered),
                "success_rate": sum(row["success"] for row in ordered) / len(ordered) if ordered else None,
                "mean_official_score": sum(row["score"] for row in ordered) / len(ordered) if ordered else None,
            }
            result = {
                "status": status, "summary": summary, "rows": ordered,
                "missing_task_ids": [task["task_id"] for task in tasks if task["task_id"] in missing],
                "pending_task_ids": [task["task_id"] for task in tasks
                                     if task["task_id"] not in rows and task["task_id"] not in missing],
                "workers": worker_count,
            }
            if error is not None:
                result["error"] = redact(error, secrets)
            atomic_write(evaluation / "result.json", encode(result))
            return result

        def run_partition(index):
            assigned = tasks[index::worker_count]
            configuration = replace(run.execution.config, runner_options={
                **run.execution.config.runner_options, "server_port_start": ports[index],
                "parallel_workers": 1,
            })
            executor = NativeTaskExecutor(
                configuration, assigned, run.execution.environment,
                evaluation / "workers" / f"{index:04d}" / "executions", skill_id,
                retries=run.settings.execution.unscored_retries, guard=guard,
            )
            for task in assigned:
                guard()
                try:
                    trace = executor.run_task(task["task_id"], rendered, run_key="test/" + task["task_id"])
                except UnscoredExecutionError:
                    with state_lock:
                        missing.add(task["task_id"])
                        save("running")
                else:
                    with state_lock:
                        rows[task["task_id"]] = trace.model_dump(mode="json")
                        result = save("running")
                        print(f'[v4 evaluation] {result["summary"]["scored"]}/{len(tasks)} scored', flush=True)

        save("running")
        pool = ThreadPoolExecutor(max_workers=worker_count)
        status, error = "completed", None
        try:
            futures = [pool.submit(run_partition, index) for index in range(worker_count)]
            for future in as_completed(futures):
                future.result()
            check(force=True)
            if missing or len(rows) != len(tasks):
                status = "needs_attention"
        except KeyboardInterrupt:
            stopped.set()
            status = "cancelled"
        except Exception as failure:
            stopped.set()
            status, error = "needs_attention", f"{type(failure).__name__}: {failure}"
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        result = save(status, error)
        overall.update(status=status, evaluation=result["summary"],
                       finished_at=datetime.now(timezone.utc).isoformat())
        if error is not None:
            overall["error"] = redact(error, secrets)
        atomic_write(output / "result.json", encode(overall))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Completed v4 evolution directory")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--port-start", type=int)
    args = parser.parse_args()
    result = run_evaluation(args.output, args.workers, args.port_start)
    print(encode(result["summary"]).decode(), flush=True)
    return 0 if result["status"] == "completed" else 130 if result["status"] == "cancelled" else 2


if __name__ == "__main__":
    sys.exit(main())
