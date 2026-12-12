"""Freeze experiment inputs and wire v4 to the existing dataset executors."""
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path
import json
import time
from .config import ROOT, Settings, settings, resolve
from .schemas import RolloutTrace, SkillDocument, digest, EVIDENCE_VERSION
from .skill import load_skill, strip_patches
from .artifacts import atomic_write, encode, read_json, write_once
from .execution import NativeTaskExecutor, ProbeExecutor, UnscoredExecutionError, file_hash, load_saved_native_config, read_native_trace

def effective_native(config, environment):
    data = json.loads(json.dumps(asdict(config), default=str))
    for key in ("tasks_path", "skill_path", "output_root"):
        data.pop(key)
    data["runner_options"] = dict(data["runner_options"])
    data["runner_options"].pop("server_port_start", None)
    data["base_url"] = config.base_url or environment.get(config.base_url_env)
    data["stream"] = str(environment.get("EXECUTION_STREAM", "false")).lower() in {"true", "1", "yes"}
    return data


def _identity(ref, benchmark):
    return ((ref["task"], ref["variation_idx"]) if benchmark == "scienceworld" else ref["task_id"])


def prepare(config_path, trajectory_manifest, output, test_manifest=None):
    from method.skillpatch.config import load_discovery_config
    from set_up.environment import load_environment, redact, secret_values
    from set_up.native_config import load_native_config
    config_path, output = Path(config_path).resolve(strict=True), Path(output).resolve()
    cfg = settings(config_path)
    if cfg.benchmark not in {"scienceworld", "appworld"}:
        raise ValueError("v4 experiment supports ScienceWorld and AppWorld")
    if (output / "plan.json").exists():
        plan = verify_plan(output)
        if plan["config_path"] != str(config_path) or (trajectory_manifest and
                plan["trajectory_manifest"] != str(Path(trajectory_manifest).resolve())) or (test_manifest and
                plan['test_manifest'] != str(Path(test_manifest).resolve())):
            raise ValueError("Frozen v4 experiment selection changed")
        return plan
    if trajectory_manifest is None:
        raise ValueError("First preparation requires --trajectory-manifest")
    manifest_path = Path(trajectory_manifest).resolve(strict=True)
    if output.is_relative_to(manifest_path.parent) or manifest_path.parent.is_relative_to(output):
        raise ValueError("v4 output must be separate from the source training archive")
    execution_env_path = resolve(config_path, cfg.models.execution_env_file)
    method_env_path = resolve(config_path, cfg.models.method_env_file)
    execution_env, method_env = load_environment(execution_env_path), load_environment(method_env_path)
    base_config_path = resolve(config_path, cfg.models.execution_config)
    base = load_native_config(base_config_path, execution_env)
    if base.benchmark != cfg.benchmark or base.skill_path is None:
        raise ValueError("Expected the dataset's original Skill execution configuration")
    agent_config_path = resolve(config_path, cfg.models.method_config)
    agent = load_discovery_config(agent_config_path, environment=method_env)
    manifest = read_json(manifest_path)
    if manifest.get("benchmark") != cfg.benchmark or not manifest.get("rows"):
        raise ValueError("Expected a nonempty frozen training trajectory manifest")
    skill_path = Path(manifest["initial_skill"]["path"]).resolve(strict=True)
    if file_hash(skill_path) != manifest["initial_skill"]["sha256"]:
        raise ValueError("Original training Skill changed")
    skill = load_skill(skill_path, cfg.benchmark + "-initial")
    if base.skill_path.read_bytes() != skill.raw_text.encode("utf-8"):
        raise ValueError("Configured initial Skill differs from the frozen training Skill")
    sources = {}

    def pin(path):
        path = Path(path).resolve(strict=True)
        sources[str(path)] = file_hash(path)

    train_refs = read_json(base.tasks_path)
    tests_path = Path(test_manifest).resolve(strict=True) if test_manifest else resolve(config_path, cfg.test_manifest)
    tests = read_json(tests_path)
    expected = len(tests) if isinstance(tests, list) else 0
    if not isinstance(tests, list) or not tests:
        raise ValueError(f"Expected the complete {expected}-task test manifest")
    if any(ref.get("split") != "train" for ref in train_refs):
        raise ValueError("Training manifest contains non-train tasks")
    expected_split = "test" if cfg.benchmark == "scienceworld" else "test_normal"
    if any(ref.get("split") != expected_split for ref in tests):
        raise ValueError("Held-out manifest has an unexpected split")
    if len({r["task_id"] for r in tests}) != len(tests):
        raise ValueError("Duplicate test tasks")
    if {_identity(r, cfg.benchmark) for r in train_refs} & {_identity(r, cfg.benchmark) for r in tests}:
        raise ValueError("Training and test tasks overlap")
    by_id = {r["task_id"]: r for r in train_refs}
    if len(by_id) != len(train_refs):
        raise ValueError('Duplicate training task references')
    traces, selected_refs, instructions, seen_traces = [], [], {}, set()
    source_budgets = Counter()
    for row in manifest["rows"]:
        task_id = row["task_id"]
        if task_id not in by_id:
            raise ValueError("Training evidence is outside configured train")
        source = Path(row["source"]).resolve(strict=True)
        if file_hash(source) != row["sha256"]:
            raise ValueError("Original training trajectory changed")
        trace = read_native_trace(source, cfg.benchmark, skill.skill_id, skill.raw_text, task_ref=by_id[task_id])
        if trace.feedback.source_path:
            pin(trace.feedback.source_path)
        if trace.success != row["success"] or trace.score != row["score"]:
            raise ValueError("Training score differs from the frozen manifest")
        source_config = source.parent.parent / "config.json"
        source_settings = effective_native(load_saved_native_config(source_config), execution_env)
        current_settings = effective_native(base, execution_env)
        source_max_tokens = row.get("source_max_tokens", base.max_tokens)
        if type(source_max_tokens) is not int or source_max_tokens < 0:
            raise ValueError("Declared source_max_tokens must be a nonnegative integer")
        current_settings["max_tokens"] = source_max_tokens
        if source_settings != current_settings:
            raise ValueError("Source training execution settings differ from selected base configuration")
        source_budgets[source_max_tokens] += 1
        if trace.trace_id in seen_traces:
            raise ValueError("Duplicate source trajectory")
        seen_traces.add(trace.trace_id)
        if task_id in instructions and instructions[task_id] != digest(trace.task_query):
            raise ValueError("One task ID refers to different instructions")
        traces.append(trace)
        if task_id not in instructions:
            selected_refs.append(by_id[task_id])
        instructions[task_id] = digest(trace.task_query)
        for p in (source, source_config, source.parent.parent / "input/tasks.json",
                  source.parent.parent / "input/SKILL.md"):
            pin(p)
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    inputs = output / "inputs"
    inputs.mkdir(exist_ok=True)
    initial = inputs / "initial_skill/SKILL.md"
    initial.parent.mkdir(exist_ok=True)
    if initial.exists() and initial.read_bytes() != skill.raw_text.encode("utf-8"):
        raise ValueError("Original Skill snapshot changed")
    if not initial.exists():
        initial.write_bytes(skill.raw_text.encode("utf-8"))
    write_once(inputs / "skill.json", skill)
    write_once(inputs / "train_traces.json", [t.model_dump(mode="json") for t in traces])
    write_once(inputs / "train_tasks.json", selected_refs)
    write_once(inputs / "test_tasks.json", tests)
    write_once(inputs / "train_instruction_digests.json", instructions)
    actual = replace(base, max_tokens=cfg.execution.max_tokens, skill_path=initial,
                     tasks_path=inputs / "train_tasks.json", output_root=output,
                     runner_options={**base.runner_options, "server_port_start": cfg.execution.train_port})
    execution_env = {**execution_env, "EXECUTION_STREAM": str(cfg.execution.stream).lower()}
    write_once(inputs / "execution.json", json.loads(json.dumps(asdict(actual), default=str)))
    write_once(inputs / "method_agent.json", asdict(agent.agent))
    write_once(inputs / "method_config.json", cfg)
    for p in (config_path, base_config_path, base.tasks_path, base.skill_path, tests_path,
              manifest_path, skill_path, agent_config_path):
        pin(p)
    for p in Path(__file__).parent.rglob("*.py"):
        pin(p)
    for p in (ROOT / "harness/agent_client.py", ROOT / "method/skillpatch/session.py",
              ROOT / "set_up/native_config.py", ROOT / "excutor/runner_common/launcher.py",
              ROOT / f"excutor/{cfg.benchmark}_runners/runner.py",
              ROOT / f"excutor/{cfg.benchmark}_runners/agent.py",
              ROOT / "excutor/prompts/execution/scienceworld_action.md"):
        if p.exists():
            pin(p)
    prompts_dir = resolve(config_path, cfg.prompts_dir)
    for name in ['select_references', 'localize', 'induce_patch', 'propose_cases', 'calibrate_patch', 'revise_patch', 'consolidate']:
        if not (prompts_dir / (name + '.md')).is_file():
            raise ValueError('Missing v4 method prompt: ' + name)
    for p in prompts_dir.glob("*.md"):
        pin(p)
    for folder in ("excutor/runner_common", "excutor/executor_adapter", f"excutor/{cfg.benchmark}_runners"):
        for p in (ROOT / folder).glob("*.py"):
            pin(p)
    input_hashes = {str(p.relative_to(inputs)): file_hash(p) for p in inputs.rglob("*") if p.is_file()}
    plan = {"schema_version": 2, "evidence_version": EVIDENCE_VERSION,
        "training_feedback_policy": "requirement_descriptions_and_outcomes_no_assertion_values",
        "method": "skillpatchv4", "benchmark": cfg.benchmark,
        "config_path": str(config_path), "trajectory_manifest": str(manifest_path), "test_manifest": str(tests_path),
        "source_files": sources, "input_hashes": input_hashes,
        "configured_training_tasks": len(train_refs), "scored_training_tasks": len(traces),
        "training_successes": sum(t.success for t in traces), "unique_training_tasks": len(selected_refs),
        "missing_training_task_ids": sorted(set(by_id) - set(instructions)),
        "test_tasks": expected, "execution_model": actual.model, "method_model": agent.agent.model,
        "method_backend": "streaming", "execution_stream": cfg.execution.stream,
        "execution_max_tokens": actual.max_tokens,
        "execution_token_policy": "max_tokens omitted; server default" if actual.max_tokens == 0 else "explicit client limit",
        "source_training_max_tokens": next(iter(source_budgets)) if len(source_budgets) == 1 else None,
        "source_training_token_budgets": {str(budget): count for budget, count in sorted(source_budgets.items())},
        "same_budget_as_original_tests": actual.max_tokens == base.max_tokens,
        "execution_settings": effective_native(actual, execution_env), "method_agent": asdict(agent.agent),
        "prompts_dir": str(prompts_dir),
        "execution_env_file": str(execution_env_path), "method_env_file": str(method_env_path),
        "test_feedback_used_for_optimization": False}
    if redact(plan, secret_values({**execution_env, **method_env})) != plan:
        raise ValueError("Known credential appears in frozen experiment metadata")
    write_once(output / "plan.json", plan)
    return verify_plan(output)


