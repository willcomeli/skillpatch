"""Selected baseline Skill delivery, provenance and official-score reuse."""

from pathlib import Path
import contextlib
import io
import unittest
from unittest.mock import patch

from excutor.executor_adapter.storage import sha256_file, write_json
from method.baseline_artifacts import export_skill, load_bundle, skill_text
from method_input_adapters.archive import read_json
from set_up.appworld_evaluation import compare, evaluate
from set_up.cli import main
import test_appworld_evaluation as evaluation_fixtures
from test_appworld_evaluation import EvaluationRunner


class BaselineEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = evaluation_fixtures.FinalEvaluationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.source = self.fixture.source
        self.experiment = self.root / "baseline-training"
        source = str(self.source.manifest_path.resolve())
        digest = sha256_file(self.source.manifest_path)
        write_json(self.experiment / "result.json", {
            "status": "completed", "trajectory_manifest": source, "manifest_sha256": digest,
            "methods": {name: {"status": "completed"} for name in ("skillopt", "trace2skill")},
        })
        write_json(self.experiment / "plan.json", {"profile": "experiment", "test_split_used": False})
        write_json(self.experiment / "inputs/optimizer.json", {"model": "fixture-optimizer"})
        for name in ("skillopt", "trace2skill"):
            write_json(self.experiment / name / "result.json", {"status": "completed"})
        opt = self.experiment / "skillopt/optimization"
        opt.mkdir()
        (opt / "best_skill.md").write_text("# Selected Skill\nUse the accepted instructions.\n")
        (opt / "candidate_skill.md").write_text("# REJECTED CANDIDATE\n")
        write_json(opt / "history.json", [{"action": "reject"}])
        trace = self.experiment / "trace2skill/optimization"
        (trace / "skill/references").mkdir(parents=True)
        (trace / "skill/SKILL.md").write_text("# Evolved Skill\nRead the references.\n")
        (trace / "skill/references/rules.md").write_text("Preserve record identities.\n")
        write_json(trace / "result.json", {"status": "completed", "skill_dir": str((trace / "skill").resolve())})
        write_json(trace / "method_config.json", {"model": "fixture-optimizer"})

    def export(self, method):
        output = self.root / method / "final"
        receipt = export_skill(self.experiment, method, self.source.manifest_path, output)
        return output, receipt

    def run_baseline(self, method, runners=None, prepare_only=False):
        final, _ = self.export(method)
        output = self.root / method / "evaluation"
        with patch("excutor.runner_common.launcher.create_runner", side_effect=runners) as factory:
            result = evaluate(self.source.manifest_path, self.fixture.tests, output, self.source.environment,
                              baseline_run=final, server_port_start=25800 if method == "skillopt" else 26000,
                              attempts=1, prepare_only=prepare_only)
        return result, factory, output

    def test_skillopt_exports_selected_best_instead_of_rejected_candidate(self):
        output, receipt = self.export("skillopt")
        self.assertIn("Selected Skill", (output / "skill/SKILL.md").read_text())
        self.assertNotIn("REJECTED", (output / "skill/SKILL.md").read_text())
        self.assertFalse(receipt["test_feedback_used_for_optimization"])
        self.assertEqual(export_skill(self.experiment, "skillopt", self.source.manifest_path, output), receipt)
        (self.experiment / "skillopt/optimization/best_skill.md").write_text("Changed selection")
        with self.assertRaisesRegex(ValueError, "source changed"):
            load_bundle(output, self.source.manifest_path)

    def test_completed_skill_can_be_scored_while_the_other_method_is_still_optimizing(self):
        state = read_json(self.experiment / "result.json")
        state.update(status="running", phase="trace2skill")
        state["methods"]["trace2skill"]["status"] = "running"
        write_json(self.experiment / "result.json", state)
        final, receipt = self.export("skillopt")
        self.assertNotIn(str((self.experiment / "result.json").resolve()), receipt["source_files"])
        self.assertIn(str((self.experiment / "plan.json").resolve()), receipt["source_files"])
        result, _, output = self.run_baseline("skillopt", [EvaluationRunner(), EvaluationRunner(success=True)])
        state.update(phase="finished", status="completed")
        state["methods"]["trace2skill"]["status"] = "completed"
        write_json(self.experiment / "result.json", state)
        load_bundle(final, self.source.manifest_path)
        saved = (output / "tasks/testing_1/verified.json").read_bytes()
        resumed, factory, _ = self.run_baseline("skillopt", [])
        factory.assert_not_called()
        self.assertEqual((resumed["status"], resumed["completed"]), ("completed", 2))
        self.assertEqual((output / "tasks/testing_1/verified.json").read_bytes(), saved)

    def test_trace_references_are_delivered_and_valid_failures_are_not_rerun(self):
        state, factory, output = self.run_baseline(
            "trace2skill", [EvaluationRunner(), EvaluationRunner(success=True)])
        self.assertEqual((state["status"], state["completed"], state["summary"]["success"]), ("completed", 2, 1))
        self.assertEqual(factory.call_count, 2)
        expected = skill_text(self.root / "trace2skill/final/skill")
        self.assertIn("\n\n--- Skill reference: references/rules.md ---\n", expected)
        for row in read_json(output / "tasks.json"):
            raw = read_json(row["archive"])
            self.assertEqual(raw["retrieved_memory_text"], expected)
            self.assertNotIn("patch_deployment", raw)
        saved = (output / "tasks/testing_1/verified.json").read_bytes()
        state, factory, _ = self.run_baseline("trace2skill", [])
        self.assertEqual(state["status"], "completed")
        factory.assert_not_called()
        self.assertEqual((output / "tasks/testing_1/verified.json").read_bytes(), saved)

    def test_full_baseline_tampering_is_rejected_before_executor_start(self):
        output, _ = self.export("trace2skill")
        (output / "skill/references/rules.md").write_text("Tampered instructions")
        with patch("excutor.runner_common.launcher.create_runner") as factory:
            with self.assertRaisesRegex(ValueError, "receipt"):
                evaluate(self.source.manifest_path, self.fixture.tests, self.root / "preview",
                         self.source.environment, baseline_run=output, prepare_only=True)
        factory.assert_not_called()

    def test_five_methods_share_test_settings_and_produce_paired_differences(self):
        runs = {}
        for name in ("vanilla", "standard", "boundary-aware"):
            _, _, runs[name] = self.fixture.run_evaluation(
                name, runners=[EvaluationRunner(success=True), EvaluationRunner()])
        for name in ("skillopt", "trace2skill"):
            _, _, runs[name] = self.run_baseline(
                name, [EvaluationRunner(), EvaluationRunner(success=True)])
        report = compare(runs, self.root / "five-methods.json")
        self.assertEqual((report["status"], report["paired"]), ("completed", 2))
        self.assertEqual(set(report["methods"]), set(runs))
        self.assertEqual(report["differences"]["trace2skill_vs_vanilla"]["wins"], 1)
        self.assertEqual(report["differences"]["trace2skill_vs_vanilla"]["losses"], 1)
        self.assertEqual(report["differences"]["trace2skill_vs_skillopt"]["ties"], 2)

    def test_cli_routes_the_frozen_baseline_bundle(self):
        final, _ = self.export("skillopt")
        env = self.root / "fixture.env"
        env.write_text("DEEPSEEK_API_KEY=synthetic-test-key\n")
        with patch("set_up.appworld_evaluation.evaluate", return_value={"status": "prepared"}) as call, contextlib.redirect_stdout(io.StringIO()):
            code = main(["appworld", "evaluate", "--trajectory-manifest", str(self.source.manifest_path),
                         "--baseline-run", str(final), "--test-manifest", str(self.fixture.tests),
                         "--output", str(self.root / "cli-preview"), "--env-file", str(env), "--prepare-only"])
        self.assertEqual(code, 0)
        self.assertEqual(call.call_args.kwargs["baseline_run"], final)


if __name__ == "__main__":
    unittest.main()
