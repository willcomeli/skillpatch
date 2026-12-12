"""v4 method semantics: real replay gates, single calibration, and recoverable artifacts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from method.skillpatchv4.config import Settings
from method.skillpatchv4.schemas import (RolloutTrace, TrajectoryStep, Patch, ProbeInput,
    CaseObservation, VerifiedPatch, ReplayResult, FinalBundle, digest)
from method.skillpatchv4.skill import parse_skill, render_skill, strip_patches
from method.skillpatchv4.localization import localize_failures, source_window
from method.skillpatchv4.verification import replay_candidates
from method.skillpatchv4.consolidation import consolidate_and_verify
from method.skillpatchv4.pipeline import evolve_skill
from method.skillpatchv4.execution import UnscoredExecutionError


def trace(task='f', success=False, trace_id=None):
    return RolloutTrace(trace_id=trace_id or 't_' + task, task_id=task, skill_id='skill',
        task_query='Mix the materials and verify the product', success=success, score=1 if success else .2,
        steps=(TrajectoryStep(step_idx=1, action='look around', observation='two separate paints'),),
        max_steps=10, termination_reason='success' if success else 'unknown')


def patch(pid='p1', sources=('f',), text='Mix before focusing.'):
    return Patch(patch_id=pid, anchor_id='c_01', clarification=text, example='Separate paints need mixing.',
                 source_task_ids=sources, version=1)


class FakeExecutor:
    def __init__(self, reference=(True,), replay=None, error=False):
        self.reference, self.replay, self.error = reference, replay or {}, error
        self.calls, self.cache = [], {}
        self.config = SimpleNamespace(runner_options={'action_history_length': 8})

    def run_task(self, task_id, rendered_skill, *, run_key):
        key = (run_key, rendered_skill)
        if key in self.cache:
            return self.cache[key]
        self.calls.append(key)
        if self.error:
            raise UnscoredExecutionError('temporary transport error')
        if run_key.startswith('reference/'):
            success = self.reference[int(run_key.rsplit('/', 1)[1]) - 1]
        else:
            success = self.replay.get(task_id, True)
        result = trace(task_id, success, 't_' + digest(run_key)[7:23]).model_copy(update={
            'delivered_skill_sha256': digest(rendered_skill)})
        self.cache[key] = result
        return result


class FakeRuntime:
    def __init__(self, executor=None):
        self.settings = Settings(benchmark='scienceworld', test_manifest='test.json',
            models={'execution_config':'x','execution_env_file':'x','method_config':'x','method_env_file':'x'},
            execution={'train_port':38000,'test_port':38200}, cases={'inv_count':1,'con_count':1})
        self.execution = executor or FakeExecutor()
        self.probes = self
        self.calls = []
        self.probe_calls = []
        self.anchor = 'c_01'
        self.merge_groups = []

    def ask(self, role, materials, model):
        self.calls.append((role, materials))
        if role == 'select_references':
            value = {'trace_ids': [materials['successful_candidates'][0]['trace_id']]}
        elif role == 'localize':
            refs = materials['references']
            value = {'anchor_id':self.anchor, 'fail_window':[1,1],
                'success_trace_id': refs[0]['trace_id'] if refs else None,
                'success_window':[1,1] if refs else None}
        elif role == 'induce_patch':
            tasks = list(dict.fromkeys(p['failed']['task_id'] for p in materials['evidence']['pairs']))
            value = {'patches':[{'clarification':'Mix before focus.', 'example':'Paints need mixing.', 'source_task_ids':tasks}]}
        elif role == 'propose_cases':
            value = {'cases':[{'type':kind, 'input':{'task':'Make paint','observation':'Paint ingredients are separate'},
                               'expected_behavior':'PRIVATE EXPECTATION', 'changed_condition':'PRIVATE CONDITION'} for kind in ['INV','CON']]}
        elif role == 'calibrate_patch':
            value = {'clarification':'Mix only when no product is observed.', 'example':'Ready paint needs no extra ingredients.',
                     'rationale':'Keep observed product boundary.', 'invalid_case_ids':[]}
        elif role == 'consolidate':
            value = {'merges':self.merge_groups}
        else:
            raise AssertionError(role)
        return model.model_validate(value)

    def probe_cases(self, cases, rendered):
        self.probe_calls.append(rendered)
        return tuple(CaseObservation(case_id=c.case_id, thought='', action='mix cup') for c in cases)


class V4MethodTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.skill = parse_skill('# Core\n\n1. Observe the materials.\n2. Finish when complete.\n', 'skill')

    def test_renderer_preserves_unicode_crlf_nested_and_no_final_newline(self):
        for text in ['# 原始\r\n\r\n- Mix.\r\n  - Inspect.\r\n', '# Core\n\nDo the task.', '---\nname: demo\n---\n# Core\n\n1. Use:\n\n   ```python\n   x = 1\n   ```\n']:
            skill = parse_skill(text, 'skill')
            p = patch().model_copy(update={'example':'First line\nSecond line'})
            self.assertEqual(strip_patches(render_skill(skill,[p])),text)
            self.assertEqual(render_skill(skill,[]),text)

    def test_invalid_anchor_and_injected_renderer_marker_rejected(self):
        with self.assertRaises(ValueError): render_skill(self.skill,[patch().model_copy(update={'anchor_id':'c_99'})])
        with self.assertRaises(ValueError): patch(text='<!-- skillpatchv4:start:x -->')

    def test_reference_stops_after_first_success(self):
        runtime=FakeRuntime(FakeExecutor(reference=(True,)))
        bundles=localize_failures(self.skill,[trace(),trace('s',True)],runtime,self.root)
        self.assertEqual(len(runtime.execution.calls),1)
        self.assertEqual(bundles[0].pairs[0].reference_type,'same_task')
        self.assertNotIn('select_references',[r for r,_ in runtime.calls])

    def test_second_reference_success_does_not_retrieve(self):
        runtime=FakeRuntime(FakeExecutor(reference=(False,True)))
        localize_failures(self.skill,[trace()],runtime,self.root)
        self.assertEqual(len(runtime.execution.calls),2)
        self.assertNotEqual(runtime.execution.calls[0][0],runtime.execution.calls[1][0])
        self.assertNotIn('select_references',[r for r,_ in runtime.calls])

    def test_both_references_failed_uses_llm_retrieval(self):
        runtime=FakeRuntime(FakeExecutor(reference=(False,False)))
        bundles=localize_failures(self.skill,[trace(),trace('s',True)],runtime,self.root)
        self.assertEqual(len(runtime.execution.calls),2)
        self.assertEqual(bundles[0].pairs[0].reference_type,'cross_task')
        self.assertEqual(bundles[0].pairs[0].successful.task_id,'s')

    def test_no_success_pool_keeps_supported_singleton(self):
        runtime=FakeRuntime(FakeExecutor(reference=(False,False)))
        bundles=localize_failures(self.skill,[trace()],runtime,self.root)
        self.assertEqual(len(bundles),1)
        self.assertIsNone(bundles[0].pairs[0].successful)

    def test_multiple_rollouts_same_task_keep_both_evidence_windows(self):
        runtime=FakeRuntime()
        bundles=localize_failures(self.skill,[trace(trace_id='t_a'),trace(trace_id='t_b')],runtime,self.root)
        self.assertEqual(len(bundles[0].pairs),2)
        self.assertEqual(len(runtime.execution.calls),1)

    def test_invalid_source_window_not_fabricated(self):
        with self.assertRaises(ValueError): source_window(trace(),(1,9))

    def test_null_anchor_not_forced(self):
        runtime=FakeRuntime();runtime.anchor=None
        self.assertEqual(localize_failures(self.skill,[trace()],runtime,self.root),[])

    def test_unscored_reference_does_not_become_failed_reference(self):
        runtime=FakeRuntime(FakeExecutor(error=True))
        with self.assertRaises(UnscoredExecutionError): localize_failures(self.skill,[trace()],runtime,self.root)
        self.assertEqual(runtime.calls,[])

    def test_pipeline_corrects_exactly_once_and_replays_corrected_skill(self):
        runtime=FakeRuntime()
        result=evolve_skill(self.skill,[trace()],runtime,self.root)
        self.assertEqual([r for r,_ in runtime.calls].count('calibrate_patch'),1)
        self.assertEqual(len(runtime.probe_calls),1)
        self.assertIn('Mix before focus.',runtime.probe_calls[0])
        replay=[text for key,text in runtime.execution.calls if key.startswith('replay/')]
        self.assertIn('Mix only when no product',replay[0])
        self.assertEqual(result['final_patches'],1)
        final=(self.root/'final/skill/SKILL.md').read_text()
        self.assertEqual(strip_patches(final),self.skill.raw_text)
        calls=len(runtime.execution.calls);semantic=len(runtime.calls)
        evolve_skill(self.skill,[trace()],runtime,self.root)
        self.assertEqual(len(runtime.execution.calls),calls)
        self.assertEqual(len(runtime.calls),semantic)

    def test_replay_preserves_partial_coverage_and_rejects_no_repair(self):
        executor=FakeExecutor(replay={'a':True,'b':False,'c':False})
        result=replay_candidates(self.skill,[patch(sources=('a','b')),patch('p2',('c',))],executor,self.root)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0].repaired_task_ids,('a',))
        self.assertEqual(len(result[0].replays),2)
        self.assertTrue((self.root/'p2.json').exists())

    def verified(self,pid,task,text):
        p=patch(pid,(task,),text)
        return VerifiedPatch(patch=p,replays=(ReplayResult(patch_id=pid,task_id=task,success=True,score=1,
            trace_id='t_'+task,source_path='',delivered_skill_sha256=''),))

    def test_exact_dedup_preserves_all_sources_without_reexecution(self):
        runtime=FakeRuntime()
        result=consolidate_and_verify(self.skill,[self.verified('p1','a','same'),self.verified('p2','b','same')],runtime,self.root)
        self.assertEqual(len(result.patches),1)
        self.assertEqual(set(result.repaired_tasks['p1']),{'a','b'})
        self.assertEqual(runtime.calls,[])
        self.assertEqual(runtime.execution.calls,[])

    def test_failed_semantic_merge_rolls_back_prior_patches(self):
        runtime=FakeRuntime(FakeExecutor(replay={'a':True,'b':False}))
        runtime.merge_groups=[{'patch_ids':['p1','p2'],'anchor_id':'c_01','clarification':'merged',
                              'example':'example','rationale':'overlap'}]
        result=consolidate_and_verify(self.skill,[self.verified('p1','a','one'),self.verified('p2','b','two')],runtime,self.root)
        self.assertEqual({p.patch_id for p in result.patches},{'p1','p2'})
        self.assertFalse(result.consolidation_log[0]['accepted'])
        self.assertEqual(len(runtime.execution.calls),2)

    def test_successful_merge_keeps_parent_provenance(self):
        runtime=FakeRuntime()
        runtime.merge_groups=[{'patch_ids':['p1','p2'],'anchor_id':'c_01','clarification':'merged',
                              'example':'example','rationale':'overlap'}]
        result=consolidate_and_verify(self.skill,[self.verified('p1','a','one'),self.verified('p2','b','two')],runtime,self.root)
        self.assertEqual(len(result.patches),1)
        self.assertEqual(result.patches[0].parent_patch_ids,('p1','p2'))
        self.assertEqual(set(result.patches[0].source_task_ids),{'a','b'})


if __name__=='__main__':
    unittest.main()
