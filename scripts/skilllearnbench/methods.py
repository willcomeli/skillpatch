"""Reuse the SkillsBench stage orchestration with SkillLearnBench I/O bindings."""
from pathlib import Path
from dataclasses import replace
import shutil
from excutor.executor_adapter.storage import tree_hashes, write_json
from scripts.skillsbench.experiment import ROOT, method_configs
from .bindings import execute, comparison, run_validation, evolve, export_skillopt


def deploy_training_patches(request, patches, output):
    """Keep all generated patches as separate sidecar entries in one family pack."""
    from method.skillpatch.patch_generation.source import load_patch
    from method.skillpatch.patch_validation.skillsbench_patch_validation.rendering import render_patch
    current = request.skills_dir
    for index, path in enumerate(patches, 1):
        patch, _, _ = load_patch(Path(path))
        deployed = output/'patch-deployment'/f'{index:06d}'
        render_patch(current, patch, deployed)
        current = deployed
    final = output/'candidate_pack'
    shutil.copytree(current, final)
    return final


def optimize_skillpatch(baseline, request, output, environment, optimizer):
    from method.skillpatch.patch_diagnosis.config import load_discovery_config
    from method.skillpatch.patch_diagnosis.discovery import run_discovery
    from method.skillpatch.patch_generation.pipeline import run_stage2
    from method.skillpatch.patch_validation.skillsbench_patch_validation.config import ValidationConfig
    from .bindings import run_validation
    from method.skillpatch.patch_generation.source import load_diagnosis

    configs, generation = method_configs(output / 'configs', optimizer)
    diagnosis = output / 'diagnosis'
    result = run_discovery(baseline, load_discovery_config(configs['diagnosis']), diagnosis, environment)
    if result['status'] == 'cancelled':
        raise KeyboardInterrupt
    if result['status'] == 'skipped':
        # Preserve SkillPatch's original success eligibility policy.
        candidate = execute(request, output / 'source_replay', environment)
        return {'status': 'completed', 'optimization_status': 'skipped', 'reason': result['reason'],
                'candidate_pack':str(deploy_training_patches(request, [], output)),
                'skill_changed': False, 'comparison': comparison(baseline, candidate)}
    if result['status'] != 'completed':
        raise ValueError(f'SkillPatch diagnosis {result["status"]}')
    records, patches = [], []
    # All original issues; independent candidates, without an issue-count cap.
    archive = load_diagnosis(diagnosis)
    for index, identifier in enumerate(archive.issue_ids, 1):
        folder = output / 'issues' / f'{index:06d}'
        generated = run_stage2(archive, identifier, generation, folder / 'generation', environment)
        if generated['status'] == 'cancelled':
            raise KeyboardInterrupt
        row = {'issue_id': identifier, 'generation_status': generated['status']}
        records.append(row)
        if generated['status'] in {'unpatchable', 'insufficient_evidence'}:
            continue
        if generated['status'] != 'generated':
            raise ValueError(f'SkillPatch generation {generated["status"]}')
        patches.append(generated['patch_path'])
        row['patch_path'] = generated['patch_path']
        validated = run_validation(Path(generated['patch_path']), ValidationConfig(configs['evaluation']),
                                   folder / 'validation', environment)
        if validated['status'] == 'cancelled':
            raise KeyboardInterrupt
        row['validation_status'] = validated['status']
        row['validation_path'] = str(folder / 'validation/result.json')
        if validated['status'] != 'completed':
            raise ValueError(f'SkillPatch validation {validated["status"]}')
        case = validated['cases'][0]
        if case.get('status') != 'completed':
            raise ValueError('SkillPatch source validation did not produce a scored replay')
        row['comparison'] = comparison(baseline, Path(case['candidate_dir']))
    if not any('comparison' in row for row in records):
        candidate = execute(request, output / 'source_replay', environment)
        return {'status': 'completed', 'skill_changed': False, 'issues': records,
                'candidate_pack':str(deploy_training_patches(request, patches, output)),
                'comparison': comparison(baseline, candidate)}
    return {'status': 'completed', 'skill_changed': True, 'issues': records,
            'candidate_pack':str(deploy_training_patches(request, patches, output)),
            'candidate_policy': 'all generated patches coexist as separate entries; seed-only validation; no merging or selection'}

