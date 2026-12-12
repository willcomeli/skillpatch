"""Source validation and real execution via the unchanged shared native runners."""
import ast
from dataclasses import fields, replace
from pathlib import Path
import hashlib
import json
import re
import time

from .schemas import RolloutTrace, TrajectoryStep, digest
from .artifacts import read_json, write_once
from .feedback import trace_feedback


class UnscoredExecutionError(RuntimeError):
    """Infrastructure or incomplete-model output; never a scored task failure."""


def file_hash(path):
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_saved_native_config(path):
    from set_up.native_config import NativeRunConfig
    value = read_json(path)
    allowed = {field.name for field in fields(NativeRunConfig)}
    if set(value) - allowed:
        raise ValueError("Unknown saved native execution settings")
    for key in ("tasks_path", "skill_path", "output_root"):
        value[key] = Path(value[key]) if value.get(key) is not None else None
    return NativeRunConfig(**value)


def _tools(action, benchmark):
    if benchmark == "scienceworld":
        return [action.strip().split(" ", 1)[0].lower()] if action.strip() else []
    try:
        tree = ast.parse(action)
    except SyntaxError:
        return re.findall(r"\bapis\.([A-Za-z_][A-Za-z_0-9]*\.[A-Za-z_][A-Za-z_0-9]*)\s*\(", action)
    result = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            try:
                name = ast.unparse(node.func)
            except AttributeError:
                continue
            if name.startswith("apis."):
                result.append(name[5:])
    return result


def read_native_trace(path, benchmark, skill_id, expected_skill, *, task_ref=None):
    from method_input_adapters.skillpatch.eligibility import native_eligibility
    path = Path(path).resolve(strict=True)
    raw = read_json(path)
    if raw.get("dataset") != benchmark:
        raise ValueError("Native archive belongs to another dataset")
    state, reason = native_eligibility(raw, benchmark)
    if state not in {"eligible", "succeeded"}:
        raise UnscoredExecutionError("Native archive has no valid official outcome: " + reason)
    if raw.get("retrieved_memory_text") != expected_skill:
        raise ValueError("Delivered Skill differs from the requested immutable/rendered text")
    if task_ref and raw.get("task_id") != task_ref["task_id"]:
        raise ValueError("Native archive task differs from frozen task reference")
    if task_ref and raw.get("split", task_ref.get("split")) != task_ref.get("split"):
        raise ValueError("Native archive split changed")
    for key in ("task", "variation_idx", "simplification") if benchmark == "scienceworld" else ("task_family", "variant"):
        if task_ref and key in task_ref and raw.get(key) != task_ref[key]:
            raise ValueError("Native archive task identity changed: " + key)
    steps, tools = [], []
    for number, row in enumerate(raw.get("trajectory", []), 1):
        action = row.get("action", "")
        observation = row.get("next_observation", row.get("observation", ""))
        if not isinstance(action, str) or not isinstance(observation, str):
            raise ValueError("Native actions and observations must be text")
        thought = row.get("thought")
        native_fields = {key: row[key] for key in ('score_before', 'score_after', 'score_delta',
            'done', 'bad_step', 'execution_ok', 'task_completed') if key in row}
        steps.append(TrajectoryStep(step_idx=number, thought=thought if isinstance(thought, str) else None,
            action=action, observation=observation, observation_before=row.get('observation'), **native_fields))
        tools.extend(_tools(action, benchmark))
    sha = file_hash(path)
    split = raw.get('split', (task_ref or {}).get('split', ''))
    feedback = trace_feedback(raw, path, split)
    source_config = path.parent.parent / 'config.json'
    execution_metadata = read_json(source_config) if source_config.exists() else {}
    termination = raw.get('termination_reason') or ('success' if raw['success'] else
        'task_completed' if raw.get('task_completed') is True else
        'environment_done' if steps and steps[-1].done else
        'step_limit' if raw.get('max_steps') and len(steps) >= raw['max_steps'] else 'unknown')
    return RolloutTrace(trace_id="t_" + digest(str(path) + sha)[7:31], task_id=raw["task_id"],
        skill_id=skill_id, task_query=raw["instruction"], steps=tuple(steps), tool_sequence=tuple(tools),
        success=raw["success"], score=raw["score"], task_family=raw.get("task_family", ""),
        error_summary=None if raw["success"] else json.dumps(raw.get("evaluation_summary", {"score": raw["score"]}), ensure_ascii=False),
        initial_observation=(raw.get("trajectory") or [{}])[0].get("observation", ""),
        source_path=str(path), source_sha256=sha, delivered_skill_sha256=digest(expected_skill),
        max_steps=raw.get('max_steps'), termination_reason=termination, feedback=feedback,
        split=split, task_completed=raw.get('task_completed'),
        execution_model=execution_metadata.get('model'), source_max_tokens=execution_metadata.get('max_tokens'))


