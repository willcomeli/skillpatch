"""Independent upstream EvoSkill, then Boundary-Aware SkillPatch on frozen Tasks.

This is experiment orchestration: method loops, prompts, patch induction and
consolidation remain in their existing implementations. The existing BenchFlow
executor backend and approved run-local preparation policies are reused.
"""

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, FIRST_COMPLETED, wait
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from dataclasses import asdict, replace
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from . import experiment as exp
from excutor.executor_adapter.models import RunRequest
from excutor.executor_adapter.storage import hash_manifest, json_digest

ROOT = Path(__file__).resolve().parents[2]
EVOSKILL_COMMIT = '36f6f04952293d7054145550c2b9f0b0411bff1c'
MERGED_COMMIT = 'ee5f5a8261dcc5e3ed26f27ef886e2523ad88d4f'
METHODS = ('evoskill', 'skillpatch_boundary')
REMOVED_METHOD_INPUT_FIELDS = ('terminal_trajectory_complete',)
BACKFILL = 'TRACE2SKILL_REMAINING_FAILURE_BACKFILL_REQUESTED_20261118.json'
PREPARATION_CONTINUATION = 'TRACE2SKILL_TLS_PREPARATION_CONTINUATION_REQUESTED_20261119.json'
PROTOCOL = 'EVOSKILL_SINGLE_TASK_PROTOCOL_CONFIRMED_20261118.json'


def alive(pid):
    result = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='], capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and 'Z' not in result.stdout


