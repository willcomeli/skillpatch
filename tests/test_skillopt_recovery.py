"""Recovery keeps official failures, rejects changed inputs, and preserves old attempts."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from excutor.executor_adapter.storage import jsonable, sha256_file, tree_hashes, write_json
from method.skillopt.recovery import bind_training, initial_validation_sources, positive_epochs
from method_input_adapters.execution import SharedExecutorBridge
from set_up.native_config import NativeRunConfig
from set_up.scienceworld_baselines import ScienceWorldBridge, execution_toml


class SkillOptRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.skill = self.root / "SKILL.md"
        self.skill.write_text("Frozen initial Skill")
        self.config = NativeRunConfig("scienceworld", self.root / "tasks.json", self.skill,
            "fixture", "KEY", "URL", None, 0.0, 4096, 300,
            {"auto_server": True, "max_steps": 100, "server_port_start": 33000}, self.root, 0)
        self.config_path = self.root / "execution.toml"
        self.config_path.write_text(execution_toml(self.config))
        self.ref = {"task_id": "validation", "task": "task-1-melt", "task_family": "task-1-melt",
                    "variation_idx": 10, "simplification": "easy", "split": "val"}
        write_json(self.root / "tasks.json", [self.ref])
        self.entry = {"id": "validation", "split": "val", "task_ref": self.ref,
                      "config": str(self.config_path)}
        self.environment = {"KEY": "fixture-key", "URL": "https://fixture.invalid/v1"}

    def scored(self, output, *, text=None, score=0.0):
        execution = output / "execution"
        write_json(execution / "config.json", jsonable(self.config))
        write_json(execution / "input/tasks.json", [self.ref])
        archive = execution / "tasks/task_000001.json"
        write_json(archive, {**self.ref, "dataset": "scienceworld", "instruction": "Melt an object",
            "success": score == 1, "score": score, "steps": 1,
            "retrieved_memory_text": text or self.skill.read_text(),
            "trajectory": [{"action": "look around", "next_observation": "Observed"}]})
        return archive

    def test_scored_failure_is_reused_without_new_execution(self):
        output = self.root / "task"
        def execute(entry, text, attempt, **kwargs):
            return self.scored(attempt, text=text)
        with patch.object(SharedExecutorBridge, "run", side_effect=execute) as run:
            archive = ScienceWorldBridge(self.environment).run(self.entry, self.skill.read_text(), output)
            digest = sha256_file(archive)
            reused = ScienceWorldBridge(self.environment, resume=True).run(self.entry, self.skill.read_text(), output)
            self.assertEqual(archive, reused)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(sha256_file(archive), digest)
            with self.assertRaisesRegex(ValueError, "settings changed"):
                ScienceWorldBridge(self.environment, resume=True).run(self.entry, "Another Skill", output)
            self.assertEqual(run.call_count, 1)

    def test_unscored_attempt_continues_with_new_number(self):
        output = self.root / "task"
        def fail(entry, text, attempt, **kwargs):
            write_json(attempt / "execution/result.json",
                       {"errors": ["ModelActionBudgetExceeded: finish_reason=length content_chars=0"]})
            raise ValueError("Unscored")
        with patch.object(SharedExecutorBridge, "run", side_effect=fail):
            with self.assertRaisesRegex(ValueError, "original budget preserved"):
                ScienceWorldBridge(self.environment, attempts=1).run(self.entry, self.skill.read_text(), output)
        first = tree_hashes(output / "attempt-0001")
        with patch.object(SharedExecutorBridge, "run",
                          side_effect=lambda entry, text, attempt, **kwargs: self.scored(attempt)):
            archive = ScienceWorldBridge(self.environment, resume=True, attempts=1).run(
                self.entry, self.skill.read_text(), output)
        self.assertIn("attempt-0002", str(archive))
        self.assertEqual(tree_hashes(output / "attempt-0001"), first)

    def test_resume_requires_unchanged_training_contract(self):
        output = self.root / "optimization"
        identity = {"epochs": 3, "budget": 4096}
        bind_training(output, identity, resume=False)
        bind_training(output, identity, resume=True)
        with self.assertRaisesRegex(ValueError, "explicit resume"):
            bind_training(output, identity, resume=False)
        with self.assertRaisesRegex(ValueError, "inputs differ"):
            bind_training(output, {**identity, "epochs": 5}, resume=True)
        for value in (0, -1, True, "3"):
            with self.assertRaises(ValueError):
                positive_epochs(value)

    def test_initial_validation_import_is_read_only_and_excludes_unscored(self):
        source = self.root / "old-run"
        inputs = source / "inputs"
        write_json(inputs / "validation_tasks.json", [self.ref])
        write_json(inputs / "trajectory_manifest.json",
                   {"execution_endpoint": self.environment["URL"]})
        (inputs / "initial_skill").mkdir()
        (inputs / "initial_skill/SKILL.md").write_text(self.skill.read_text())
        write_json(source / "plan.json", {"benchmark": "scienceworld", "input_hashes": tree_hashes(inputs)})
        previous = source / "skillopt/optimization/selection_eval_baseline-executions/validation/attempt-0001"
        archive = self.scored(previous)
        before = tree_hashes(source)
        reuse = initial_validation_sources(source, [self.entry], self.config, self.skill, self.environment)
        self.assertEqual(reuse["results"]["validation"]["archive"], str(archive))
        output = self.root / "new/selection_eval_baseline-executions/validation"
        with patch.object(SharedExecutorBridge, "run", side_effect=AssertionError("Replayed valid failure")):
            value = ScienceWorldBridge(self.environment, initial_validation=reuse["results"]).run(
                self.entry, self.skill.read_text(), output)
        self.assertEqual(value, archive)
        self.assertEqual(tree_hashes(source), before)
        changed = replace(self.config, max_tokens=8192)
        self.config_path.write_text(execution_toml(changed))
        with self.assertRaisesRegex(ValueError, "settings differ"):
            initial_validation_sources(source, [self.entry], changed, self.skill, self.environment)
