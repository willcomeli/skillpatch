"""Tests for domain-isolated grouping, concise patch budgets, replay iteration, and regression checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from method.skillpatchv4.config import (Settings, LocalizationSettings, PatchBudgetSettings,
                                        ReplaySettings, settings as load_settings)
from method.skillpatchv4.schemas import (RolloutTrace, TrajectoryStep, Patch, VerifiedPatch,
                                         ReplayResult, AnchorEvidence, EvidencePair, Window,
                                         CaseObservation, digest)
from method.skillpatchv4.skill import parse_skill, strip_patches
from method.skillpatchv4.localization import localize_failures
from method.skillpatchv4.induction import induce_patches, calibrate_once
from method.skillpatchv4.verification import replay_candidates, select_regression_tasks
from method.skillpatchv4.consolidation import consolidate_and_verify
from method.skillpatchv4.pipeline import evolve_skill


def make_trace(task_id, *, family='', success=False, score=None, trace_id=None, split='train'):
    sc = 1.0 if success else (0.2 if score is None else score)
    return RolloutTrace(
        trace_id=trace_id or f't_{task_id}',
        task_id=task_id,
        skill_id='skill',
        task_family=family,
        split=split,
        task_query=f'Solve {family or task_id}',
        success=success,
        score=sc,
        steps=(
            TrajectoryStep(step_idx=1, action='look around', observation='initial obs'),
            TrajectoryStep(step_idx=2, action='connect a to b', observation='result obs'),
        ),
        max_steps=20,
        termination_reason='success' if success else 'step_limit',
    )


class DynamicExecutor:
    """Executor whose outcomes depend on task_id and rendered skill content."""
    def __init__(self, reference_map=None, eval_fn=None):
        self.reference_map = reference_map or {}
        self.eval_fn = eval_fn or (lambda tid, skill, rk: (True, 1.0))
        self.calls = []
        self.cache = {}
        self.config = SimpleNamespace(runner_options={'action_history_length': 8})

    def run_task(self, task_id, rendered_skill, *, run_key):
        key = (run_key, rendered_skill)
        if key in self.cache:
            return self.cache[key]
        self.calls.append((run_key, task_id, rendered_skill))
        if run_key.startswith('reference/'):
            idx = int(run_key.rsplit('/', 1)[1]) - 1
            seq = self.reference_map.get(task_id, (False, False))
            succ = seq[idx]
            sc = 1.0 if succ else 0.3
        else:
            succ, sc = self.eval_fn(task_id, rendered_skill, run_key)
        res = make_trace(task_id, success=succ, score=sc, trace_id='t_' + digest(run_key)[7:23]).model_copy(
            update={'delivered_skill_sha256': digest(rendered_skill)})
        self.cache[key] = res
        return res


class UpgradeRuntime:
    def __init__(self, executor, *, settings_obj=None, anchor_map=None, revisions=None,
                 select_empty=False, merge_groups=None):
        self.settings = settings_obj or Settings(
            benchmark='scienceworld',
            test_manifest='test.json',
            models={'execution_config': 'x', 'execution_env_file': 'x',
                    'method_config': 'x', 'method_env_file': 'x'},
            execution={'train_port': 38000, 'test_port': 38200},
            cases={'inv_count': 1, 'con_count': 1},
            localization=LocalizationSettings(group_by_family=True),
            patch_budget=PatchBudgetSettings(max_clarification_chars=200, max_example_chars=150),
            replay=ReplaySettings(max_iterations=3, retain_on_score_gain=0.25,
                                  min_score_for_partial_retain=0.5,
                                  regression_samples_per_family=2,
                                  max_regression_drop=0.0, verify_composed_skill=True),
        )
        self.execution = executor
        self.probes = self
        self.anchor_map = anchor_map or {}
        self.revisions = list(revisions or [])
        self.select_empty = select_empty
        self.merge_groups = list(merge_groups or [])
        self.calls = []
        self.rev_idx = 0

    def ask(self, role, materials, model):
        self.calls.append((role, materials))
        if role == 'select_references':
            if self.select_empty or not materials['successful_candidates']:
                return model.model_validate({'trace_ids': []})
            return model.model_validate({'trace_ids': [materials['successful_candidates'][0]['trace_id']]})
        if role == 'localize':
            tid = materials['failed']['task_id']
            anchor = self.anchor_map.get(tid, 'c_01')
            refs = materials['references']
            return model.model_validate({
                'anchor_id': anchor, 'fail_window': [1, 2],
                'success_trace_id': refs[0]['trace_id'] if refs else None,
                'success_window': [1, 2] if refs else None,
                'note': f'Diagnosed {tid}',
            })
        if role == 'induce_patch':
            tasks = list(dict.fromkeys(p['failed']['task_id'] for p in materials['evidence']['pairs']))
            return model.model_validate({'patches': [{
                'clarification': 'Initial draft rule.',
                'example': 'Initial short example.',
                'source_task_ids': tasks,
            }]})
        if role == 'propose_cases':
            return model.model_validate({'cases': [
                {'type': kind, 'input': {'task': 'Do task', 'observation': 'obs'},
                 'expected_behavior': 'exp', 'changed_condition': 'cond'}
                for kind in ['INV', 'CON']
            ]})
        if role == 'calibrate_patch':
            return model.model_validate({
                'clarification': 'Calibrated initial rule.',
                'example': 'Calibrated short example.',
                'rationale': 'Concise boundary.',
                'invalid_case_ids': [],
            })
        if role == 'revise_patch':
            if self.rev_idx < len(self.revisions):
                item = self.revisions[self.rev_idx]
                self.rev_idx += 1
            else:
                item = {'clarification': f'Revised rule {self.rev_idx}.',
                        'example': 'Revised short example.',
                        'hypothesis': 'Test new hypothesis.',
                        'rationale': 'Previous iteration failed.'}
                self.rev_idx += 1
            return model.model_validate(item)
        if role == 'consolidate':
            return model.model_validate({'merges': self.merge_groups})
        raise AssertionError(role)

    def probe_cases(self, cases, rendered):
        return tuple(CaseObservation(case_id=c.case_id, thought='', action='act') for c in cases)


class V4ImprovementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.skill = parse_skill('# Core\n\n1. Inspect first.\n2. Wire correctly.\n3. Verify state.\n', 'skill')

    def test_domain_isolated_grouping_and_shared_rerun_successes(self):
        # fam_a has two tasks localized to different anchors (c_01, c_02) + one more at c_01 -> majority c_01.
        # fam_b is also localized to c_01 -> MUST be in its own separate bundle!
        # fam_a_1 succeeds on rerun 1 -> Pass 1 shares that success with fam_a_2 and fam_b_1 in Pass 2!
        executor = DynamicExecutor(reference_map={
            'a1': (True,), 'a2': (False, False), 'a3': (False, False), 'b1': (False, False)
        })
        runtime = UpgradeRuntime(executor, anchor_map={'a1': 'c_01', 'a2': 'c_02', 'a3': 'c_01', 'b1': 'c_01'})
        traces = [
            make_trace('a1', family='fam_a'),
            make_trace('a2', family='fam_a'),
            make_trace('a3', family='fam_a'),
            make_trace('b1', family='fam_b'),
        ]
        bundles = localize_failures(self.skill, traces, runtime, self.root)
        self.assertEqual(len(bundles), 2)
        by_domain = {b.domain_key: b for b in bundles}
        self.assertEqual(set(by_domain), {'fam_a', 'fam_b'})
        # Majority anchor for fam_a is c_01 (2 vs 1), all 3 tasks stay together!
        self.assertEqual(by_domain['fam_a'].anchor_id, 'c_01')
        self.assertEqual(set(by_domain['fam_a'].source_task_ids), {'a1', 'a2', 'a3'})
        self.assertEqual(by_domain['fam_b'].anchor_id, 'c_01')
        self.assertEqual(by_domain['fam_b'].source_task_ids, ('b1',))
        self.assertNotEqual(by_domain['fam_a'].bundle_dir_name, by_domain['fam_b'].bundle_dir_name)
        # Verify a2 saw a1's newly discovered rerun success in select_references with final_steps!
        sel_calls = [m for r, m in runtime.calls if r == 'select_references' and m['failed']['task_id'] == 'a2']
        self.assertEqual(len(sel_calls), 1)
        cand = sel_calls[0]['successful_candidates'][0]
        self.assertEqual(cand['task_id'], 'a1')
        self.assertIn('final_steps', cand)
        self.assertEqual(cand['step_count'], 2)

    def test_select_references_can_return_empty_when_no_match(self):
        executor = DynamicExecutor(reference_map={'f1': (False, False)})
        runtime = UpgradeRuntime(executor, select_empty=True)
        bundles = localize_failures(
            self.skill,
            [make_trace('f1', family='fam_x'), make_trace('s1', family='fam_y', success=True)],
            runtime, self.root)
        self.assertEqual(bundles[0].pairs[0].reference_type, 'none')
        self.assertEqual(bundles[0].pairs[0].references, ())

    def test_induce_patches_enforces_full_coverage_and_length_budget(self):
        pair1 = EvidencePair(
            failed=Window(trace_id='t_f1', task_id='f1', task_query='q1', selected_range=(1, 1),
                          steps=(TrajectoryStep(step_idx=1, action='a', observation='o'),), success=False),
            reference_type='none')
        pair2 = EvidencePair(
            failed=Window(trace_id='t_f2', task_id='f2', task_query='q2', selected_range=(1, 1),
                          steps=(TrajectoryStep(step_idx=1, action='a', observation='o'),), success=False),
            reference_type='none')
        bundle = AnchorEvidence(anchor_id='c_01', anchor_text='Inspect first.', pairs=(pair1, pair2), domain_key='fam')
        responses = [
            # Attempt 1: omits f2 AND exceeds clarification length budget (200 chars)
            {'patches': [{'clarification': 'X' * 260, 'example': 'Short ex.', 'source_task_ids': ['f1']}]},
            # Attempt 2: covers both f1 & f2 and obeys length budget
            {'patches': [{'clarification': 'Concise rule covering both.', 'example': 'Short ex.',
                          'source_task_ids': ['f1', 'f2']}]},
        ]
        calls = []
        def ask(role, materials, model):
            calls.append(materials)
            return model.model_validate(responses[len(calls) - 1])
        run = SimpleNamespace(
            settings=SimpleNamespace(
                localization=LocalizationSettings(),
                patch_budget=PatchBudgetSettings(max_clarification_chars=200, max_example_chars=150)),
            ask=ask)
        patches = induce_patches(bundle, run)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]['validation_feedback']['missing_source_task_ids'], ['f2'])
        self.assertEqual(patches[0].source_task_ids, ('f1', 'f2'))

    def test_replay_feedback_loop_revises_and_passes_on_iter2_with_resume(self):
        # Iter 1 ("Calibrated initial rule.") fails; Iter 2 ("CONNECT_OPPOSITE_POLES") passes!
        def eval_fn(tid, skill, rk):
            if 'CONNECT_OPPOSITE_POLES' in skill:
                return (True, 1.0)
            return (False, 0.5)
        executor = DynamicExecutor(reference_map={'f1': (False, False)}, eval_fn=eval_fn)
        runtime = UpgradeRuntime(executor, revisions=[
            {'clarification': 'CONNECT_OPPOSITE_POLES: wire anode to cathode.',
             'example': 'Battery anode -> bulb cathode.',
             'hypothesis': 'Reverse polarity powers the load.',
             'rationale': 'Iter 1 same-pole wiring stayed off.'}
        ])
        traces = [make_trace('f1', family='power', success=False, score=0.4)]
        result = evolve_skill(self.skill, traces, runtime, self.root)
        self.assertEqual(result['replay_retained'], 1)
        self.assertEqual(result['retained_by_repair'], 1)
        self.assertEqual(result['replay_total_iterations'], 2)
        final_skill = (self.root / 'final/skill/SKILL.md').read_text()
        self.assertIn('CONNECT_OPPOSITE_POLES', final_skill)
        self.assertEqual(strip_patches(final_skill), self.skill.raw_text)
        # Verify revise_patch received real iter-1 replay trace!
        rev_calls = [m for r, m in runtime.calls if r == 'revise_patch']
        self.assertEqual(len(rev_calls), 1)
        self.assertEqual(rev_calls[0]['replay_history'][0]['source_replays'][0]['steps'][0]['action'], 'look around')
        # Resume must make zero new LLM or execution calls!
        n_llm, n_exec = len(runtime.calls), len(executor.calls)
        evolve_skill(self.skill, traces, runtime, self.root)
        self.assertEqual(len(runtime.calls), n_llm)
        self.assertEqual(len(executor.calls), n_exec)

    def test_same_family_regression_triggers_revision_or_rejects(self):
        # Iter 1 fixes f1 but BREAKS same-family historical success s1!
        # Iter 2 ("SCOPED_FIX") fixes f1 AND preserves s1!
        def eval_fn(tid, skill, rk):
            if 'SCOPED_FIX' in skill:
                return (True, 1.0)
            if tid == 'f1':
                return (True, 1.0)
            return (False, 0.0)  # s1 regressed!
        executor = DynamicExecutor(reference_map={'f1': (False, False)}, eval_fn=eval_fn)
        runtime = UpgradeRuntime(executor, revisions=[
            {'clarification': 'SCOPED_FIX: apply only when target is unpowered.',
             'example': 'Keep passing case unchanged.',
             'hypothesis': 'Narrow trigger preserves s1.',
             'rationale': 'Iter 1 regressed s1.'}
        ])
        traces = [
            make_trace('f1', family='elec', success=False, score=0.0),
            make_trace('s1', family='elec', success=True, score=1.0),
            make_trace('s2', family='other', success=True, score=1.0),
        ]
        # Verify select_regression_tasks picks ONLY same-family s1!
        self.assertEqual(select_regression_tasks(('f1',), traces, 2), ('s1',))
        result = evolve_skill(self.skill, traces, runtime, self.root)
        self.assertEqual(result['replay_retained'], 1)
        self.assertIn('SCOPED_FIX', (self.root / 'final/skill/SKILL.md').read_text())
        rev_calls = [m for r, m in runtime.calls if r == 'revise_patch']
        self.assertEqual(len(rev_calls), 1)
        self.assertFalse(rev_calls[0]['replay_history'][0]['regression_passed'])
        self.assertEqual(rev_calls[0]['replay_history'][0]['regression_replays'][0]['task_id'], 's1')

    def test_partial_score_gain_retains_when_regression_safe(self):
        # Never hits 1.0, but improves score 0.0 -> 0.65 (gain 0.65 >= 0.25, max >= 0.5) and keeps s1 passing!
        def eval_fn(tid, skill, rk):
            if tid == 's1':
                return (True, 1.0)
            return (False, 0.65)
        executor = DynamicExecutor(reference_map={'f1': (False, False)}, eval_fn=eval_fn)
        runtime = UpgradeRuntime(executor, revisions=[
            {'clarification': 'Rule v2.', 'example': 'Ex v2.', 'hypothesis': 'h2', 'rationale': 'r2'},
            {'clarification': 'Rule v3.', 'example': 'Ex v3.', 'hypothesis': 'h3', 'rationale': 'r3'},
        ])
        traces = [
            make_trace('f1', family='grow', success=False, score=0.0),
            make_trace('s1', family='grow', success=True, score=1.0),
        ]
        result = evolve_skill(self.skill, traces, runtime, self.root)
        self.assertEqual(result['replay_retained'], 1)
        self.assertEqual(result['retained_by_score_gain'], 1)
        self.assertEqual(result['retained_by_repair'], 0)

    def test_composed_skill_verification_prunes_interfering_patch(self):
        # Patch p1 repairs f1 and keeps s1 passing; patch p2 is partial-only and BREAKS f1 and s1 when combined!
        p1 = Patch(patch_id='p1', anchor_id='c_01', clarification='GOOD_PATCH', example='ex1',
                   source_task_ids=('f1',), version=1)
        p2 = Patch(patch_id='p2', anchor_id='c_02', clarification='INTERFERING_PATCH', example='ex2',
                   source_task_ids=('f2',), version=1)
        v1 = VerifiedPatch(
            patch=p1,
            replays=(ReplayResult(patch_id='p1', task_id='f1', success=True, score=1.0,
                                  trace_id='t_f1', source_path='', delivered_skill_sha256=''),),
            regression_replays=(ReplayResult(patch_id='p1', task_id='s1', success=True, score=1.0,
                                             trace_id='t_s1', source_path='', delivered_skill_sha256=''),),
            retained_reason='repaired')
        v2 = VerifiedPatch(
            patch=p2,
            replays=(ReplayResult(patch_id='p2', task_id='f2', success=False, score=0.7,
                                  trace_id='t_f2', source_path='', delivered_skill_sha256=''),),
            retained_reason='score_gain')

        def eval_fn(tid, skill, rk):
            if 'INTERFERING_PATCH' in skill:
                return (False, 0.2)
            return (True, 1.0)

        runtime = UpgradeRuntime(DynamicExecutor(eval_fn=eval_fn))
        bundle = consolidate_and_verify(self.skill, [v1, v2], runtime, self.root, verify_composed=True)
        self.assertEqual([p.patch_id for p in bundle.patches], ['p1'])
        actions = [entry['action'] for entry in bundle.consolidation_log]
        self.assertIn('composed_verify', actions)
        self.assertIn('composed_prune', actions)

    def test_toml_profiles_load_cleanly(self):
        for path in [Path('configs/scienceworld/skillpatchv4.toml'),
                     Path('configs/appworld/skillpatchv4.toml')]:
            cfg = load_settings(path)
            self.assertTrue(cfg.localization.group_by_family)
            self.assertEqual(cfg.patch_budget.max_clarification_chars, 500)
            self.assertEqual(cfg.patch_budget.max_example_chars, 300)
            self.assertEqual(cfg.replay.max_iterations, 3)
            self.assertEqual(cfg.replay.regression_samples_per_family, 2)
            self.assertFalse(cfg.replay.verify_composed_skill)
            self.assertFalse(cfg.replay.enable_consolidation)



    def test_skip_consolidation_when_disabled(self):
        from method.skillpatchv4.config import settings
        aw = settings(Path("configs/appworld/skillpatchv4.toml"))
        sw = settings(Path("configs/scienceworld/skillpatchv4.toml"))
        self.assertFalse(aw.replay.enable_consolidation)
        self.assertFalse(sw.replay.enable_consolidation)
        self.assertFalse(aw.replay.verify_composed_skill)
        self.assertFalse(sw.replay.verify_composed_skill)


    def test_evidence_materials_progressive_compaction_caps_huge_bundles(self):
        import json
        from method.skillpatchv4.localization import evidence_materials
        from method.skillpatchv4.schemas import (
            AnchorEvidence, EvidencePair, RolloutTrace, TraceFeedback, TrajectoryStep, Window
        )
        big_obs = "X" * 20000
        steps = tuple(
            TrajectoryStep(
                step_idx=i,
                thought="T" * 1000,
                action=f"act_{i}",
                observation=big_obs,
                observation_before=big_obs,
            )
            for i in range(1, 25)
        )
        fb = TraceFeedback(summary={"failed": 1})
        tr = RolloutTrace(
            trace_id="tr_big", task_id="t_1", task_family="fam", split="train",
            skill_id="s", delivered_skill_sha256="sha256:0",
            task_query="do thing", initial_observation="init", steps=steps,
            success=False, score=0.0, termination_reason="step_limit", feedback=fb,
            source_path="/tmp/x", source_sha256="sha256:1",
        )
        win = Window(trace_id="tr_big", task_id="t_1", selected_range=(1, 24),
                     steps=steps, success=False, score=0.0, termination_reason="step_limit", feedback=fb, task_query="do thing")
        pair = EvidencePair(
            failed=win, successful=None, reference_type="none",
            additional_windows=(win,), original=tr, reruns=(tr, tr), references=(tr,),
        )
        bundle = AnchorEvidence(anchor_id="c_01", anchor_text="core", pairs=(pair, pair, pair))
        out = evidence_materials(bundle, 1200, max_total_chars=180000)
        encoded = json.dumps(out, ensure_ascii=False)
        self.assertLessEqual(len(encoded), 180000)
        # Duplicate additional_window identical to failed should be deduped
        self.assertEqual(len(out["pairs"][0]["additional_windows"]), 0)
        # Redundant observation_before dropped under compaction
        self.assertNotIn("observation_before", out["pairs"][0]["failed"]["steps"][0])

if __name__ == '__main__':
    unittest.main()
