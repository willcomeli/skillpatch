"""Domain-isolated patch induction, bounded calibration, and replay-driven hypothesis revision."""
from collections import Counter
from .config import PatchBudgetSettings, ReplaySettings
from .schemas import (InductionOutput, Patch, CasesOutput, ContrastiveCase,
                      CalibrationOutput, RevisionOutput, digest)
from .localization import evidence_materials


def _patch_budget(runtime) -> PatchBudgetSettings:
    return getattr(runtime.settings, 'patch_budget', PatchBudgetSettings())


def _length_errors(items, budget: PatchBudgetSettings):
    errors = []
    for index, item in enumerate(items):
        if len(item.clarification) > budget.max_clarification_chars:
            errors.append(
                f'patch[{index}].clarification is {len(item.clarification)} chars '
                f'(limit {budget.max_clarification_chars})')
        if len(item.example) > budget.max_example_chars:
            errors.append(
                f'patch[{index}].example is {len(item.example)} chars '
                f'(limit {budget.max_example_chars})')
    return errors


def induce_patches(bundle, runtime):
    evidence = evidence_materials(bundle, runtime.settings.localization.max_obs_chars)
    materials = {'evidence': evidence}
    allowed_sources = set(bundle.source_task_ids)
    budget = _patch_budget(runtime)
    # Validate provenance, full failed-source coverage, and concise length budget.
    for attempt in range(3):
        result = runtime.ask('induce_patch', materials, InductionOutput)
        sources_valid = all(len(set(p.source_task_ids)) == len(p.source_task_ids)
                            and set(p.source_task_ids) <= allowed_sources for p in result.patches)
        covered_sources = {t for p in result.patches for t in p.source_task_ids}
        missing_sources = sorted(allowed_sources - covered_sources)
        length_errors = _length_errors(result.patches, budget)
        if sources_valid and not missing_sources and not length_errors:
            break
        if attempt == 2:
            if not sources_valid:
                raise ValueError('Patch provenance still invalid after two correction requests')
            if missing_sources:
                raise ValueError('Induced patches still omit failed source tasks after two correction requests: '
                                 + str(missing_sources))
            raise ValueError('Induced patches still exceed patch length budget after two correction requests: '
                             + '; '.join(length_errors))
        instructions = []
        if not sources_valid:
            instructions.append(
                'Correct the invalid source_task_ids. Use distinct IDs only from allowed_source_task_ids. '
                'Successful reference tasks are comparison evidence, not failed source tasks.')
        if missing_sources:
            instructions.append(
                'Every failed task in allowed_source_task_ids must be covered by at least one patch. '
                'Missing source_task_ids: ' + str(missing_sources) + '.')
        if length_errors:
            instructions.append(
                f'Compress every patch within the strict length budget: '
                f'clarification <= {budget.max_clarification_chars} chars and '
                f'example <= {budget.max_example_chars} chars. Remove hedging/meta-commentary. '
                f'Violations: ' + '; '.join(length_errors) + '.')
        materials = {'evidence': evidence,
            'validation_feedback': {
                'instruction': ' '.join(instructions) + ' Preserve the draft intent where possible.',
                'allowed_source_task_ids': sorted(allowed_sources),
                'missing_source_task_ids': missing_sources,
                'patch_budget': budget.model_dump(mode='json'),
                'previous_response': result.model_dump(mode='json'),
                'correction_attempt': attempt + 1}}
    patches = []
    for index, draft in enumerate(result.patches):
        patches.append(Patch(**draft.model_dump(), anchor_id=bundle.anchor_id,
            patch_id='p_' + digest(bundle.model_dump_json() + str(index))[7:23]))
    return patches


def propose_cases(bundle, patch, runtime):
    cfg = runtime.settings.cases
    result = runtime.ask('propose_cases', {'benchmark': runtime.settings.benchmark,
        'evidence': evidence_materials(bundle, runtime.settings.localization.max_obs_chars),
        'initial_patch': patch.model_dump(mode='json'),
        'inv_count': cfg.inv_count, 'con_count': cfg.con_count,
        'history_limit': int(runtime.execution.config.runner_options.get('action_history_length', 8))}, CasesOutput)
    if Counter(c.type for c in result.cases) != {'INV': cfg.inv_count, 'CON': cfg.con_count}:
        raise ValueError('Case counts differ from the frozen configuration')
    return tuple(ContrastiveCase(**c.model_dump(), case_id=f'{patch.patch_id}_{i + 1:02d}')
                 for i, c in enumerate(result.cases))


