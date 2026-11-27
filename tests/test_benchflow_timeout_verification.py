"""Opt-in Docker regression: an expired agent budget still reaches verification.

Run with the installed BenchFlow Python and SKILLPATCH_RUN_DOCKER_TESTS=1.
The agent is synthetic; no model requests or benchmark answers are used.
SKILLPATCH_DOCKER_TEST_IMAGE selects a locally available Python/procps image;
the default is the already built court-form-filling task image.
"""

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest


@unittest.skipUnless(os.environ.get("SKILLPATCH_RUN_DOCKER_TESTS") == "1", "requires Docker and BenchFlow")
class TimeoutVerificationTests(unittest.TestCase):
    def test_timeout_preserves_output_and_runs_verifier(self):
        from benchflow.rollout import Rollout, RolloutConfig
        from benchflow.usage_tracking import UsageTrackingConfig

        async def run(root):
            task = root / "timeout-fixture"
            (task / "environment").mkdir(parents=True)
            (task / "tests").mkdir()
            (task / "instruction.md").write_text("Synthetic timeout regression.\n")
            (task / "task.toml").write_text(
                'version = "1.0"\n[agent]\ntimeout_sec = 1\n'
                '[verifier]\ntimeout_sec = 60\n[environment]\nbuild_timeout_sec = 60\n')
            image = os.environ.get("SKILLPATCH_DOCKER_TEST_IMAGE", "bf__court-form-filling-1:latest")
            (task / "environment/Dockerfile").write_text(f"FROM {image}\n")
            (task / "tests/test.sh").write_text(
                '#!/bin/bash\nset -eu\n'
                'test "$(cat /root/timeout-answer.txt)" = ready\n'
                'cp /root/timeout-answer.txt /logs/verifier/preserved-answer.txt\n'
                'echo 1 > /logs/verifier/reward.txt\n')

            class ExpiredAgentRollout(Rollout):
                async def _run_steps(self, steps):
                    result = await self._env.exec(
                        "printf ready > /root/timeout-answer.txt", user="agent")
                    if result.return_code:
                        raise RuntimeError(result.stderr or result.stdout)
                    # Exercise the normal Rollout timeout handler, using a real
                    # expired deadline after a task artifact has been written.
                    async with asyncio.timeout(0.05):
                        await asyncio.sleep(10)

            rollout = ExpiredAgentRollout(RolloutConfig(
                task_path=task, jobs_dir=root / "jobs", agent="openhands",
                sandbox_user="agent", skip_agent_install=True,
                agent_env={"LLM_API_KEY": "synthetic-unused"},
                usage_tracking=UsageTrackingConfig("off")))
            await rollout.run()
            path = next((root / "jobs").glob("*/*/result.json"))
            result = json.loads(path.read_text())
            self.assertEqual(result["error_category"], "timeout")
            self.assertIsNone(result["verifier_error"])
            self.assertEqual(result["rewards"]["reward"], 1.0)
            self.assertEqual((path.parent / "verifier/preserved-answer.txt").read_text(), "ready")

        output = os.environ.get("SKILLPATCH_DOCKER_TEST_OUTPUT")
        if output:
            root = Path(output).resolve()
            root.mkdir(parents=True, exist_ok=False)
            asyncio.run(run(root))
        else:
            with tempfile.TemporaryDirectory(prefix="skillpatch-timeout-") as temporary:
                asyncio.run(run(Path(temporary)))
