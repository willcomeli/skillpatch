"""Use the same independent SkillAligner implementation and model role as ALFWorld."""
from dataclasses import replace
import json
from pathlib import Path

from excutor.executor_adapter.storage import write_json


def public_inputs(job, request):
    """Read only this instance's public instruction and its frozen family Skills."""
    query=(request.task_dir/'instruction.md').read_text(encoding='utf-8')
    specification=json.dumps({'agent':request.agent,'sandbox':request.sandbox,
        'skill_delivery':'SKILL.md documents and their packaged resources',
        'interaction':'Use the tools supplied by the execution agent. Follow the task instruction for input files, output paths and formats. Do not assume unavailable tools or external services.',
        'evaluation':'The task verifier is external to the agent. Its code, expected answers and evaluation outcomes are not adaptation inputs.'},ensure_ascii=False)
    skills=[]
    for document in sorted(request.skills_dir.glob('*/SKILL.md')):
        skills.append({'id':document.parent.name,'name':document.parent.name,
                       'text':document.read_text(encoding='utf-8')})
    if not skills:
        raise ValueError('SkillAligner requires the frozen family Skill pack')
    return query,specification,skills


def adapt_request(job, request, environment):
    from openai import OpenAI
    from method.skillaligner import adapt, render_guide
    from method_input_adapters.chat_compat import ChatClient
    query,specification,skills=public_inputs(job,request)
    output=Path(job['output'])
    with OpenAI(api_key=environment['EXECUTION_API_KEY'],base_url=environment['EXECUTION_BASE_URL'],
                timeout=None,max_retries=0) as client:
        guide=adapt(query,specification,skills,output/'adaptation',ChatClient(client),
                    model=environment['EXECUTION_MODEL'])
    # Match ALFWorld: only the task-specific guide is supplied as active Skill.
    # Keep original resources at the same relative paths, since the Docker runner
    # can deliver them and guidance may refer to those files.
    import shutil
    pack=output/'guide-pack'
    for source in sorted(request.skills_dir.iterdir()):
        if not source.is_dir():
            continue
        target=pack/source.name
        shutil.copytree(source,target)
        (target/'SKILL.md').unlink()
    skill=pack/'execution-guide'
    skill.mkdir(parents=True,exist_ok=True)
    (skill/'SKILL.md').write_text('---\nname: execution-guide\ndescription: Task-specific execution guidance\n---\n'+render_guide(guide),encoding='utf-8')
    write_json(output/'adaptation-policy.json',{'method':'skillaligner',
        'source_family':job['family'],'source_skill_hashes':job['frozen_skill']['skill_hashes'],
        'model_role':'EXECUTION_MODEL','test_outcome_feedback':False,
        'implementation':'existing independent paper reproduction, as in ALFWorld'})
    return replace(request,skills_dir=pack,skill_condition='skillaligner-guide')
