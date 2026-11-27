import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from scripts.skilllearnbench_retry_runtime import install

try:
    from benchflow.evaluation import Evaluation, RetryConfig
except ImportError:
    Evaluation = None


@unittest.skipIf(Evaluation is None, 'Requires the experiment BenchFlow environment')
class NativeRetryTests(unittest.TestCase):
    def exercise(self, failures, *, category='infra_failure', success=False):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backend = root / 'backend'
            backend.mkdir()
            task = root / 'court-form-filling-1'
            task.mkdir()

            class Runner(Evaluation):
                pass

            runner = Runner.__new__(Runner)
            runner._config = SimpleNamespace(retry=RetryConfig(
                max_retries=5, min_wait_sec=0, max_wait_sec=0))
            runner._sdk = object()
            runner._jobs_dir = root / 'jobs'
            runner._job_name = 'job'
            runner._prune_docker = lambda: None
            calls = []

            async def single(task_dir, config):
                attempt = len(calls) + 1
                name = task.name + '__' + f'{attempt:08x}'
                folder = runner._jobs_dir / runner._job_name / name
                folder.mkdir(parents=True)
                raw = {'task_name': task.name, 'attempt': attempt}
                (folder / 'result.json').write_text(json.dumps(raw))
                (folder / 'installation.log').write_text('original installation output')
                calls.append(name)
                failed = attempt <= failures
                return SimpleNamespace(rollout_name=name,
                    error='RuntimeError: Command timed out after 900 seconds' if failed else None,
                    error_category=category if failed else None, verifier_error=None,
                    rewards={'reward': 1 if success else 0})

            runner._run_single_task_legacy = single
            install(Runner, backend / 'config.json')
            result = asyncio.run(runner._run_task(task))
            remaining = list((root / 'jobs').rglob('result.json'))
            history = list((backend / 'retry-history').rglob('result.json'))
            receipt = json.loads((backend / 'retry-attempts.json').read_text())
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0].parent.name, result.rollout_name)
            self.assertEqual(len(history), len(calls) - 1)
            self.assertEqual(len(receipt['attempts']), len(calls))
            for file in history:
                self.assertEqual((file.parent / 'installation.log').read_text(),
                                 'original installation output')
            return len(calls)

    def test_installation_timeout_has_five_retries(self):
        self.assertEqual(self.exercise(99), 6)

    def test_recovered_attempt_stops_early(self):
        self.assertEqual(self.exercise(2, success=True), 3)

    def test_scored_zero_does_not_retry(self):
        self.assertEqual(self.exercise(0), 1)

    def test_native_agent_timeout_does_not_retry(self):
        self.assertEqual(self.exercise(99, category='timeout'), 1)


if __name__ == '__main__':
    unittest.main()
