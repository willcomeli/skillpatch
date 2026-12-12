"""Joint localization over original, rerun, successful and verifier evidence."""
from collections import Counter
from .schemas import Alignment, AnchorEvidence, EvidencePair, ReferenceSelection, Window
from .artifacts import write_once


def compact_trace(trace, max_obs_chars):
    data = trace.model_dump(mode='json')
    for key in ('source_path', 'source_sha256', 'delivered_skill_sha256'):
        data.pop(key, None)
    data['feedback'].pop('source_path', None)

    def shorten(value):
        if value is None or len(value) <= max_obs_chars:
            return value
        half = max_obs_chars // 2
        return value[:half] + f' [TRUNCATED: original {len(value)} chars; omitted middle] ' + value[-half:]

    data['initial_observation'] = shorten(data['initial_observation'])
    for step in data['steps']:
        for field in ('observation', 'observation_before'):
            original = step[field]
            step[field] = shorten(original)
            step[field + '_truncated'] = original is not None and step[field] != original
    return data


def _shorten_text(value, limit):
    if value is None or len(value) <= limit:
        return value
    half = max(limit // 2, 1)
    return value[:half] + f' [TRUNCATED: original {len(value)} chars; omitted middle] ' + value[-half:]


def _trim_step_fields(steps, obs_limit, *, drop_obs_before=False, thought_limit=None):
    for step in steps:
        if drop_obs_before:
            step.pop('observation_before', None)
            step.pop('observation_before_truncated', None)
        elif 'observation_before' in step:
            orig = step['observation_before']
            step['observation_before'] = _shorten_text(orig, obs_limit)
            step['observation_before_truncated'] = orig is not None and step['observation_before'] != orig
        if 'observation' in step:
            orig = step['observation']
            step['observation'] = _shorten_text(orig, obs_limit)
            step['observation_truncated'] = orig is not None and step['observation'] != orig
        if thought_limit is not None:
            for field in ('thought', 'action'):
                if field in step and step[field] is not None:
                    step[field] = _shorten_text(step[field], thought_limit)


def _summarize_background_trace(trace_dict, obs_limit, keep_head=2, keep_tail=6):
    if not trace_dict:
        return trace_dict
    steps = trace_dict.get('steps') or []
    if len(steps) > keep_head + keep_tail:
        omitted = len(steps) - keep_head - keep_tail
        trace_dict['steps'] = steps[:keep_head] + steps[-keep_tail:]
        trace_dict['steps_omitted_middle'] = omitted
    if 'initial_observation' in trace_dict:
        trace_dict['initial_observation'] = _shorten_text(trace_dict['initial_observation'], obs_limit)
    _trim_step_fields(trace_dict.get('steps') or [], obs_limit, drop_obs_before=True, thought_limit=obs_limit)
    return trace_dict


def _dedupe_additional_windows(pair):
    seen = set()
    for primary in (pair.get('failed'), pair.get('successful')):
        if primary:
            seen.add((primary.get('trace_id'), tuple(primary.get('selected_range') or ())))
    kept = []
    for win in pair.get('additional_windows') or []:
        key = (win.get('trace_id'), tuple(win.get('selected_range') or ()))
        if key not in seen:
            seen.add(key)
            kept.append(win)
    pair['additional_windows'] = kept


def evidence_materials(bundle, max_obs_chars, max_total_chars=180000):
    """Same grounded evidence for induction, case proposal, calibration and replay revision.

    Applies progressive compaction only when serialized evidence exceeds max_total_chars
    so multi-task bundles with long tool outputs stay safely inside LLM gateway limits.
    """
    import json

    data = bundle.model_dump(mode='json')
    for pair, saved in zip(data['pairs'], bundle.pairs):
        pair['original'] = compact_trace(saved.original, max_obs_chars) if saved.original else None
        pair['reruns'] = [compact_trace(t, max_obs_chars) for t in saved.reruns]
        pair['references'] = [compact_trace(t, max_obs_chars) for t in saved.references]
        _dedupe_additional_windows(pair)
        # Selected windows retain full observations unless total payload exceeds max_total_chars.
        for window in [pair['failed'], pair['successful'], *pair['additional_windows']]:
            if window:
                window['feedback'].pop('source_path', None)

    def payload_size():
        return len(json.dumps(data, ensure_ascii=False))

    if payload_size() <= max_total_chars:
        return data

    # Level 1: drop redundant observation_before (already present as prior step's observation)
    # and cap oversized single-step window observations/thoughts.
    win_cap = max(max_obs_chars * 2, 2400)
    for pair in data['pairs']:
        for tr in [pair['original'], *pair['reruns'], *pair['references']]:
            if tr:
                _trim_step_fields(tr.get('steps') or [], max_obs_chars, drop_obs_before=True, thought_limit=win_cap)
        for window in [pair['failed'], pair['successful'], *pair['additional_windows']]:
            if window:
                _trim_step_fields(window.get('steps') or [], win_cap, drop_obs_before=True, thought_limit=win_cap)
    if payload_size() <= max_total_chars:
        return data

    # Level 2: keep localized windows intact, summarize full background traces to head+tail steps.
    for pair in data['pairs']:
        pair['original'] = _summarize_background_trace(pair['original'], max_obs_chars)
        pair['reruns'] = [_summarize_background_trace(t, max_obs_chars) for t in pair['reruns']]
        pair['references'] = [_summarize_background_trace(t, max_obs_chars) for t in pair['references']]
    if payload_size() <= max_total_chars:
        return data

    # Level 3: progressively tighten per-step caps until safely under max_total_chars.
    for cap in (max_obs_chars, 600, 300, 160):
        for pair in data['pairs']:
            pair['original'] = _summarize_background_trace(pair['original'], cap, keep_head=1, keep_tail=3)
            pair['reruns'] = [_summarize_background_trace(t, cap, keep_head=1, keep_tail=3) for t in pair['reruns'][:1]]
            pair['references'] = [_summarize_background_trace(t, cap, keep_head=1, keep_tail=3) for t in pair['references'][:1]]
            for window in [pair['failed'], pair['successful'], *pair['additional_windows']]:
                if window:
                    _trim_step_fields(window.get('steps') or [], cap, drop_obs_before=True, thought_limit=cap)
        if payload_size() <= max_total_chars:
            break
    return data


def source_window(trace, bounds):
    if bounds is None or not 1 <= bounds[0] <= bounds[1] <= len(trace.steps):
        raise ValueError('LLM window is outside the saved trace')
    start, end = max(1, bounds[0] - 1), min(len(trace.steps), bounds[1] + 1)
    return Window(trace_id=trace.trace_id, task_id=trace.task_id, task_query=trace.task_query,
        selected_range=bounds, steps=trace.steps[start - 1:end], success=trace.success,
        max_steps=trace.max_steps, termination_reason=trace.termination_reason,
        score=trace.score, feedback=trace.feedback)


def collect_reference_rollouts(failed, skill, runtime, cfg, rerun_cache=None):
    if rerun_cache is not None and failed.task_id in rerun_cache:
        return list(rerun_cache[failed.task_id])
    attempts = []
    for number in range(1, cfg.max_reference_rollouts + 1):
        trace = runtime.execution.run_task(failed.task_id, skill.raw_text,
            run_key=f'reference/{failed.task_id}/{number:02d}')
        attempts.append(trace)
        if trace.success:
            break
    if rerun_cache is not None:
        rerun_cache[failed.task_id] = list(attempts)
    return attempts


def select_cross_task_references(failed, attempts, success_pool, runtime, cfg, output):
    dedup = {t.trace_id: t for t in success_pool if t.success and t.task_id != failed.task_id}
    pool = [dedup[k] for k in sorted(dedup)]
    if not pool:
        selected = []
    else:
        records = []
        for t in pool:
            compacted = compact_trace(t, cfg.max_obs_chars)
            steps = compacted['steps']
            records.append({
                'trace_id': t.trace_id,
                'task_id': t.task_id,
                'task_query': t.task_query,
                'task_family': t.task_family,
                'tools': sorted(set(t.tool_sequence)),
                'step_count': len(steps),
                'early_steps': steps[:3],
                'final_steps': steps[-4:],
            })
        materials = {'failed': compact_trace(failed, cfg.max_obs_chars),
            'reruns': [compact_trace(t, cfg.max_obs_chars) for t in attempts],
            'top_k': cfg.top_k_success_references, 'successful_candidates': records}
        lookup = {t.trace_id: t for t in pool}
        request = materials
        for number in range(1, 4):
            choice = runtime.ask('select_references', request, ReferenceSelection)
            if (len(choice.trace_ids) == len(set(choice.trace_ids)) and
                    len(choice.trace_ids) <= cfg.top_k_success_references and all(t in lookup for t in choice.trace_ids)):
                break
            error = ('Reference selector returned invalid or duplicate IDs, or exceeded top_k. '
                'Select at most ' + str(cfg.top_k_success_references) + ' distinct exact supplied trace IDs: '
                + str(list(lookup)))
            write_once(output / f'reference_validation_error-{number:02d}.json',
                {'selection': choice.model_dump(mode='json'), 'error': error})
            if number == 3:
                raise ValueError(error)
            request = {**materials, 'previous_selection': choice.model_dump(mode='json'),
                       'validation_feedback': error}
        selected = [lookup[t] for t in choice.trace_ids]
    kind = 'cross_task' if selected else 'none'
    write_once(output / 'reference.json', {'kind': kind,
        'attempts': [t.model_dump(mode='json') for t in attempts], 'selected': [t.trace_id for t in selected]})
    return selected, kind


def references_for(failed, success_pool, skill, runtime, cfg, output):
    attempts = collect_reference_rollouts(failed, skill, runtime, cfg)
    first_success = next((t for t in attempts if t.success), None)
    if first_success is not None:
        write_once(output / 'reference.json', {'kind': 'same_task',
            'attempts': [t.model_dump(mode='json') for t in attempts], 'selected': [first_success.trace_id]})
        return attempts, [first_success], 'same_task'
    selected, kind = select_cross_task_references(failed, attempts, success_pool, runtime, cfg, output)
    return attempts, selected, kind


def alignment_windows(skill, failed, attempts, references, result):
    """Validate every citation before publishing a diagnosis, including abstentions."""
    supplied = {t.trace_id: t for t in [failed, *attempts, *references]}
    positive = None
    if result.success_trace_id is not None:
        chosen = next((t for t in references if t.trace_id == result.success_trace_id), None)
        if chosen is None:
            raise ValueError('Alignment cites a successful reference that was not provided: ' + result.success_trace_id)
        positive = source_window(chosen, result.success_window)
    elif result.success_window is not None:
        raise ValueError('Successful window without a referenced trace')
    windows = []
    for item in result.evidence_windows:
        if item.trace_id not in supplied:
            raise ValueError('Evidence window cites a trace outside this diagnosis: ' + item.trace_id)
        windows.append(source_window(supplied[item.trace_id], item.bounds))
    for ref in result.feedback_refs:
        allowed = [c.check_id for c in supplied[ref.trace_id].feedback.checks] if ref.trace_id in supplied else []
        if ref.check_id not in allowed:
            raise ValueError('Feedback citation is not bound to the cited trace: '
                + ref.model_dump_json() + '. Allowed check IDs for that trace: ' + str(allowed)
                + '. Use exact supplied IDs; do not infer or automatically substitute a match.')
    primary = None
    if result.anchor_id is not None:
        skill.clause(result.anchor_id)
        primary = source_window(failed, result.fail_window)
    elif result.fail_window is not None:
        source_window(failed, result.fail_window)
    return primary, positive, tuple(windows)


def localize_failures(skill, traces, runtime, output):
    cfg = runtime.settings.localization
    if any(t.split and t.split != 'train' for t in traces):
        raise ValueError('Localization only accepts training trajectories')
    failed_traces = sorted((t for t in traces if not t.success), key=lambda t: (t.task_id, t.trace_id))
    # Pass 1: collect all original-Skill reference rollouts so newly discovered successes
    # can be shared deterministically with same-domain failures in Pass 2.
    rerun_cache = {}
    attempts_by_trace = {}
    expanded_successes = {t.trace_id: t for t in traces if t.success}
    for failed in failed_traces:
        episode = output / failed.trace_id
        if not failed.steps:
            write_once(episode / 'unlocated.json', {'reason': 'empty_saved_trajectory'})
            continue
        attempts = collect_reference_rollouts(failed, skill, runtime, cfg, rerun_cache=rerun_cache)
        attempts_by_trace[failed.trace_id] = attempts
        for attempt in attempts:
            if attempt.success:
                expanded_successes[attempt.trace_id] = attempt
    success_pool = [expanded_successes[k] for k in sorted(expanded_successes)]
    # Pass 2: select references (if needed), localize each failure, and group by domain/family.
    group_by_family = getattr(cfg, 'group_by_family', True)
    grouped = {}
    for failed in failed_traces:
        if failed.trace_id not in attempts_by_trace:
            continue
        episode = output / failed.trace_id
        attempts = attempts_by_trace[failed.trace_id]
        first_success = next((a for a in attempts if a.success), None)
        if first_success is not None:
            references, kind = [first_success], 'same_task'
            write_once(episode / 'reference.json', {'kind': 'same_task',
                'attempts': [t.model_dump(mode='json') for t in attempts], 'selected': [first_success.trace_id]})
        else:
            references, kind = select_cross_task_references(failed, attempts, success_pool, runtime, cfg, episode)
        materials = {'clauses': [c.model_dump() for c in skill.clauses],
            'failed': compact_trace(failed, cfg.max_obs_chars),
            'reruns': [compact_trace(t, cfg.max_obs_chars) for t in attempts],
            'references': [compact_trace(t, cfg.max_obs_chars) for t in references],
            'reference_type': kind}
        request = materials
        for number in range(1, 4):
            result = runtime.ask('localize', request, Alignment)
            try:
                primary, positive, windows = alignment_windows(skill, failed, attempts, references, result)
            except ValueError as error:
                write_once(episode / f'alignment_validation_error-{number:02d}.json',
                    {'alignment': result.model_dump(mode='json'), 'error': str(error)})
                if number == 3:
                    raise
                request = {**materials, 'previous_alignment': result.model_dump(mode='json'),
                    'validation_feedback': 'The previous alignment was rejected. Correct its source references '
                        'and ranges using the supplied evidence; return the complete Alignment. ' + str(error)}
            else:
                break
        write_once(episode / 'alignment.json', result)
        if result.anchor_id is None:
            continue
        pair = EvidencePair(failed=primary, successful=positive,
            reference_type=kind if positive else 'none', original=failed, reruns=tuple(attempts),
            references=tuple(references), diagnosis=result, additional_windows=windows)
        domain_key = failed.task_family.strip() if group_by_family and failed.task_family else ''
        group_key = ('family', domain_key) if domain_key else ('anchor', result.anchor_id)
        grouped.setdefault(group_key, []).append((result.anchor_id, pair))
    bundles = []
    for (kind_tag, key), entries in grouped.items():
        pairs = tuple(pair for _, pair in entries)
        if kind_tag == 'family':
            counts = Counter(anchor for anchor, _ in entries)
            anchor_id = min(counts, key=lambda a: (-counts[a], skill.clause(a).index))
            domain_key = key
        else:
            anchor_id = key
            domain_key = ''
        bundles.append(AnchorEvidence(anchor_id=anchor_id, anchor_text=skill.clause(anchor_id).text,
            pairs=pairs, skill_context=skill.raw_text, domain_key=domain_key))
    bundles.sort(key=lambda b: (b.anchor_id, b.domain_key))
    write_once(output / 'bundles.json', [b.model_dump(mode='json') for b in bundles])
    return bundles
