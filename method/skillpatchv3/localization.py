"""Success retrieval, source-bound divergence attribution and anchor aggregation."""
from dataclasses import dataclass
from typing import Dict, List, Optional
import json
import numpy as np

from .config import V3Config
from .schemas import (AnchorEvidenceBundle, AttributionResult, DivergenceSnippet,
                      RerankResult, RolloutTrace, SkillDocument, digest)
from . import prompts


@dataclass(frozen=True)
class RetrievedSuccess:
    trace: RolloutTrace
    score: float


def embeddings(client, texts):
    values = np.asarray(client.embed(list(texts)), dtype=float)
    if values.ndim != 2 or values.shape[0] != len(texts) or not np.isfinite(values).all():
        raise ValueError("Embedding client returned invalid vectors")
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    return values / np.maximum(norms, 1e-12)


def compact_trace(trace: RolloutTrace, max_obs_chars: int, *, first_steps=None):
    data = trace.model_dump(mode="json")
    data.pop("source_path", None)
    if len(data["initial_observation"]) > max_obs_chars:
        data["initial_observation"] = data["initial_observation"][:max_obs_chars] + " [OBSERVATION TRUNCATED]"
    data["steps"] = []
    selected = trace.steps if first_steps is None else trace.steps[:first_steps]
    for step in selected:
        row = step.model_dump()
        if len(row["observation"]) > max_obs_chars:
            row["observation"] = row["observation"][:max_obs_chars] + " [OBSERVATION TRUNCATED]"
        data["steps"].append(row)
    return data


def retrieve_similar_successes(fail_trace, succ_pool, embedding, config: V3Config, llm=None):
    pool = sorted((t for t in succ_pool if t.success and t.skill_id == fail_trace.skill_id),
                  key=lambda t: (t.task_id, t.trace_id))
    unique = {}
    for trace in pool:
        unique.setdefault(trace.task_id, trace)
    pool = list(unique.values())
    if not pool:
        return []
    vectors = embeddings(embedding, [fail_trace.task_query] + [t.task_query for t in pool])
    fail_tools = set(fail_trace.tool_sequence)
    ranked = []
    for i, trace in enumerate(pool, 1):
        tools = set(trace.tool_sequence)
        union = fail_tools | tools
        tool_score = len(fail_tools & tools) / len(union) if union else 0.0
        semantic = float(vectors[0] @ vectors[i])
        score = config.retrieval_alpha * semantic + (1 - config.retrieval_alpha) * tool_score
        ranked.append(RetrievedSuccess(trace, score))
    ranked.sort(key=lambda r: (-r.score, r.trace.task_id, r.trace.trace_id))
    coarse = ranked[:config.coarse_retrieval_size]
    if config.enable_llm_rerank:
        if llm is None:
            raise ValueError("LLM reranking requires an LLM client")
        response = llm.complete_structured(prompts.RERANK, json.dumps({
            "top_k": config.top_k_similar_success,
            "failed": compact_trace(fail_trace, config.max_obs_chars, first_steps=4),
            "candidates": [compact_trace(x.trace, config.max_obs_chars, first_steps=4) for x in coarse],
        }, ensure_ascii=False), RerankResult)
        lookup = {x.trace.trace_id: x for x in coarse}
        if len(response.trace_ids) != len(set(response.trace_ids)) or any(t not in lookup for t in response.trace_ids):
            raise ValueError("Reranker returned duplicate or unknown trace IDs")
        return [lookup[t] for t in response.trace_ids[:config.top_k_similar_success]]
    return ranked[:config.top_k_similar_success]


def _check_range(trace, bounds):
    if bounds is None or not 1 <= bounds[0] <= bounds[1] <= len(trace.steps):
        raise ValueError("Attribution range is outside the original saved trace")


def extract_excerpt(trace, bounds):
    _check_range(trace, bounds)
    start, end = max(1, bounds[0] - 1), min(len(trace.steps), bounds[1] + 1)
    return json.dumps({"trace_id": trace.trace_id, "included_step_range": [start, end],
                       "steps": [s.model_dump() for s in trace.steps[start - 1:end]]}, ensure_ascii=False, indent=2)


