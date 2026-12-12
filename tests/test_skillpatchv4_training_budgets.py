"""Exercise mixed training budgets through v4 preparation and archive validation."""
from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from harness.agent_client import AgentConfig
from method.skillpatch.config import DiscoveryConfig
from method.skillpatchv4.config import Settings
from method.skillpatchv4.execution import file_hash
from method.skillpatchv4.experiment import prepare
from set_up.native_config import NativeRunConfig


class V4TrainingBudgetTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.skill = self.root / "SKILL.md"
        self.skill.write_text("# Skill\n\n1. Inspect the task before acting.\n")
        self.tasks = [
            {"task_id": "train_a", "split": "train", "task_family": "fixture", "variant": 1},
            {"task_id": "train_b", "split": "train", "task_family": "fixture", "variant": 2},
        ]
        self.write(self.root / "train.json", self.tasks)
        self.write(self.root / "test.json", [
            {"task_id": "test_a", "split": "test_normal", "task_family": "fixture", "variant": 3},
        ])
        self.base = NativeRunConfig(
            benchmark="appworld",
            tasks_path=self.root / "train.json",
            skill_path=self.skill,
            model="execution-fixture",
            api_key_env="EXECUTION_API_KEY",
            base_url_env="EXECUTION_BASE_URL",
            base_url="https://fixture.invalid/v1",
            temperature=0.0,
            max_tokens=4096,
            timeout_sec=300,
            runner_options={"max_steps": 100},
            output_root=self.root / "runs",
        )
        self.profile = self.root / "profile.toml"
        for name in ["profile.toml", "execution.toml", "method.toml"]:
            (self.root / name).write_text("# fixture\n")
        self.settings = Settings(
            benchmark="appworld",
            test_manifest="test.json",
            prompts_dir="prompts",
            models={
                "execution_config": "execution.toml",
                "execution_env_file": "execution.env",
                "method_config": "method.toml",
                "method_env_file": "method.env",
            },
            execution={"max_tokens": 0, "train_port": 38000, "test_port": 38200},
        )
        for role in ["select_references", "localize", "induce_patch",
                     "propose_cases", "calibrate_patch", "revise_patch", "consolidate"]:
            destination = self.root / "prompts" / (role + ".md")
            destination.parent.mkdir(exist_ok=True)
            destination.write_text("Fixture prompt.\n")
        self.rows = []
        self.source_configs = []
        for index, (task, budget) in enumerate(zip(self.tasks, [4096, 0])):
            archive = self.root / "archives" / task["task_id"]
            config_path = archive / "config.json"
            self.write(config_path, asdict(replace(self.base, max_tokens=budget)))
            self.source_configs.append(config_path)
            self.write(archive / "input/tasks.json", [task])
            (archive / "input/SKILL.md").write_text(self.skill.read_text())
            source = archive / "tasks/task_000001.json"
            success = index == 0
            self.write(source, {
                "dataset": "appworld", **task, "instruction": "Inspect the task.",
                "success": success, "score": 1 if success else 0,
                "retrieved_memory_text": self.skill.read_text(),
                "evaluation_summary": {
                    "num_tests": 1, "passed_tests": int(success), "failed_tests": int(not success),
                },
                "trajectory": [{"observation": "initial", "action": "print('state')",
                                "next_observation": "state"}],
            })
            self.rows.append({
                "task_id": task["task_id"], "source": str(source), "sha256": file_hash(source),
                "success": success, "score": 1 if success else 0, "source_max_tokens": budget,
            })

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, default=str))

    def prepare(self):
        manifest = self.root / "manifests" / "trajectories.json"
        self.write(manifest, {
            "benchmark": "appworld",
            "initial_skill": {"path": str(self.skill), "sha256": file_hash(self.skill)},
            "rows": self.rows,
        })
        discovery = DiscoveryConfig(
            AgentConfig(model="openai/fixture", base_url="https://fixture.invalid",
                        api_key_env="METHOD_API_KEY"),
            self.root / "unused.md",
        )
        with patch("method.skillpatchv4.experiment.settings", return_value=self.settings), \
             patch("set_up.environment.load_environment", return_value={}), \
             patch("set_up.native_config.load_native_config", return_value=self.base), \
             patch("method.skillpatch.config.load_discovery_config", return_value=discovery):
            return prepare(self.profile, manifest, self.root / "output")

    def test_declared_mixed_budgets_are_verified_and_reported(self):
        plan = self.prepare()
        self.assertEqual(plan["scored_training_tasks"], 2)
        self.assertEqual(plan["missing_training_task_ids"], [])
        self.assertIsNone(plan["source_training_max_tokens"])
        self.assertEqual(plan["source_training_token_budgets"], {"0": 1, "4096": 1})
        self.assertEqual(plan["execution_max_tokens"], 0)
        for source_config in self.source_configs:
            self.assertEqual(plan["source_files"][str(source_config)], file_hash(source_config))

    def test_legacy_manifest_keeps_strict_base_budget(self):
        for row in self.rows:
            row.pop("source_max_tokens")
        with self.assertRaisesRegex(ValueError, "execution settings differ"):
            self.prepare()

    def test_legacy_uniform_manifest_preserves_scalar_budget(self):
        self.write(self.source_configs[1], asdict(self.base))
        for row in self.rows:
            row.pop("source_max_tokens")
        plan = self.prepare()
        self.assertEqual(plan["source_training_max_tokens"], 4096)
        self.assertEqual(plan["source_training_token_budgets"], {"4096": 2})

    def test_declared_budget_must_match_saved_configuration(self):
        self.rows[1]["source_max_tokens"] = 8192
        with self.assertRaisesRegex(ValueError, "execution settings differ"):
            self.prepare()

    def test_budget_declaration_does_not_allow_a_different_model(self):
        saved = json.loads(self.source_configs[1].read_text())
        saved["model"] = "other-model"
        self.write(self.source_configs[1], saved)
        with self.assertRaisesRegex(ValueError, "execution settings differ"):
            self.prepare()

    def test_boolean_budget_is_rejected(self):
        self.rows[1]["source_max_tokens"] = False
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            self.prepare()


if __name__ == "__main__":
    unittest.main()
