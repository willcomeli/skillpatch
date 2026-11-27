"""Offline checks: preserve request identity and native EvoSkill selection."""

import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from scripts.skillsbench.method_http_relay import method_relay


class MethodRelayTests(unittest.TestCase):
    def test_terminal_provider_errors_are_preserved_without_network_retry(self):
        for event in ('response.incomplete', 'response.failed', 'error'):
            calls = []

            def upstream(request):
                calls.append(request.content)
                payload = ('event: ' + event + '\ndata: ' + json.dumps({'type': event}) + '\n\n').encode()
                return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=payload)

            with self.subTest(event=event), tempfile.TemporaryDirectory() as temporary:
                with method_relay('https://test.invalid', Path(temporary) / 'relay.jsonl',
                                  transport=httpx.MockTransport(upstream)) as relay:
                    response = httpx.post(relay + '/responses', json={'stream': True}, trust_env=False)
                self.assertIn(event, response.text)
                self.assertEqual(len(calls), 1)

    def test_retry_preserves_request_and_withholds_incomplete_model_output(self):
        requests = []

        def upstream(request):
            requests.append((request.url.path, request.content, request.headers['authorization']))
            if len(requests) == 1:
                raise httpx.ReadError('connection reset', request=request)
            if len(requests) == 2:
                return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                      content=b'event: response.output_text.delta\ndata: PARTIAL\n\n')
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                  content=b'event: response.completed\ndata: {"type":"response.completed"}\n\n')

        with tempfile.TemporaryDirectory() as temporary:
            journal = Path(temporary) / 'relay.jsonl'
            with patch('scripts.skillsbench.method_http_relay.retry_delay', return_value=0), \
                    method_relay('https://test.invalid/v1', journal,
                                 transport=httpx.MockTransport(upstream)) as relay:
                response = httpx.post(relay + '/responses', json={'stream': True, 'input': 'unchanged'},
                                      headers={'Authorization': 'Bearer fake-secret'}, trust_env=False)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('PARTIAL', response.text)
            self.assertEqual(len(requests), 3)
            self.assertEqual(requests, [requests[0]] * 3)
            self.assertEqual(requests[0][0], '/v1/responses')
            self.assertNotIn('fake-secret', journal.read_text())

    def test_permanent_400_is_returned_without_rephrasing_or_retry(self):
        calls = []

        def upstream(request):
            calls.append(request.content)
            return httpx.Response(400, json={'error': 'content filter'})

        with tempfile.TemporaryDirectory() as temporary:
            with method_relay('https://test.invalid', Path(temporary) / 'relay.jsonl',
                              transport=httpx.MockTransport(upstream)) as relay:
                response = httpx.post(relay + '/responses', json={'stream': True}, trust_env=False)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(calls), 1)

    def test_certificate_failure_is_not_retried(self):
        calls = []

        def upstream(request):
            calls.append(request.content)
            raise httpx.ConnectError('certificate verify failed', request=request)

        with tempfile.TemporaryDirectory() as temporary:
            with method_relay('https://test.invalid', Path(temporary) / 'relay.jsonl',
                              transport=httpx.MockTransport(upstream)) as relay:
                response = httpx.post(relay + '/responses', json={'stream': False}, trust_env=False)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(len(calls), 1)