def attribute_divergence(skill, fail_trace, retrieved, llm, config, audit=None):
    if fail_trace.success or not fail_trace.steps:
        raise ValueError("Attribution requires a nonempty failed task trace")
    skill.assert_immutable()
    result = llm.complete_structured(prompts.ATTRIBUTION, json.dumps({
        "skill_id": skill.skill_id,
        "clauses": [c.model_dump() for c in skill.clauses],
        "failed_trace": compact_trace(fail_trace, config.max_obs_chars),
        "successful_traces": [compact_trace(x.trace, config.max_obs_chars) for x in retrieved],
    }, ensure_ascii=False), AttributionResult)
    reason = None
    if result.is_execution_slip:
        reason = "execution_slip"
    elif result.anchor_clause_id not in {c.clause_id for c in skill.clauses}:
        reason = "no_valid_anchor"
    elif result.confidence < config.min_attr_confidence:
        reason = "low_confidence"
    elif result.fail_step_range is None:
        reason = "missing_failure_range"
    if audit is not None:
        audit({"fail_trace_id": fail_trace.trace_id, "retrieved": [
            {"trace_id": x.trace.trace_id, "task_id": x.trace.task_id, "score": x.score} for x in retrieved],
            "attribution": result.model_dump(), "filtered_reason": reason})
    if reason:
        return None
    _check_range(fail_trace, result.fail_step_range)
    lookup = {x.trace.trace_id: x.trace for x in retrieved}
    success = lookup.get(result.best_succ_trace_id)
    if result.best_succ_trace_id is not None and success is None:
        raise ValueError("Attribution cites a successful trace that was not supplied")
    if success is None and result.succ_step_range is not None:
        raise ValueError("Successful step range has no corresponding trace")
    if success is not None:
        _check_range(success, result.succ_step_range)
    return DivergenceSnippet(
        fail_trace_id=fail_trace.trace_id, succ_trace_id=result.best_succ_trace_id,
        anchor_clause_id=result.anchor_clause_id, fail_step_range=result.fail_step_range,
        succ_step_range=result.succ_step_range, fail_excerpt=extract_excerpt(fail_trace, result.fail_step_range),
        succ_excerpt=extract_excerpt(success, result.succ_step_range) if success is not None else None,
        observed_gap=result.observed_gap, confidence=result.confidence)


def aggregate_by_anchor(skill, snippets, trace_map, retrieved_by_fail, embedding, config, total_failed_tasks):
    grouped = {}
    for snippet in snippets:
        skill.clause(snippet.anchor_clause_id)
        if snippet.fail_trace_id not in trace_map or trace_map[snippet.fail_trace_id].success:
            raise ValueError("Snippet does not reference a known failed trace")
        grouped.setdefault(snippet.anchor_clause_id, []).append(snippet)
    bundles = []
    for anchor, values in sorted(grouped.items()):
        # SPEC 4.1.3 gates independent-task support at the anchor BEFORE
        # separating its different failure modes into evidence bundles.
        anchor_tasks = {trace_map[x.fail_trace_id].task_id for x in values}
        sufficient = len(anchor_tasks) >= config.min_anchor_support
        singleton = (total_failed_tasks < config.small_sample_threshold and
                     max(x.confidence for x in values) >= config.singleton_confidence)
        if not sufficient and not singleton:
            continue
        vectors = embeddings(embedding, [x.observed_gap for x in values])
        parent = list(range(len(values)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(len(values)):
            for j in range(i):
                if float(vectors[i] @ vectors[j]) >= config.gap_cluster_threshold:
                    parent[find(i)] = find(j)
        clusters = {}
        for i, value in enumerate(values):
            clusters.setdefault(find(i), []).append(value)
        for group in clusters.values():
            group.sort(key=lambda x: (-x.confidence, x.fail_trace_id))
            failed = tuple(dict.fromkeys(trace_map[x.fail_trace_id].task_id for x in group))
            successes = {}
            for snippet in group:
                for selected in retrieved_by_fail.get(snippet.fail_trace_id, []):
                    successes[selected.trace.task_id] = max(selected.score, successes.get(selected.trace.task_id, -2))
            ranked = sorted(successes, key=lambda t: (-successes[t], t))[:config.max_bundle_successes]
            identity = skill.checksum + anchor + json.dumps([x.model_dump() for x in group], sort_keys=True)
            bundles.append(AnchorEvidenceBundle(bundle_id="b_" + digest(identity)[7:23],
                skill_id=skill.skill_id, anchor_clause_id=anchor, anchor_text=skill.clause(anchor).text,
                snippets=tuple(group[:config.max_bundle_snippets]), fail_task_ids=failed,
                contrastive_succ_task_ids=tuple(ranked)))
    return sorted(bundles, key=lambda b: (-len(b.fail_task_ids), b.anchor_clause_id, b.bundle_id))


def localize(skill, traces, llm, embedding, config, audit=None):
    trace_map = {t.trace_id: t for t in traces}
    if len(trace_map) != len(traces) or any(t.skill_id != skill.skill_id for t in traces):
        raise ValueError("Training traces must have unique IDs and share the frozen Skill")
    failures = sorted((t for t in traces if not t.success), key=lambda t: (t.task_id, t.trace_id))
    successes = [t for t in traces if t.success]
    snippets, retrieval = [], {}
    for failed in failures:
        if not failed.steps:
            if audit is not None:
                audit({"fail_trace_id": failed.trace_id, "filtered_reason": "empty_saved_trajectory"})
            continue
        selected = retrieve_similar_successes(failed, successes, embedding, config, llm)
        retrieval[failed.trace_id] = selected
        snippet = attribute_divergence(skill, failed, selected, llm, config, audit)
        if snippet is not None:
            snippets.append(snippet)
    return aggregate_by_anchor(skill, snippets, trace_map, retrieval, embedding, config,
                               len({t.task_id for t in failures}))
