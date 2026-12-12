"""Freeze train-only v3 evolution inputs, then score the frozen final Skill."""
from dataclasses import asdict, replace
from pathlib import Path
import json
import os
import time
from typing import Literal
try:
    import tomllib
except ImportError:
    import tomli as tomllib

from pydantic import Field
from .config import V3Config
from .schemas import Record, RolloutTrace, SkillDocument, digest
from .parser import load_skill
from .store import atomic_write, encode, read_json, write_once
from .native import NativeTaskExecutor, UnscoredExecutionError, file_hash, load_saved_native_config, read_native_trace

ROOT = Path(__file__).resolve().parents[2]


class Models(Record):
    execution_config: str
    execution_env_file: str
    method_config: str
    method_env_file: str
    method_backend: Literal["streaming", "harness"] = "streaming"


class EmbeddingSettings(Record):
    python: str
    model: str = "sentence-transformers/all-MiniLM-L6-v2"
    path: str


class ExecutionSettings(Record):
    max_tokens: int = Field(default=0, ge=0)
    calibration_port: int = Field(ge=1024, le=65000)
    test_port: int = Field(ge=1024, le=65000)
    stream: bool = True


class ExperimentSettings(Record):
    benchmark: str
    test_manifest: str
    models: Models
    embedding: EmbeddingSettings
    execution: ExecutionSettings
    v3: V3Config = V3Config()


def settings(path):
    with Path(path).open("rb") as stream:
        return ExperimentSettings.model_validate(tomllib.load(stream))


def resolve(config_path, value):
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (Path(config_path).resolve().parent / path).resolve()


