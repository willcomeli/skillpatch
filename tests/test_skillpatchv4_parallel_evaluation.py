"""Check task concurrency, independent workers and partial evaluation reporting."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from method.skillpatchv4.artifacts import read_json, write_once
from method.skillpatchv4.execution import UnscoredExecutionError
from scripts.skillpatchv4.evaluate_parallel import run_evaluation
from set_up.native_config import NativeRunConfig


class V4ParallelEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.tasks = [{"task_id": f"task_{index}"} for index in range(4)]
        write_once(self.root / "inputs/test_tasks.json", self.tasks)
        write_once(self.root / "result.json", {
            "method": "skillpatchv4", "status": "completed",
            "optimization": {"final_patches": 2},
        })
        self.configuration = NativeRunConfig(
            "scienceworld", self.root / "tasks.json", self.root / "SKILL.md",
            "fixture", "EXECUTION_API_KEY", "EXECUTION_BASE_URL", None,
            0.0, 0, 300, {"parallel_workers": 1}, self.root,
        )
        self.runtime = SimpleNamespace(
            execution=SimpleNamespace(config=self.configuration, environment={}),
            settings=SimpleNamespace(execution=SimpleNamespace(test_port=38200, unscored_retries=2)),
        )
        self.loaded = ({"execution_settings": {"model": "fixture"}},
                       self.runtime, "skill", "rendered skill", "final-receipt", lambda **kwargs: None)

    def run_parallel(self, factory, workers=2):
        with patch("scripts.skillpatchv4.evaluate_parallel.load_final", return_value=self.loaded), \
             patch("scripts.skillpatchv4.evaluate_parallel.NativeTaskExecutor", factory), \
             patch("scripts.skillpatchv4.evaluate_parallel.socket.socket"):
            return run_evaluation(self.root, workers=workers)

    def result(self, task):
        return SimpleNamespace(model_dump=lambda **kwargs: {
            "task_id": task, "success": True, "score": 1.0,
        })

    def test_workers_execute_concurrently_with_independent_ports_and_outputs(self):
        barrier = Barrier(2, timeout=5)
        lock = Lock()
        records = []
        test = self

        class Executor:
            def __init__(self, config, tasks, environment, output, skill_id, **kwargs):
                self.tasks = {task["task_id"] for task in tasks}
                with lock:
                    records.append((config.runner_options["server_port_start"], output, self.tasks))

            def run_task(self, task, rendered, *, run_key):
                test.assertIn(task, self.tasks)
                barrier.wait()
                return test.result(task)

        result = self.run_parallel(Executor)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["summary"]["scored"], 4)
        self.assertEqual([row["task_id"] for row in result["rows"]], [row["task_id"] for row in self.tasks])
        self.assertEqual({port for port, _, _ in records}, {38200, 38210})
        self.assertEqual(len({output for _, output, _ in records}), 2)
        self.assertFalse(records[0][2] & records[1][2])
        overall = read_json(self.root / "result.json")
        self.assertEqual(overall["optimization"]["final_patches"], 2)
        self.assertEqual(overall["evaluation"]["scored"], 4)

    def test_unscored_task_is_reported_without_becoming_a_zero_score(self):
        test = self

        class Executor:
            def __init__(self, *args, **kwargs):
                pass

            def run_task(self, task, rendered, *, run_key):
                if task == "task_1":
                    raise UnscoredExecutionError("fixture infrastructure failure")
                return test.result(task)

        result = self.run_parallel(Executor)
        self.assertEqual(result["status"], "needs_attention")
        self.assertEqual(result["summary"]["scored"], 3)
        self.assertEqual(result["summary"]["success_rate"], 1.0)
        self.assertEqual(result["missing_task_ids"], ["task_1"])
        self.assertEqual(result["pending_task_ids"], [])

    def test_changed_worker_assignment_cannot_reuse_a_frozen_plan(self):
        test = self

        class Executor:
            def __init__(self, *args, **kwargs):
                pass

            def run_task(self, task, rendered, *, run_key):
                return test.result(task)

        self.run_parallel(Executor)
        with self.assertRaisesRegex(ValueError, "Immutable artifact changed"):
            self.run_parallel(Executor, workers=1)


if __name__ == "__main__":
    unittest.main()
