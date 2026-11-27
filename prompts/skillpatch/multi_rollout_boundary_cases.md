Propose grounded boundary cases for the candidate patches generated from the
joint rollouts of one training task. Inspect the original Skill, all rollouts,
the joint analysis and initial patches. Successful rollouts are also evidence.

For each patch identify its original Skill passage and local decision. Establish
an APPLY reference. Propose INV variants that change background factors while
preserving APPLY, and CON variants that change a relevant applicability condition
so that SKIP is appropriate. Hold other relevant conditions fixed.
Derive expected behavior independently from task requirements, environment rules
and the original Skill, rather than treating the patch as the answer.

Return JSON with a cases list, associating each entry with its patch index.
Include reference, boundary_cases and unresolved. Each case describes its type,
pre_decision_state, changed_factor, held_fixed, expected_use, expected_behavior,
and evidence_refs (archive paths and trajectory steps are usable references).
There is no fixed case count. These are proposed local scenarios, not executed
tests. Explain unsupported boundaries in unresolved rather than inventing rules.
