"""Group, consolidate and deliver candidate patches against one frozen Skill."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import tempfile

from excutor.executor_adapter.storage import json_digest, jsonable, sha256_file, tree_hashes
from excutor.excutor_runners.patch_sidecars import NOTE_EXAMPLE_SIDECAR_VERSION, write_sidecars
from excutor.patch_delivery.skill_bank import PatchedSkillBank
from excutor.runner_common.launcher import FileSkillBank
from method.skillpatch.artifacts import freeze, next_attempt
from method.skillpatch.patch_consolidation.patch_consolidation import validate_proposal
from method.skillpatch.patch_consolidation import pipeline as consolidation_pipeline
from method.skillpatch.patch_consolidation.source import bind_target
from method.skillpatch.patch_generation.models import NOTE_EXAMPLE_FORMAT, NoteExamplePatch, SkillPatch
from method.skillpatch.patch_generation.source import load_patch
from method_input_adapters.archive import read_json


def batch_consolidation(root, manifest, candidates, replay_sources, base_skill, config, environment, workers, *,
                        induction, skill_key, client=None):
    patch_format = NOTE_EXAMPLE_FORMAT if induction == "boundary-aware" else None
    fields = ("note", "example") if patch_format else ("when_to_use", "how_to_interpret")
    patch_type = NoteExamplePatch if patch_format else SkillPatch
    schema = NOTE_EXAMPLE_SIDECAR_VERSION if patch_format else 1
    version = sha256_file(base_skill)
    base_text = base_skill.read_text(encoding="utf-8")
    groups, patches = {}, {}
    proposal_config = config.proposal_config(environment, patch_format=patch_format)
    agent = jsonable(proposal_config.agent)
    prompt_hash = sha256_file(proposal_config.prompt_path)
    for row in candidates:
        patch, source, _ = load_patch(Path(row["patch_path"]))
        binding = bind_target(patch, source, skill_key)
        quote = binding["quote"]
        if (not isinstance(patch, patch_type) or patch.patch_id != row["patch_id"]
                or patch.target.version != version or binding["relative_path"] != "SKILL.md"
                or base_text.count(quote) != 1):
            raise ValueError(f"Patch target differs from the original Skill: {patch.patch_id}")
        patches[patch.patch_id] = patch
        group = groups.setdefault(binding["target_id"], {
            "line": base_text.count("\n", 0, base_text.index(quote)) + 1,
            "binding": binding, "candidates": [],
        })
        group["candidates"].append(row)
    ordered = sorted(groups.values(), key=lambda group: (group["line"], group["binding"]["target_id"]))
    plan_path = root / "plan.json"
    freeze(plan_path, {"stage2_manifest": str(manifest), "stage2_manifest_sha256": sha256_file(manifest),
                       "base_skill": str(base_skill), "base_skill_version": version, "skill_key": skill_key,
                       "replay_sources": replay_sources, "groups": ordered})

    def select(job):
        index, group = job
        rows, binding = group["candidates"], group["binding"]
        ids = [row["patch_id"] for row in rows]
        paths = [row["patch_path"] for row in rows]
        selection = {"line": group["line"], "target_id": binding["target_id"],
                     "source_patch_ids": ids, "source_patch_paths": paths}
        target = {name: binding[name] for name in ("relative_path", "scope", "quote")}
        target["version"] = version
        action = "singleton"
        proposal = None
        if len(rows) > 1:
            folder = root / "groups" / f"group-{index:04d}"
            attempt, state = next_attempt(folder, {"proposed"})
            if state is None:
                state = consolidation_pipeline.run_consolidation(
                    [Path(path) for path in paths[:-1]], Path(paths[-1]), skill_key, config,
                    attempt, environment, client=client,
                )
            if state["status"] == "cancelled":
                raise KeyboardInterrupt
            if state["status"] != "proposed":
                raise ValueError(f"Consolidation failed. See {attempt / 'result.json'}")
            proposal_path = attempt / "proposal/proposal.json"
            record = read_json(proposal_path)
            proposal = validate_proposal(record["proposal"], patch_format=patch_format)
            action = proposal["action"]
            if (record.get("patch_format") != patch_format or record["target_binding"] != binding
                    or [item["patch"]["patch_id"] for item in record["source_patches"]] != ids
                    or proposal != read_json(attempt / "proposal/response.json") or action != state["action"]
                    or sha256_file(attempt / "proposal/prompt.md") != prompt_hash
                    or read_json(attempt / "proposal/config.json")["agent"] != agent):
                raise ValueError(f"Consolidation archive differs from its planned source group: {attempt}")
            selection["proposal_path"] = str(proposal_path)
        if action == "merge":
            target_key = "target_id" if patch_format else "target"
            identity = json_digest({target_key: binding["target_id"], "sources": ids, "proposal": proposal})
            entries = [{"entry_id": "M" + identity.split(":")[1][:16], "target": target,
                        **{name: proposal[name] for name in fields}}]
        else:
            entries = [{"entry_id": patch_id, "target": target,
                        **{name: getattr(patches[patch_id], name) for name in fields}} for patch_id in ids]
        selection.update(action=action, entry_ids=[entry["entry_id"] for entry in entries])
        print(f"Stage 3 line {group['line']}: {action} ({len(ids)} candidates)", flush=True)
        return selection, entries

    with ThreadPoolExecutor(max_workers=workers) as pool:
        selected = list(pool.map(select, enumerate(ordered, 1)))
    selections = [selection for selection, _ in selected]
    entries = [entry for _, group_entries in selected for entry in group_entries]
    result_path = root / "result.json"
    freeze(result_path, {"status": "completed", "groups": selections, "entry_count": len(entries)})

    destination = root / "candidate_skill"
    with tempfile.TemporaryDirectory(prefix=".build-", dir=root) as temporary:
        bundle = Path(temporary) / "candidate_skill"
        bundle.mkdir()
        shutil.copyfile(base_skill, bundle / "SKILL.md")
        write_sidecars(bundle, entries, schema_version=schema)
        PatchedSkillBank(FileSkillBank(base_skill), bundle).format_for_prompt({})
        hashes = tree_hashes(bundle)
        if destination.exists():
            if tree_hashes(destination) != hashes:
                raise ValueError(f"The saved Skill bundle differs: {destination}")
        else:
            bundle.rename(destination)

    freeze(root / "bundle_receipt.json", {
        "status": "candidate", "candidate_skill": str(destination), "base_skill_version": version,
        "stage3_plan_sha256": sha256_file(plan_path), "stage3_result_sha256": sha256_file(result_path),
        "entry_count": len(entries), "source_candidate_count": len(candidates),
        "file_hashes": hashes, "selections": selections,
    })

