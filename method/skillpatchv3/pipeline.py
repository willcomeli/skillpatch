"""Independent v3 method; training execution gates each serial patch commit."""
from pathlib import Path
import fcntl
from .calibration import calibrate_patch_scope, verify_and_gate
from .localization import localize
from .patching import synthesize_patch
from .renderer import render_skill_with_patches
from .schemas import AnchorEvidenceBundle, digest
from .store import PatchStore, atomic_write, encode, read_json, write_once


def evolve_skill_with_patches(skill, traces, llm, embedding, executor, config, output):
    root = Path(output)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".evolution.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        write_once(root / "config.json", config)
        store = PatchStore(root / "store", skill, traces)
        path = root / "localization/bundles.json"
        if path.exists():
            bundles = [AnchorEvidenceBundle.model_validate(x) for x in read_json(path)]
        else:
            records = []
            bundles = localize(skill, traces, llm, embedding, config, audit=records.append)
            write_once(root / "localization/attributions.json", records)
            write_once(path, [b.model_dump(mode="json") for b in bundles])
        for bundle in bundles:
            if bundle.bundle_id in store.state()["decisions"]:
                continue
            atomic_write(root / "progress.json", encode({"phase": "patching", "current_bundle": bundle.bundle_id,
                "bundle_count": len(bundles), "completed_bundles": len(store.state()["decisions"]),
                "active_patches": len(store.get_active_patches())}))
            episode = root / "bundles" / bundle.bundle_id
            write_once(episode / "evidence.json", bundle)
            active_digest = store.active_digest()
            existing = store.get_active_patches(bundle.anchor_clause_id)
            candidate = synthesize_patch(llm, bundle, existing)
            write_once(episode / "candidate.json", candidate)
            calibration = calibrate_patch_scope(llm, executor, skill, store.get_active_patches(),
                candidate, bundle, store.get_success_pool(), config,
                audit=lambda value: atomic_write(episode / "live_calibration.json", encode(value)))
            write_once(episode / "calibration.json", calibration)
            if calibration.patch is None:
                store.log_rejected(bundle.bundle_id, candidate, calibration.reason)
                continue
            gated = verify_and_gate(llm, executor, skill, store.get_active_patches(),
                calibration, bundle, store.get_success_pool(), config)
            write_once(episode / "gate.json", gated)
            if gated.accepted:
                store.commit_patch(bundle.bundle_id, gated.patch, active_digest,
                    successful_traces=(*gated.local_traces, *gated.global_traces))
            else:
                store.log_rejected(bundle.bundle_id, gated.patch, gated.reason)
        active = store.get_active_patches()
        rendered = render_skill_with_patches(skill, active)
        final = root / "final"
        final.mkdir(exist_ok=True)
        target = final / "skill/SKILL.md"
        target.parent.mkdir(exist_ok=True)
        if target.exists() and target.read_bytes() != rendered.encode("utf-8"):
            raise ValueError("Frozen final Skill differs from selected patches")
        if not target.exists():
            atomic_write(target, rendered.encode("utf-8"))
        write_once(final / "patches.json", [p.model_dump(mode="json") for p in active])
        receipt = {"method": "skillpatchv3", "status": "frozen", "base_skill_sha256": skill.checksum,
                   "rendered_skill_sha256": digest(rendered), "patch_count": len(active),
                   "active_patch_digest": store.active_digest(), "config": config.model_dump(),
                   "test_feedback_used_for_optimization": False}
        write_once(final / "receipt.json", receipt)
        result = {"status": "completed", "method": "skillpatchv3", "bundles": len(bundles),
                  "active_patches": len(active), "decisions": store.state()["decisions"],
                  "final_skill": str(target.resolve()), "receipt": str((final / "receipt.json").resolve())}
        atomic_write(root / "result.json", encode(result))
        atomic_write(root / "progress.json", encode({"phase": "completed", "bundle_count": len(bundles),
            "completed_bundles": len(store.state()["decisions"]), "active_patches": len(active)}))
        return result
