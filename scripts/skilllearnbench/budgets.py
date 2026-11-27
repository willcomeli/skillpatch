"""Experiment-only budget bindings; leave method and executor files unchanged."""
from contextlib import contextmanager
import copy
from functools import wraps
import json
from pathlib import Path
from threading import RLock
from unittest.mock import patch


TOKEN_FIELDS=('max_tokens','max_completion_tokens','max_output_tokens')
_receipt=None
_binding_lock=RLock()


def model_parameters(values):
    """No experiment-added output cap or HTTP timeout on method model calls."""
    result={key:value for key,value in values.items() if key not in TOKEN_FIELDS}
    if isinstance(result.get('extra_body'),dict):
        result['extra_body']={key:value for key,value in result['extra_body'].items()
                              if key not in TOKEN_FIELDS}
    result['timeout']=None
    return result


@contextmanager
def method_budgets(output):
    """Apply only inside one isolated SkillLearnBench job process.

    Method loops, retries, sampling and scoring are unchanged. Nominal upstream
    request caps may remain in upstream artifacts; wire-budget.jsonl records
    the effective limits at the actual SDK request boundary.
    """
    global _receipt
    import openai
    from harness.agent_client import AgentClient
    output=Path(output)
    receipt=output/'wire-budget.jsonl'

    def record(values):
        row={'model':values.get('model'),'removed_token_fields':[
            key for key in TOKEN_FIELDS if key in values or key in (values.get('extra_body') or {})],
             'http_timeout':None,'output_token_limit':None}
        with _receipt.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(row)+'\n')

    def factory(original,asynchronous=False):
        class Client(original):
            def __init__(self,*args,**kwargs):
                if _receipt is not None:
                    kwargs['timeout']=None
                super().__init__(*args,**kwargs)
                for resource in (self.chat.completions,self.responses):
                    create=resource.create
                    if asynchronous:
                        def wrap(target):
                            @wraps(target)
                            async def call(*args,**kwargs):
                                if _receipt is not None:
                                    record(kwargs)
                                    kwargs=model_parameters(kwargs)
                                return await target(*args,**kwargs)
                            return call
                    else:
                        def wrap(target):
                            @wraps(target)
                            def call(*args,**kwargs):
                                if _receipt is not None:
                                    record(kwargs)
                                    kwargs=model_parameters(kwargs)
                                return target(*args,**kwargs)
                            return call
                    resource.create=wrap(create)
        return Client

    original_run=AgentClient.run
    @wraps(original_run)
    def run(client,config,*args,**kwargs):
        # AgentConfig's input schema requires a positive integer. This private
        # runtime copy uses subprocess's supported None timeout without editing
        # its config schema or replacing its cancellation / cleanup behavior.
        runtime=copy.copy(config)
        object.__setattr__(runtime,'timeout_sec',None)
        return original_run(client,runtime,*args,**kwargs)

    # Each real process executes one family job at a time. Its upstream model
    # threads must see the same policy, including cached client factories.
    with _binding_lock:
        previous=_receipt
        _receipt=receipt
        try:
            with patch.object(openai,'OpenAI',factory(openai.OpenAI)), \
                 patch.object(openai,'AsyncOpenAI',factory(openai.AsyncOpenAI,True)), \
                 patch.object(AgentClient,'run',run):
                yield
        finally:
            _receipt=previous


def install_native_task_budgets(runtime):
    """Map BenchFlow's unset-task sentinel to asyncio's unlimited timeout.

    Positive task.toml budgets pass through exactly; no large-number substitute.
    The experiment already disables the optional idle watchdog in its request.
    """
    original=runtime._prompt_with_wall_clock_budget
    @wraps(original)
    async def prompt(client,session,text,timeout):
        return await original(client,session,text,None if timeout==0 else timeout)
    runtime._prompt_with_wall_clock_budget=prompt
