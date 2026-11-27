"""Joint task analysis and raw patch generation, without method content gates."""
from dataclasses import replace
from pathlib import Path
import shutil

from harness.agent_client import AgentClient
from excutor.executor_adapter.storage import write_json

PROMPTS = Path(__file__).resolve().parents[2] / 'prompts/skillpatch'


def analyze_and_generate(materials, config, output, environment, *, client=None):
    """Forward every rollout and the unvalidated analysis to patch generation.

    No diagnosis adapter, eligibility filter, report/patch schema validation,
    evidence binding, issue cap, score gate or execution validation is applied.
    AgentClient handles the model process and JSON report transport only.
    """
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    client = client or AgentClient()
    agent = replace(config, timeout_sec=None)
    state = {'status': 'running', 'materials': [str(p) for p in materials]}
    write_json(output / 'result.json', state)
    for stage, prompt_name in [('analysis', 'multi_rollout_analysis.md'),
                               ('generation', 'multi_rollout_generation.md')]:
        prompt = (PROMPTS / prompt_name).read_text()
        result = client.run(agent, prompt, list(materials), output / stage,
                            environment, progress=print)
        if result.status != 'completed':
            state.update(status=result.status, stage=stage, errors=result.errors)
            write_json(output / 'result.json', state)
            return state
        destination = output / ('analysis.json' if stage == 'analysis' else 'patches.json')
        shutil.copyfile(result.report_path, destination)
        materials = [*materials, destination]
    state.update(status='completed', analysis=str(output / 'analysis.json'),
                 patches=str(output / 'patches.json'))
    write_json(output / 'result.json', state)
    return state