class EvoSkillNativeLoopTests(unittest.TestCase):
    def test_native_five_rounds_select_official_soft_score_in_private_git_workspace(self):
        from scripts.skillsbench import continuation as flow
        from method_input_adapters.evoskill.upstream import load_module
        from method_input_adapters.evoskill import adapter as adapter_module
        harness = load_module('harness')
        harness.set_sdk('codex')
        load_module('loop')
        executions = []

        class FakeAgent:
            def __init__(self, options, model, **kwargs):
                self.options, self.model = options, model

            async def run(self, query):
                options = self.options()
                workspace = Path(options['working_directory'])
                if self.model.__name__ == 'SkillProposerResponse':
                    result = self.model(action='edit', target_skill='example',
                                        proposed_skill='Remember the example rule', justification='Offline fixture')
                else:
                    with (workspace / '.claude/skills/example/SKILL.md').open('a') as file:
                        file.write('\nRemember the example rule.\n')
                    result = self.model(generated_skill='example', reasoning='Offline fixture')
                return SimpleNamespace(output=result, total_cost_usd=0.0, parse_error=None)

        def official(source, **kwargs):
            # Deterministic executor fixtures; never used by real experiment jobs.
            score = 0.25 if Path(source).name == 'baseline' else 0.9
            receipt = 'fixture-' + flow.uuid4().hex
            trace = SimpleNamespace(output=SimpleNamespace(final_answer=receipt), total_cost_usd=0.0,
                                    summarize=lambda **kwargs: 'Official archived fixture feedback',
                                    model_dump=lambda **kwargs: {'receipt': receipt})
            return trace, SimpleNamespace(score=score, success=score == 1, task_id='fixture-task')

        def execute(request, output, environment):
            Path(output).mkdir(parents=True)
            executions.append((request, Path(output)))
            return output

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reference = root / 'reference'
            (reference / 'example').mkdir(parents=True)
            (reference / 'example/SKILL.md').write_text('---\nname: example\ndescription: Example\n---\nRule.\n')
            (reference / 'reference.md').write_text('Original pack-level reference.\n')
            (reference / 'licenses').mkdir()
            (reference / 'licenses/NOTICE').write_text('Original license notice.\n')
            baseline = root / 'baseline'
            baseline.mkdir()
            (baseline / 'receipt.txt').write_text('Frozen fixture')
            output = root / 'method'
            output.mkdir()
            request = SimpleNamespace(task_dir=root / 'fixture-task', model='execution-model', skills_dir=reference)
            # dataclasses.replace is part of the bridge contract.
            request = flow.RunRequest(benchmark='skillsbench', task_dir=request.task_dir,
                agent='fixture', model='execution-model', skills_dir=reference, bench_command=('fixture',))
            optimizer = SimpleNamespace(model='method-model')
            with patch.object(harness, 'Agent', FakeAgent), \
                    patch.object(flow, 'configured_codex', return_value=nullcontext()), \
                    patch.object(flow.exp, 'execute', side_effect=execute), \
                    patch.object(flow.exp, 'comparison', return_value={'candidate_score': 0.9}), \
                    patch.object(adapter_module, 'archive_trace', side_effect=official):
                result = flow.optimize_evoskill(baseline, reference, request, output, {}, optimizer,
                                               final_score_policy='reuse_selected_official_score')
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(result['optimization']['iterations_completed'], 5)
            self.assertEqual(result['optimization']['best_score'], 0.9)
            self.assertNotEqual(result['selected_program'], 'base')
            self.assertTrue(result['skill_changed'])
            self.assertTrue((output / 'program-workspace/.git').is_dir())
            self.assertEqual((reference / 'example/SKILL.md').read_text(),
                             '---\nname: example\ndescription: Example\n---\nRule.\n')
            self.assertEqual((output / 'candidate_pack/reference.md').read_bytes(),
                             (reference / 'reference.md').read_bytes())
            self.assertEqual((output / 'candidate_pack/licenses/NOTICE').read_bytes(),
                             (reference / 'licenses/NOTICE').read_bytes())
            config = json.loads((output / 'method-config.json').read_text())
            self.assertEqual(config['loop']['max_iterations'], 5)
            self.assertEqual(config['execution_concurrency_per_task'], 1)
            self.assertEqual(config['score_mode'], 'soft')
            self.assertGreaterEqual(len(executions), 1)


