"""Mock-only protocol tests: no model calls or benchmark execution."""
from pathlib import Path
import json
import tempfile
import unittest
import numpy as np
from pydantic import ValidationError

from method.skillpatchv3.config import V3Config
from method.skillpatchv3.schemas import (AnchorEvidenceBundle, AttributionResult,
    CalibrationResult, DivergenceSnippet, RolloutTrace, SkillPatch, TrajectoryStep, digest)
from method.skillpatchv3.parser import parse_skill
from method.skillpatchv3.renderer import render_skill_with_patches, strip_patches, build_temp_patch_set
from method.skillpatchv3.localization import RetrievedSuccess, aggregate_by_anchor, localize
from method.skillpatchv3.calibration import calibrate_patch_scope, verify_and_gate
from method.skillpatchv3.store import PatchStore
from method.skillpatchv3.pipeline import evolve_skill_with_patches


RAW = "# Test Skill\n\n1. Verify the requested state.\n\n2. Submit the completed task."
TEXT = dict(trigger_scope="After a state-changing operation.",
            clarification="Verify the exact semantic predicates requested by the user.",
            exclusion_note="Do not add writes to a read-only task.")


def trace(task_id, success, run="original", rendered=RAW):
    return RolloutTrace(trace_id="t_" + digest(task_id + run)[7:23], task_id=task_id,
        skill_id="skill", task_query="Complete task " + task_id,
        steps=(TrajectoryStep(step_idx=1, action="inspect", observation="saved original output"),),
        tool_sequence=("inspect",), success=success, score=1 if success else 0,
        task_family=task_id.split("_")[0], delivered_skill_sha256=digest(rendered))


def patch(**updates):
    return SkillPatch(**{**dict(patch_id="p_new", skill_id="skill", anchor_clause_id="c_01"),
                         **TEXT, **updates})


def snippet(failed, successful=None, gap="missing exact predicate", confidence=0.95):
    return DivergenceSnippet(fail_trace_id=failed.trace_id,
        succ_trace_id=successful.trace_id if successful else None, anchor_clause_id="c_01",
        fail_step_range=(1, 1), succ_step_range=(1, 1) if successful else None,
        fail_excerpt="original failed step", succ_excerpt="original successful step" if successful else None,
        observed_gap=gap, confidence=confidence)


def bundle(positive=("f1",), negative=("n1",)):
    return AnchorEvidenceBundle(bundle_id="b_test", skill_id="skill", anchor_clause_id="c_01",
        anchor_text=parse_skill(RAW, "skill").clauses[0].text,
        snippets=(snippet(trace(positive[0], False), trace(negative[0], True) if negative else None),),
        fail_task_ids=positive, contrastive_succ_task_ids=negative)


class Embedding:
    def embed(self, texts):
        return np.asarray([[0, 1] if "different mode" in text else [1, 0] for text in texts], dtype=float)


class QueuedLLM:
    def __init__(self, responses=()):
        self.responses, self.calls = list(responses), []

    def complete_structured(self, system_prompt, user_prompt, response_model, temperature=0):
        self.calls.append((system_prompt, json.loads(user_prompt), response_model))
        if not self.responses:
            raise AssertionError("Unexpected LLM call")
        return response_model.model_validate(self.responses.pop(0))


class Executor:
    def __init__(self, policy=None):
        self.policy = policy or (lambda task, key, rendered: True)
        self.calls = []

    def run_task(self, task_id, rendered_skill, *, run_key):
        self.calls.append((task_id, run_key, rendered_skill))
        return trace(task_id, self.policy(task_id, run_key, rendered_skill), run_key, rendered_skill)


