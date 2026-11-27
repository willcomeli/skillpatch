import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from harness.agent_client import AgentConfig
from excutor.executor_adapter.models import RunRequest
from method.skillpatch.multi_rollout import analyze_and_generate
from scripts.skilllearnbench.multi_rollout import collect


class MultiRolloutTests(unittest.TestCase):
    def test_same_skill_all_outcomes_and_independent_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root/'original'
            skill.mkdir()
            (skill/'SKILL.md').write_text('fixed original')
            calls = []
            class Executor:
                def run(self, request, archive, environment):
                    calls.append((request.skills_dir, archive))
                    self_test.assertEqual((request.skills_dir/'SKILL.md').read_text(), 'fixed original')
                    return {'status': ['completed', 'failed', 'completed'][len(calls)-1],
                            'score': [1, None, 0][len(calls)-1]}
            self_test = self
            request = RunRequest('skilllearnbench', root/'task', 'openhands', 'model', (), skills_dir=skill)
            manifest = collect(request, 3, root/'out',
                               {'EXECUTION_API_KEY': 'test', 'EXECUTION_BASE_URL': 'https://example.com'},
                               executor=Executor())
            rows = json.loads(manifest.read_text())['rounds']
            self.assertEqual(len(rows), 3)
            self.assertEqual([r['result']['score'] for r in rows], [1, None, 0])
            self.assertEqual(len({archive for _, archive in calls}), 3)
            self.assertEqual(len({pack for pack, _ in calls}), 1)
            self.assertNotEqual(calls[0][0], skill)

    def test_unrestricted_reports_forwarded_verbatim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            material = root/'rollouts.json'
            material.write_text('{"rounds": []}')
            calls = []
            class Client:
                def run(self, config, prompt, materials, output, environment, **kwargs):
                    calls.append((config, materials))
                    output.mkdir(parents=True)
                    report = output/'report.json'
                    if len(calls) == 1:
                        report.write_text('{ "arbitrary_experience": "success" }\n')
                    else:
                        self_test.assertEqual(materials[-1].read_text(), '{ "arbitrary_experience": "success" }\n')
                        report.write_text('{"anything": [1, 2, 3]}')
                    return SimpleNamespace(status='completed', report_path=report)
            self_test = self
            result = analyze_and_generate([material], AgentConfig('m', 'https://example.com'),
                                          root/'method', {}, client=Client())
            self.assertEqual(result['status'], 'completed')
            self.assertTrue(all(config.timeout_sec is None for config, _ in calls))
            self.assertEqual((root/'method/patches.json').read_text(), '{"anything": [1, 2, 3]}')

    def test_failed_agent_does_not_claim_patches_generated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            class Client:
                def run(self, *args, **kwargs):
                    return SimpleNamespace(status='failed', errors=['transport error'])
            result = analyze_and_generate([], AgentConfig('m', 'https://example.com'),
                                          root, {}, client=Client())
            self.assertEqual(result['status'], 'failed')
            self.assertFalse((root/'patches.json').exists())

    def test_boundary_cases_are_forwarded_to_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []
            class Client:
                def run(self, config, prompt, materials, output, environment, **kwargs):
                    calls.append((output.name, list(materials)))
                    output.mkdir()
                    report = output/'report.json'
                    report.write_text('{"raw": "unvalidated"}')
                    return SimpleNamespace(status='completed', report_path=report)
            result = analyze_and_generate([], AgentConfig('m', 'https://example.com'),
                root, {}, client=Client(), boundary_aware=True)
            self.assertEqual([name for name, _ in calls],
                             ['analysis', 'generation', 'boundary_cases', 'revision'])
            self.assertIn(root/'boundary_cases.json', calls[-1][1])
            self.assertEqual(result['patches'], str(root/'revised_patches.json'))

    def test_resume_reuses_completed_analysis_and_keeps_failed_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = root/'analysis'
            saved.mkdir()
            report = saved/'report.json'
            report.write_text('{"analysis": "saved"}')
            (saved/'result.json').write_text(json.dumps({'status':'completed','report_path':str(report)}))
            (root/'generation').mkdir()
            (root/'generation/error.txt').write_text('429')
            calls = []
            class Client:
                def run(self, config, prompt, materials, output, environment, **kwargs):
                    calls.append(output.name)
                    output.mkdir()
                    report = output/'report.json'
                    report.write_text('{"patches": []}')
                    return SimpleNamespace(status='completed', report_path=report)
            analyze_and_generate([], AgentConfig('m','https://example.com'), root, {},
                                 client=Client(), resume=True)
            self.assertEqual(calls, ['generation'])
            self.assertEqual((root/'analysis.json').read_text(), '{"analysis": "saved"}')
            self.assertEqual((root/'attempts/generation-000001/error.txt').read_text(), '429')


if __name__ == '__main__':
    unittest.main()
