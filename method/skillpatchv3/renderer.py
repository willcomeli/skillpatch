"""Insert independently versioned clarification blocks without rewriting core text."""
import re
from typing import Iterable
from .schemas import SkillDocument, SkillPatch, digest

BLOCK = re.compile(
    r"\n  > \*\*\[Usage Clarification\]\*\* <!-- skillpatchv3:start:(?P<id>[A-Za-z0-9_-]+:v[0-9]+) -->\n"
    r"(?:  >[^\n]*\n)*?  > <!-- skillpatchv3:end:(?P=id) -->\n"
)


def strip_patches(text: str) -> str:
    result = BLOCK.sub("", text)
    if "skillpatchv3:" in result:
        raise ValueError("Malformed or nested clarification block")
    return result


def render_skill_with_patches(skill: SkillDocument, patches: Iterable[SkillPatch], *,
                              include_candidates: bool = False) -> str:
    skill.assert_immutable()
    groups, identifiers = {}, set()
    allowed = {"active", "candidate", "calibrated"} if include_candidates else {"active"}
    for patch in patches:
        if patch.status not in allowed:
            continue
        if patch.skill_id != skill.skill_id or patch.patch_id in identifiers:
            raise ValueError("Patch belongs to another Skill or duplicates an ID")
        identifiers.add(patch.patch_id)
        skill.clause(patch.anchor_clause_id)
        groups.setdefault(patch.anchor_clause_id, []).append(patch)
    insertions = {}
    for clause in skill.clauses:
        blocks = []
        for patch in sorted(groups.get(clause.clause_id, []), key=lambda p: p.patch_id):
            identity = f"{patch.patch_id}:v{patch.version}"
            blocks.append(
                f"\n  > **[Usage Clarification]** <!-- skillpatchv3:start:{identity} -->\n"
                f"  > - **When applicable:** {patch.trigger_scope}\n"
                f"  > - **Guidance:** {patch.clarification}\n"
                f"  > - **Do not apply when:** {patch.exclusion_note}\n"
                f"  > <!-- skillpatchv3:end:{identity} -->\n")
        if blocks:
            insertions[clause.end_char] = "".join(blocks)
    result, previous = [], 0
    for end, block in sorted(insertions.items()):
        result.extend((skill.raw_text[previous:end], block))
        previous = end
    result.append(skill.raw_text[previous:])
    rendered = "".join(result)
    if digest(strip_patches(rendered)) != skill.checksum or strip_patches(rendered) != skill.raw_text:
        raise ValueError("Clarification rendering changed the immutable Skill")
    return rendered


def build_temp_patch_set(active_patches, candidate):
    replaced = candidate.replaces_patch_id
    if replaced is not None and replaced != candidate.patch_id:
        raise ValueError("A merge must retain the replaced patch ID")
    result = [p for p in active_patches if p.patch_id != replaced]
    if replaced is not None and not any(p.patch_id == replaced for p in active_patches):
        raise ValueError("Merge target is not active")
    if replaced is None and any(p.patch_id == candidate.patch_id for p in active_patches):
        raise ValueError("New candidate collides with an active patch")
    return [*result, candidate]
