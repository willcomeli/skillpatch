"""Joint task analysis and raw patch generation, without method content gates."""
from dataclasses import replace
from pathlib import Path
import shutil
import json

from harness.agent_client import AgentClient
from excutor.executor_adapter.storage import write_json

PROMPTS = Path(__file__).resolve().parents[2] / 'prompts/skillpatch'


def analyze_and_generate(materials, config, output, environment, *, client=None, boundary_aware=False, resume=False):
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
    stages = [('analysis', 'multi_rollout_analysis.md'),
              ('generation', 'multi_rollout_generation.md')]
    if boundary_aware:
        stages += [('boundary_cases', 'multi_rollout_boundary_cases.md'),
                   ('revision', 'multi_rollout_boundary_revision.md')]
    for stage, prompt_name in stages:
        name = {'analysis': 'analysis.json', 'generation': 'patches.json',
                'boundary_cases': 'boundary_cases.json', 'revision': 'revised_patches.json'}[stage]
        destination = output / name
        stage_output = output / stage
        receipt = stage_output / 'result.json'
        if resume and receipt.exists():
            saved = json.loads(receipt.read_text())
            if saved.get('status') == 'completed' and saved.get('report_path'):
                shutil.copyfile(saved['report_path'], destination)
                materials = [*materials, destination]
                continue
        if stage_output.exists():
            history = output / 'attempts'
            history.mkdir(exist_ok=True)
            index = len(list(history.glob(stage+'-*'))) + 1
            stage_output.rename(history / f'{stage}-{index:06d}')
        prompt = (PROMPTS / prompt_name).read_text()
        result = client.run(agent, prompt, list(materials), output / stage,
                            environment, progress=print)
        if result.status != 'completed':
            state.update(status=result.status, stage=stage, errors=result.errors)
            write_json(output / 'result.json', state)
            return state
        shutil.copyfile(result.report_path, destination)
        materials = [*materials, destination]
    state.update(status='completed', analysis=str(output / 'analysis.json'),
                 patches=str(output / ('revised_patches.json' if boundary_aware else 'patches.json')),
                 boundary_aware=boundary_aware)
    write_json(output / 'result.json', state)
    return state