class NativeTaskExecutor:
    def __init__(self, config, task_refs, environment, output, skill_id, *, retries=2,
                 expected_instructions=None, guard=None):
        self.config, self.environment = config, dict(environment)
        self.tasks = {t["task_id"]: t for t in task_refs}
        if len(self.tasks) != len(task_refs):
            raise ValueError("Duplicate execution task IDs")
        self.output, self.skill_id = Path(output), skill_id
        self.output.mkdir(parents=True, exist_ok=True)
        self.retries, self.guard = retries, guard
        self.expected_instructions = expected_instructions or {}
        saved_config = {field.name: getattr(config, field.name) for field in fields(config)}
        saved_config = json.loads(json.dumps(saved_config, default=str))
        write_once(self.output / "executor.json", {"config": saved_config, "tasks": task_refs,
            "endpoint": config.base_url or self.environment.get(config.base_url_env),
            "instruction_digests": self.expected_instructions,
            "stream": self.environment.get("EXECUTION_STREAM", "false")})

    def _validate(self, path, task_id, rendered, *, imported=False):
        trace = read_native_trace(path, self.config.benchmark, self.skill_id, rendered,
                                  task_ref=self.tasks[task_id])
        expected = self.expected_instructions.get(task_id)
        if expected is not None and digest(trace.task_query) != expected:
            raise ValueError("Task instruction changed from its frozen source")
        actual = load_saved_native_config(Path(path).parent.parent / "config.json")
        for key in ("benchmark", "model", "temperature", "max_tokens", "max_retries", "timeout_sec", "runner_options"):
            saved, expected_value = getattr(actual, key), getattr(self.config, key)
            if imported and key == 'runner_options':
                saved, expected_value = dict(saved), dict(expected_value)
                saved.pop('server_port_start', None)
                expected_value.pop('server_port_start', None)
            if saved != expected_value:
                raise ValueError("Archived execution setting differs from its frozen plan: " + key)
        return trace

    def _receipt(self, trace):
        execution = Path(trace.source_path).parent.parent
        files = [Path(trace.source_path), execution / "config.json", execution / "input/tasks.json",
                 execution / "input/SKILL.md", execution / "result.json"]
        if trace.feedback.source_path:
            files.append(Path(trace.feedback.source_path))
        return {"archive": trace.source_path, "archive_sha256": trace.source_sha256,
                "task_id": trace.task_id, "success": trace.success, "score": trace.score,
                "protected_files": {str(p): file_hash(p) for p in files}}

    def run_task(self, task_id, rendered_skill, *, run_key):
        from excutor.runner_common.launcher import run_native
        if task_id not in self.tasks:
            raise ValueError("Requested task is outside this executor's frozen split")
        if self.guard is not None:
            self.guard()
        identity = {"run_key": run_key, "task_id": task_id, "skill_sha256": digest(rendered_skill)}
        folder = self.output / digest(json.dumps(identity, sort_keys=True))[7:]
        write_once(folder / "request.json", identity)
        verified = folder / "verified.json"
        if verified.exists():
            saved = read_json(verified)
            if file_hash(saved["archive"]) != saved["archive_sha256"]:
                raise ValueError("Previously scored task archive changed")
            for name, sha in saved["protected_files"].items():
                if file_hash(name) != sha:
                    raise ValueError("Previously verified score provenance changed: " + name)
            return self._validate(saved["archive"], task_id, rendered_skill,
                                  imported='imported_from' in saved)
        original = folder / "input/SKILL.md"
        original.parent.mkdir(parents=True, exist_ok=True)
        if original.exists() and original.read_bytes() != rendered_skill.encode("utf-8"):
            raise ValueError("Frozen candidate execution Skill changed")
        if not original.exists():
            original.write_bytes(rendered_skill.encode("utf-8"))
        task_path = folder / "input/tasks.json"
        write_once(task_path, [self.tasks[task_id]])
        config = replace(self.config, tasks_path=task_path.resolve(), skill_path=original.resolve(),
                          output_root=folder.resolve())
        # Recover completed official failures and successes equally, before any retry.
        for execution in sorted(folder.glob("attempt-*")):
            state_file = execution / "result.json"
            if not state_file.is_file():
                continue
            state = read_json(state_file)
            if state.get("status") == "completed" and not state.get("errors") and len(state.get("task_results", [])) == 1:
                trace = self._validate(state["task_results"][0], task_id, rendered_skill)
                write_once(verified, self._receipt(trace))
                return trace
        for retry in range(self.retries + 1):
            number = len(sorted(folder.glob("attempt-*"))) + 1
            execution = folder / f"attempt-{number:04d}"
            print(f"[v4 {self.config.benchmark}] {run_key}: attempt {number}", flush=True)
            kwargs = {"skip_model_budget_errors": True} if self.config.benchmark == "scienceworld" else {}
            state = run_native(config, execution, self.environment, **kwargs)
            if self.guard is not None:
                self.guard()
            if state.get("status") == "cancelled":
                raise KeyboardInterrupt
            if state.get("status") == "completed" and not state.get("errors") and len(state.get("task_results", [])) == 1:
                trace = self._validate(state["task_results"][0], task_id, rendered_skill)
                write_once(verified, self._receipt(trace))
                return trace
            error = json.dumps({"status": state.get("status"), "errors": state.get("errors", []),
                                "skipped_tasks": state.get("skipped_tasks", [])})
            write_once(execution / "v4_unscored.json", {"kind": "unscored_execution", "native_result": str(execution / "result.json")})
            transient = any(t in error.lower() for t in ("429", "408", "http request failed: 5", "timeout",
                "timed out", "connection", "incompletemodelresponse", "modelactionbudgetexceeded", "eof"))
            if not transient or retry == self.retries:
                raise UnscoredExecutionError("No valid official score; inspect " + str(execution / "result.json"))
            time.sleep(30 if "429" in error else min(2 ** retry, 5))
        raise AssertionError("Unreachable execution state")


