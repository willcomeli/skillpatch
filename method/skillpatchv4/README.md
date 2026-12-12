# SkillPatch v4

v4 implements cross-rollout localization with domain-isolated grouping, concise single-pass calibration,
bounded real-environment replay-feedback hypothesis iteration, lightweight same-family regression checks,
and verified consolidation. Core Skill text remains byte-for-byte unchanged; concise clarification/example
annotations are inserted after stable anchors.

## Read the code in this order

1. `pipeline.py:evolve_skill` is the method orchestration.
2. `localization.py:localize_failures` runs in two deterministic passes:
   - Pass 1 reruns each failed training task under Core Skill at most twice, stopping on the first success,
     and adds any newly succeeded original-Skill reruns into the training success pool.
   - Pass 2 selects up to Top-k mechanism-compatible cross-task references (inspecting both early and final
     steps, and allowing an empty selection when no compatible reference exists), localizes each failure,
     and groups pairs by `task_family` (`group_by_family = true`) with majority-vote anchor assignment so
     unrelated domains never contaminate one bundle or fragment a single family across anchors.
3. `induction.py:induce_patches` produces 1 to 3 concise patches per domain bundle while enforcing 100%
   coverage of failed `source_task_ids` and strict character budgets (`patch_budget`: default 500/300 chars).
   `propose_cases` and `calibrate_once` run one lightweight synthetic-probe calibration pass while enforcing
   the same conciseness budget.
4. `verification.py:replay_candidates` runs a bounded real-environment replay feedback loop
   (`replay.max_iterations`, default 3) for each candidate:
   - Replays the candidate on its failed `source_task_ids`.
   - Whenever a candidate repairs >= 1 source task or achieves a qualifying mean score gain, checks up to
     `regression_samples_per_family` (default 2) historical same-family training successes.
   - If source tasks still fail or a same-family regression occurs, calls `induction.py:revise_from_replay`
     (`revise_patch` role) with the real replay/regression trajectories so GPT can test a materially different
     operational hypothesis in the next replay iteration.
   - Selects the best regression-safe iteration per candidate.
5. `consolidation.py:consolidate_and_verify` deduplicates identical annotations, checks concise length
   budgets on semantic merges, replays merged patches on repaired + regression tasks (rolling back failed
   merges), and optionally verifies the final composed Skill with greedy interference pruning.

## Entry points

From the repository root (Python 3.12 `.venvs/methods`):

```bash
.venvs/methods/bin/python -m set_up.cli scienceworld skillpatchv4 prepare \
  --trajectory-manifest runs/skillpatchv4/scienceworld-train-completion-20261209/trajectory_manifest.json \
  --output runs/skillpatchv4/EXPERIMENT/scienceworld

# Optional, before evolve: reuse verified original-Skill reruns from a compatible old run.
.venvs/methods/bin/python -m method.skillpatchv4.reference_import \
  --source runs/skillpatchv4/scienceworld-v4-evidence-20261209-r3 \
  --output runs/skillpatchv4/EXPERIMENT/scienceworld

.venvs/methods/bin/python -m set_up.cli scienceworld skillpatchv4 evolve \
  --output runs/skillpatchv4/EXPERIMENT/scienceworld

.venvs/methods/bin/python -m set_up.cli scienceworld skillpatchv4 evaluate \
  --output runs/skillpatchv4/EXPERIMENT/scienceworld
```
