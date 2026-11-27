"""Dataset I/O bindings for unchanged method entrypoints.

Function namespaces inject executor/archive dependencies without modifying the
installed methods or their module globals. Workers run in separate processes.
"""
from dataclasses import replace
from pathlib import Path
from types import FunctionType
import json
import math

from excutor.executor_adapter.storage import hash_manifest, tree_hashes
from excutor.executor_adapter.registry import get_execution_adapter
from excutor.excutor_runners.benchflow import BenchFlowBackend
from excutor.excutors import Executor
from method_input_adapters.archive import Archive
from .diagnosis_inputs import SkillLearnBenchDiagnosisAdapter
from .scoring import usable_scored_execution


def bind(function, **dependencies):
    result = FunctionType(function.__code__, {**function.__globals__, **dependencies},
                          function.__name__, function.__defaults__, function.__closure__)
    result.__kwdefaults__ = function.__kwdefaults__
    return result


def install_diagnosis():
    from method_input_adapters.skillpatch.registry import _factories, register_diagnosis_adapter
    if 'skilllearnbench' not in _factories:
        register_diagnosis_adapter('skilllearnbench', SkillLearnBenchDiagnosisAdapter)


def load_archive(source):
    source = Path(source).resolve(strict=True)
    raw = json.loads((source/'result.json').read_text())
    if raw.get('benchmark') != 'skilllearnbench':
        raise ValueError('Expected a real SkillLearnBench execution archive')
    checked = SkillLearnBenchDiagnosisAdapter().build_diagnosis_context(source)
    if not usable_scored_execution(raw):
        raise ValueError('Execution requires valid official scoring without infrastructure errors')
    feedback = raw['feedback']
    score = feedback.get('metrics', {}).get('reward')
    if feedback.get('status') != 'scored' or feedback.get('issues') or type(score) not in (int,float) or not math.isfinite(score) or not 0<=score<=1:
        raise ValueError('Valid official verifier score required')
    events = Path(raw['execution']['normalized_trajectory_path'])
    if not events.is_absolute():
        events=source/events
    conversation=[]
    payloads=[]
    for line in events.read_text().split('\n'):
        if line.strip():
            event=json.loads(line)['event']
            payloads.append(event)
            conversation.append({'role':'user' if event.get('type')=='user_message' else 'assistant',
                                 'content':json.dumps(event,ensure_ascii=False),'event':event})
    instruction='\n\n'.join(e.get('text','') for e in payloads if e.get('type')=='user_message')
    if not instruction:
        instruction=Path(raw['prepared']['task_document']).read_text()
    conversation.append({'role':'system','content':'Official verifier feedback:\n'+json.dumps(feedback,ensure_ascii=False)})
    return Archive(source,'skilllearnbench',raw['task_id'],instruction,score==1,float(score),
                   conversation,sum(e.get('type')=='tool_call' for e in payloads),raw['task_id'],checked.limitations)


def export_skillopt(*args, **kwargs):
    from method_input_adapters.skillopt.results import export_results
    return bind(export_results,load_archive=load_archive)(*args,**kwargs)


def evolve(*args, **kwargs):
    from method_input_adapters.trace2skill.evolution import evolve as original
    from method_input_adapters.trace2skill.results import export_results
    exporter=bind(export_results,load_archive=load_archive)
    return bind(original,export_results=exporter,load_archive=load_archive)(*args,**kwargs)


def execute(request,output,environment,*,prepare_only=False):
    result=Executor(get_execution_adapter('skilllearnbench'),BenchFlowBackend()).run(
        request,output,environment,prepare_only=prepare_only,
        expected_skill_digest=hash_manifest(tree_hashes(request.skills_dir)) if request.skills_dir is not None else None)
    if (result.status != 'prepared' if prepare_only else not usable_scored_execution(result)):
        raise ValueError(f'Execution {result.status}: {output}/result.json')
    if not prepare_only:
        load_archive(output)
    return output


def comparison(baseline,candidate):
    before,after=load_archive(baseline),load_archive(candidate)
    if before.task_id!=after.task_id:
        raise ValueError('Validation must use the original task')
    return {'baseline_archive':str(baseline),'candidate_archive':str(candidate),
            'task_id':before.task_id,'baseline_score':before.score,'candidate_score':after.score,
            'score_delta':after.score-before.score,'baseline_success':before.success,'candidate_success':after.success}


def run_validation(patch,config,output,environment,**kwargs):
    from method.skillpatch.patch_validation.skillsbench_patch_validation import pipeline, task_messages
    from prompts.prompt_augmenters.skill_invocation import _artifact_content, _check_artifacts
    from method.skillpatch.patch_validation.skillsbench_patch_validation.records import load_execution
    from .validation_source import load_validation_source, load_request
    load_execution = bind(load_execution, usable_execution=usable_scored_execution)
    # Current protocol validates only the source task, matching SkillsBench.
    if config.regression_configs:
        raise ValueError('Source-task experiment does not configure regression tasks')
    def prompt_artifacts(directory):
        execution=load_execution(directory)
        request=load_request(directory/'request.json')
        content=_artifact_content(request,execution.prepared)
        if content is None:
            raise ValueError('Missing explicit prompt artifacts')
        files,manifest=content
        _check_artifacts(directory/'prompt',files,manifest)
        return files,manifest
    same_messages=bind(task_messages.task_messages_equal,_validated_prompt_artifacts=prompt_artifacts)
    function=bind(pipeline.run_validation,load_validation_source=load_validation_source,
                  get_execution_adapter=lambda _:get_execution_adapter('skilllearnbench'),
                  usable_execution=usable_scored_execution,
                  task_messages_equal=same_messages)
    return function(patch,config,output,environment,**kwargs)