def calibrate_once(bundle, initial, cases, observations, runtime):
    if [o.case_id for o in observations] != [c.case_id for c in cases]:
        raise ValueError('Missing or misaligned case observations')
    case_records = [c.model_dump(mode='json') for c in cases]
    if runtime.settings.benchmark == 'appworld':
        # The execution Agent only sees tool outputs in history. Do not let the
        # calibrator judge it against a separate summary that was never shown.
        for record in case_records:
            history = record['input']['history']
            if not history:
                raise ValueError('AppWorld calibration requires the executed interaction prefix')
            record['input']['observation'] = history[-1]['next_observation']
    budget = _patch_budget(runtime)
    base_materials = {'evidence': evidence_materials(bundle, runtime.settings.localization.max_obs_chars),
        'initial_patch': initial.model_dump(mode='json'),
        'cases': case_records,
        'actual_agent_behaviors': [o.model_dump(mode='json') for o in observations]}
    materials = base_materials
    allowed_cases = {c.case_id for c in cases}
    for attempt in range(3):
        result = runtime.ask('calibrate_patch', materials, CalibrationOutput)
        if not set(result.invalid_case_ids) <= allowed_cases:
            raise ValueError('Calibration references an unknown case')
        length_errors = _length_errors([result], budget)
        if not length_errors:
            break
        if attempt == 2:
            raise ValueError('Calibrated patch still exceeds length budget after two correction requests: '
                             + '; '.join(length_errors))
        materials = {**base_materials,
            'validation_feedback': {
                'instruction': (f'Compress clarification to <= {budget.max_clarification_chars} chars and '
                                f'example to <= {budget.max_example_chars} chars. Keep reasoning/caveats in '
                                f'rationale only, not in clarification/example. Violations: '
                                + '; '.join(length_errors)),
                'patch_budget': budget.model_dump(mode='json'),
                'previous_response': result.model_dump(mode='json'),
                'correction_attempt': attempt + 1}}
    corrected = Patch.model_validate({**initial.model_dump(), 'version': 1,
        'clarification': result.clarification, 'example': result.example})
    return corrected, result


def revise_from_replay(bundle, current_patch, replay_history, runtime):
    """Revise a patch from real environment replay (and any same-family regression) traces."""
    budget = _patch_budget(runtime)
    replay_cfg = getattr(runtime.settings, 'replay', ReplaySettings())
    base_materials = {
        'evidence': evidence_materials(bundle, runtime.settings.localization.max_obs_chars),
        'current_patch': current_patch.model_dump(mode='json'),
        'iteration': len(replay_history) + 1,
        'max_iterations': replay_cfg.max_iterations,
        'patch_budget': budget.model_dump(mode='json'),
        'replay_history': replay_history,
    }
    materials = base_materials
    for attempt in range(3):
        result = runtime.ask('revise_patch', materials, RevisionOutput)
        length_errors = _length_errors([result], budget)
        if not length_errors:
            break
        if attempt == 2:
            raise ValueError('Revised patch still exceeds length budget after two correction requests: '
                             + '; '.join(length_errors))
        materials = {**base_materials,
            'validation_feedback': {
                'instruction': (f'Compress clarification to <= {budget.max_clarification_chars} chars and '
                                f'example to <= {budget.max_example_chars} chars. Put all diagnosis, '
                                f'uncertainty, and hypothesis discussion in hypothesis/rationale only. '
                                f'Violations: ' + '; '.join(length_errors)),
                'patch_budget': budget.model_dump(mode='json'),
                'previous_response': result.model_dump(mode='json'),
                'correction_attempt': attempt + 1}}
    revised = Patch.model_validate({
        **current_patch.model_dump(),
        'version': current_patch.version + 1,
        'clarification': result.clarification,
        'example': result.example,
    })
    return revised, result
