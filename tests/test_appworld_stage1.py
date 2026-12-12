"""Validate shared AppWorld Stage 1 publication without real model requests."""

import contextlib
import io
from pathlib import Path
import unittest
from unittest.mock import patch

from excutor.executor_adapter.storage import tree_hashes
from set_up.appworld_patching import diagnose_training
from set_up.cli import main
import test_appworld_experiments as fixtures


class AppWorldStage1Tests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.AppWorldExperimentTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.output = self.fixture.root / "stage1"

    def run_batch(self, payloads, *, prepare_only=False):
        queued = fixtures.QueuedAgent(payloads)
        with patch("harness.agent_client.AgentClient.run", side_effect=queued.run) as agent:
            result = diagnose_training(self.fixture.manifest_path, self.fixture.diagnosis_config,
                                       self.output, self.fixture.environment, workers=1,
                                       prepare_only=prepare_only)
        return result, agent.call_count

    def test_validated_index_reuses_reports_and_keeps_frozen_sources(self):
        before = tree_hashes(self.fixture.manifest_path.parent)
        result, calls = self.run_batch([fixtures.report(self.fixture.first_quote),
                                        fixtures.report(self.fixture.second_quote)])
        self.assertEqual((result["status"], calls, result["completed_tasks"]), ("completed", 2, 2))
        index = self.fixture.read(self.output / "issues.json")
        self.assertEqual(len(index["issues"]), 2)
        self.assertEqual(len(index["replay_sources"]), 2)
        self.assertTrue(all(row["diagnosis_files"] for row in index["issues"]))
        again, calls = self.run_batch([])
        self.assertEqual((again["status"], calls), ("completed", 0))
        self.assertEqual(tree_hashes(self.fixture.manifest_path.parent), before)

    def test_invalid_anchor_is_not_published_and_only_failed_task_retries(self):
        result, calls = self.run_batch([fixtures.report(self.fixture.first_quote),
                                        fixtures.report("This anchor is absent.")])
        self.assertEqual((result["status"], calls), ("incomplete", 2))
        self.assertFalse((self.output / "issues.json").exists())
        invalid = self.output / "tasks/fixture_2/attempt-0001/report.json"
        self.assertTrue(invalid.exists())
        original = invalid.read_bytes()
        result, calls = self.run_batch([fixtures.report(self.fixture.second_quote)])
        self.assertEqual((result["status"], calls), ("completed", 1))
        self.assertEqual(invalid.read_bytes(), original)
        self.assertTrue((self.output / "tasks/fixture_2/attempt-0002/report.json").exists())

    def test_prepare_only_has_no_model_calls_or_published_index(self):
        result, calls = self.run_batch([], prepare_only=True)
        self.assertEqual((result["status"], calls), ("prepared", 0))
        self.assertFalse((self.output / "issues.json").exists())
        self.assertEqual(len(list(self.output.glob("tasks/*/attempt-*/input/context.json"))), 2)

    def test_changed_prompt_blocks_resume_before_model_calls(self):
        self.run_batch([fixtures.report(self.fixture.first_quote), fixtures.report()])
        (self.fixture.root / "prompt.md").write_text("Changed prompt.")
        with patch("harness.agent_client.AgentClient.run") as agent:
            with self.assertRaisesRegex(ValueError, "Frozen Stage 1"):
                diagnose_training(self.fixture.manifest_path, self.fixture.diagnosis_config,
                                  self.output, self.fixture.environment)
        agent.assert_not_called()

    def test_output_cannot_modify_the_training_archive(self):
        with self.assertRaisesRegex(ValueError, "separate"):
            diagnose_training(self.fixture.manifest_path, self.fixture.diagnosis_config,
                              self.fixture.manifest_path.parent / "diagnosis", self.fixture.environment)

    def test_valid_empty_reports_keep_the_same_replay_sources(self):
        result, calls = self.run_batch([fixtures.report(), fixtures.report()])
        self.assertEqual((result["status"], result["issue_count"], calls), ("completed", 0, 2))
        index = self.fixture.read(self.output / "issues.json")
        self.assertEqual(index["issues"], [])
        self.assertEqual(len(index["replay_sources"]), 2)

    def test_shared_cli_dispatches_only_stage1(self):
        env = self.fixture.root / "models.env"
        env.write_text("DEEPSEEK_API_KEY=synthetic-credential-for-tests\n"
                       "DEEPSEEK_BASE_URL=https://fixture.invalid\n")
        with patch("set_up.appworld_patching.diagnose_training", return_value={"status": "prepared"}) as call, \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(["appworld", "diagnose", "--trajectory-manifest", str(self.fixture.manifest_path),
                         "--config", str(self.fixture.diagnosis_config), "--env-file", str(env),
                         "--output", str(self.output), "--prepare-only"])
        self.assertEqual(code, 0)
        self.assertTrue(call.call_args.kwargs["prepare_only"])
        self.assertEqual(call.call_args.args[0], self.fixture.manifest_path)


if __name__ == "__main__":
    unittest.main()
