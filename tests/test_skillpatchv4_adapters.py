"""v4 adapter boundaries, using real production Agents and mocked model/environment transport."""
from dataclasses import asdict
from pathlib import Path
import io
import json
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from harness.agent_client import AgentConfig
from method.skillpatch.config import DiscoveryConfig
from method.skillpatchv4.clients import StructuredLLM
from method.skillpatchv4.execution import NativeTaskExecutor, ProbeExecutor, UnscoredExecutionError
from method.skillpatchv4.schemas import PatchText, ContrastiveCase, ProbeInput
from set_up.native_config import NativeRunConfig

RAW = "# Skill\n1. Verify.\n"
REF = {"task_id": "example_1", "split": "train", "task_family": "example", "variant": 1}

def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,default=str))

class V4AdapterTests(unittest.TestCase):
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


    def test_probes_use_production_agents_without_expected_answer_or_world_execution(self):
        for benchmark in ['scienceworld','appworld']:
            with self.subTest(benchmark=benchmark), tempfile.TemporaryDirectory() as folder:
                root=Path(folder); cfg=self.config(root);cfg.benchmark=benchmark
                cfg.runner_options['action_history_length']=8
                seen=[]
                class Client:
                    def chat(self,messages):
                        seen.append(messages)
                        return '<think>Inspect first.</think><action>look around</action>' if benchmark=='scienceworld' else '```python\nprint(apis.api_docs.show_app_descriptions())\n```'
                executor=ProbeExecutor(cfg,{},root/'probes',client_factory=lambda *_:Client())
                data=ProbeInput(task='Inspect the current state',observation='known state',
                    history=({'action':'print("state")','next_observation':'known state'},))
                case=ContrastiveCase(case_id='case1',type='INV',input=data,
                    expected_behavior='PRIVATE_ORACLE_SENTINEL',changed_condition='PRIVATE_CONDITION_SENTINEL')
                with patch('excutor.runner_common.launcher.run_native',side_effect=AssertionError('must not start environment')):
                    first=executor.probe_cases([case],RAW)
                    second=executor.probe_cases([case],RAW)
                self.assertEqual(first,second)
                self.assertEqual(len(seen),1)
                wire=json.dumps(seen)
                self.assertNotIn('PRIVATE_ORACLE_SENTINEL',wire)
                self.assertNotIn('PRIVATE_CONDITION_SENTINEL',wire)
                if benchmark == 'appworld':
                    context_message = next(m['content'] for m in seen[0] if m['content'].startswith('Actual AppWorld task context:'))
                    context_text = context_message.split('\n', 1)[1].split('\n\nGenerate the first', 1)[0]
                    self.assertEqual(json.loads(context_text)['skill_md'], RAW)
                else:
                    self.assertTrue(any(RAW in m['content'] for m in seen[0]))
                self.assertTrue(first[0].action)
                self.assertEqual(first[0].kind,'local_behavior_probe')
                if benchmark=='appworld':
                    from excutor.appworld_runners.prompts import APPWORLD_ACTION_AGENT_PROMPT
                    self.assertEqual(seen[0][0]['content'],APPWORLD_ACTION_AGENT_PROMPT)
                    self.assertIn('apis.api_docs',first[0].action)
                else:
                    from excutor.scienceworld_runners.prompts import SCIENCEWORLD_ACTION_AGENT_PROMPT
                    self.assertEqual(seen[0][0]['content'],SCIENCEWORLD_ACTION_AGENT_PROMPT)

    def test_appworld_probe_requires_realistic_prefix_shape_before_model_call(self):
        from method.skillpatchv4.datasets.appworld import probe
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                probe(None,ProbeInput(task='Do task'),RAW,self.config(Path(folder)))

    def test_trace_keeps_step_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            executor=NativeTaskExecutor(self.config(root),[REF],{},root/'runs','skill',retries=0)
            def run(cfg,output,env,**kwargs):
                result=self.fake_execution(cfg,output,env,**kwargs)
                path=Path(result['task_results'][0]);data=json.loads(path.read_text());data['max_steps']=1;write(path,data)
                return result
            with patch('excutor.runner_common.launcher.run_native',side_effect=run):
                result=executor.run_task(REF['task_id'],RAW,run_key='reference/one')
            self.assertEqual(result.max_steps,1)
            self.assertEqual(result.termination_reason,'step_limit')

    def test_streaming_method_reuses_model_and_validated_response(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            config=DiscoveryConfig(AgentConfig(model='openai/gpt-5.6-sol',base_url='https://fixture.invalid',api_key_env='METHOD_API_KEY'),root/'unused.md')
            llm=StructuredLLM(config,{'METHOD_API_KEY':'fixture-key'},root/'llm',progress=None)
            text={'clarification':'Inspect actual state.','example':'Confirm a product before delivery.'}
            chunks=[SimpleNamespace(usage=None,choices=[SimpleNamespace(delta=SimpleNamespace(content=json.dumps(text)),finish_reason='stop')])]
            with patch('openai.OpenAI') as factory:
                client=factory.return_value.__enter__.return_value
                client.chat.completions.create.return_value.__enter__.return_value=chunks
                first=llm.complete_structured('Return JSON.','{}',PatchText)
                second=llm.complete_structured('Return JSON.','{}',PatchText)
                arguments=client.chat.completions.create.call_args.kwargs
            self.assertEqual(first,second)
            self.assertEqual(arguments['model'],'gpt-5.6-sol')
            self.assertTrue(arguments['stream'])
            self.assertNotIn('max_tokens',arguments)
            self.assertEqual(factory.call_count,1)

    def test_cli_registers_both_datasets_and_direct_entry(self):
        from set_up.cli import main
        from method.skillpatchv4.cli import main as direct
        for dataset in ['scienceworld','appworld']:
            with self.subTest(dataset=dataset), patch('method.skillpatchv4.cli.run',return_value=0) as handler:
                self.assertEqual(main([dataset,'skillpatchv4','prepare','--output','/tmp/v4-fixture']),0)
                self.assertEqual(handler.call_args.args[0].v4_benchmark,dataset)
            with patch('method.skillpatchv4.cli.run',return_value=0):
                self.assertEqual(direct([dataset,'evolve','--output','/tmp/v4-fixture']),0)


if __name__=='__main__':
    unittest.main()
