"""Validate native grading/cache boundaries and structured harness retries with mocks."""
from dataclasses import asdict
from pathlib import Path
import json
import io
import tempfile
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from harness.agent_client import AgentConfig
from method.skillpatch.config import DiscoveryConfig
from method.skillpatchv3.clients import HarnessStructuredLLM, StreamingStructuredLLM, MethodTransportError
from method.skillpatchv3.native import NativeTaskExecutor, UnscoredExecutionError
from method.skillpatchv3.experiment import resolve_executable
from method.skillpatchv3.schemas import PatchText
from set_up.native_config import NativeRunConfig

RAW = "# Skill\n1. Verify.\n"
REF = {"task_id": "example_1", "split": "train", "task_family": "example", "variant": 1}
TEXT = {"trigger_scope": "After a mutation.", "clarification": "Inspect the requested state.",
        "exclusion_note": "Skip unrelated operations."}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, default=str))


class V3AdapterTests(unittest.TestCase):
    def test_embedding_python_keeps_the_virtual_environment_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config.toml";config.write_text("")
            invoked = root / ".venv/bin/python"
            invoked.parent.mkdir(parents=True)
            invoked.symlink_to(sys.executable)
            selected = resolve_executable(config, ".venv/bin/python")
            self.assertEqual(selected, invoked)
            self.assertNotEqual(selected, invoked.resolve())

    def config(self, root):
        return NativeRunConfig("appworld", root / "tasks.json", root / "SKILL.md", "deepseek-flash",
            "EXECUTION_API_KEY", "EXECUTION_BASE_URL", None, 0.0, 0, 300,
            {"max_steps": 100, "server_port_start": 37000}, root, 2)

    def fake_execution(self, cfg, output, environment, **kwargs):
        self.assertEqual(cfg.max_tokens, 0)
        output.mkdir(parents=True)
        skill = cfg.skill_path.read_text()
        write(output / "config.json", asdict(cfg))
        write(output / "input/tasks.json", [REF])
        (output / "input/SKILL.md").write_text(skill)
        archive = output / "tasks/task_000001.json"
        write(archive, {"dataset": "appworld", **REF, "instruction": "Check state",
            "success": False, "score": 0.0, "steps": 1,
            "evaluation_summary": {"num_tests": 1, "passed_tests": 0, "failed_tests": 1},
            "retrieved_memory_text": skill,
            "trajectory": [{"observation": "initial state", "thought": "inspect", "action": "apis.example.inspect()",
                            "next_observation": "state was not corrected"}]})
        state = {"status": "completed", "errors": [], "task_results": [str(archive)]}
        write(output / "result.json", state)
        return state

    def test_appworld_uncapped_request_omits_both_token_limit_fields(self):
        from excutor.runner_common.launcher import ChatClient
        with tempfile.TemporaryDirectory() as folder:
            client = ChatClient(self.config(Path(folder)), {"EXECUTION_API_KEY": "fixture-key",
                                 "EXECUTION_BASE_URL": "https://fixture.invalid/v1"})
            response = {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}
            with patch("excutor.runner_common.launcher.urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as request:
                self.assertEqual(client.chat([{"role": "user", "content": "Reply OK"}]), "OK")
            body = json.loads(request.call_args.args[0].data)
            self.assertNotIn("max_tokens", body)
            self.assertNotIn("max_completion_tokens", body)

    def test_official_failure_is_cached_and_never_rerun(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executor = NativeTaskExecutor(self.config(root), [REF], {}, root / "runs", "skill", retries=0)
            with patch("excutor.runner_common.launcher.run_native", side_effect=self.fake_execution) as native:
                first = executor.run_task(REF["task_id"], RAW, run_key="test/one")
                second = executor.run_task(REF["task_id"], RAW, run_key="test/one")
            self.assertFalse(first.success)
            self.assertEqual(first.score, 0)
            self.assertEqual(first, second)
            self.assertEqual(native.call_count, 1)
            self.assertEqual(first.initial_observation, "initial state")

    def test_tampered_score_provenance_is_rejected_before_new_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executor = NativeTaskExecutor(self.config(root), [REF], {}, root / "runs", "skill", retries=0)
            with patch("excutor.runner_common.launcher.run_native", side_effect=self.fake_execution) as native:
                trace = executor.run_task(REF["task_id"], RAW, run_key="test/one")
                config = Path(trace.source_path).parent.parent / "config.json"
                value = json.loads(config.read_text());value["max_tokens"] = 4096;write(config, value)
                with self.assertRaises(ValueError):
                    executor.run_task(REF["task_id"], RAW, run_key="test/one")
            self.assertEqual(native.call_count, 1)

    def test_model_or_budget_changes_cannot_reuse_executor_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            NativeTaskExecutor(self.config(root), [REF], {}, root / "runs", "skill")
            changed = self.config(root);changed.max_tokens = 4096
            with self.assertRaises(ValueError):
                NativeTaskExecutor(changed, [REF], {}, root / "runs", "skill")

    def test_infrastructure_failure_is_not_scored_as_task_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executor = NativeTaskExecutor(self.config(root), [REF], {}, root / "runs", "skill", retries=0)

            def failed(cfg, output, environment, **kwargs):
                state = {"status": "backend_error", "errors": ["HTTP request failed: 429"], "task_results": []}
                write(output / "result.json", state)
                return state

            with patch("excutor.runner_common.launcher.run_native", side_effect=failed):
                with self.assertRaises(UnscoredExecutionError):
                    executor.run_task(REF["task_id"], RAW, run_key="test/one")
            self.assertEqual(list((root / "runs").rglob("verified.json")), [])

    def test_execution_split_is_enforced(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            executor = NativeTaskExecutor(self.config(root), [REF], {}, root / "runs", "skill")
            with self.assertRaises(ValueError):
                executor.run_task("held_out_task", RAW, run_key="train/local")

    def llm(self, root, retries=1):
        prompt = root / "structured.md";prompt.write_text("Return schema-valid JSON.")
        config = DiscoveryConfig(AgentConfig(model="openai/gpt-5.6-sol", base_url="https://example.invalid",
                                             api_key_env="METHOD_API_KEY"), prompt)
        return HarnessStructuredLLM(config, {}, root / "llm", retries=retries, progress=None)

    def test_structured_response_cache_avoids_duplicate_model_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            llm = self.llm(Path(folder))
            with patch("method.skillpatch.session.run_session", return_value=TEXT) as session:
                first = llm.complete_structured("trusted system", "{}", PatchText)
                second = llm.complete_structured("trusted system", "{}", PatchText)
            self.assertEqual(first, second)
            self.assertEqual(session.call_count, 1)

    def test_schema_retry_supplies_feedback_without_changing_the_request(self):
        with tempfile.TemporaryDirectory() as folder:
            llm = self.llm(Path(folder))
            invalid = {**TEXT, "clarification": "word " * 61}
            with patch("method.skillpatch.session.run_session", side_effect=[invalid, TEXT]) as session:
                result = llm.complete_structured("trusted system", "{}", PatchText)
            self.assertEqual(result.clarification, TEXT["clarification"])
            self.assertEqual(session.call_count, 2)
            request = session.call_args_list[1].args[1]
            self.assertIn("60 words", request["validation_feedback"])
            self.assertEqual(request["user_prompt"], "{}")

    def test_malformed_json_is_retried_as_well_as_schema_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            llm = self.llm(Path(folder))
            malformed = json.JSONDecodeError("Expecting property name", "{broken", 1)
            with patch("method.skillpatch.session.run_session", side_effect=[malformed, TEXT]) as session:
                result = llm.complete_structured("trusted system", "{}", PatchText)
            self.assertEqual(result.clarification, TEXT["clarification"])
            self.assertEqual(session.call_count, 2)

    def test_streaming_method_uses_the_same_gpt_model_and_validates_json(self):
        with tempfile.TemporaryDirectory() as folder:
            original = self.llm(Path(folder))
            llm = StreamingStructuredLLM(original.config, {"METHOD_API_KEY": "fixture-key"},
                                         Path(folder) / "stream", progress=None)
            chunks = [SimpleNamespace(usage=None, choices=[SimpleNamespace(
                delta=SimpleNamespace(content=json.dumps(TEXT)), finish_reason="stop")])]
            with patch("openai.OpenAI") as factory:
                client = factory.return_value.__enter__.return_value
                client.chat.completions.create.return_value.__enter__.return_value = chunks
                first = llm.complete_structured("Return the annotation JSON.", "{}", PatchText)
                second = llm.complete_structured("Return the annotation JSON.", "{}", PatchText)
                args = client.chat.completions.create.call_args.kwargs
            self.assertEqual(first, second)
            self.assertEqual(args["model"], "gpt-5.6-sol")
            self.assertTrue(args["stream"])
            self.assertNotIn("max_tokens", args)
            self.assertNotIn("max_completion_tokens", args)
            self.assertEqual(factory.call_count, 1)

    def test_provider_error_never_becomes_a_structured_diagnosis(self):
        import httpx
        from openai import BadRequestError
        with tempfile.TemporaryDirectory() as folder:
            original = self.llm(Path(folder))
            llm = StreamingStructuredLLM(original.config, {"METHOD_API_KEY": "fixture-key"},
                                         Path(folder) / "stream", progress=None)
            error = BadRequestError("unsupported request", response=httpx.Response(400,
                request=httpx.Request("POST", "https://fixture.invalid")), body={"error": {"code": "unsupported"}})
            with patch("openai.OpenAI") as factory:
                client = factory.return_value.__enter__.return_value
                client.chat.completions.create.side_effect = error
                with self.assertRaises(MethodTransportError):
                    llm.complete_structured("Return JSON.", "{}", PatchText)
            self.assertEqual(list((Path(folder) / "stream").glob("*/validated.json")), [])


if __name__ == "__main__":
    unittest.main()
