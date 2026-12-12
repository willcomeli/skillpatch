"""Deduplicate verified patches; semantic merges and composed skills require real rechecks."""
from pathlib import Path
from .artifacts import read_json, write_once
from .config import PatchBudgetSettings
from .schemas import ConsolidationOutput, FinalBundle, Patch, digest
from .verification import replay_tasks


def _patch_budget(runtime) -> PatchBudgetSettings:
    return getattr(runtime.settings, 'patch_budget', PatchBudgetSettings())


def _merge_length_errors(merges, budget: PatchBudgetSettings):
    errors = []
    for index, group in enumerate(merges):
        if len(group.clarification) > budget.max_clarification_chars:
            errors.append(
                f'merges[{index}].clarification is {len(group.clarification)} chars '
                f'(limit {budget.max_clarification_chars})')
        if len(group.example) > budget.max_example_chars:
            errors.append(
                f'merges[{index}].example is {len(group.example)} chars '
                f'(limit {budget.max_example_chars})')
    return errors


def _propose_consolidation(skill, patches, repaired, runtime):
    budget = _patch_budget(runtime)
    base_materials = {
        'clauses': [c.model_dump() for c in skill.clauses],
        'patches': [p.model_dump(mode='json') for p in patches.values()],
        'repaired_tasks': repaired,
    }
    materials = base_materials
    for attempt in range(3):
        proposal = runtime.ask('consolidate', materials, ConsolidationOutput)
        length_errors = _merge_length_errors(proposal.merges, budget)
        if not length_errors:
            return proposal
        if attempt == 2:
            raise ValueError('Consolidated merge still exceeds patch length budget after two correction requests: '
                             + '; '.join(length_errors))
        materials = {
            **base_materials,
            'validation_feedback': {
                'instruction': (f'Compress merged patches within the strict length budget: '
                                f'clarification <= {budget.max_clarification_chars} chars and '
                                f'example <= {budget.max_example_chars} chars. Violations: '
                                + '; '.join(length_errors)),
                'patch_budget': budget.model_dump(mode='json'),
                'previous_response': proposal.model_dump(mode='json'),
                'correction_attempt': attempt + 1,
            },
        }
    raise AssertionError('Unreachable consolidation state')


def _verify_composed_and_prune(skill, patches, repaired, reg_tasks, runtime, log):
    check_tasks = sorted(
        {t for ts in repaired.values() for t in ts}
        | {t for ts in reg_tasks.values() for t in ts}
    )
    if not check_tasks or len(patches) <= 1:
        return
    base_results = replay_tasks(
        skill, list(patches.values()), check_tasks, runtime.execution,
        'consolidation/composed/v0', 'composed')
    passed_count = sum(1 for r in base_results if r.success)
    failed_tasks = sorted(r.task_id for r in base_results if not r.success)
    print(f"[v4 consolidate] composed_verify: passed={passed_count}/{len(check_tasks)} "
          f"failed={failed_tasks}", flush=True)
    log.append({
        'action': 'composed_verify',
        'round': 0,
        'checked_tasks': check_tasks,
        'passed': passed_count,
        'total': len(check_tasks),
        'failed_tasks': failed_tasks,
        'accepted': not failed_tasks,
    })
    prune_round = 0
    while failed_tasks and len(patches) > 1:
        prune_round += 1
        # Test removing patches from lowest repair count first to resolve cross-patch interference.
        ordered_pids = sorted(patches, key=lambda pid: (len(repaired[pid]), len(patches[pid].source_task_ids), pid))
        best_prune = None
        for pid in ordered_pids:
            remaining = [p for k, p in patches.items() if k != pid]
            probe_tasks = sorted(set(failed_tasks) | set(repaired[pid]))
            probe_results = replay_tasks(
                skill, remaining, probe_tasks, runtime.execution,
                f'consolidation/prune/{prune_round:02d}/{pid}', f'without_{pid}')
            probe_map = {r.task_id: r.success for r in probe_results}
            newly_fixed = sum(1 for t in failed_tasks if probe_map.get(t, False))
            lost_repairs = sum(1 for t in repaired[pid] if t not in failed_tasks and not probe_map.get(t, False))
            if newly_fixed <= lost_repairs:
                continue
            full_results = replay_tasks(
                skill, remaining, check_tasks, runtime.execution,
                f'consolidation/composed/r{prune_round:02d}_without_{pid}', f'composed_without_{pid}')
            new_passed = sum(1 for r in full_results if r.success)
            if new_passed > passed_count:
                best_prune = (new_passed, pid, full_results)
                break
        if best_prune is None:
            break
        new_passed, drop_pid, full_results = best_prune
        del patches[drop_pid]
        del repaired[drop_pid]
        del reg_tasks[drop_pid]
        passed_count = new_passed
        failed_tasks = sorted(r.task_id for r in full_results if not r.success)
        log.append({
            'action': 'composed_prune',
            'round': prune_round,
            'removed': drop_pid,
            'checked_tasks': check_tasks,
            'passed': passed_count,
            'total': len(check_tasks),
            'failed_tasks': failed_tasks,
        })


