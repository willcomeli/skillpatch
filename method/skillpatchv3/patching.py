import json
from . import prompts
from .localization import compact_trace
from .schemas import PatchSynthesisOutput, PatchText, SkillPatch, digest


def synthesize_patch(llm, bundle, existing_anchor_patches):
    response = llm.complete_structured(prompts.SYNTHESIS, json.dumps({
        "bundle": bundle.model_dump(mode="json"),
        "existing_anchor_patches": [p.model_dump(mode="json") for p in existing_anchor_patches],
    }, ensure_ascii=False), PatchSynthesisOutput)
    if response.action == "merge_with_existing":
        choices = [p for p in existing_anchor_patches if p.patch_id == response.target_patch_id]
        if len(choices) != 1:
            raise ValueError("Merge target is not an active patch on this anchor")
        previous = choices[0]
        patch_id, version, replaces = previous.patch_id, previous.version + 1, previous.patch_id
        provenance = tuple(dict.fromkeys((*previous.provenance_task_ids, *bundle.fail_task_ids)))
    else:
        if response.target_patch_id is not None:
            raise ValueError("create_new must not specify a merge target")
        patch_id, version, replaces = "p_" + digest(bundle.bundle_id)[7:23], 1, None
        provenance = bundle.fail_task_ids
    return SkillPatch(patch_id=patch_id, skill_id=bundle.skill_id, anchor_clause_id=bundle.anchor_clause_id,
        trigger_scope=response.trigger_scope, clarification=response.clarification,
        exclusion_note=response.exclusion_note, version=version, provenance_task_ids=provenance,
        replaces_patch_id=replaces)


def refine_patch_with_feedback(llm, skill, patch, mode, *, baseline_successes=(),
                               pos_failed_traces=(), neg_regressed_traces=(), conflicts=(), max_obs_chars=600):
    response = llm.complete_structured(prompts.REFINEMENT, json.dumps({
        "mode": mode, "anchor_text": skill.clause(patch.anchor_clause_id).text,
        "current_patch": patch.model_dump(mode="json"),
        "baseline_successful_traces": [compact_trace(t, max_obs_chars) for t in baseline_successes],
        "positive_failures": [compact_trace(t, max_obs_chars) for t in pos_failed_traces],
        "regressed_successes": [compact_trace(t, max_obs_chars) for t in neg_regressed_traces],
        "conflicts": [c.model_dump() for c in conflicts],
    }, ensure_ascii=False), PatchText)
    return SkillPatch.model_validate({**patch.model_dump(), **response.model_dump(), "status": "candidate"})