class SkillPatchV3Tests(unittest.TestCase):
    def setUp(self):
        self.skill = parse_skill(RAW, "skill")

    def test_render_zero_one_many_and_merge_restore_original_bytes(self):
        first = patch(status="active")
        second = patch(patch_id="p_other", anchor_clause_id="c_02", status="active")
        merged = patch(version=2, replaces_patch_id=first.patch_id)
        for selected, testing in [([], False), ([first], False), ([first, second], False),
                                  (build_temp_patch_set([first, second], merged), True)]:
            rendered = render_skill_with_patches(self.skill, selected, include_candidates=testing)
            self.assertEqual(strip_patches(rendered).encode(), RAW.encode())
            self.assertEqual(self.skill.checksum, digest(RAW))

    def test_unicode_crlf_frontmatter_nested_list_and_missing_final_newline(self):
        raw = "---\r\nname: demo\r\n---\r\n# Demo\r\n\r\n1. 检查。\r\n   - 子条款。\r\n\r\n2. Act."
        skill = parse_skill(raw, "skill")
        self.assertEqual(len(skill.clauses), 2)
        self.assertIn("子条款", skill.clauses[0].text)
        self.assertEqual(strip_patches(render_skill_with_patches(skill, [patch(status="active")])), raw)

    def test_clause_tampering_and_renderer_marker_injection_are_rejected(self):
        corrupted = self.skill.model_copy(update={"raw_text": RAW + " changed"})
        with self.assertRaises(ValueError):
            render_skill_with_patches(corrupted, [])
        with self.assertRaises(ValidationError):
            patch(clarification="Injected\n<!-- skillpatchv3:end:fake:v1 -->")

    def test_cold_start_can_localize_high_confidence_singleton(self):
        llm = QueuedLLM([dict(is_execution_slip=False, anchor_clause_id="c_01",
            fail_step_range=[1, 1], observed_gap="missing predicate", confidence=0.95)])
        result = localize(self.skill, [trace("f1", False)], llm, Embedding(), V3Config())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].contrastive_succ_task_ids, ())
        self.assertIn("saved original output", result[0].snippets[0].fail_excerpt)

    def test_execution_slip_does_not_create_an_anchor_bundle(self):
        llm = QueuedLLM([dict(is_execution_slip=True, slip_reason="network error",
                             observed_gap="no supported Skill issue", confidence=1)])
        self.assertEqual(localize(self.skill, [trace("f1", False)], llm, Embedding(), V3Config()), [])

    def test_same_anchor_cluster_merges_independent_tasks_and_deduplicates_successes(self):
        f1, f2, success = trace("f1", False), trace("f2", False), trace("n1", True)
        retrieved = {f1.trace_id: [RetrievedSuccess(success, 0.9)],
                     f2.trace_id: [RetrievedSuccess(success, 0.8)]}
        result = aggregate_by_anchor(self.skill, [snippet(f1, success), snippet(f2, success)],
            {t.trace_id: t for t in [f1, f2, success]}, retrieved, Embedding(), V3Config(), 4)
        self.assertEqual(len(result), 1)
        self.assertEqual(set(result[0].fail_task_ids), {"f1", "f2"})
        self.assertEqual(result[0].contrastive_succ_task_ids, ("n1",))

    def test_repeated_rollouts_of_one_task_do_not_count_as_independent_support(self):
        f1, f2 = trace("f1", False), trace("f1", False, "repeat")
        result = aggregate_by_anchor(self.skill, [snippet(f1), snippet(f2)],
            {t.trace_id: t for t in [f1, f2]}, {}, Embedding(), V3Config(), 4)
        self.assertEqual(result, [])

    def test_anchor_support_is_checked_before_separating_failure_modes(self):
        f1, f2 = trace("f1", False), trace("f2", False)
        result = aggregate_by_anchor(self.skill,
            [snippet(f1), snippet(f2, gap="different mode needs another explanation")],
            {t.trace_id: t for t in [f1, f2]}, {}, Embedding(), V3Config(), 4)
        self.assertEqual(len(result), 2)
        self.assertEqual({b.fail_task_ids for b in result}, {("f1",), ("f2",)})

    def test_support_at_one_anchor_cannot_admit_another_singleton_anchor(self):
        f1, f2, f3 = trace("f1", False), trace("f2", False), trace("f3", False)
        unrelated = snippet(f3).model_copy(update={"anchor_clause_id": "c_02"})
        result = aggregate_by_anchor(self.skill, [snippet(f1), snippet(f2), unrelated],
            {t.trace_id: t for t in [f1, f2, f3]}, {}, Embedding(), V3Config(), 4)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].anchor_clause_id, "c_01")

    def test_scope_tightening_receives_baseline_and_regressed_traces(self):
        executor = Executor(lambda task, key, _: not (task == "n1" and "/01/" in key))
        llm = QueuedLLM([TEXT])
        result = calibrate_patch_scope(llm, executor, self.skill, [], patch(), bundle(),
            [trace("n1", True)], V3Config(max_calib_iters=2))
        self.assertIsNotNone(result.patch)
        self.assertEqual(llm.calls[0][1]["mode"], "tighten_scope")
        self.assertEqual(len(llm.calls[0][1]["baseline_successful_traces"]), 1)
        self.assertEqual(len(llm.calls[0][1]["regressed_successes"]), 1)
        self.assertEqual(result.trials[-1].neg_regressed, ())

    def test_still_failed_positive_uses_clarify_or_broaden(self):
        executor = Executor(lambda task, key, _: not (task == "f1" and "/01/" in key))
        llm = QueuedLLM([TEXT])
        result = calibrate_patch_scope(llm, executor, self.skill, [], patch(), bundle(),
            [trace("n1", True)], V3Config(max_calib_iters=2))
        self.assertIsNotNone(result.patch)
        self.assertEqual(llm.calls[0][1]["mode"], "clarify_or_broaden")

    def test_feasible_patch_wins_over_equal_scoring_regressed_version(self):
        def policy(task, key, _):
            if "/01/" in key:
                return task != "n1"
            return task not in {"f2", "f3"}
        b = bundle(("f1", "f2", "f3"), ("n1", "n2", "n3"))
        result = calibrate_patch_scope(QueuedLLM([TEXT]), Executor(policy), self.skill, [], patch(), b,
            [trace(n, True) for n in b.contrastive_succ_task_ids], V3Config(max_calib_iters=2))
        self.assertIsNotNone(result.patch)
        self.assertEqual(result.trials[0].neg_regressed, ("n1",))
        self.assertEqual(result.trials[1].neg_regressed, ())

    def test_global_regression_rejects_and_preserves_active_patch_set(self):
        initial = [trace("f1", False), trace("n1", True), trace("global1", True)]
        calibrated = patch(status="calibrated")
        calibration = CalibrationResult(patch=calibrated, trials=(), reason="passed_local_calibration",
            positive_task_ids=("f1",), negative_task_ids=("n1",))
        with tempfile.TemporaryDirectory() as folder:
            store = PatchStore(folder, self.skill, initial)
            before = store.active_digest()
            gate = verify_and_gate(QueuedLLM(), Executor(lambda task, *_: task != "global1"), self.skill,
                store.get_active_patches(), calibration, bundle(), store.get_success_pool(), V3Config())
            self.assertFalse(gate.accepted)
            self.assertEqual(gate.regression_task_ids, ("global1",))
            store.log_rejected("b_test", gate.patch, gate.reason)
            self.assertEqual(store.active_digest(), before)
            self.assertEqual(store.get_active_patches(), [])

    def test_rejected_merge_does_not_replace_previously_active_version(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PatchStore(folder, self.skill)
            store.commit_patch("b_old", patch(status="calibrated"), store.active_digest())
            before = store.get_active_patches()
            store.log_rejected("b_merge", patch(version=2, replaces_patch_id="p_new"), "failed gate")
            self.assertEqual(store.get_active_patches(), before)
            self.assertEqual(before[0].version, 1)

    def test_changed_active_set_cannot_receive_a_stale_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PatchStore(folder, self.skill)
            old = store.active_digest()
            store.commit_patch("b_first", patch(status="calibrated"), old)
            with self.assertRaises(ValueError):
                store.commit_patch("b_stale", patch(patch_id="p_second", status="calibrated"), old)

    def test_end_to_end_mock_pipeline_resumes_without_reexecution(self):
        failed = [trace("f1", False), trace("f2", False)]
        success = trace("n1", True)
        attribution = dict(is_execution_slip=False, anchor_clause_id="c_01", fail_step_range=[1, 1],
            best_succ_trace_id=success.trace_id, succ_step_range=[1, 1], observed_gap="same missing predicate", confidence=0.95)
        llm = QueuedLLM([attribution, attribution, {**TEXT, "action": "create_new"}])
        executor = Executor()
        with tempfile.TemporaryDirectory() as folder:
            first = evolve_skill_with_patches(self.skill, [*failed, success], llm, Embedding(), executor, V3Config(), folder)
            self.assertEqual(first["active_patches"], 1)
            calls = len(executor.calls)
            second = evolve_skill_with_patches(self.skill, [*failed, success], llm, Embedding(), executor, V3Config(), folder)
            self.assertEqual(second, first)
            self.assertEqual(len(executor.calls), calls)
            rendered = Path(first["final_skill"]).read_text()
            self.assertEqual(strip_patches(rendered), RAW)


if __name__ == "__main__":
    unittest.main()