def resolve_executable(config_path, value):
    """Preserve a venv's invoked Python path instead of following its symlink."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(config_path).resolve().parent / path
    return Path(os.path.abspath(path))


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
        raise ValueError("v3 experiment supports ScienceWorld and AppWorld")
    if (output / "plan.json").exists():
        plan = verify_plan(output)
        if plan["config_path"] != str(config_path) or (trajectory_manifest and
                plan["trajectory_manifest"] != str(Path(trajectory_manifest).resolve())):
            raise ValueError("Frozen v3 experiment selection changed")
        return plan
    if trajectory_manifest is None:
        raise ValueError("First preparation requires --trajectory-manifest")
    manifest_path = Path(trajectory_manifest).resolve(strict=True)
    if output.is_relative_to(manifest_path.parent) or manifest_path.parent.is_relative_to(output):
        raise ValueError("v3 output must be separate from the source training archive")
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
    expected = 211 if cfg.benchmark == "scienceworld" else 168
    if not isinstance(tests, list) or len(tests) != expected:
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
    traces, selected_refs, instructions = [], [], {}
    for row in manifest["rows"]:
        task_id = row["task_id"]
        if task_id not in by_id or task_id in instructions:
            raise ValueError("Training evidence is duplicated or outside configured train")
        source = Path(row["source"]).resolve(strict=True)
        if file_hash(source) != row["sha256"]:
            raise ValueError("Original training trajectory changed")
        trace = read_native_trace(source, cfg.benchmark, skill.skill_id, skill.raw_text, task_ref=by_id[task_id])
        if trace.success != row["success"] or trace.score != row["score"]:
            raise ValueError("Training score differs from the frozen manifest")
        source_config = source.parent.parent / "config.json"
        source_settings = effective_native(load_saved_native_config(source_config), execution_env)
        current_settings = effective_native(base, execution_env)
        if source_settings != current_settings:
            raise ValueError("Source training execution settings differ from selected base configuration")
        traces.append(trace)
        selected_refs.append(by_id[task_id])
        instructions[task_id] = digest(trace.task_query)
        for p in (source, source_config, source.parent.parent / "input/tasks.json",
                  source.parent.parent / "input/SKILL.md"):
            pin(p)
    if not any(not t.success for t in traces):
        raise ValueError("No failed training evidence to localize")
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
                     runner_options={**base.runner_options, "server_port_start": cfg.execution.calibration_port})
    execution_env = {**execution_env, "EXECUTION_STREAM": str(cfg.execution.stream).lower()}
    write_once(inputs / "execution.json", json.loads(json.dumps(asdict(actual), default=str)))
    write_once(inputs / "method_agent.json", asdict(agent.agent))
    write_once(inputs / "method_config.json", cfg)
    embedding_root = resolve(config_path, cfg.embedding.path)
    embedding_source = embedding_root / "model_source.json"
    embedding = read_json(embedding_source)
    if embedding["model_name"] != cfg.embedding.model:
        raise ValueError("Embedding model differs from the experiment configuration")
    for name, sha in embedding["files"].items():
        path = embedding_root / name
        if file_hash(path) != sha:
            raise ValueError("Embedding artifact differs from its frozen manifest")
        pin(path)
    write_once(inputs / "embedding_source.json", embedding)
    for p in (config_path, base_config_path, base.tasks_path, base.skill_path, tests_path,
              manifest_path, skill_path, agent_config_path, embedding_source):
        pin(p)
    for p in Path(__file__).parent.glob("*.py"):
        pin(p)
    for p in (ROOT / "harness/agent_client.py", ROOT / "method/skillpatch/session.py",
              ROOT / "set_up/native_config.py", ROOT / "excutor/runner_common/launcher.py",
              ROOT / f"excutor/{cfg.benchmark}_runners/runner.py",
              ROOT / f"excutor/{cfg.benchmark}_runners/agent.py",
              ROOT / "prompts/skillpatchv3/structured.md"):
        if p.exists():
            pin(p)
    input_hashes = {str(p.relative_to(inputs)): file_hash(p) for p in inputs.rglob("*") if p.is_file()}
    plan = {"schema_version": 1, "method": "skillpatchv3", "benchmark": cfg.benchmark,
        "config_path": str(config_path), "trajectory_manifest": str(manifest_path),
        "source_files": sources, "input_hashes": input_hashes,
        "configured_training_tasks": len(train_refs), "scored_training_tasks": len(traces),
        "training_successes": sum(t.success for t in traces),
        "missing_training_task_ids": sorted(set(by_id) - set(instructions)),
        "test_tasks": expected, "execution_model": actual.model, "method_model": agent.agent.model,
        "method_backend": cfg.models.method_backend, "execution_stream": cfg.execution.stream,
        "execution_max_tokens": actual.max_tokens,
        "execution_token_policy": "max_tokens omitted; server default" if actual.max_tokens == 0 else "explicit client limit",
        "source_training_max_tokens": base.max_tokens, "same_budget_as_original_tests": actual.max_tokens == base.max_tokens,
        "execution_settings": effective_native(actual, execution_env), "method_agent": asdict(agent.agent),
        "embedding_python": str(resolve_executable(config_path, cfg.embedding.python)), "embedding_path": str(embedding_root),
        "execution_env_file": str(execution_env_path), "method_env_file": str(method_env_path),
        "test_feedback_used_for_optimization": False}
    if redact(plan, secret_values({**execution_env, **method_env})) != plan:
        raise ValueError("Known credential appears in frozen experiment metadata")
    write_once(output / "plan.json", plan)
    return verify_plan(output)


def verify_plan(output):
    output = Path(output)
    plan = read_json(output / "plan.json")
    for name, sha in plan["source_files"].items():
        if file_hash(name) != sha:
            raise ValueError("Frozen v3 source changed: " + name)
    inputs = output / "inputs"
    current = {str(p.relative_to(inputs)): file_hash(p) for p in inputs.rglob("*") if p.is_file()}
    if current != plan["input_hashes"]:
        raise ValueError("Frozen v3 inputs changed")
    return plan


class SourceGuard:
    def __init__(self, output):
        self.output, self.last = Path(output), 0.0

    def __call__(self, force=False):
        if force or time.monotonic() - self.last >= 60:
            verify_plan(self.output)
            self.last = time.monotonic()


def runtime(output):
    from method.skillpatch.config import DiscoveryConfig
    from harness.agent_client import AgentConfig
    from set_up.environment import load_environment
    output = Path(output)
    plan = verify_plan(output)
    cfg = ExperimentSettings.model_validate(read_json(output / "inputs/method_config.json"))
    execution_env, method_env = load_environment(Path(plan["execution_env_file"])), load_environment(Path(plan["method_env_file"]))
    execution_env = {**execution_env, "EXECUTION_STREAM": str(cfg.execution.stream).lower()}
    config = load_saved_native_config(output / "inputs/execution.json")
    if effective_native(config, execution_env) != plan["execution_settings"]:
        raise ValueError("Effective execution model/endpoint/settings changed")
    agent = DiscoveryConfig(AgentConfig(**{**plan["method_agent"],
        "command": tuple(plan["method_agent"].get("command", []))}), ROOT / "prompts/skillpatchv3/structured.md")
    return plan, cfg, config, agent, execution_env, method_env


def evolve(output):
    from .clients import HarnessStructuredLLM, StreamingStructuredLLM, LocalEmbeddingClient
    from .pipeline import evolve_skill_with_patches
    output = Path(output)
    plan, cfg, config, agent, execution_env, method_env = runtime(output)
    guard = SourceGuard(output)
    skill = SkillDocument.model_validate(read_json(output / "inputs/skill.json"))
    traces = [RolloutTrace.model_validate(x) for x in read_json(output / "inputs/train_traces.json")]
    executor = NativeTaskExecutor(config, read_json(output / "inputs/train_tasks.json"), execution_env,
        output / "optimization/executions", skill.skill_id, retries=cfg.v3.unscored_execution_retries,
        expected_instructions=read_json(output / "inputs/train_instruction_digests.json"), guard=guard)
    llm_type = StreamingStructuredLLM if cfg.models.method_backend == "streaming" else HarnessStructuredLLM
    llm = llm_type(agent, method_env, output / "optimization/llm", cfg.v3.structured_retries, guard)
    embedding = LocalEmbeddingClient(plan["embedding_python"], cfg.embedding.model,
                                     plan["embedding_path"], output / "optimization/embedding")
    try:
        result = evolve_skill_with_patches(skill, traces, llm, embedding, executor, cfg.v3, output / "optimization")
        guard(force=True)
        final = output / "optimization/final"
        write_once(final / "experiment_receipt.json", {"method": "skillpatchv3", "status": "frozen_before_test",
            "plan_sha256": file_hash(output / "plan.json"), "core_receipt_sha256": file_hash(final / "receipt.json"),
            "method_result_sha256": file_hash(output / "optimization/result.json"),
            "skill_sha256": file_hash(final / "skill/SKILL.md"), "patches_sha256": file_hash(final / "patches.json"),
            "test_feedback_used_for_optimization": False})
        return result
    finally:
        embedding.close()


def summarize(rows, expected):
    count = len(rows)
    return {"expected": expected, "scored": count, "success": sum(t.success for t in rows),
            "success_rate": sum(t.success for t in rows) / count if count else None,
            "mean_score": sum(t.score for t in rows) / count if count else None}


def evaluate(output):
    output = Path(output)
    plan, cfg, config, _, execution_env, _ = runtime(output)
    final = output / "optimization/final"
    receipt = read_json(final / "receipt.json")
    binding = read_json(final / "experiment_receipt.json")
    for key, path in (("plan_sha256", output / "plan.json"), ("core_receipt_sha256", final / "receipt.json"),
                      ("method_result_sha256", output / "optimization/result.json"),
                      ("skill_sha256", final / "skill/SKILL.md"), ("patches_sha256", final / "patches.json")):
        if file_hash(path) != binding[key]:
            raise ValueError("Final method receipt no longer matches its source: " + key)
    if file_hash(final / "patches.json") != receipt["active_patch_digest"]:
        raise ValueError("Final patch metadata differs from selected active patches")
    skill_path = final / "skill/SKILL.md"
    if file_hash(skill_path) != receipt["rendered_skill_sha256"]:
        raise ValueError("Final Skill differs from its frozen receipt")
    from .renderer import strip_patches
    skill = SkillDocument.model_validate(read_json(output / "inputs/skill.json"))
    rendered = skill_path.read_bytes().decode("utf-8")
    if strip_patches(rendered) != skill.raw_text:
        raise ValueError("Final Skill changed original clauses")
    receipt_hash, final_hash = file_hash(final / "receipt.json"), file_hash(skill_path)
    guard = SourceGuard(output)

    def evaluation_guard():
        guard()
        if file_hash(final / "receipt.json") != receipt_hash or file_hash(skill_path) != final_hash:
            raise ValueError("Final Skill changed after testing started")

    config = replace(config, runner_options={**config.runner_options, "server_port_start": cfg.execution.test_port})
    tasks = read_json(output / "inputs/test_tasks.json")
    executor = NativeTaskExecutor(config, tasks, execution_env, output / "evaluation/executions",
                                  skill.skill_id, retries=cfg.v3.unscored_execution_retries, guard=evaluation_guard)
    write_once(output / "evaluation/plan.json", {"method": "skillpatchv3", "test_tasks": len(tasks),
        "final_receipt_sha256": receipt_hash, "delivered_skill_sha256": final_hash,
        "execution_settings": plan["execution_settings"], "test_feedback_used_for_optimization": False})
    rows, missing = [], []
    for ref in tasks:
        try:
            rows.append(executor.run_task(ref["task_id"], rendered, run_key="test/" + ref["task_id"]))
        except UnscoredExecutionError as error:
            missing.append({"task_id": ref["task_id"], "error": str(error)})
        state = {"status": "running", "method": "skillpatchv3", "benchmark": plan["benchmark"],
            "summary": summarize(rows, len(tasks)), "rows": [t.model_dump(mode="json") for t in rows],
            "unscored": missing, "test_feedback_used_for_optimization": False}
        atomic_write(output / "evaluation/result.json", encode(state))
        print(f"[v3 test {plan['benchmark']}] {len(rows)}/{len(tasks)} scored, {state['summary']['success']} successful", flush=True)
    guard(force=True)
    evaluation_guard()
    state["status"] = "completed" if not missing else "needs_attention"
    atomic_write(output / "evaluation/result.json", encode(state))
    if not missing:
        write_once(output / "evaluation/verification.json", {"status": "verified", "official_scores": len(rows),
            "final_receipt_sha256": receipt_hash, "rendered_skill_sha256": final_hash,
            "original_skill_preserved": True, "frozen_sources_verified": True,
            "score_files": {t.source_path: t.source_sha256 for t in rows},
            "test_feedback_used_for_optimization": False})
    return state