def run_git(workspace, *args):
    return subprocess.run(['git', '-C', str(workspace), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def read_request(path):
    fields = exp.read(path)
    fields['task_dir'] = Path(fields['task_dir'])
    fields['skills_dir'] = Path(fields['skills_dir']) if fields.get('skills_dir') else None
    fields['bench_command'] = tuple(fields['bench_command'])
    return RunRequest(**fields)


def settings(run):
    launch = exp.read(run.with_suffix('.launcher.json'))
    command = launch['command']
    config = Path(command[command.index('--config') + 1])
    env_file = Path(command[command.index('--env-file') + 1])
    _, tasks, native, optimizer, environment = exp.load_settings(config, exp.load_environment(env_file))
    if optimizer.harness != 'codex':
        raise ValueError('This experiment requires the Codex method harness')
    policy = exp.read(run / PROTOCOL)
    if (policy['status'] != 'confirmed' or policy['score_mode'] != 'soft'
            or policy['max_iterations'] != 5 or policy['task_concurrency'] != 10
            or policy.get('final_score_policy') not in {'reuse_selected_official_score', 'independent_replay'}):
        raise ValueError('Missing the confirmed same-task, normalized-score protocol')
    if policy.get('method_materials_removed_fields') != list(REMOVED_METHOD_INPUT_FIELDS):
        raise ValueError('Method-material audit-field policy differs from the confirmed choice')
    if run_git(ROOT / 'method/evoskill', 'rev-parse', 'HEAD') != EVOSKILL_COMMIT:
        raise ValueError('EvoSkill differs from the pinned upstream version')
    if run_git(ROOT / 'method/evoskill', 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError('Upstream EvoSkill code has local changes')
    if run_git(ROOT, 'rev-parse', 'HEAD') != MERGED_COMMIT:
        raise ValueError('Expected the reviewed Boundary-Aware merge checkout')
    source = exp.read(run / 'result.json')
    names = [task.name for task in tasks]
    if len(names) != 87 or set(names) != set(source['baselines']):
        raise ValueError('The continuation must cover the same 87 original Tasks')
    if any(row['status'] != 'completed' for row in source['baselines'].values()):
        raise ValueError('Every original baseline must have an official score')
    return source, native, optimizer, environment


def baseline_binding(run, name, record):
    baseline = Path(record['source']).resolve(strict=True)
    if exp.tree_hashes(baseline) != record['hashes']:
        raise ValueError('Frozen baseline changed: ' + name)
    raw = exp.read(baseline / 'result.json')
    reference = Path(raw['prepared']['skills_dir']).resolve(strict=True)
    request = read_request(baseline / 'request.json')
    if raw['prepared']['skill_digest'] != hash_manifest(exp.tree_hashes(reference)):
        raise ValueError('The original reference Skill pack changed')
    # Start from the *prepared* native Task, which also retains already approved
    # architecture/dependency/verifier exceptions. Do not inject Task budgets.
    request = replace(request, task_dir=Path(raw['prepared']['task_dir']), skills_dir=reference)
    old_wrapper = run.parents[2] / 'scripts/skillsbench/bench.py'
    shim = run / 'bench_tls_step_retry.py'
    if request.bench_command[1] != str(old_wrapper) or not shim.is_file():
        raise ValueError('Unexpected original BenchFlow transport command')
    request = replace(request, bench_command=(request.bench_command[0], str(shim), *request.bench_command[2:]))
    if request.task_dir.name != name:
        raise ValueError('Native Task identity changed')
    return baseline, reference, request


def configured_codex(workspace, output, optimizer, environment):
    """Configure only the worker's public SDK endpoint and private Codex home."""
    import openai_codex_sdk
    from .method_http_relay import method_relay
    from contextlib import contextmanager

    @contextmanager
    def configure():
        native = openai_codex_sdk.Codex
        with method_relay(optimizer.base_url, output / 'method-http-retries.jsonl') as relay:
            codex_home = output / 'codex-home'
            codex_home.mkdir(exist_ok=True)
            provider = dict(name='Experiment method endpoint', base_url=relay,
                            env_key=optimizer.api_key_env, wire_api='responses', requires_openai_auth=False)
            inline = '{ ' + ', '.join(key + ' = ' + json.dumps(value) for key, value in provider.items()) + ' }'
            (codex_home / 'config.toml').write_text(
                'model_provider = "experiment_method"\ncli_auth_credentials_store = "ephemeral"\n'
                '[model_providers]\nexperiment_method = ' + inline + '\n', encoding='utf-8')
            child = {**os.environ, **environment, 'CODEX_HOME': str(codex_home),
                     'OPENAI_API_KEY': environment[optimizer.api_key_env]}

            class ConfiguredCodex(native):
                def __init__(self, options=None):
                    super().__init__({**(options or {}), 'api_key': environment[optimizer.api_key_env],
                                      'base_url': relay, 'env': child,
                                      'codex_path_override': shutil.which('codex')})

                def start_thread(self, options=None):
                    return super().start_thread({**(options or {}), 'sandbox_mode': 'workspace-write',
                        'approval_policy': 'never', 'skip_git_repo_check': True,
                        'working_directory': str(workspace)})

            previous = os.environ.get('OPENAI_API_KEY')
            os.environ['OPENAI_API_KEY'] = environment[optimizer.api_key_env]
            openai_codex_sdk.Codex = ConfiguredCodex
            try:
                yield
            finally:
                openai_codex_sdk.Codex = native
                if previous is None:
                    os.environ.pop('OPENAI_API_KEY', None)
                else:
                    os.environ['OPENAI_API_KEY'] = previous

    return configure()


def snapshot_program_pack(workspace, output):
    """Keep SkillsBench pack-level reference files/licenses beside Skill folders."""
    from excutor.executor_adapter.skillsbench import _tree_state
    source = Path(workspace) / '.claude/skills'
    before = _tree_state(source)
    shutil.copytree(source, output, symlinks=True)
    if _tree_state(source) != before or _tree_state(output) != before:
        raise ValueError('Active Skill pack changed during snapshot')
    return before[0]


def without_audit_field(value):
    """Copy method materials without the user-rejected native audit field."""
    if isinstance(value, dict):
        return {key: without_audit_field(item) for key, item in value.items()
                if key not in REMOVED_METHOD_INPUT_FIELDS}
    if isinstance(value, list):
        return [without_audit_field(item) for item in value]
    return value


@contextmanager
def diagnosis_material_filter():
    from method_input_adapters.skillpatch.adapter import skillsbench
    original = skillsbench._sanitize

    def sanitize(value, *args, **kwargs):
        # Native canonical-event equality and source-hash checks run before
        # this presentation function. Do not edit the original archive.
        return original(without_audit_field(value), *args, **kwargs)

    skillsbench._sanitize = sanitize
    try:
        yield
    finally:
        skillsbench._sanitize = original


@contextmanager
def evoskill_material_filter():
    from method_input_adapters.evoskill import adapter
    original = adapter.load_archive

    def method_archive(source):
        archive = original(source)
        conversation = []
        for row in archive.conversation:
            clean = without_audit_field(row)
            if isinstance(row, dict) and isinstance(row.get('event'), dict) and isinstance(row.get('content'), str):
                try:
                    content = json.loads(row['content'])
                except ValueError:
                    content = None
                if content == row['event']:
                    clean['content'] = json.dumps(clean['event'], ensure_ascii=False)
            conversation.append(clean)
        return replace(archive, conversation=conversation)

    adapter.load_archive = method_archive
    try:
        yield
    finally:
        adapter.load_archive = original


def diagnosis_context(source):
    """Honor the approved formally scored Agent-timeout protocol in Stage 1."""
    from method_input_adapters.skillpatch import build_diagnosis_context
    from method_input_adapters.archive import is_scored_agent_timeout, load_archive
    with diagnosis_material_filter():
        context = build_diagnosis_context(source)
    raw = exp.read(Path(source) / 'result.json')
    if is_scored_agent_timeout(raw):
        official = load_archive(source)
        context.task_succeeded = official.score == 1
        context.evolution_eligibility = 'succeeded' if official.score == 1 else 'eligible'
        context.eligibility_reason = 'official_verifier_reward_after_native_agent_deadline'
        # Preserve the archived timeout/error caveats and all observed events.
        # The user approved optimizing these formally scored Task trajectories.
    return context


@contextmanager
def skillsbench_pack_snapshots():
    # The generic adapter assumes only Skill directories at the pack root.
    # These frozen SkillsBench packs also contain reference.md and licenses.
    # Replace just snapshot transport within this Task; upstream stays intact.
    from method_input_adapters.evoskill import adapter
    original = adapter.snapshot_skills
    adapter.snapshot_skills = snapshot_program_pack
    try:
        yield
    finally:
        adapter.snapshot_skills = original


def optimize_evoskill(baseline, reference, request, output, environment, optimizer, *, final_score_policy):
    from method_input_adapters.evoskill.adapter import SharedExecutionAdapter, GROUND_TRUTH, archive_trace
    from method_input_adapters.evoskill.upstream import load_module
    harness = load_module('harness')
    harness.set_sdk('codex')
    loop_module = load_module('loop')
    schemas = load_module('schemas')
    proposer = load_module('agent_profiles.skill_proposer').get_skill_proposer_options
    generator = load_module('agent_profiles.skill_generator').get_skill_generator_options
    manager_class = load_module('registry').ProgramManager
    name = request.task_dir.name
    workspace = output / 'program-workspace'
    workspace.mkdir()
    shutil.copytree(reference, workspace / '.claude/skills')
    run_git(workspace, 'init', '--initial-branch=initial')
    run_git(workspace, 'config', 'user.name', 'SkillPatch experiment')
    run_git(workspace, 'config', 'user.email', 'experiment@localhost')
    (workspace / '.gitignore').write_text('.evoskill/\n.agents/\n.cache/\n')
    run_git(workspace, 'add', '.')
    run_git(workspace, 'add', '--force', '.claude/skills')
    run_git(workspace, 'commit', '-m', 'Original reference Skill pack')
    task_config = output / 'task.toml'
    task_config.write_text('[task]\nbenchmark = "skillsbench"\n')
    entry = dict(id=name, split='train', task_type=name, task_ref={'task_id': name}, config=str(task_config))
    original_hashes = exp.tree_hashes(reference)
    frozen = exp.tree_hashes(baseline)
    ledger = {}
    selection_archives = {}

    class Bridge:
        def run(self, row, text, folder, *, skill_pack):
            if row['id'] != name:
                raise ValueError('EvoSkill requested another Task')
            source = exp.execute(replace(request, skills_dir=skill_pack), folder, environment)
            ledger['last_source'] = source
            return source

    class SingleTaskAdapter(SharedExecutionAdapter):
        def data(self):
            # Explicit user-approved within-Task selection, not a held-out split.
            return {name: [(name, GROUND_TRUTH)]}, [(name, GROUND_TRUTH, name)], []

        def _run(self, question):
            if exp.tree_hashes(baseline) != frozen:
                raise ValueError('Shared baseline changed during EvoSkill')
            if exp.tree_hashes(workspace / '.claude/skills') != original_hashes:
                return super()._run(question)
            folder = self.output / ('execution-' + uuid4().hex)
            folder.mkdir()
            hashes = snapshot_program_pack(workspace, folder / 'skills')
            trace, archive = archive_trace(baseline, model=self.model)
            self._receipts[trace.output.final_answer] = (question, archive.score)
            ledger['last_source'] = baseline
            exp.write_json(folder / 'trace.json', trace.model_dump(mode='json'))
            exp.write_json(folder / 'receipt.json', dict(task=entry, score_mode='soft',
                official_success=archive.success, official_score=archive.score,
                receipt=trace.output.final_answer, skill_hashes=hashes, source=str(baseline),
                reference_reused=True, selection_protocol='same_task_not_independent_validation'))
            return trace

    adapter = SingleTaskAdapter([entry], Bridge(), workspace, output / 'executions',
                               model=request.model, score_mode='soft', concurrency=1)
    config = loop_module.LoopConfig()
    exp.write_json(output / 'method-config.json', dict(upstream_commit=EVOSKILL_COMMIT,
        loop=asdict(config), execution_concurrency_per_task=1, score_mode='soft',
        selection_protocol='same_task_not_independent_validation', method_harness='codex',
        method_model=optimizer.model, method_session_timeout_sec=1800,
        removed_method_input_fields=list(REMOVED_METHOD_INPUT_FIELDS),
        reference_hashes=original_hashes, native_trace_cache='bypassed by shared execution adapter'))
    agents = loop_module.LoopAgents(base=adapter,
        skill_proposer=harness.Agent(lambda: proposer(model=optimizer.model, project_root=str(workspace)),
                                    schemas.SkillProposerResponse, timeout_seconds=1800),
        skill_generator=harness.Agent(lambda: generator(model=optimizer.model, project_root=workspace),
                                     schemas.ToolGeneratorResponse, timeout_seconds=1800),
        prompt_proposer=None, prompt_generator=None)
    manager = manager_class(cwd=workspace)

    def event(kind, data):
        with (output / 'events.jsonl').open('a') as stream:
            stream.write(json.dumps(dict(at=exp.now(), kind=kind, data=data)) + '\n')

    loop = adapter.build_loop(config, agents, manager, on_event=event)
    native_evaluate = loop._evaluate

    async def evaluate(data):
        score = await native_evaluate(data)
        selection_archives[manager.get_current_name()] = dict(source=str(ledger['last_source']),
            official_score=score, skill_hashes=exp.tree_hashes(workspace / '.claude/skills'))
        exp.write_json(output / 'selection-archives.json', selection_archives)
        return score

    loop._evaluate = evaluate
    with configured_codex(workspace, output, optimizer, environment), skillsbench_pack_snapshots(), evoskill_material_filter():
        evolved = asyncio.run(loop.run())
    exp.write_json(output / 'evolution-result.json', asdict(evolved))
    manager.switch_to(evolved.best_program)
    pack = output / 'candidate_pack'
    snapshot_program_pack(workspace, pack)
    if final_score_policy == 'reuse_selected_official_score':
        selected = selection_archives[evolved.best_program]
        if (selected['skill_hashes'] != exp.tree_hashes(pack)
                or selected['official_score'] != evolved.best_score):
            raise ValueError('Selected Skill pack differs from its official selection evaluation')
        candidate = Path(selected['source'])
    elif final_score_policy == 'independent_replay':
        candidate = exp.execute(replace(request, skills_dir=pack), output / 'source_replay', environment)
    else:
        raise ValueError('EvoSkill final scoring protocol must be explicitly confirmed')
    return dict(status='completed', candidate_pack=str(pack), selected_program=evolved.best_program,
                final_score_policy=final_score_policy,
                optimization=asdict(evolved), skill_changed=exp.tree_hashes(pack) != original_hashes,
                comparison=exp.comparison(baseline, candidate))


def optimize_boundary(baseline, reference, request, output, environment, optimizer):
    from harness.agent_client import AgentConfig
    from method.skillpatch.config import DiscoveryConfig, StageAgentConfig
    from method.skillpatch.patch_diagnosis.discovery import run_discovery
    from method.skillpatch.patch_generation.config import Stage2Config
    from method.skillpatch.patch_generation.pipeline import run_stage2
    from method.skillpatch.patch_generation.source import load_diagnosis, load_patch
    from method.skillpatch.patch_generation.models import NoteExamplePatch, NOTE_EXAMPLE_FORMAT, FindingIssue
    from method.skillpatch.patch_consolidation.config import ConsolidationConfig
    from method.skillpatch.patch_consolidation.pipeline import run_consolidation
    from method.skillpatch.patch_consolidation.patch_consolidation import validate_proposal
    from method.skillpatch.patch_consolidation.source import bind_target
    from excutor.excutor_runners.patch_sidecars import write_sidecars, NOTE_EXAMPLE_SIDECAR_VERSION
    from .method_http_relay import method_relay

    original_hashes = exp.tree_hashes(reference)
    pack = output / 'candidate_pack'
    shutil.copytree(reference, pack)
    issues = []
    selections = []
    with method_relay(optimizer.base_url, output / 'method-http-retries.jsonl') as relay:
        agent = AgentConfig(model=optimizer.model, base_url=relay,
                            api_key_env=optimizer.api_key_env, harness='codex', timeout_sec=1800)
        diagnosis_config = DiscoveryConfig(agent, ROOT / 'prompts/skillpatch/discovery.md')
        generation_config = Stage2Config(ROOT / 'configs/skillpatch-generation.toml',
            StageAgentConfig(agent, ROOT / 'prompts/skillpatch/patch_generation.md'))
        consolidation_config = ConsolidationConfig(ROOT / 'configs/skillpatch-consolidation.toml',
            StageAgentConfig(agent, ROOT / 'prompts/skillpatch/patch_consolidation.md'))
        diagnosis = output / 'diagnosis'
        diagnosed = run_discovery(baseline, diagnosis_config, diagnosis, environment,
                                 input_builder=diagnosis_context)
        if diagnosed['status'] == 'cancelled':
            raise KeyboardInterrupt
        if diagnosed['status'] not in {'completed', 'skipped'}:
            raise ValueError('Boundary-Aware diagnosis failed; see ' + str(diagnosis / 'result.json'))
        groups = {}
        if diagnosed['status'] == 'completed':
            archive = load_diagnosis(diagnosis)
            for index, issue_id in enumerate(archive.issue_ids, 1):
                source = archive.select(issue_id)
                if source.conflict.target is None or isinstance(source.conflict, FindingIssue):
                    issues.append(dict(issue_id=issue_id, status='unanchored'))
                    continue
                folder = output / 'issues' / f'{index:06d}'
                generated = run_stage2(archive, issue_id, generation_config, folder, environment,
                                       induction='boundary-aware')
                issues.append(dict(issue_id=issue_id, status=generated['status'], generation=str(folder)))
                if generated['status'] in {'unpatchable', 'insufficient_evidence'}:
                    continue
                if generated['status'] != 'generated':
                    raise ValueError('Boundary-Aware induction failed; see ' + str(folder / 'result.json'))
                patch_path = Path(generated['patch_path'])
                patch, source, _ = load_patch(patch_path)
                if not isinstance(patch, NoteExamplePatch):
                    raise ValueError('Expected native Boundary-Aware Note/Example patch')
                declaration = Path(patch.target.skill_id)
                owner = declaration.parent.name
                if not (reference / owner / 'SKILL.md').is_file():
                    raise ValueError('Patch refers to an unknown original Skill')
                binding = bind_target(patch, source, owner)
                original = reference / owner / binding['relative_path']
                if not original.is_file() or exp.sha256_file(original) != patch.target.version:
                    raise ValueError('Patch does not bind the original reference Skill version')
                group = groups.setdefault(binding['target_id'], dict(owner=owner, binding=binding, patches=[]))
                group['patches'].append((patch, patch_path))
        entries_by_skill = {}
        for index, group in enumerate(groups.values(), 1):
            rows, binding, owner = group['patches'], group['binding'], group['owner']
            target = {field: binding[field] for field in ('relative_path', 'scope', 'quote')}
            target['version'] = rows[0][0].target.version
            ids = [patch.patch_id for patch, _ in rows]
            action = 'singleton'
            proposal = None
            if len(rows) > 1:
                folder = output / 'consolidation' / f'{index:06d}'
                state = run_consolidation([path for _, path in rows[:-1]], rows[-1][1], owner,
                                          consolidation_config, folder, environment)
                if state['status'] != 'proposed':
                    raise ValueError('Boundary-Aware consolidation failed; see ' + str(folder / 'result.json'))
                record = exp.read(folder / 'proposal/proposal.json')
                proposal = validate_proposal(record['proposal'], patch_format=NOTE_EXAMPLE_FORMAT)
                if record['target_binding'] != binding or record.get('patch_format') != NOTE_EXAMPLE_FORMAT:
                    raise ValueError('Consolidation target or format differs from generated patches')
                action = proposal['action']
            if action == 'merge':
                digest = json_digest(dict(target_id=binding['target_id'], sources=ids, proposal=proposal))
                entries = [dict(entry_id='M' + digest.split(':')[1][:16], target=target,
                                note=proposal['note'], example=proposal['example'])]
            else:
                # Native Stage 3 bundle policy retains original entries for
                # non-merge proposals. There is no added validation score gate.
                entries = [dict(entry_id=patch.patch_id, target=target, note=patch.note, example=patch.example)
                           for patch, _ in rows]
            entries_by_skill.setdefault(owner, []).extend(entries)
            selections.append(dict(skill=owner, target_id=binding['target_id'], action=action,
                                   source_patch_ids=ids, entry_ids=[row['entry_id'] for row in entries]))
        for owner, entries in entries_by_skill.items():
            write_sidecars(pack / owner, entries, schema_version=NOTE_EXAMPLE_SIDECAR_VERSION)
    exp.write_json(output / 'bundle_receipt.json', dict(induction='boundary-aware', rounds=1,
        removed_method_input_fields=list(REMOVED_METHOD_INPUT_FIELDS),
        original_reference_hashes=original_hashes, candidate_hashes=exp.tree_hashes(pack),
        issues=issues, groups=selections, independent_validation=False,
        entry_count=sum(len(rows) for rows in entries_by_skill.values())))
    candidate = exp.execute(replace(request, skills_dir=pack), output / 'source_replay', environment)
    return dict(status='completed', candidate_pack=str(pack), issues=issues, groups=selections,
                optimization_status=diagnosed['status'], skill_changed=exp.tree_hashes(pack) != original_hashes,
                comparison=exp.comparison(baseline, candidate))


def worker(run, method, name, baseline_record, folder, optimizer, environment, final_score_policy, expected_sources):
    run, folder = Path(run), Path(folder)
    sys.path.insert(0, str(run / 'continuation-dependencies'))
    folder.mkdir(parents=True, exist_ok=False)
    exp.write_json(folder / 'worker.json', dict(pid=os.getpid(), started_at=exp.now(), method=method, task=name))
    secrets = exp.secret_values(environment)
    try:
        with (folder / 'method.log').open('a') as log, redirect_stdout(log), redirect_stderr(log):
            if source_fingerprint(run) != expected_sources:
                raise ValueError('Method source differs from the frozen continuation plan')
            baseline, reference, request = baseline_binding(run, name, baseline_record)
            implementation = optimize_evoskill if method == 'evoskill' else optimize_boundary
            extra = ({'final_score_policy': final_score_policy}
                     if method == 'evoskill' else {})
            result = implementation(baseline, reference, request, folder, environment, optimizer, **extra)
            if exp.tree_hashes(baseline) != baseline_record['hashes']:
                raise ValueError('Shared reference trajectory changed')
    except Exception as error:
        result = exp._failure(error, secrets)
    result.update(method=method, task=name, output=str(folder), finished_at=exp.now())
    result = exp.redact(result, secrets)
    exp.write_json(folder / 'result.json', result)
    return result


def source_fingerprint(run=None):
    paths = [Path(__file__), Path(__file__).with_name('method_http_relay.py')]
    paths += sorted((ROOT / 'method/skillpatch').rglob('*.py'))
    paths += sorted((ROOT / 'method_input_adapters/evoskill').glob('*.py'))
    paths += sorted((ROOT / 'prompts/skillpatch').rglob('*.md'))
    result = {str(path.relative_to(ROOT)): exp.sha256_file(path) for path in paths}
    if run is not None:
        for name in ('bench_tls_step_retry.py', 'bench_download_integrity_retry.py'):
            result['@parent_run/' + name] = exp.sha256_file(Path(run) / name)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    run, output = args.run_dir.resolve(strict=True), args.output.resolve()
    if not output.is_relative_to(run):
        raise ValueError('Continuation must retain parent-run preparation policies')
    source, native, optimizer, environment = settings(run)
    names = sorted(source['baselines'])
    for name in names:
        baseline_binding(run, name, source['baselines'][name])
    plan = dict(methods=list(METHODS), task_names=names, baselines=source['baselines'],
        concurrency=10, execution_model=native.model, method_model=optimizer.model, method_harness='codex',
        source_checkout=str(ROOT), merged_commit=MERGED_COMMIT, evoskill_commit=EVOSKILL_COMMIT,
        protocol=exp.read(run / PROTOCOL), source_hashes=source_fingerprint(run),
        dependency='openai-codex-sdk==0.1.11', boundary_rounds=1,
        original_pack_per_method=True, task_budgets='native plus already approved parent-run exceptions')
    if args.check:
        print(dict(validated=True, tasks=len(names), methods=list(METHODS), concurrency=10,
                   score_mode='soft', evoskill_iterations=5, boundary_rounds=1,
                   task_agent_runs=0, method_calls=0))
        return
    output.mkdir(parents=True, exist_ok=True)
    lock = (output / '.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if (output / 'plan.json').exists():
        if exp.read(output / 'plan.json') != json.loads(json.dumps(plan, default=str)):
            raise ValueError('Continuation settings differ from the frozen plan')
    else:
        exp.write_json(output / 'plan.json', plan)
    state_path = output / 'result.json'
    state = exp.read(state_path) if state_path.exists() else dict(status='waiting', phase='trace2skill_backfill',
        started_at=exp.now(), methods={}, active=[], queued=names)
    state['pid'] = os.getpid()

    def save():
        state['updated_at'] = exp.now()
        state['counts'] = {method: dict(Counter(value['status'] for key, value in state['methods'].items()
                                              if key.startswith(method + '/'))) for method in METHODS}
        exp.write_json(state_path, state)

    while (exp.read(run / BACKFILL)['status'] != 'completed'
           or ((run / PREPARATION_CONTINUATION).exists()
               and exp.read(run / PREPARATION_CONTINUATION)['status'] != 'completed')):
        save()
        time.sleep(30)
    if source_fingerprint(run) != plan['source_hashes']:
        raise ValueError('Method source changed while waiting; review before activation')
    # Only the old backfill owns the old result. Its terminal marker is the
    # handoff; new results stay in this separate continuation run.
    state['status'] = 'running'
    save()
    for method in METHODS:
        state['phase'] = method
        remaining = [name for name in names if method + '/' + name not in state['methods']]
        state['active'] = []
        state['queued'] = remaining.copy()
        save()
        with ProcessPoolExecutor(max_workers=10, mp_context=multiprocessing.get_context('spawn'),
                                 max_tasks_per_child=1) as pool:
            futures = {}
            while remaining or futures:
                while remaining and len(futures) < 10:
                    name = remaining.pop(0)
                    task = output / method / name
                    saved = sorted(task.glob('attempt-*/result.json'))
                    if saved:
                        # Crash after a completed output but before aggregation.
                        state['methods'][method + '/' + name] = exp.read(saved[-1])
                        continue
                    attempts = sorted(task.glob('attempt-*'))
                    for attempt in attempts:
                        owner = attempt / 'worker.json'
                        if owner.exists() and alive(exp.read(owner)['pid']):
                            raise ValueError('An earlier Task worker is still running: ' + name)
                    folder = task / f'attempt-{len(attempts) + 1:04d}'
                    future = pool.submit(worker, run, method, name, source['baselines'][name], folder, optimizer, environment,
                                         plan['protocol']['final_score_policy'], plan['source_hashes'])
                    futures[future] = name
                    state['active'].append(name)
                state['queued'] = remaining.copy()
                save()
                if not futures:
                    break
                done, _ = wait(futures, timeout=30, return_when=FIRST_COMPLETED)
                for future in done:
                    name = futures.pop(future)
                    try:
                        result = future.result()
                    except Exception as error:
                        result = exp._failure(error, exp.secret_values(environment))
                    state['methods'][method + '/' + name] = result
                    state['active'].remove(name)
                save()
    state.update(status='completed' if all(row['status'] == 'completed' for row in state['methods'].values())
                 else 'completed_with_errors', phase='finished', active=[], queued=[], finished_at=exp.now())
    save()


if __name__ == '__main__':
    main()