def verify_plan(output):
    output = Path(output)
    plan = read_json(output / "plan.json")
    if plan.get('evidence_version') != EVIDENCE_VERSION:
        raise ValueError('Legacy evidence plan; re-adapt native archives in a new experiment directory')
    for name, sha in plan["source_files"].items():
        if file_hash(name) != sha:
            raise ValueError("Frozen v4 source changed: " + name)
    inputs = output / "inputs"
    current = {str(p.relative_to(inputs)): file_hash(p) for p in inputs.rglob("*") if p.is_file()}
    if current != plan["input_hashes"]:
        raise ValueError("Frozen v4 inputs changed")
    return plan


class SourceGuard:
    def __init__(self, output):
        self.output, self.last = output, 0.0

    def __call__(self, force=False):
        if force or time.monotonic() - self.last >= 60:
            verify_plan(self.output)
            self.last = time.monotonic()


class Runtime:
    def __init__(self, cfg, llm, execution, probes, prompts_dir):
        self.settings, self.llm = cfg, llm
        self.execution, self.probes = execution, probes
        self.prompts_dir = Path(prompts_dir)

    def ask(self, role, materials, model):
        if role not in {'select_references', 'localize', 'induce_patch', 'propose_cases', 'calibrate_patch', 'revise_patch', 'consolidate'}:
            raise ValueError('Unknown method role')
        prompt = (self.prompts_dir / (role + '.md')).read_text(encoding='utf-8')
        return self.llm.complete_structured(prompt, json.dumps(materials, ensure_ascii=False), model)


