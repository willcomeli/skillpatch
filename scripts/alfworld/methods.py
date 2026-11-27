"""Call existing baseline implementations; do not replace their learning algorithms."""
from dataclasses import asdict
from pathlib import Path
import asyncio
import json
import os
import shutil
import subprocess
import tomllib

from .protocol import read, save, sha
from .runtime import ExperimentBridge, evaluate, execute, stage
from .parallel import ordered_map, shared_collection_lock


def settings(output):
    with (Path(output) / 'inputs/experiment.toml').open('rb') as stream:
        return tomllib.load(stream)


def partitions(output):
    entries = read(Path(output) / 'inputs/manifest.json')
    return {split: [row for row in entries if row['split'] == split] for split in ('train', 'val', 'test')}


def execution_options(output):
    cfg = settings(output)['execution']
    return {'workers': cfg['workers'], 'retries': cfg['task_retries']}


def initial_skill(output):
    return (Path(output) / 'inputs/initial_skill/SKILL.md').read_text(encoding='utf-8')


def collect(output, environment):
    with shared_collection_lock(output):
        return evaluate(partitions(output)['train'], initial_skill(output), Path(output) / 'shared/train',
                        environment, **execution_options(output))


def trace2skill(output, environment):
    from method_input_adapters.trace2skill.evolution import evolve
    output = Path(output)
    sources = [row['source'] for row in collect(output, environment)['rows']]
    def operation(path):
        return evolve(sources, output / 'inputs/initial_skill', path, environment,
                      model=environment['METHOD_MODEL'], api_key_env='METHOD_API_KEY',
                      base_url_env='METHOD_BASE_URL',
                      max_output_tokens=settings(output)['trace2skill']['max_output_tokens'])
    result, _ = stage(output / 'methods/trace2skill/optimization', operation, {'completed'})
    candidate = Path(result['skill_dir'])
    # Original text-analysis + combined evolver. Validation is reported, not used
    # to invent a new acceptance rule absent from this upstream method.
    return {'skill': str(candidate / 'SKILL.md'), 'skill_dir': str(candidate),
            'policy': 'final upstream evolved candidate; no additional validation selection',
            'optimization': result}


def skillopt(output, environment):
    from method_input_adapters.skillopt import training
    from method_input_adapters.skillopt import adapter as adapter_module
    from unittest.mock import patch
    output = Path(output)
    def operation(path):
        # Select the experiment's I/O bridge; keep the upstream trainer unchanged.
        from .task_execution import skillopt_adapter, TaskProcessBridge
        task_adapter = skillopt_adapter(settings(output)['execution']['workers'])
        with TaskProcessBridge(environment, settings(output)['execution']['workers']) as bridge, \
             patch.object(training, 'SharedExecutorBridge', lambda _: bridge), \
             patch.object(adapter_module, 'SharedExecutionAdapter', task_adapter):
            summary = training.train(output / 'inputs/manifest.json', output / 'inputs/initial_skill/SKILL.md',
                            path, environment, config=output / 'inputs/skillopt.yaml',
                            model=environment['METHOD_MODEL'], api_key_env='METHOD_API_KEY',
                            base_url_env='METHOD_BASE_URL')
        selected = path / 'best_skill.md'
        if not selected.is_file() or not selected.read_text(encoding='utf-8').strip():
            raise ValueError('SkillOpt did not save its selected best_skill.md')
        result = {'status': 'completed', 'skill': str(selected), 'summary': summary,
                  'policy': 'upstream best-on-validation; test disabled during training'}
        save(path / 'result.json', result)
        return result
    result, _ = stage(output / 'methods/skillopt/optimization', operation, {'completed'})
    return result


