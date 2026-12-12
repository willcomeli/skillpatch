"""Official source-task replay, bounded replay-feedback iteration, and same-family regression checks."""
from pathlib import Path
from .artifacts import read_json, write_once
from .config import ReplaySettings
from .execution import read_native_trace
from .induction import revise_from_replay
from .localization import compact_trace
from .schemas import Patch, ReplayIterationRecord, ReplayResult, RevisionOutput, VerifiedPatch
from .skill import render_skill


def replay_tasks_with_traces(skill, patches, task_ids, execution, phase, patch_id):
    rendered = render_skill(skill, patches)
    results, traces = [], {}
    for task in sorted(set(task_ids)):
        trace = execution.run_task(task, rendered, run_key=f'{phase}/{task}')
        traces[task] = trace
        results.append(ReplayResult(patch_id=patch_id, task_id=task, success=trace.success,
            score=trace.score, trace_id=trace.trace_id, source_path=trace.source_path,
            delivered_skill_sha256=trace.delivered_skill_sha256, feedback=trace.feedback,
            termination_reason=trace.termination_reason))
    return tuple(results), traces


def replay_tasks(skill, patches, task_ids, execution, phase, patch_id):
    results, _ = replay_tasks_with_traces(skill, patches, task_ids, execution, phase, patch_id)
    return results


def select_regression_tasks(source_task_ids, traces, samples_per_family):
    if not traces or samples_per_family <= 0:
        return ()
    train = [t for t in traces if not t.split or t.split == 'train']
    source_set = set(source_task_ids)
    families = sorted({t.task_family.strip() for t in train
                       if t.task_id in source_set and t.task_family and t.task_family.strip()})
    if not families:
        return ()
    selected = []
    for fam in families:
        candidates = sorted({t.task_id for t in train
                             if t.success and t.task_family and t.task_family.strip() == fam
                             and t.task_id not in source_set})
        selected.extend(candidates[:samples_per_family])
    return tuple(dict.fromkeys(selected))


def _initial_scores(traces):
    buckets = {}
    for t in traces or ():
        buckets.setdefault(t.task_id, []).append(float(t.score))
    return {tid: sum(scores) / len(scores) for tid, scores in buckets.items()}


def _history_trace_payload(replay_result, trace_map, skill_id, rendered_skill, max_obs_chars, benchmark):
    trace = trace_map.get(replay_result.task_id)
    if trace is None and replay_result.source_path and benchmark:
        source_path = Path(replay_result.source_path)
        if source_path.is_file():
            try:
                trace = read_native_trace(source_path, benchmark, skill_id, rendered_skill)
            except Exception:
                trace = None
    if trace is not None:
        return compact_trace(trace, max_obs_chars)
    return {
        'task_id': replay_result.task_id,
        'trace_id': replay_result.trace_id,
        'success': replay_result.success,
        'score': replay_result.score,
        'termination_reason': replay_result.termination_reason,
        'feedback': replay_result.feedback.model_dump(mode='json'),
    }


def _regression_ok(reg_replays, max_drop: float) -> bool:
    if not reg_replays:
        return True
    if max_drop <= 0.0:
        return all(r.success for r in reg_replays)
    mean_score = sum(r.score for r in reg_replays) / len(reg_replays)
    return (1.0 - mean_score) <= max_drop + 1e-9


def _iteration_rank(rec: ReplayIterationRecord):
    repaired_count = sum(1 for r in rec.replays if r.success)
    return (
        bool(rec.qualifies_for_retention and rec.regression_passed),
        repaired_count,
        round(rec.source_mean_score, 6),
        round(rec.score_gain, 6),
        -(len(rec.patch.clarification) + len(rec.patch.example)),
    )


