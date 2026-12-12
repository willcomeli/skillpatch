"""Export frozen Skill assets without modifying experiment archives.

Run with --check to verify the checked-in assets without the original runs.
"""

import argparse
import json
import os
import tempfile
from pathlib import Path

from excutor.executor_adapter.storage import hash_manifest, sha256_file, tree_hashes, write_json
from excutor.excutor_runners.patch_sidecars import load_sidecars
from excutor.patch_delivery.skill_bank import PatchedSkillBank
from excutor.runner_common.launcher import FileSkillBank

ROOT = Path(__file__).resolve().parents[1]


def inside(root, relative):
    path = Path(relative)
    if not relative or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Expected a repository-relative path: {relative}")
    result = (root / path).resolve()
    if not result.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes its root: {relative}")
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def rendered(bundle):
    return PatchedSkillBank(FileSkillBank(bundle / "SKILL.md"), bundle).format_for_prompt({}).encode("utf-8")


def evaluation(root, specification):
    path = inside(root, specification["result"])
    result = read(path)
    summary = result["summary"]
    rows = result["rows"]
    count = result["expected"]
    if (result["status"] != "completed" or result["missing"] or count < 1
            or len(rows) != count or summary["count"] != count
            or len({row["task_id"] for row in rows}) != count
            or sum(bool(row["success"]) for row in rows) != summary["success"]
            or abs(summary["success_rate"] - summary["success"] / count) > 1e-12
            or abs(summary["mean_score"] - sum(row["score"] for row in rows) / count) > 1e-12):
        raise ValueError("Evaluation must be complete and its summary must match the saved task results")
    return {"split": "test", "source": specification["result"],
            "source_sha256": sha256_file(path), **summary}