def evoskill(output, environment):
    """Use original profiles, Agent, sampler, frontier and ProgramManager."""
    from method_input_adapters.evoskill import create_adapter
    from method_input_adapters.evoskill.upstream import load_module
    output = Path(output)
    def operation(path):
        path.mkdir()
        workspace = path / 'program'
        (workspace / '.claude/skills/alfworld-initial').mkdir(parents=True)
        shutil.copyfile(output / 'inputs/initial_skill/SKILL.md',
                        workspace / '.claude/skills/alfworld-initial/SKILL.md')
        (workspace / '.gitignore').write_text('.evoskill/\n.cache/\n.agents/\n', encoding='utf-8')
        for args in (['init', '-q'], ['config', 'user.name', 'ALFWorld experiment'],
                     ['config', 'user.email', 'alfworld@localhost'], ['add', '.'],
                     ['commit', '-qm', 'Initialize from unchanged EviSkill ALFWorld skill']):
            subprocess.run(['git', '-C', str(workspace), *args], check=True, capture_output=True)
        load_module('harness.sdk_config').set_sdk('codex')
        # The pinned upstream transport supplies only api_key. Bind its SDK
        # construction explicitly to the selected method endpoint and executable.
        # The native Agent and its schema/parser/retries stay unchanged.
        import openai_codex_sdk
        original_codex = openai_codex_sdk.Codex
        class MethodCodex(original_codex):
            def __init__(self, options=None):
                super().__init__({**(options or {}), 'api_key': environment['METHOD_API_KEY'],
                                  'base_url': environment['METHOD_BASE_URL'],
                                  'codex_path_override': shutil.which('codex')})
        openai_codex_sdk.Codex = MethodCodex
        previous = {key: os.environ.get(key) for key in ('OPENAI_API_KEY', 'OPENAI_BASE_URL')}
        os.environ['OPENAI_API_KEY'] = environment['METHOD_API_KEY']
        os.environ['OPENAI_BASE_URL'] = environment['METHOD_BASE_URL']
        task_bridge = None
        try:
            harness, schemas = load_module('harness'), load_module('schemas')
            proposer = load_module('agent_profiles.skill_proposer.skill_proposer')
            generator = load_module('agent_profiles.skill_generator.skill_generator')
            model = environment['METHOD_MODEL']
            agents = load_module('loop').LoopAgents(
                base=None,
                skill_proposer=harness.Agent(
                    lambda: proposer.get_skill_proposer_options(model=model, project_root=str(workspace)),
                    schemas.SkillProposerResponse),
                skill_generator=harness.Agent(
                    lambda: generator.get_skill_generator_options(model=model, project_root=str(workspace)),
                    schemas.ToolGeneratorResponse),
                prompt_proposer=None, prompt_generator=None)
            config_values = settings(output)['evoskill'].copy()
            score_mode = config_values.pop('score_mode')
            config = load_module('loop.config').LoopConfig(
                **config_values, evolution_mode='skill_only',
                concurrency=settings(output)['execution']['workers'])
            adapter = create_adapter(output / 'inputs/manifest.json', workspace, path / 'executions',
                                     environment, model=environment['EXECUTION_MODEL'],
                                     score_mode=score_mode, concurrency=config.concurrency)
            from .task_execution import TaskProcessBridge
            task_bridge = TaskProcessBridge(environment, config.concurrency)
            adapter.bridge = task_bridge
            manager = load_module('registry').ProgramManager(cwd=workspace)
            loop = adapter.build_loop(config, agents, manager, task_constraints=(
                (output / 'inputs/execution-specification.txt').read_text(encoding='utf-8') +
                '\nThe action agent receives Skill text only. Generate SKILL.md and optional '
                'Markdown/text reference documents; do not require executable scripts or binary assets.'))
            outcome = asyncio.run(loop.run())
            manager.switch_to(outcome.best_program)
            from method_input_adapters.evoskill.adapter import native_skill_text
            pack = workspace / '.claude/skills'
            text = native_skill_text(pack)
            # Snapshot final content before a later ProgramManager checkout.
            selected = path / 'selected-skill.txt'
            selected.write_text(text, encoding='utf-8')
            shutil.copytree(pack, path / 'selected-pack')
            result = {'status': 'completed', 'skill': str(selected), 'loop': asdict(outcome),
                      'selected_pack': str(path / 'selected-pack'),
                      'policy': 'native upstream validation frontier; full train pool with native sampling'}
            save(path / 'result.json', result)
            return result
        finally:
            if task_bridge is not None:
                task_bridge.close()
            openai_codex_sdk.Codex = original_codex
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    result, _ = stage(output / 'methods/evoskill/optimization', operation, {'completed'})
    return result


