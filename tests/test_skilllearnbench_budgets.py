"""Verify effective wire budgets and native timeout semantics without model calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from scripts.skilllearnbench.budgets import method_budgets,install_native_task_budgets


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def test_missing_task_budget_really_waits_and_positive_budget_still_expires(self):
        observed=[]
        async def original(client,session,text,timeout):
            observed.append(timeout)
            return await asyncio.wait_for(client.prompt(text),timeout=timeout)
        runtime=SimpleNamespace(_prompt_with_wall_clock_budget=original)
        install_native_task_budgets(runtime)
        class Client:
            async def prompt(self,text):
                await asyncio.sleep(0.03)
                return 'completed'
        async def check():
            result=await runtime._prompt_with_wall_clock_budget(Client(),None,'task',0)
            self.assertEqual(result,'completed')
            with self.assertRaises(TimeoutError):
                await runtime._prompt_with_wall_clock_budget(Client(),None,'task',0.005)
        asyncio.run(check())
        self.assertEqual(observed,[None,0.005])

    def test_actual_sdk_payload_omits_token_caps_and_timeout_in_worker_threads(self):
        import httpx,openai
        original=openai.OpenAI
        calls=[]
        def respond(request):
            calls.append((json.loads(request.content),request.extensions['timeout']))
            return httpx.Response(200,json={'id':'fixture','object':'chat.completion',
                'created':0,'model':'fixture','choices':[{'index':0,'finish_reason':'stop',
                'message':{'role':'assistant','content':'done'}}]})
        first=self.root/'first';first.mkdir()
        second=self.root/'second';second.mkdir()
        with method_budgets(first):
            # Upstream modules cache this constructor and run model work in
            # their own threads, then reuse it for the next family job.
            cached=openai.OpenAI
            client=cached(api_key='fixture',timeout=1800,http_client=httpx.Client(transport=httpx.MockTransport(respond)))
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(client.chat.completions.create,model='fixture',messages=[],
                            max_tokens=4096,timeout=1800).result()
        self.assertIs(openai.OpenAI,original)
        with method_budgets(second):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(client.chat.completions.create,model='fixture',messages=[],
                            max_completion_tokens=8192,extra_body={'max_output_tokens':1024},timeout=300).result()
        for payload,timeout in calls:
            self.assertFalse({'max_tokens','max_completion_tokens','max_output_tokens'} & payload.keys())
            self.assertTrue(all(value is None for value in timeout.values()))
        self.assertEqual(len((first/'wire-budget.jsonl').read_text().splitlines()),1)
        self.assertEqual(len((second/'wire-budget.jsonl').read_text().splitlines()),1)
        client.close()

    def test_skillpatch_session_receives_none_without_mutating_original_config(self):
        from harness.agent_client import AgentClient,AgentConfig
        config=AgentConfig(model='fixture',base_url='https://fixture.invalid',timeout_sec=1800)
        received=[]
        def run(client,actual,*args,**kwargs):
            received.append(actual.timeout_sec)
            return 'done'
        with patch.object(AgentClient,'run',run):
            with method_budgets(self.root):
                self.assertEqual(AgentClient().run(config), 'done')
        self.assertEqual(received,[None])
        self.assertEqual(config.timeout_sec,1800)


if __name__=='__main__':
    unittest.main()