class ProbeExecutor:
    """A single next-action call using the production Agent, without a world server."""
    def __init__(self, config, environment, output, guard=None, client_factory=None):
        self.config, self.environment = config, dict(environment)
        self.output, self.guard = Path(output), guard
        self.client_factory = client_factory

    def probe_case(self, case_id, data, rendered_skill):
        from excutor.runner_common.launcher import ChatClient
        from set_up.environment import redact, secret_values
        from .datasets import adapter
        from .schemas import CaseObservation
        request = {'case_id': case_id, 'input': data.model_dump(mode='json'),
            'skill_sha256': digest(rendered_skill), 'model': self.config.model,
            'temperature': self.config.temperature, 'max_tokens': self.config.max_tokens,
            'stream': self.environment.get('EXECUTION_STREAM', 'false'),
            'endpoint': self.config.base_url or self.environment.get(self.config.base_url_env)}
        folder = self.output / digest(json.dumps(request, sort_keys=True))[7:]
        if self.guard:
            self.guard()
        secrets = secret_values(self.environment)
        if redact(request, secrets) != request:
            raise ValueError('Credentials in a synthetic probe input')
        write_once(folder / 'request.json', request)
        if (folder / 'observation.json').exists():
            return CaseObservation.model_validate(read_json(folder / 'observation.json'))
        factory = self.client_factory or ChatClient
        client = factory(self.config, self.environment)
        client.diagnostics_path = folder / 'model_responses.jsonl'

        class Recorder:
            def chat(_, messages):
                if redact(messages, secrets) != messages:
                    raise ValueError('Credentials in probe messages')
                write_once(folder / 'messages.json', messages)
                if (folder / 'response.json').exists():
                    return read_json(folder / 'response.json')['text']
                response = client.chat(messages)
                if redact(response, secrets) != response:
                    raise ValueError('Credentials in probe response')
                write_once(folder / 'response.json', {'text': response})
                return response

        decision = adapter(self.config.benchmark).probe(Recorder(), data, rendered_skill, self.config)
        if self.guard:
            self.guard()
        result = CaseObservation(case_id=case_id, thought=decision.get('thought', ''), action=decision['action'])
        write_once(folder / 'observation.json', result)
        return result

    def probe_cases(self, cases, rendered_skill):
        # Deliberate whitelist: expected_behavior/type/changed_condition never reach act().
        return tuple(self.probe_case(c.case_id, c.input, rendered_skill) for c in cases)
