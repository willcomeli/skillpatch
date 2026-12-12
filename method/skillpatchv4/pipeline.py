"""Read this file first: the complete v4 learning algorithm with replay-guided iteration."""
from pathlib import Path
from .config import ReplaySettings
from .schemas import AnchorEvidence, FinalBundle, Patch, ContrastiveCase, EVIDENCE_VERSION, digest
from .artifacts import read_json, write_once, atomic_write, encode
from .localization import localize_failures
from .induction import induce_patches, propose_cases, calibrate_once
from .skill import render_skill
from .verification import replay_candidates
from .consolidation import consolidate_and_verify


def evolve_skill(skill, traces, runtime, output):
    output = Path(output)
    protocol = output / 'evidence_protocol.json'
    if (output / 'localization/bundles.json').exists() and not protocol.exists():
        raise ValueError('Legacy localization cache lacks rerun/feedback evidence; use a new experiment directory')
    write_once(protocol, {'version': EVIDENCE_VERSION,
        'inputs_sha256': digest(encode([t.model_dump(mode='json') for t in traces]).decode()),
        'settings': runtime.settings.model_dump(mode='json')})
    write_once(output / 'core.json', skill)
    # 1. Reuse a frozen localization result; new same-task reference runs occur only here.
    bundle_file = output / 'localization/bundles.json'
    bundles = ([AnchorEvidence.model_validate(x) for x in read_json(bundle_file)] if bundle_file.exists()
               else localize_failures(skill, traces, runtime, output / 'localization'))
    candidates = []
    bundle_by_patch = {}
    for bundle in bundles:
        root = output / 'candidates' / bundle.bundle_dir_name
        initial_file = root / 'initial.json'
        if initial_file.exists():
            initial = [Patch.model_validate(x) for x in read_json(initial_file)]
        else:
            initial = induce_patches(bundle, runtime)
            write_once(initial_file, [p.model_dump(mode='json') for p in initial])
        for p0 in initial:
            episode = root / p0.patch_id
            atomic_write(output / 'progress.json', encode({'phase': 'induction', 'patch_id': p0.patch_id}))
            cases_file = episode / 'cases.json'
            if cases_file.exists():
                cases = tuple(ContrastiveCase.model_validate(x) for x in read_json(cases_file))
            else:
                cases = propose_cases(bundle, p0, runtime)
                write_once(cases_file, [c.model_dump(mode='json') for c in cases])
            # 2. Probe p0 with production action Agents. No environment or oracle answer is supplied.
            observations = runtime.probes.probe_cases(cases, render_skill(skill, [p0]))
            write_once(episode / 'observations.json', [o.model_dump(mode='json') for o in observations])
            # 3. Single concise semantic calibration pass before real replay iteration.
            corrected_file = episode / 'calibrated.json'
            if corrected_file.exists():
                p1 = Patch.model_validate(read_json(corrected_file))
            else:
                p1, explanation = calibrate_once(bundle, p0, cases, observations, runtime)
                write_once(episode / 'calibration_feedback.json', explanation)
                write_once(corrected_file, p1)
            candidates.append(p1)
            bundle_by_patch[p1.patch_id] = bundle
    # 4. Bounded real-environment replay feedback loop with lightweight same-family regression checks.
    replay_cfg = getattr(runtime.settings, 'replay', ReplaySettings())
    atomic_write(output / 'progress.json', encode({'phase': 'replay', 'candidates': len(candidates)}))
    retained = replay_candidates(skill, candidates, runtime.execution, output / 'replay',
                                 runtime=runtime, bundles=bundle_by_patch, traces=traces)
    consolidation_enabled = getattr(replay_cfg, 'enable_consolidation', True)
    if consolidation_enabled:
        final = consolidate_and_verify(skill, retained, runtime, output / 'consolidation',
                                       verify_composed=replay_cfg.verify_composed_skill)
    else:
        final = FinalBundle(
            patches=tuple(v.patch for v in retained),
            repaired_tasks={
                v.patch.patch_id: tuple(r.task_id for r in v.replays if r.success)
                for v in retained
            },
            consolidation_log=({'action': 'skipped', 'reason': 'enable_consolidation=false'},),
            regression_tasks={
                v.patch.patch_id: tuple(r.task_id for r in v.regression_replays if r.success)
                for v in retained
            },
        )
        write_once(output / 'consolidation/result.json', final)
    rendered = render_skill(skill, final.patches)
    destination = output / 'final/skill/SKILL.md'
    if destination.exists() and destination.read_bytes() != rendered.encode('utf-8'):
        raise ValueError('Frozen final Skill changed')
    if not destination.exists():
        atomic_write(destination, rendered.encode('utf-8'))
    write_once(output / 'final/patches.json', [p.model_dump(mode='json') for p in final.patches])
    write_once(output / 'final/provenance.json', final)
    result = {
        'status': 'completed',
        'method': 'skillpatchv4',
        'anchors': len({b.anchor_id for b in bundles}),
        'bundles': len(bundles),
        'candidates': len(candidates),
        'replay_retained': len(retained),
        'retained_by_repair': sum(1 for v in retained if v.retained_reason == 'repaired'),
        'retained_by_score_gain': sum(1 for v in retained if v.retained_reason == 'score_gain'),
        'replay_max_iterations': replay_cfg.max_iterations,
        'replay_total_iterations': sum(v.iterations_run for v in retained),
        'consolidation_enabled': consolidation_enabled,
        'final_patches': len(final.patches),
        'calibration_passes_per_candidate': 1,
        'final_skill': str(destination.resolve()),
    }
    write_once(output / 'result.json', result)
    atomic_write(output / 'progress.json', encode(result))
    return result
