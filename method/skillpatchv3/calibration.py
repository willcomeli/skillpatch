"""Real training execution, directed refinement and serial regression gates."""
import json
import random
from . import prompts
from .patching import refine_patch_with_feedback
from .renderer import build_temp_patch_set, render_skill_with_patches
from .schemas import (CalibrationResult, CalibrationTrial, ConflictResult,
                      GateResult, SkillPatch, digest)


def build_contrastive_suite(bundle, config):
    positive = tuple(dict.fromkeys(bundle.fail_task_ids))[:config.max_local_pos]
    negative = tuple(t for t in dict.fromkeys(bundle.contrastive_succ_task_ids)
                     if t not in positive)[:config.max_local_neg]
    return positive, negative


def _execute(executor, task_ids, rendered, key):
    traces = []
    for task_id in task_ids:
        trace = executor.run_task(task_id, rendered, run_key=key + "/" + task_id)
        if trace.task_id != task_id:
            raise ValueError("Executor returned a different task")
        if trace.delivered_skill_sha256 and trace.delivered_skill_sha256 != digest(rendered):
            raise ValueError("Executor did not deliver the requested Skill")
        traces.append(trace)
    return traces


def calibrate_patch_scope(llm, executor, skill, active_patches, candidate, bundle,
                          success_pool, config, audit=None):
    positive, negative = build_contrastive_suite(bundle, config)
    if not positive:
        return CalibrationResult(patch=None, trials=(), reason="no_positive_tasks",
                                 positive_task_ids=positive, negative_task_ids=negative)
    baseline = {t.task_id: t for t in success_pool if t.success}
    if any(t not in baseline for t in negative):
        raise ValueError("Local negative tasks must have historical successful traces")
    current, best, best_score, best_traces = candidate, None, -float("inf"), ()
    trials = []
    for iteration in range(config.max_calib_iters):
        rendered = render_skill_with_patches(skill, build_temp_patch_set(active_patches, current),
                                             include_candidates=True)
        key = f"{bundle.bundle_id}/calibration/{iteration + 1:02d}"
        pos = _execute(executor, positive, rendered, key + "/positive")
        neg = _execute(executor, negative, rendered, key + "/negative")
        fixed, failed = [t for t in pos if t.success], [t for t in pos if not t.success]
        regressed = [t for t in neg if not t.success]
        score = len(fixed) / len(pos) - config.regression_penalty * len(regressed) / max(len(neg), 1)
        trial = CalibrationTrial(iteration=iteration + 1, patch=current,
            pos_fixed=tuple(t.task_id for t in fixed), pos_failed=tuple(t.task_id for t in failed),
            neg_regressed=tuple(t.task_id for t in regressed), score=score)
        trials.append(trial)
        if audit is not None:
            audit(trial.model_dump(mode="json"))
        # Select only feasible versions. An equally scoring regressed version
        # must never displace a version with zero local regressions.
        if fixed and not regressed and score > best_score:
            best, best_score, best_traces = current, score, tuple(pos + neg)
        if not failed and not regressed:
            break
        if iteration + 1 < config.max_calib_iters:
            mode = "tighten_scope" if regressed else "clarify_or_broaden"
            current = refine_patch_with_feedback(llm, skill, current, mode,
                baseline_successes=[baseline[t.task_id] for t in regressed],
                pos_failed_traces=failed, neg_regressed_traces=regressed,
                max_obs_chars=config.max_obs_chars)
    selected = (SkillPatch.model_validate({**best.model_dump(), "status": "calibrated"})
                if best is not None else None)
    return CalibrationResult(patch=selected, trials=tuple(trials),
        reason="passed_local_calibration" if selected else "no_positive_fix_without_regression",
        positive_task_ids=positive, negative_task_ids=negative, selected_traces=best_traces)


def check_patch_conflicts(llm, skill, candidate, active_patches):
    remaining = [p for p in active_patches if p.patch_id != candidate.replaces_patch_id]
    if not remaining:
        return ()
    result = llm.complete_structured(prompts.CONFLICTS, json.dumps({
        "candidate": candidate.model_dump(mode="json"),
        "candidate_anchor": skill.clause(candidate.anchor_clause_id).text,
        "active_patches": [{"patch": p.model_dump(mode="json"),
                             "anchor": skill.clause(p.anchor_clause_id).text} for p in remaining],
    }, ensure_ascii=False), ConflictResult)
    identifiers = {p.patch_id for p in remaining}
    if any(c.other_patch_id not in identifiers for c in result.conflicts):
        raise ValueError("Conflict checker references an unknown active patch")
    return tuple(result.conflicts)


def diverse_successes(success_pool, excluded, limit, seed):
    unique = {t.task_id: t for t in success_pool if t.success and t.task_id not in excluded}
    groups = {}
    for task_id, trace in sorted(unique.items()):
        family = trace.task_family or task_id.rsplit("_", 1)[0]
        groups.setdefault(family, []).append(trace)
    rng = random.Random(seed)
    for values in groups.values():
        rng.shuffle(values)
    selected = []
    while groups and len(selected) < limit:
        for family in sorted(list(groups)):
            if len(selected) == limit:
                break
            selected.append(groups[family].pop())
            if not groups[family]:
                del groups[family]
    return selected


def verify_and_gate(llm, executor, skill, active_patches, calibration, bundle,
                    success_pool, config, audit=None):
    if calibration.patch is None:
        raise ValueError("Global gates require a locally calibrated patch")
    patch = calibration.patch
    local_traces = calibration.selected_traces
    conflicts = check_patch_conflicts(llm, skill, patch, active_patches)
    if conflicts:
        patch = refine_patch_with_feedback(llm, skill, patch, "resolve_conflict",
                                           conflicts=conflicts, max_obs_chars=config.max_obs_chars)
        rendered = render_skill_with_patches(skill, build_temp_patch_set(active_patches, patch),
                                             include_candidates=True)
        pos = _execute(executor, calibration.positive_task_ids, rendered, bundle.bundle_id + "/conflict/positive")
        neg = _execute(executor, calibration.negative_task_ids, rendered, bundle.bundle_id + "/conflict/negative")
        if not any(t.success for t in pos) or any(not t.success for t in neg):
            return GateResult(accepted=False, reason="conflict_resolution_failed_local_recheck", patch=patch)
        if check_patch_conflicts(llm, skill, patch, active_patches):
            return GateResult(accepted=False, reason="unresolved_patch_conflict", patch=patch)
        local_traces = tuple(pos + neg)
        patch = SkillPatch.model_validate({**patch.model_dump(), "status": "calibrated"})
    selected = diverse_successes(success_pool, set(calibration.negative_task_ids),
                                 config.max_global_reg_tasks, config.random_seed)
    rendered = render_skill_with_patches(skill, build_temp_patch_set(active_patches, patch), include_candidates=True)
    global_traces = _execute(executor, [t.task_id for t in selected], rendered,
                              bundle.bundle_id + "/global")
    regressions = tuple(t.task_id for t in global_traces if not t.success)
    accepted = len(regressions) <= config.max_regression_tolerance
    result = GateResult(accepted=accepted, reason="accepted" if accepted else "global_regression_gate",
                      patch=patch, regression_task_ids=regressions,
                      global_traces=tuple(global_traces), local_traces=local_traces)
    if audit is not None:
        audit(result.model_dump(mode="json"))
    return result
