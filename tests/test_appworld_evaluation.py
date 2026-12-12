"""Final AppWorld bundle delivery, scored-failure reuse and paired comparisons."""

import contextlib
import io
from pathlib import Path
import unittest
from unittest.mock import patch

from excutor.executor_adapter.storage import tree_hashes, write_json
from excutor.patch_delivery.skill_bank import PatchedSkillBank
from method_input_adapters.archive import read_json
from set_up.appworld_evaluation import compare, evaluate
from set_up.cli import main
import test_appworld_evolution as evolution_fixtures
from test_appworld_patch_validation import Runner


class EvaluationRunner(Runner):
    def __init__(self, *, success=False, invalid=False, error=None):
        super().__init__(success=success, invalid=invalid)
        self.error = error

    def run_task(self, task, bank, **kwargs):
        if self.error:
            raise self.error
        row = super().run_task(task, bank, **kwargs)
        if kwargs.get("patch_skill_dir"):
            patched = PatchedSkillBank(bank, kwargs["patch_skill_dir"])
            row["patch_deployment"]["skill_digest"] = patched.digest
            row["patch_deployment"]["presentation_mode"] = "skill_text_with_sidecar"
        return row


class FinalEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = evolution_fixtures.AppWorldEvolutionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.source = self.fixture.fixture
        self.root = self.source.root
        data = self.root / "data"
        for split, ids in (("dev", ["development_1"]), ("test_normal", ["testing_1", "testing_2"])):
            (data / "datasets" / f"{split}.txt").write_text("\n".join(ids) + "\n")
            for task_id in ids:
                write_json(data / "tasks" / task_id / "specs.json", {})
        self.tests = self.root / "test_tasks.json"
        self.refs = [{"dataset": "appworld", "task_id": f"testing_{i}", "task_family": "testing",
                      "variant": i, "split": "test_normal"} for i in (1, 2)]
        write_json(self.tests, self.refs)
        self.fixture.diagnose(evolution_fixtures.fixtures.report(self.source.first_quote),
                              evolution_fixtures.fixtures.report(self.source.second_quote))
        self.fixture.run_evolution([evolution_fixtures.fixtures.generation()] * 2, stop_after="stage3",
                                  output=self.root / "standard")
        self.fixture.run_evolution([self.fixture.boundary_initial(), self.fixture.no_cases()] * 2,
                                  induction="boundary-aware", stop_after="stage3",
                                  output=self.root / "boundary-aware")

    def run_evaluation(self, variant="vanilla", *, runners=None, prepare_only=False, attempts=1):
        stage3 = None if variant == "vanilla" else self.root / variant / "stage3"
        output = self.root / variant / "evaluation"
        with patch("excutor.runner_common.launcher.create_runner", side_effect=runners) as factory, \
                patch("harness.agent_client.AgentClient.run") as method_agent:
            result = evaluate(self.source.manifest_path, self.tests, output, self.source.environment,
                              stage3_run=stage3, server_port_start={"vanilla": 24800, "standard": 25000,
                                                                  "boundary-aware": 25200}[variant],
                              attempts=attempts, prepare_only=prepare_only)
        method_agent.assert_not_called()
        return result, factory, output

    def test_three_formats_share_model_and_tasks_and_deliver_exact_frozen_skills(self):
        before = tree_hashes(self.source.manifest_path.parent)
        plans = []
        for variant, count in (("vanilla", 0), ("standard", 2), ("boundary-aware", 2)):
            runners = [EvaluationRunner(success=True), EvaluationRunner(success=False)]
            state, factory, output = self.run_evaluation(variant, runners=runners)
            self.assertEqual((state["status"], state["completed"], state["patch_count"]), ("completed", 2, count))
            self.assertEqual(state["summary"]["success_rate"], 0.5)
            self.assertEqual(factory.call_count, 2)
            config = factory.call_args.args[0]
            self.assertEqual((config.model, config.max_tokens, config.runner_options["max_steps"]),
                             ("fixture-model", 4096, 50))
            self.assertTrue(all(runner.closed for runner in runners))
            plans.append(read_json(output / "plan.json"))
            for row in read_json(output / "tasks.json"):
                raw = read_json(row["archive"])
                if count:
                    self.assertIn("Skill interpretation supplements", raw["retrieved_memory_text"])
                    self.assertIn("skill_digest", raw["patch_deployment"])
                else:
                    self.assertNotIn("patch_deployment", raw)
        self.assertEqual(plans[0]["execution_settings"], plans[1]["execution_settings"])
        self.assertEqual(plans[1]["execution_settings"], plans[2]["execution_settings"])
        self.assertEqual(plans[0]["tasks"], plans[2]["tasks"])
        self.assertEqual(tree_hashes(self.source.manifest_path.parent), before)

    def test_prepare_never_launches_runner_and_valid_failures_are_reused(self):
        state, factory, _ = self.run_evaluation(prepare_only=True)
        self.assertEqual(state["status"], "prepared")
        factory.assert_not_called()
        self.run_evaluation(runners=[EvaluationRunner(), EvaluationRunner()])
        state, factory, _ = self.run_evaluation(runners=[])
        self.assertEqual((state["status"], state["completed"], state["summary"]["success"]), ("completed", 2, 0))
        factory.assert_not_called()

    def test_interrupt_resumes_only_the_unscored_task(self):
        state, factory, output = self.run_evaluation(
            "boundary-aware", runners=[EvaluationRunner(), EvaluationRunner(error=KeyboardInterrupt())])
        self.assertEqual((state["status"], state["completed"]), ("cancelled", 1))
        saved = (output / "tasks/testing_1/verified.json").read_bytes()
        state, factory, _ = self.run_evaluation("boundary-aware", runners=[EvaluationRunner(success=True)])
        self.assertEqual((state["status"], state["completed"], factory.call_count), ("completed", 2, 1))
        self.assertEqual((output / "tasks/testing_1/verified.json").read_bytes(), saved)
        self.assertTrue((output / "tasks/testing_2/attempt-0002/execution/result.json").exists())

    def test_transient_unscored_error_retries_and_preserves_failed_attempt(self):
        with patch("set_up.appworld_evaluation.time.sleep"):
            state, factory, output = self.run_evaluation(
                runners=[EvaluationRunner(error=ValueError("Model HTTP request failed: 503")),
                         EvaluationRunner(success=True), EvaluationRunner()], attempts=2)
        self.assertEqual((state["status"], state["completed"], factory.call_count), ("completed", 2, 3))
        self.assertTrue((output / "tasks/testing_1/attempt-0001/unscored.json").exists())
        self.assertTrue((output / "tasks/testing_1/attempt-0002/execution/result.json").exists())

    def test_missing_official_score_is_not_published_as_zero(self):
        state, _, output = self.run_evaluation(runners=[EvaluationRunner(invalid=True)])
        self.assertEqual((state["status"], state["completed"]), ("failed", 0))
        self.assertFalse((output / "tasks/testing_1/verified.json").exists())

    def test_bundle_corruption_is_rejected_before_runner_start(self):
        bundle = self.root / "boundary-aware/stage3/candidate_skill/SKILL_PATCHES.md"
        bundle.write_text(bundle.read_text() + "Changed supplement.")
        with patch("excutor.runner_common.launcher.create_runner") as factory:
            with self.assertRaisesRegex(ValueError, "bundle"):
                self.run_evaluation("boundary-aware", prepare_only=True)
        factory.assert_not_called()

    def test_test_subset_and_train_leakage_are_rejected(self):
        for refs in (self.refs[:1], [*self.refs, {"dataset": "appworld", "task_id": "fixture_1",
                                                "task_family": "fixture", "variant": 1, "split": "train"}]):
            write_json(self.tests, refs)
            with self.assertRaisesRegex(ValueError, "complete official"):
                self.run_evaluation(prepare_only=True)

    def test_tampered_verified_archive_blocks_resume_before_new_calls(self):
        _, _, output = self.run_evaluation(runners=[EvaluationRunner(), EvaluationRunner()])
        archive = Path(read_json(output / "tasks/testing_2/verified.json")["archive"])
        raw = read_json(archive)
        write_json(archive, {**raw, "instruction": "Modified test instruction."})
        with patch("excutor.runner_common.launcher.create_runner") as factory:
            with self.assertRaisesRegex(ValueError, "Verified test"):
                self.run_evaluation(runners=[])
        factory.assert_not_called()

    def test_original_model_or_port_cannot_change_on_resume(self):
        self.run_evaluation(prepare_only=True)
        with self.assertRaisesRegex(ValueError, "Frozen method input"):
            evaluate(self.source.manifest_path, self.tests, self.root / "vanilla/evaluation",
                     self.source.environment, server_port_start=24999, prepare_only=True)

    def test_comparison_pairs_task_ids_and_keeps_partial_coverage_explicit(self):
        self.run_evaluation(runners=[EvaluationRunner(success=True), EvaluationRunner()])
        self.run_evaluation("standard", runners=[EvaluationRunner(success=True), EvaluationRunner(success=True)])
        self.run_evaluation("boundary-aware", runners=[EvaluationRunner(), EvaluationRunner(success=True)])
        runs = {name: self.root / name / "evaluation" for name in ("vanilla", "standard", "boundary-aware")}
        result = compare(runs, self.root / "comparison.json")
        self.assertEqual((result["status"], result["paired"]), ("completed", 2))
        self.assertEqual(result["differences"]["standard_vs_vanilla"]["wins"], 1)
        self.assertEqual(result["differences"]["boundary-aware_vs_standard"]["losses"], 1)
        (runs["boundary-aware"] / "tasks/testing_2/verified.json").unlink()
        result = compare(runs, self.root / "comparison.json")
        self.assertEqual((result["status"], result["paired"]), ("incomplete", 1))

    def test_cli_routes_final_bundle_and_preserves_legacy_evaluation(self):
        env = self.root / "models.env"
        env.write_text("DEEPSEEK_API_KEY=synthetic-credential-for-tests\n")
        with patch("set_up.appworld_evaluation.evaluate", return_value={"status": "prepared"}) as call, \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(["appworld", "evaluate", "--trajectory-manifest", str(self.source.manifest_path),
                         "--stage3-run", str(self.root / "standard/stage3"), "--test-manifest", str(self.tests),
                         "--env-file", str(env), "--output", str(self.root / "preview"), "--prepare-only"])
        self.assertEqual(code, 0)
        self.assertTrue(call.call_args.kwargs["prepare_only"])
        with patch("set_up.appworld_patch_test.evaluate", return_value={"status": "prepared"}) as legacy, \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(["appworld", "evaluate", "--training", str(self.root / "legacy-training"),
                         "--experiment", str(self.root / "legacy-experiment"), "--env-file", str(env),
                         "--output", str(self.root / "legacy-test"), "--prepare-only"])
        self.assertEqual(code, 0)
        legacy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