def consolidate_and_verify(skill, verified, runtime, output, *, verify_composed: bool = False):
    output = Path(output)
    result_file = output / 'result.json'
    if result_file.exists():
        return FinalBundle.model_validate(read_json(result_file))
    patches, repaired, reg_tasks, log = {}, {}, {}, []
    source_scores = {}
    identical = {}
    for record in verified:
        p = record.patch
        key = (p.anchor_id, p.clarification, p.example)
        if key in identical:
            old = identical[key]
            source_ids = tuple(dict.fromkeys((*patches[old].source_task_ids, *p.source_task_ids)))
            patches[old] = patches[old].model_copy(update={'source_task_ids': source_ids})
            repaired[old] = tuple(dict.fromkeys((*repaired[old], *record.repaired_task_ids)))
            reg_tasks[old] = tuple(dict.fromkeys((*reg_tasks[old], *record.regression_task_ids)))
            log.append({'action': 'exact_dedup', 'removed': p.patch_id, 'retained': old})
        else:
            identical[key] = p.patch_id
            patches[p.patch_id] = p
            repaired[p.patch_id] = record.repaired_task_ids
            reg_tasks[p.patch_id] = record.regression_task_ids
            source_scores[p.patch_id] = {r.task_id: r.score for r in record.replays}
    if len(patches) > 1:
        proposal_file = output / 'proposal.json'
        if proposal_file.exists():
            proposal = ConsolidationOutput.model_validate(read_json(proposal_file))
        else:
            proposal = _propose_consolidation(skill, patches, repaired, runtime)
            write_once(proposal_file, proposal)
        mentioned = set()
        for group in proposal.merges:
            if (len(set(group.patch_ids)) != len(group.patch_ids) or
                    not set(group.patch_ids) <= patches.keys() or mentioned & set(group.patch_ids)):
                raise ValueError('Consolidation groups must reference disjoint existing patches')
            if group.anchor_id not in {patches[p].anchor_id for p in group.patch_ids}:
                raise ValueError('Consolidation cannot invent a new anchor')
            mentioned.update(group.patch_ids)
        for index, group in enumerate(proposal.merges):
            sources = tuple(sorted({t for pid in group.patch_ids for t in patches[pid].source_task_ids}))
            covered = tuple(sorted({t for pid in group.patch_ids for t in repaired[pid]}))
            affected_reg = tuple(sorted({t for pid in group.patch_ids for t in reg_tasks[pid]}))
            merged = Patch(patch_id='m_' + digest(group.model_dump_json())[7:23],
                anchor_id=group.anchor_id, clarification=group.clarification, example=group.example,
                source_task_ids=sources, parent_patch_ids=group.patch_ids, version=1)
            proposed = [p for pid, p in patches.items() if pid not in group.patch_ids] + [merged]
            strict_check = tuple(sorted(set(covered) | set(affected_reg)))
            if strict_check:
                results = replay_tasks(skill, proposed, strict_check, runtime.execution,
                    f'consolidation/{index:02d}/{merged.patch_id}', merged.patch_id)
                accepted = all(r.success for r in results)
            else:
                results = replay_tasks(skill, proposed, sources, runtime.execution,
                    f'consolidation/{index:02d}/{merged.patch_id}', merged.patch_id)
                old_scores = [source_scores.get(pid, {}).get(t, 0.0)
                              for pid in group.patch_ids for t in patches[pid].source_task_ids]
                old_mean = sum(old_scores) / len(old_scores) if old_scores else 0.0
                new_mean = sum(r.score for r in results) / len(results) if results else 0.0
                accepted = new_mean >= old_mean - 1e-9
            log.append({'action': 'semantic_merge', 'accepted': accepted,
                'proposal': group.model_dump(mode='json'), 'patch': merged.model_dump(mode='json'),
                'replays': [r.model_dump(mode='json') for r in results]})
            if accepted:
                for pid in group.patch_ids:
                    del patches[pid]
                    del repaired[pid]
                    del reg_tasks[pid]
                    source_scores.pop(pid, None)
                patches[merged.patch_id] = merged
                repaired[merged.patch_id] = covered
                reg_tasks[merged.patch_id] = affected_reg
                source_scores[merged.patch_id] = {r.task_id: r.score for r in results}
    if verify_composed and len(patches) > 1:
        _verify_composed_and_prune(skill, patches, repaired, reg_tasks, runtime, log)
    result = FinalBundle(patches=tuple(patches.values()), repaired_tasks=repaired,
                         consolidation_log=tuple(log), regression_tasks=reg_tasks)
    write_once(result_file, result)
    return result