class BoundaryPackTests(unittest.TestCase):
    def test_method_audit_filter_preserves_timeout_actions_and_raw_archive(self):
        from scripts.skillsbench import continuation as flow
        from method_input_adapters.skillpatch.adapter import skillsbench
        from method_input_adapters.evoskill import adapter
        from method_input_adapters.archive import Archive
        event = {'type': 'agent_timeout', 'reason': 'wall_clock_timeout',
                 'terminal_trajectory_complete': False, 'timeout_sec': 900,
                 'last_action': {'command': 'look', 'output': 'Observed state'}}
        raw = json.dumps(event)
        limitations = []
        with flow.diagnosis_material_filter():
            text = skillsbench._field_dump(skillsbench._sanitize(event, limitations, 'T0001'))
        self.assertNotIn('terminal_trajectory_complete', text)
        self.assertIn('wall_clock_timeout', text)
        self.assertIn('Observed state', text)
        self.assertEqual(json.dumps(event), raw)
        archive = Archive(Path('/fixture'), 'skillsbench', 'task', 'Act', False, 0.25,
            [{'role': 'assistant', 'content': raw, 'event': event}], 1, 'task', [])
        with patch.object(adapter, 'load_archive', return_value=archive):
            with flow.evoskill_material_filter():
                filtered = adapter.load_archive(Path('/fixture'))
        self.assertNotIn('terminal_trajectory_complete', json.dumps(filtered.conversation))
        self.assertEqual(filtered.score, 0.25)
        self.assertEqual(filtered.conversation[0]['event']['last_action'], event['last_action'])
        self.assertEqual(json.dumps(archive.conversation[0]['event']), raw)

    def test_scored_native_deadline_keeps_caveats_and_uses_official_reward(self):
        from scripts.skillsbench import continuation as flow
        context = SimpleNamespace(evolution_eligibility='invalid', eligibility_reason='execution_or_verifier_error',
                                  limitations=['The native Agent deadline was reached.'])
        with patch('method_input_adapters.skillpatch.build_diagnosis_context', return_value=context), \
                patch('method_input_adapters.archive.is_scored_agent_timeout', return_value=True), \
                patch('method_input_adapters.archive.load_archive', return_value=SimpleNamespace(score=0.25)), \
                patch.object(flow.exp, 'read', return_value={}):
            result = flow.diagnosis_context(Path('/fixture'))
        self.assertEqual(result.evolution_eligibility, 'eligible')
        self.assertFalse(result.task_succeeded)
        self.assertEqual(result.limitations, ['The native Agent deadline was reached.'])

    def test_sidecars_stay_with_their_own_skill_and_keep_original_resources(self):
        from scripts.skillsbench import continuation as flow
        from method.skillpatch.patch_generation.models import NoteExamplePatch
        from method.skillpatch.patch_diagnosis.models import SkillTarget
        from method.skillpatch.patch_consolidation.source import bind_target
        from excutor.excutor_runners.patch_sidecars import load_sidecars
        patches, sources, native_calls = {}, {}, []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reference = root / 'reference'
            for owner in ('first', 'second'):
                (reference / owner).mkdir(parents=True)
                (reference / owner / 'SKILL.md').write_text('Observe after acting.\n')
                (reference / owner / 'tool.py').write_bytes(b'print("original resource")\n')
            before = flow.exp.tree_hashes(reference)
            for number, owner in enumerate(('first', 'first', 'second'), 1):
                key = 'I' + str(number)
                main = owner + '/SKILL.md'
                target = SkillTarget('substep', main, 'S' + str(number), 'Observe after acting.', main,
                                     flow.exp.sha256_file(reference / main), str(reference / main))
                item = SimpleNamespace(context_id=target.skill_ref, kind='skill', relative_path=main,
                                       skill_id=main, text='Observe after acting.\n')
                source = SimpleNamespace(context=SimpleNamespace(items=[item]),
                                         conflict=SimpleNamespace(target=target))
                candidate = NoteExamplePatch('P' + str(number), 'run', 'digest', key, 'misuse', 0, target,
                                             note='Note ' + key, example='Example ' + key)
                patches[key] = candidate
                sources[key] = source
            archive = SimpleNamespace(issue_ids=list(patches), select=lambda key: sources[key])

            def generation(archive, key, config, folder, environment, **kwargs):
                self.assertEqual(kwargs['induction'], 'boundary-aware')
                return dict(status='generated', patch_path=str(root / key))

            def consolidation(existing, incoming, owner, config, folder, environment):
                self.assertEqual(owner, 'first')
                binding = bind_target(patches['I2'], sources['I2'], owner)
                flow.exp.write_json(folder / 'proposal/proposal.json', dict(
                    target_binding=binding, patch_format='note_example_v1', proposal=dict(
                        action='merge', reason='Equivalent fixture anchors', note='Merged note', example='Merged example')))
                return dict(status='proposed')

            def execute(request, folder, environment):
                native_calls.append(request)
                return folder

            output = root / 'output'
            output.mkdir()
            request = flow.RunRequest(benchmark='skillsbench', task_dir=root / 'task',
                agent='fixture', model='execution-model', skills_dir=reference, bench_command=('fixture',))
            optimizer = SimpleNamespace(base_url='https://test.invalid', model='method-model', api_key_env='FIXTURE_KEY')
            with patch('scripts.skillsbench.method_http_relay.method_relay', return_value=nullcontext('http://local')), \
                    patch('method.skillpatch.patch_diagnosis.discovery.run_discovery', return_value={'status': 'completed'}), \
                    patch('method.skillpatch.patch_generation.source.load_diagnosis', return_value=archive), \
                    patch('method.skillpatch.patch_generation.pipeline.run_stage2', side_effect=generation), \
                    patch('method.skillpatch.patch_generation.source.load_patch',
                          side_effect=lambda path: (patches[path.name], sources[path.name], None)), \
                    patch('method.skillpatch.patch_consolidation.pipeline.run_consolidation', side_effect=consolidation), \
                    patch.object(flow.exp, 'execute', side_effect=execute), \
                    patch.object(flow.exp, 'comparison', return_value={'candidate_score': 0.5}):
                result = flow.optimize_boundary(root / 'baseline', reference, request, output, {}, optimizer)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(len(native_calls), 1)
            first = load_sidecars(output / 'candidate_pack/first')
            second = load_sidecars(output / 'candidate_pack/second')
            self.assertEqual(first['schema_version'], 2)
            self.assertEqual(first['entries'][0]['note'], 'Merged note')
            self.assertEqual(second['entries'][0]['note'], 'Note I3')
            for name, digest in before.items():
                self.assertEqual(flow.exp.tree_hashes(output / 'candidate_pack')[name], digest)
            self.assertEqual(flow.exp.tree_hashes(reference), before)


if __name__ == '__main__':
    unittest.main()