def replay_candidates(skill, candidates, execution, output, *, runtime=None, bundles=None, traces=None):
    output = Path(output)
    retained_file = output / 'retained.json'
    if retained_file.exists():
        return [VerifiedPatch.model_validate(x) for x in read_json(retained_file)]
    if runtime is None:
        replay_cfg = ReplaySettings(max_iterations=1, retain_on_score_gain=0.0,
                                    regression_samples_per_family=0, verify_composed_skill=False)
    else:
        replay_cfg = getattr(runtime.settings, 'replay', ReplaySettings())
    init_scores = _initial_scores(traces)
    retained = []
    for patch in candidates:
        final_file = output / (patch.patch_id + '.json')
        if final_file.exists():
            record = VerifiedPatch.model_validate(read_json(final_file))
            if record.retained_reason in {'repaired', 'score_gain'} or (
                    not record.retained_reason and bool(record.repaired_task_ids)):
                retained.append(record)
            continue
        bundle = (bundles or {}).get(patch.patch_id)
        reg_task_ids = select_regression_tasks(
            patch.source_task_ids, traces or (), replay_cfg.regression_samples_per_family)
        init_mean = sum(init_scores.get(t, 0.0) for t in patch.source_task_ids) / len(patch.source_task_ids)
        patch_dir = output / patch.patch_id
        current = patch
        seen_texts = set()
        iteration_records = []
        history_payloads = []
        pending_hypothesis, pending_rationale = '', ''
        for iteration in range(1, replay_cfg.max_iterations + 1):
            seen_texts.add((current.clarification.strip(), current.example.strip()))
            iter_file = patch_dir / f'iter_{iteration:02d}.json'
            phase_src = (f'replay/{patch.patch_id}' if iteration == 1
                         else f'replay/{patch.patch_id}/iter_{iteration:02d}')
            phase_reg = f'regression/{patch.patch_id}/iter_{iteration:02d}'
            src_traces, reg_traces = {}, {}
            if iter_file.exists():
                rec = ReplayIterationRecord.model_validate(read_json(iter_file))
                current = rec.patch
            else:
                src_replays, src_traces = replay_tasks_with_traces(
                    skill, [current], current.source_task_ids, execution, phase_src, current.patch_id)
                repaired_count = sum(1 for r in src_replays if r.success)
                mean_score = sum(r.score for r in src_replays) / len(src_replays)
                max_score = max(r.score for r in src_replays)
                score_gain = mean_score - init_mean
                qualifies = (repaired_count >= 1) or (
                    replay_cfg.retain_on_score_gain > 0.0
                    and score_gain >= replay_cfg.retain_on_score_gain - 1e-9
                    and max_score >= replay_cfg.min_score_for_partial_retain - 1e-9)
                if qualifies and reg_task_ids:
                    reg_replays, reg_traces = replay_tasks_with_traces(
                        skill, [current], reg_task_ids, execution, phase_reg, current.patch_id)
                    reg_passed = _regression_ok(reg_replays, replay_cfg.max_regression_drop)
                else:
                    reg_replays, reg_passed = (), True
                rec = ReplayIterationRecord(
                    iteration=iteration,
                    patch=current,
                    replays=src_replays,
                    regression_replays=reg_replays,
                    hypothesis=pending_hypothesis,
                    rationale=pending_rationale,
                    source_mean_score=round(mean_score, 6),
                    score_gain=round(score_gain, 6),
                    regression_passed=reg_passed,
                    qualifies_for_retention=qualifies,
                )
                write_once(iter_file, rec)
                print(f"[v4 replay] {patch.patch_id} iter {iteration}/{replay_cfg.max_iterations}: "
                      f"repaired={repaired_count}/{len(src_replays)} mean={mean_score:.3f} "
                      f"gain={score_gain:+.3f} reg_ok={reg_passed}", flush=True)
            iteration_records.append(rec)
            all_repaired = all(r.success for r in rec.replays)
            if all_repaired and rec.regression_passed:
                break
            if iteration >= replay_cfg.max_iterations or runtime is None or bundle is None:
                break
            rendered_cur = render_skill(skill, [rec.patch])
            max_obs = runtime.settings.localization.max_obs_chars
            bench = getattr(runtime.settings, 'benchmark', '')
            history_payloads.append({
                'iteration': rec.iteration,
                'patch': rec.patch.model_dump(mode='json'),
                'hypothesis': rec.hypothesis,
                'rationale': rec.rationale,
                'initial_mean_score': round(init_mean, 6),
                'source_mean_score': rec.source_mean_score,
                'score_gain': rec.score_gain,
                'regression_passed': rec.regression_passed,
                'source_replays': [_history_trace_payload(
                    r, src_traces, skill.skill_id, rendered_cur, max_obs, bench) for r in rec.replays],
                'regression_replays': [_history_trace_payload(
                    r, reg_traces, skill.skill_id, rendered_cur, max_obs, bench) for r in rec.regression_replays],
            })
            rev_file = patch_dir / f'revision_{iteration + 1:02d}.json'
            if rev_file.exists():
                rev_saved = read_json(rev_file)
                next_patch = Patch.model_validate(rev_saved['patch'])
                rev_out = RevisionOutput.model_validate(rev_saved['revision'])
            else:
                next_patch, rev_out = revise_from_replay(bundle, rec.patch, history_payloads, runtime)
                write_once(rev_file, {
                    'patch': next_patch.model_dump(mode='json'),
                    'revision': rev_out.model_dump(mode='json'),
                })
            pending_hypothesis, pending_rationale = rev_out.hypothesis, rev_out.rationale
            if (next_patch.clarification.strip(), next_patch.example.strip()) in seen_texts:
                break
            current = next_patch
        best = max(iteration_records, key=_iteration_rank)
        if best.qualifies_for_retention and best.regression_passed:
            reason = 'repaired' if any(r.success for r in best.replays) else 'score_gain'
        elif best.qualifies_for_retention and not best.regression_passed:
            reason = 'rejected_regression'
        else:
            reason = 'rejected_no_gain'
        record = VerifiedPatch(
            patch=best.patch,
            replays=best.replays,
            regression_replays=best.regression_replays,
            iterations_run=len(iteration_records),
            selected_iteration=best.iteration,
            retained_reason=reason,
            initial_mean_score=round(init_mean, 6),
            replay_mean_score=best.source_mean_score,
        )
        write_once(final_file, record)
        if reason in {'repaired', 'score_gain'}:
            retained.append(record)
    write_once(retained_file, [v.model_dump(mode='json') for v in retained])
    return retained