def optimize_skillopt_one(baseline, request, skill, output, environment, optimizer, config_path):
    """Bind the unmodified trainer to one task as both feedback and validation."""
    from method_input_adapters.skillopt.adapter import SharedExecutionAdapter
    from .bindings import export_skillopt as export_results
    from method_input_adapters.chat_compat import skillopt_chat_parameters
    from skillopt.config import flatten_config, load_config
    from skillopt.engine.trainer import ReflACTTrainer

    initial = (request.skills_dir / skill / 'SKILL.md').read_text(encoding='utf-8')
    frozen = tree_hashes(baseline)

    class SingleTaskAdapter(SharedExecutionAdapter):
        def rollout(self, env_manager, skill_content, out_dir, **kwargs):
            entries = list(env_manager)
            if len(entries) != 1 or entries[0]['id'] != request.task_dir.name:
                raise ValueError('SkillOpt batch must contain exactly the original source task')
            if tree_hashes(baseline) != frozen:
                raise ValueError('Shared reference trajectory changed')
            out_dir = Path(out_dir)
            if skill_content == initial:
                source = baseline
            else:
                pack = out_dir.with_name(out_dir.name + '-pack')
                shutil.copytree(request.skills_dir, pack)
                (pack / skill / 'SKILL.md').write_text(skill_content, encoding='utf-8')
                source = execute(replace(request, skills_dir=pack),
                                 out_dir.with_name(out_dir.name + '-execution'), environment)
            rows = export_results([source], out_dir, ids=[request.task_dir.name])
            write_json(out_dir / 'source_binding.json', {'source': source, 'reference_reused': source == baseline,
                       'validation_policy': 'same task as optimization', 'skill_target': skill + '/SKILL.md'})
            return rows

    cfg = flatten_config(load_config(str(ROOT / 'method/skillopt/configs/_base_/default.yaml')))
    cfg.update(flatten_config(load_config(str(config_path))))
    cfg.update(out_root=str(output), skill_init=str(request.skills_dir / skill / 'SKILL.md'),
               model_backend='openai_compatible', optimizer_backend='openai_compatible',
               target_backend='openai_compatible', optimizer_model=optimizer.model,
               target_model='shared-executor', reasoning_effort=None,
               openai_compatible_base_url=optimizer.base_url,
               openai_compatible_api_key=environment[optimizer.api_key_env])
    # The job's model transport binding removes request time/output caps.
    # The current trainer reads batches from get_dataloader(), including
    # selection. Bind both roles explicitly to this one source task.
    tasks = [{'id': request.task_dir.name, 'task_type': request.task_dir.name, 'split': split}
             for split in ('train', 'val')]
    with skillopt_chat_parameters(optimizer.model):
        summary = ReflACTTrainer(cfg, SingleTaskAdapter(tasks, None)).train()
    if tree_hashes(baseline) != frozen:
        raise ValueError('Shared reference trajectory changed during SkillOpt')
    return summary

def optimize_pack(method, baseline, request, output, environment, optimizer, skillopt_config):
    from .bindings import evolve

    pack = output / 'candidate_pack'
    shutil.copytree(request.skills_dir, pack)
    records = []
    # Every Skill receives the same source task feedback and starts from its
    # original reference version. No earlier Skill's changes enter reflection.
    for skill_file in sorted(request.skills_dir.glob('*/SKILL.md')):
        skill = skill_file.parent.name
        folder = output / 'skills' / skill
        if method == 'trace2skill':
            result = evolve([baseline], skill_file.parent, folder, environment,
                            model=optimizer.model, api_key_env=optimizer.api_key_env,
                            base_url_env=optimizer.base_url_env)
            if result['status'] != 'completed':
                raise ValueError('Trace2Skill evolution failed')
            shutil.rmtree(pack / skill)
            shutil.copytree(Path(result['skill_dir']), pack / skill)
        else:
            result = optimize_skillopt_one(baseline, request, skill, folder, environment, optimizer, skillopt_config)
            # Keep the original trainer's selection gate and selected Skill.
            shutil.copyfile(folder / 'best_skill.md', pack / skill / 'SKILL.md')
        records.append({'skill': skill, 'optimization': result})
    candidate = execute(replace(request, skills_dir=pack), output / 'source_replay', environment)
    return {'status': 'completed', 'skills': records, 'candidate_pack': str(pack),
            'skill_changed': tree_hashes(pack) != tree_hashes(request.skills_dir),
            'comparison': comparison(baseline, candidate)}