def runtime(output):
    from set_up.environment import load_environment
    from method.skillpatch.config import load_discovery_config
    from .clients import StructuredLLM
    output = Path(output)
    plan = verify_plan(output)
    cfg = Settings.model_validate(read_json(output / 'inputs/method_config.json'))
    execution_env = load_environment(Path(plan['execution_env_file']))
    execution_env['EXECUTION_STREAM'] = str(cfg.execution.stream).lower()
    method_env = load_environment(Path(plan['method_env_file']))
    execution = load_saved_native_config(output / 'inputs/execution.json')
    if effective_native(execution, execution_env) != plan['execution_settings']:
        raise ValueError('Execution settings changed since preparation')
    discovery = load_discovery_config(resolve(plan['config_path'], cfg.models.method_config), environment=method_env)
    if json.loads(json.dumps(asdict(discovery.agent))) != plan['method_agent']:
        raise ValueError('Method model/endpoint settings changed since preparation')
    guard = SourceGuard(output)
    train = NativeTaskExecutor(execution, read_json(output / 'inputs/train_tasks.json'), execution_env,
        output / 'optimization/executions', cfg.benchmark + '-initial', retries=cfg.execution.unscored_retries,
        expected_instructions=read_json(output / 'inputs/train_instruction_digests.json'), guard=guard)
    probes = ProbeExecutor(execution, execution_env, output / 'optimization/probes', guard)
    llm = StructuredLLM(discovery, method_env, output / 'optimization/llm', retries=2, guard=guard)
    return plan, Runtime(cfg, llm, train, probes, plan['prompts_dir']), guard