def skillpatch(output, environment):
    from dataclasses import replace
    from method.skillpatch.patch_diagnosis.config import load_discovery_config
    from method.skillpatch.patch_diagnosis.discovery import run_discovery
    from method.skillpatch.patch_generation.config import Stage2Config
    from method.skillpatch.patch_generation.pipeline import run_stage2
    from method.skillpatch.patch_generation.source import load_patch
    from method.skillpatch.patch_consolidation.source import bind_target
    from method.skillpatch.patch_consolidation.config import ConsolidationConfig
    from method.skillpatch.patch_consolidation.pipeline import run_consolidation
    from excutor.excutor_runners.patch_sidecars import write_sidecars
    from set_up.appworld_experiments import issue_ids
    output = Path(output)
    method = output / 'methods/skillpatch'
    original = initial_skill(output)
    sources = collect(output, environment)['rows']
    diagnosis = load_discovery_config(output / 'inputs/diagnosis.toml')
    generation = Stage2Config(output / 'inputs/generation.toml')
    induction = settings(output)['skillpatch'].get('induction', 'standard')
    if induction not in {'standard', 'boundary-aware'}:
        raise ValueError('Unknown SkillPatch induction')
    boundary = induction == 'boundary-aware'
    if boundary:
        prompts = output / 'inputs/boundary_aware'
        generation = replace(generation, resolved=replace(generation.agent_config(environment),
            boundary_inductor_prompt=prompts / 'patch_inductor.md',
            boundary_proposer_prompt=prompts / 'boundary_test_proposer.md'))
    groups = {}
    for row in sources:
        folder = method / 'training' / row['id']
        result, diagnostic = stage(folder / 'diagnosis', lambda p: run_discovery(
            Path(row['source']), diagnosis, p, environment, progress=print), {'completed', 'skipped'})
        if result['status'] == 'skipped':
            if result.get('reason') != 'succeeded':
                raise ValueError('Unexpected SkillPatch diagnosis exclusion')
            continue
        for identifier in issue_ids(diagnostic):
            result, _ = stage(folder / 'issues' / identifier, lambda p: run_stage2(
                diagnostic, identifier, generation, p, environment, induction=induction, progress=print),
                {'generated', 'unpatchable', 'insufficient_evidence'})
            if result['status'] != 'generated':
                continue
            patch, source, _ = load_patch(Path(result['patch_path']))
            binding = bind_target(patch, source, 'eviskill-alfworld-initial')
            item = next(item for item in source.context.items if item.context_id == patch.target.skill_ref)
            if item.text != original or original.count(patch.target.quote) != 1:
                raise ValueError('Patch is not anchored uniquely in the shared initial Skill')
            groups.setdefault(binding['target_id'], []).append((result['patch_path'], patch))
    entries, provenance = [], []
    candidate = method / 'candidate'
    candidate.mkdir(parents=True, exist_ok=True)
    (candidate / 'SKILL.md').write_text(original, encoding='utf-8')
    for target_id, group in sorted(groups.items()):
        consolidated = None
        if len(group) > 1 and settings(output)['skillpatch']['consolidate']:
            cfg = ConsolidationConfig(output / 'inputs/consolidation.toml')
            if boundary:
                cfg = replace(cfg, resolved=replace(cfg.agent_config(environment),
                    boundary_consolidation_prompt=prompts / 'patch_consolidation.md'))
            result, folder = stage(method / 'consolidation' / target_id,
                lambda p: run_consolidation([Path(x[0]) for x in group[:-1]], Path(group[-1][0]),
                    'eviskill-alfworld-initial', cfg, p, environment, progress=print), {'proposed'})
            consolidated = read(folder / 'proposal/proposal.json')['proposal']
            provenance.append({'target_id': target_id, 'sources': [x[0] for x in group],
                               'action': consolidated['action'], 'proposal': str(folder / 'proposal/proposal.json')})
        selected = [(group[0][1], consolidated)] if consolidated and consolidated['action'] == 'merge' else [(patch, None) for _, patch in group]
        for patch, proposal in selected:
            fields = ('note', 'example') if boundary else ('when_to_use', 'how_to_interpret')
            entries.append({'entry_id': ('merged-' + target_id.replace(':', '-')) if proposal else patch.patch_id,
                'target': {'relative_path': 'SKILL.md', 'scope': patch.target.scope,
                           'quote': patch.target.quote, 'version': 'sha256:' + sha(candidate / 'SKILL.md')},
                **{field: proposal[field] if proposal else getattr(patch, field) for field in fields}})
    if entries:
        write_sidecars(candidate, entries, schema_version=2 if boundary else 1)
    save(method / 'patches.json', {'patch_count': sum(len(x) for x in groups.values()),
         'deployed_entries': len(entries), 'consolidation': provenance,
         'induction': induction,
         'policy': 'same-anchor Stage3 proposals; keep/defer preserve separate candidates; original Skill unchanged'})
    chosen = candidate if entries else None
    return {'skill': str(output / 'inputs/initial_skill/SKILL.md'),
            'patch_dir': str(chosen) if chosen else None,
            'policy': 'train Stage1/2; same-anchor Stage3; freeze final patches without validation; immutable initial Skill'}


