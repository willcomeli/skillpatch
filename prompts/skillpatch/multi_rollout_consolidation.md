Perform Stage3 consolidation of patches from independent multi-rollout training
tasks that used the same original Skill. Read the original Skill, candidate
patches, joint analyses and proposed boundary cases through the supplied index.
Do not run tasks or use any held-out test feedback.

Identify patches concerning the same original passage and local decision.
Keep distinct useful guidance. Merge overlapping guidance only when the merged
version preserves supported actions, applicability conditions and exceptions.
Defer incompatible or uncertain combinations, retaining their individual patches.
Account for proposed INV and CON cases; these have no execution outcomes.

Return a JSON object with decisions and patches. decisions records keep/merge/defer,
source task IDs and patch indices, and reasons. patches is the complete final
deployable list, including retained individual patches, using the original fields:
status, reason, when_to_use, how_to_interpret (and target when available).
Preserve original Skill text; the final patches supplement it. No fixed patch count.
