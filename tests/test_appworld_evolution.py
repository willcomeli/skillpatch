"""AppWorld batch evolution with real method stages and synthetic model responses."""

import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from excutor.executor_adapter.storage import tree_hashes, write_json
from excutor.excutor_runners.patch_sidecars import load_sidecars
from method.skillpatch.patch_generation.source import load_patch
from set_up.appworld_evolution import evolve, load_sources
from set_up.appworld_patching import diagnose_training
from set_up.cli import main
import test_appworld_experiments as fixtures


class AppWorldEvolutionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.AppWorldExperimentTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.output = self.fixture.root / "evolution"
        self.index = self.fixture.root / "stage1/issues.json"
        self.config = self.fixture.root / "evolution.toml"
        prompts = {name: self.fixture.root / f"{name}.md"
                   for name in ("stage1", "stage2", "stage3", "inductor", "proposer", "consolidation")}
        for name, path in prompts.items():
            path.write_text(f"Configured {name} prompt.", encoding="utf-8")
        self.config.write_text(
            '[agent]\nmodel = "fixture-model"\nbase_url = "https://fixture.invalid"\n'
            'api_key_env = "DEEPSEEK_API_KEY"\n'
            + "".join(f'[{name}]\nprompt_path = {json.dumps(str(prompts[name]))}\n'
                      for name in ("stage1", "stage2", "stage3"))
            + '[boundary_aware.stage2]\n'
            + f'inductor_prompt_path = {json.dumps(str(prompts["inductor"]))}\n'
            + f'proposer_prompt_path = {json.dumps(str(prompts["proposer"]))}\n'
            + '[boundary_aware.stage3]\n'
            + f'consolidation_prompt_path = {json.dumps(str(prompts["consolidation"]))}\n',
            encoding="utf-8",
        )

    def diagnose(self, *reports):
        client = fixtures.QueuedAgent(reports)
        result = diagnose_training(self.fixture.manifest_path, self.fixture.diagnosis_config,
                                   self.index.parent, self.fixture.environment, workers=1, client=client)
        self.assertEqual(result["status"], "completed")

    def run_evolution(self, payloads=(), *, induction="standard", stop_after="stage2", prepare_only=False,
                      output=None, after_write=None):
        client = fixtures.QueuedAgent(payloads, after_write=after_write)
        with patch("harness.agent_client.AgentClient.run", side_effect=client.run) as agent, \
                patch("excutor.runner_common.launcher.create_runner") as runner:
            result = evolve(output or self.output, self.index, self.config, self.fixture.environment,
                            induction=induction, workers=1, stop_after=stop_after, prepare_only=prepare_only)
        runner.assert_not_called()
        return result, agent.call_count, client

    @staticmethod
    def boundary_initial():
        return {
            "decision": {"target_step": "Normalize the date before comparing.", "decision_ref": "T000001"},
            "patch": {"status": "candidate", "reason": "Bind the comparison to the requested time zone.",
                      "note": "Normalize dates in the requested time zone before comparing.",
                      "example": "Two zones differ: APPLY normalization before comparing."},
        }

    @staticmethod
    def no_cases():
        return {"reference": None, "boundary_cases": [], "unresolved": ["No grounded boundary case."]}

    def test_standard_keeps_local_issue_ids_separate_and_resumes_without_models(self):
        self.diagnose(fixtures.report(self.fixture.first_quote, self.fixture.second_quote),
                      fixtures.report(self.fixture.first_quote))
        before = tree_hashes(self.fixture.manifest_path.parent), tree_hashes(self.index.parent)
        state, calls, _ = self.run_evolution([fixtures.generation()] * 3)
        self.assertEqual((state["status"], state["issue_count"], state["candidate_count"], calls),
                         ("completed", 3, 3, 3))
        candidates = self.fixture.read(self.output / "stage2/candidates.json")
        self.assertEqual([(row["task_id"], row["issue_id"]) for row in candidates],
                         [("fixture_1", "I000001"), ("fixture_1", "I000002"), ("fixture_2", "I000001")])
        self.assertFalse((self.output / "stage3").exists())
        for row in candidates:
            load_patch(Path(row["patch_path"]))
        again, calls, _ = self.run_evolution()
        self.assertEqual((again["status"], calls), ("completed", 0))
        self.assertEqual((tree_hashes(self.fixture.manifest_path.parent), tree_hashes(self.index.parent)), before)

    def test_empty_report_stays_in_the_shared_replay_cohort(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        state, calls, _ = self.run_evolution([fixtures.generation()])
        self.assertEqual((state["issue_count"], state["candidate_count"], state["replay_task_count"], calls),
                         (1, 1, 2, 1))
        self.assertEqual(len(self.fixture.read(self.output / "plan.json")["replay_sources"]), 2)

    def test_boundary_uses_configured_prompts_and_delivers_appworld_schema2_bundle(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report(self.fixture.second_quote))
        payloads = [self.boundary_initial(), self.no_cases()] * 2
        state, calls, client = self.run_evolution(payloads, induction="boundary-aware", stop_after="stage3")
        self.assertEqual((state["status"], state["candidate_count"], calls), ("completed", 2, 4))
        bundle = load_sidecars(self.output / "stage3/candidate_skill")
        self.assertEqual(bundle["schema_version"], 2)
        plan = self.fixture.read(self.output / "stage3/plan.json")
        self.assertEqual(plan["skill_key"], "appworld_initial")
        self.assertEqual(plan["replay_sources"], self.fixture.read(self.index)["replay_sources"])
        self.assertEqual([(call[2].parent / "prompt.md").read_text() for call in client.calls],
                         ["Configured inductor prompt.", "Configured proposer prompt."] * 2)
        again, calls, _ = self.run_evolution(induction="boundary-aware", stop_after="stage3")
        self.assertEqual((again["status"], calls), ("completed", 0))

    def test_boundary_revision_consumes_the_same_initial_patch_and_grounded_cases(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        reference = {"pre_decision_state": "The dates use different zones.", "expected_use": "APPLY",
                     "expected_behavior": "Normalize before comparing.", "evidence_refs": ["T000001"]}
        cases = {"reference": reference, "unresolved": [], "boundary_cases": [{
            **reference, "case_id": "INV-1", "type": "INV", "changed_factor": "requested time zone",
            "held_fixed": ["date comparison"], "pre_decision_state": "Compare dates in another zone.",
        }]}
        revised = {**self.boundary_initial()["patch"], "note": "Normalize only when a date comparison needs it."}
        state, calls, client = self.run_evolution([self.boundary_initial(), cases, revised],
                                                induction="boundary-aware")
        self.assertEqual((state["candidate_count"], calls), (1, 3))
        requests = [self.fixture.read(call[1][0]) for call in client.calls]
        self.assertEqual(requests[1]["current_patch"]["note"], self.boundary_initial()["patch"]["note"])
        self.assertEqual(requests[2]["boundary_cases"], cases["boundary_cases"])
        candidate = self.fixture.read(self.output / "stage2/candidates.json")[0]
        patch_value, _, _ = load_patch(Path(candidate["patch_path"]))
        self.assertEqual((patch_value.revision, patch_value.note), (1, revised["note"]))

    def test_partial_failure_retries_only_the_failed_issue_and_preserves_its_archive(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report(self.fixture.second_quote))
        with self.assertRaisesRegex(ValueError, "Generation failed"):
            self.run_evolution([fixtures.generation(), {"invalid": "response"}])
        bad = self.output / "stage2/issue-0002/attempt-0001/generation/response.json"
        original = bad.read_bytes()
        self.assertEqual(self.fixture.read(self.output / "result.json")["status"], "failed")
        state, calls, _ = self.run_evolution([fixtures.generation()])
        self.assertEqual((state["status"], calls), ("completed", 1))
        self.assertEqual(bad.read_bytes(), original)
        self.assertTrue((self.output / "stage2/issue-0002/attempt-0002/result.json").exists())

    def test_changed_prompt_or_model_blocks_resume_before_requests(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        self.run_evolution([fixtures.generation()])
        prompt = self.fixture.root / "stage2.md"
        original = prompt.read_text()
        prompt.write_text("Changed generation prompt.")
        with patch("harness.agent_client.AgentClient.run") as agent:
            with self.assertRaisesRegex(ValueError, "Frozen method input"):
                evolve(self.output, self.index, self.config, self.fixture.environment, stop_after="stage2")
        agent.assert_not_called()
        prompt.write_text(original)
        self.config.write_text(self.config.read_text().replace('model = "fixture-model"', 'model = "other-model"'))
        with patch("harness.agent_client.AgentClient.run") as agent:
            with self.assertRaisesRegex(ValueError, "Frozen method input"):
                evolve(self.output, self.index, self.config, self.fixture.environment, stop_after="stage2")
        agent.assert_not_called()

    def test_tampered_diagnosis_or_replay_cohort_is_rejected_before_requests(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        index = self.fixture.read(self.index)
        write_json(self.index, {**index, "replay_sources": index["replay_sources"][:1]})
        with self.assertRaisesRegex(ValueError, "replay sources"):
            load_sources(self.index)
        write_json(self.index, index)
        report_path = Path(index["issues"][0]["diagnosis_dir"]) / "report.json"
        raw = self.fixture.read(report_path)
        write_json(report_path, {**raw, "summary": "Changed diagnosis summary."})
        with patch("harness.agent_client.AgentClient.run") as agent:
            with self.assertRaisesRegex(ValueError, "diagnosis differs"):
                evolve(self.output, self.index, self.config, self.fixture.environment)
        agent.assert_not_called()

    def test_duplicate_issue_pair_is_rejected(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        index = self.fixture.read(self.index)
        index["issues"].append(index["issues"][0])
        write_json(self.index, index)
        with self.assertRaisesRegex(ValueError, "Duplicate Stage 1 issue"):
            load_sources(self.index)

    def test_output_cannot_overlap_either_frozen_input_tree(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        for output in (self.index.parent / "nested", self.fixture.manifest_path.parent / "nested",
                       self.fixture.root):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, "separate"):
                evolve(output, self.index, self.config, self.fixture.environment)

    def test_prepare_and_cli_dispatch_do_not_generate_or_consolidate(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        state, calls, _ = self.run_evolution(prepare_only=True)
        self.assertEqual((state["status"], calls), ("prepared", 0))
        self.assertFalse((self.output / "stage2").exists())
        env = self.fixture.root / "models.env"
        env.write_text("DEEPSEEK_API_KEY=synthetic-credential-for-tests\n")
        with patch("set_up.appworld_evolution.evolve", return_value={"status": "prepared"}) as call, \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(["appworld", "evolve", "--issues", str(self.index),
                         "--evolution-config", str(self.config), "--env-file", str(env),
                         "--output", str(self.output), "--induction", "boundary-aware",
                         "--stop-after", "stage2", "--prepare-only"])
        self.assertEqual(code, 0)
        self.assertEqual(call.call_args.kwargs["induction"], "boundary-aware")
        self.assertEqual(call.call_args.kwargs["stop_after"], "stage2")
        self.assertTrue(call.call_args.kwargs["prepare_only"])

    def test_stage2_can_continue_to_stage3_without_regenerating_candidates(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report(self.fixture.first_quote))
        self.run_evolution([fixtures.generation()] * 2)
        merge = {"action": "merge", "reason": "The two notes share a target.",
                 "when_to_use": "When comparing dates.", "how_to_interpret": "Use the requested time zone."}
        state, calls, _ = self.run_evolution([merge], stop_after="stage3")
        self.assertEqual((state["status"], calls), ("completed", 1))
        self.assertEqual(load_sidecars(self.output / "stage3/candidate_skill")["schema_version"], 1)
        again, calls, _ = self.run_evolution(stop_after="stage3")
        self.assertEqual((again["status"], calls), ("completed", 0))

    def test_expected_non_candidate_is_terminal_and_never_retried(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report(self.fixture.second_quote))
        state, calls, _ = self.run_evolution([fixtures.generation(),
                                            fixtures.generation("insufficient_evidence")])
        self.assertEqual((state["candidate_count"], calls), (1, 2))
        state, calls, _ = self.run_evolution()
        self.assertEqual((state["status"], state["candidate_count"], calls), ("completed", 1, 0))

    def test_changed_source_during_generation_fails_before_stage3(self):
        self.diagnose(fixtures.report(self.fixture.first_quote), fixtures.report())
        task = Path(self.fixture.read(self.fixture.manifest_path)["rows"][0]["source"])

        def mutate(_):
            raw = self.fixture.read(task)
            write_json(task, {**raw, "instruction": "Changed source task."})

        with self.assertRaisesRegex(ValueError, "integrity check failed"):
            self.run_evolution([fixtures.generation()], after_write=mutate, stop_after="stage3")
        self.assertFalse((self.output / "stage3").exists())
        self.assertEqual(self.fixture.read(self.output / "result.json")["status"], "failed")


if __name__ == "__main__":
    unittest.main()