def evolve(output):
    from .pipeline import evolve_skill
    output = Path(output)
    plan, run, guard = runtime(output)
    skill = SkillDocument.model_validate(read_json(output / 'inputs/skill.json'))
    traces = [RolloutTrace.model_validate(t) for t in read_json(output / 'inputs/train_traces.json')]
    result = evolve_skill(skill, traces, run, output / 'optimization')
    guard(force=True)
    final = output / 'optimization/final'
    write_once(final / 'receipt.json', {'method': 'skillpatchv4', 'status': 'frozen_before_test',
        'plan_sha256': file_hash(output / 'plan.json'), 'core_sha256': skill.checksum,
        'skill_sha256': file_hash(final / 'skill/SKILL.md'), 'patches_sha256': file_hash(final / 'patches.json'),
        'provenance_sha256': file_hash(final / 'provenance.json'),
        'result_sha256': file_hash(output / 'optimization/result.json'),
        'calibration_passes': 1, 'replay_max_iterations': run.settings.replay.max_iterations, 'probe_kind': 'local_behavior_probe',
        'test_feedback_used_for_optimization': False})
    return result


def evaluate(output):
    output = Path(output)
    plan, cfg_run, guard = runtime(output)
    final = output / 'optimization/final'
    receipt = read_json(final / 'receipt.json')
    for key, path in [('plan_sha256', output / 'plan.json'), ('skill_sha256', final / 'skill/SKILL.md'),
                      ('patches_sha256', final / 'patches.json'), ('provenance_sha256', final / 'provenance.json'),
                      ('result_sha256', output / 'optimization/result.json')]:
        if file_hash(path) != receipt[key]:
            raise ValueError('Frozen final result changed: ' + str(path))
    rendered = (final / 'skill/SKILL.md').read_bytes().decode('utf-8')
    skill = SkillDocument.model_validate(read_json(output / 'inputs/skill.json'))
    if strip_patches(rendered) != skill.raw_text or receipt['core_sha256'] != skill.checksum:
        raise ValueError('Final Skill modified the original Core')
    frozen_hash = file_hash(final / 'receipt.json')

    def evaluation_guard():
        guard()
        if file_hash(final / 'receipt.json') != frozen_hash or file_hash(final / 'skill/SKILL.md') != receipt['skill_sha256']:
            raise ValueError('Final Skill or receipt changed during test')

    original = cfg_run.execution
    config = replace(original.config, runner_options={**original.config.runner_options,
        'server_port_start': cfg_run.settings.execution.test_port})
    tasks = read_json(output / 'inputs/test_tasks.json')
    executor = NativeTaskExecutor(config, tasks, original.environment, output / 'evaluation/executions',
        skill.skill_id, retries=cfg_run.settings.execution.unscored_retries, guard=evaluation_guard)
    write_once(output / 'evaluation/plan.json', {'final_receipt_sha256': frozen_hash,
        'tasks': tasks, 'execution_settings': plan['execution_settings']})
    rows, missing = [], []
    for task in tasks:
        try:
            rows.append(executor.run_task(task['task_id'], rendered, run_key='test/' + task['task_id']))
        except UnscoredExecutionError:
            missing.append(task['task_id'])
        count = len(rows)
        summary = {'expected': len(tasks), 'scored': count, 'success': sum(t.success for t in rows),
            'success_rate': sum(t.success for t in rows) / count if count else None,
            'mean_official_score': sum(t.score for t in rows) / count if count else None}
        result = {'status': 'running', 'summary': summary, 'missing_task_ids': missing,
                  'rows': [t.model_dump(mode='json') for t in rows]}
        atomic_write(output / 'evaluation/result.json', encode(result))
    guard(force=True)
    evaluation_guard()
    result['status'] = 'completed' if not missing else 'needs_attention'
    atomic_write(output / 'evaluation/result.json', encode(result))
    return result