def skillaligner_task(arguments):
    output, environment, entry = arguments
    output = Path(output)
    from openai import OpenAI
    from method.skillaligner import adapt, render_guide
    from method_input_adapters.chat_compat import ChatClient
    from excutor.alfworld_runners.runner import add_alfworld_path, make_alfworld_env_for_gamefile, parse_task_instruction
    native = read(output / 'plan.json')
    add_alfworld_path(native['alfworld_path'])
    method = output / 'methods/skillaligner'
    spec = (output / 'inputs/execution-specification.txt').read_text(encoding='utf-8')
    with OpenAI(api_key=environment['EXECUTION_API_KEY'], base_url=environment['EXECUTION_BASE_URL'],
                timeout=1800, max_retries=0) as client:
        client = ChatClient(client)
        folder = method / 'test' / entry['id']
        query_file = folder / 'query.json'
        if query_file.exists():
            query = read(query_file)['query']
        else:
            env = make_alfworld_env_for_gamefile(str(output / 'inputs/environment.yaml'), entry['task_ref']['gamefile'])
            try:
                observations, _ = env.reset()
                query = parse_task_instruction(observations[0])
            finally:
                env.close()
            save(query_file, {'query': query, 'source': 'public initial environment goal; no actions executed'})
        def operation(path):
            skills = [{'id': 'eviskill-alfworld-initial', 'name': 'ALFWorld initial skill',
                       'text': initial_skill(output)}]
            guide = adapt(query, spec, skills, path, client, model=environment['EXECUTION_MODEL'], max_tokens=4096)
            return read(path / 'result.json')
        _, adapted = stage(folder / 'adaptation', operation, {'completed'})
        guide = read(adapted / 'guide.json')
        text = render_guide(guide)
        source = execute(entry, text, folder / 'execution', environment,
                         retries=settings(output)['execution']['task_retries'])
        from method_input_adapters.archive import load_archive
        record = load_archive(source)
        return {'id': entry['id'], 'source': source, 'success': record.success, 'score': record.score}


def skillaligner(output, environment):
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    output = Path(output)
    native = read(output / 'plan.json')
    method = output / 'methods/skillaligner'
    method.mkdir(parents=True, exist_ok=True)
    jobs = [(str(output), environment, entry) for entry in partitions(output)['test']]
    workers = settings(output)['execution']['workers']
    if workers == 1:
        rows = [skillaligner_task(job) for job in jobs]
    else:
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context('spawn')) as pool:
            rows = list(pool.map(skillaligner_task, jobs))
    save(method / 'progress.json', {'completed': len(rows), 'total': native['counts']['test']})
    summary = {'status': 'completed', 'count': len(rows), 'rows': rows,
               'successes': sum(bool(row['success']) for row in rows),
               'success_rate': sum(bool(row['success']) for row in rows) / len(rows),
               'mean_score': sum(row['score'] for row in rows) / len(rows),
               'adaptation_model': environment['EXECUTION_MODEL'], 'initial_skill_sha256': native['initial_skill']['sha256'],
               'implementation': 'independent SkillAligner paper reimplementation, not author code'}
    save(method / 'test-summary.json', summary)
    return summary


def run(method, output, environment):
    output = Path(output)
    environment = {**environment, 'ALFWORLD_DATA': read(output / 'plan.json')['data_root']}
    if method == 'skillaligner':
        return skillaligner(output, environment)
    if method == 'no-skill':
        selected = {'skill': None, 'policy': 'no training or Skill injection'}
    else:
        selected = {'evoskill': evoskill, 'trace2skill': trace2skill,
                    'skillopt': skillopt, 'skillpatch': skillpatch}[method](output, environment)
    folder = output / 'methods' / method
    save(folder / 'selected.json', selected)
    text = Path(selected['skill']).read_text(encoding='utf-8') if selected['skill'] else None
    if selected.get('skill_dir'):
        # The shared bridge's native rendering also delivers textual references.
        skill_dir = Path(selected['skill_dir'])
        for reference in sorted(skill_dir.rglob('*')):
            if reference.is_symlink():
                raise ValueError('Skill references cannot be symlinks')
            if reference.is_file() and reference != skill_dir / 'SKILL.md':
                if reference.suffix.lower() not in {'.md', '.txt'}:
                    raise ValueError('Native ALFWorld does not provide executable Skill resources')
                text += f'\n\n--- Skill reference: {reference.relative_to(skill_dir).as_posix()} ---\n' + reference.read_text(encoding='utf-8')
    summary = evaluate(partitions(output)['test'], text, folder / 'test', environment,
                       patch_dir=selected.get('patch_dir'), **execution_options(output))
    save(folder / 'test-summary.json', summary)
    return summary