def prepare_asset(root, specification):
    import hashlib

    entry = {name: specification[name] for name in
             ("id", "benchmark", "method", "induction", "initial_id", "destination") if name in specification}
    payload = {}
    sources = {}
    if "source_skill" in specification:
        source = inside(root, specification["source_skill"])
        if source.is_symlink() or not source.is_file():
            raise ValueError("Initial Skill must be a regular file")
        payload["SKILL.md"] = source.read_bytes()
        sources["skill"] = {"path": specification["source_skill"], "sha256": sha256_file(source)}
        entry.update(kind="initial", status="initial", patch_count=0,
                     base_skill_sha256=sha256_file(source))
        if "evaluation" in specification:
            frozen = inside(root, specification["evaluation"]["skill"])
            if frozen.read_bytes() != payload["SKILL.md"]:
                raise ValueError("Evaluated initial Skill differs from the exported source")
    else:
        bundle = inside(root, specification["source_bundle"])
        hashes = tree_hashes(bundle)
        receipt_path = inside(root, specification["source_receipt"])
        receipt = read(receipt_path)
        sidecars = load_sidecars(bundle)
        frozen = inside(root, specification["evaluation"]["bundle"])
        if (sidecars is None or hashes != receipt["file_hashes"] or hashes != tree_hashes(frozen)
                or receipt["entry_count"] != len(sidecars["entries"])
                or receipt["base_skill_version"] != hashes["SKILL.md"]):
            raise ValueError("Stage 3 receipt, original bundle and evaluated bundle must match")
        expected_schema = 2 if specification["induction"] == "boundary-aware" else 1
        if sidecars["schema_version"] != expected_schema:
            raise ValueError("Induction method does not match the patch schema")
        payload = {"bundle/" + name: (bundle / name).read_bytes() for name in hashes}
        payload["effective_skill.md"] = rendered(bundle)
        if hashes != tree_hashes(bundle):
            raise ValueError("Source bundle changed during export")
        entry.update(kind="patched", status="consolidated",
                     patch_count=len(sidecars["entries"]), patch_schema_version=sidecars["schema_version"],
                     base_skill_sha256=hashes["SKILL.md"], bundle_digest=hash_manifest(hashes),
                     stage3_status=receipt["status"], source_candidate_count=receipt["source_candidate_count"])
        sources.update(bundle={"path": specification["source_bundle"], "files": hashes},
                       receipt={"path": specification["source_receipt"], "sha256": sha256_file(receipt_path)})
    if "evaluation" in specification:
        entry["evaluation"] = evaluation(root, specification["evaluation"])
        entry["status"] = "evaluated"
    entry["sources"] = sources
    entry["artifact_hashes"] = {
        name: "sha256:" + hashlib.sha256(content).hexdigest() for name, content in sorted(payload.items())
    }
    if entry["kind"] == "patched":
        payload["manifest.json"] = (json.dumps(entry, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return entry, payload


def publish(directory, payload):
    if directory.exists():
        import hashlib
        expected = {name: "sha256:" + hashlib.sha256(content).hexdigest() for name, content in payload.items()}
        if tree_hashes(directory) != expected:
            raise ValueError(f"Refusing to overwrite an existing Skill version: {directory}")
        return
    directory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".skill-export-", dir=directory.parent) as temporary:
        staging = Path(temporary) / "asset"
        staging.mkdir()
        for name, content in payload.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        os.rename(staging, directory)


def verify_catalog(catalog):
    document = read(catalog / "catalog.json")
    if document["schema_version"] != 1:
        raise ValueError("Unsupported Skill catalog schema")
    entries = document["entries"]
    by_id = {entry["id"]: entry for entry in entries}
    if len(by_id) != len(entries):
        raise ValueError("Duplicate Skill version IDs")
    for entry in entries:
        directory = inside(catalog, entry["destination"])
        hashes = tree_hashes(directory)
        if entry["kind"] == "patched":
            if read(directory / "manifest.json") != entry:
                raise ValueError("Version manifest differs from the catalog")
            del hashes["manifest.json"]
        if hashes != entry["artifact_hashes"]:
            raise ValueError(f"Exported Skill files changed: {entry['id']}")
        bundle = directory / "bundle" if entry["kind"] == "patched" else directory
        if sha256_file(bundle / "SKILL.md") != entry["base_skill_sha256"]:
            raise ValueError("Base Skill checksum differs from its version record")
        if entry["kind"] == "patched":
            sidecars = load_sidecars(bundle)
            initial = inside(catalog, by_id[entry["initial_id"]]["destination"]) / "SKILL.md"
            if (sidecars is None or len(sidecars["entries"]) != entry["patch_count"]
                    or sidecars["schema_version"] != entry["patch_schema_version"]
                    or hash_manifest(tree_hashes(bundle)) != entry["bundle_digest"]
                    or sha256_file(initial) != entry["base_skill_sha256"]
                    or rendered(bundle) != (directory / "effective_skill.md").read_bytes()):
                raise ValueError("Exported bundle, initial Skill and rendered instructions must agree")
    return entries


def export_catalog(root=ROOT):
    catalog = root / "skills"
    specifications = read(catalog / "sources.json")
    if specifications["schema_version"] != 1:
        raise ValueError("Unsupported Skill export specification")
    assets = [prepare_asset(root, item) for item in specifications["entries"]]
    ids = [entry["id"] for entry, _ in assets]
    destinations = [entry["destination"] for entry, _ in assets]
    if len(ids) != len(set(ids)) or len(destinations) != len(set(destinations)):
        raise ValueError("Skill IDs and output directories must be unique")
    for entry, payload in assets:
        publish(inside(catalog, entry["destination"]), payload)
    write_json(catalog / "catalog.json", {"schema_version": 1, "entries": [entry for entry, _ in assets]})
    return verify_catalog(catalog)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify exported assets without reading original runs")
    args = parser.parse_args(argv)
    entries = verify_catalog(ROOT / "skills") if args.check else export_catalog()
    print(json.dumps({"status": "verified", "entries": [
        {"id": item["id"], "status": item["status"], "patch_count": item["patch_count"]} for item in entries
    ]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
