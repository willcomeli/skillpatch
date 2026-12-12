"""Freeze selected full baseline Skills and their training provenance."""

from pathlib import Path
import shutil

from excutor.executor_adapter.storage import sha256_file, tree_hashes, write_json
from method_input_adapters.archive import read_json
from set_up.appworld_trajectories import load_manifest

METHODS = ("skillopt", "trace2skill")


def skill_text(folder):
    folder = Path(folder)
    main = folder / "SKILL.md"
    if not main.is_file() or main.is_symlink() or not main.read_text(encoding="utf-8").strip():
        raise ValueError("Baseline requires a nonempty regular SKILL.md")
    text = main.read_text(encoding="utf-8")
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise ValueError("Baseline Skill cannot contain links")
        if path.is_file() and path != main:
            if path.suffix.lower() not in {".md", ".txt"}:
                raise ValueError("Native baseline delivery requires text reference documents")
            text += f"\n\n--- Skill reference: {path.relative_to(folder).as_posix()} ---\n" + path.read_text(encoding="utf-8")
    return text


def _pin(path, sources):
    path = Path(path).resolve(strict=True)
    sources[str(path)] = sha256_file(path)
    return path


def load_bundle(folder, manifest_path):
    folder = Path(folder).resolve(strict=True)
    receipt = read_json(folder / "receipt.json")
    manifest_path = Path(manifest_path).resolve(strict=True)
    manifest = load_manifest(manifest_path)
    skill = folder / "skill"
    if (receipt.get("schema_version") != 1 or receipt.get("status") != "frozen"
            or receipt.get("method") not in METHODS
            or receipt.get("benchmark") != "appworld"
            or receipt.get("trajectory_manifest_sha256") != sha256_file(manifest_path)
            or receipt.get("base_skill_version") != manifest["initial_skill"]["sha256"]
            or receipt.get("test_feedback_used_for_optimization") is not False
            or receipt.get("skill_file_hashes") != tree_hashes(skill)):
        raise ValueError("Baseline Skill receipt or training provenance changed")
    for name, digest in receipt["source_files"].items():
        if sha256_file(Path(name)) != digest:
            raise ValueError("Frozen baseline source changed: " + name)
    if sha256_file(skill / "SKILL.md") != receipt["skill_file_hashes"].get("SKILL.md"):
        raise ValueError("Frozen baseline Skill changed")
    skill_text(skill)
    return skill, receipt


def export_skill(experiment, method, manifest_path, output):
    if method not in METHODS:
        raise ValueError("Choose skillopt or trace2skill")
    experiment = Path(experiment).resolve(strict=True)
    manifest_path = Path(manifest_path).resolve(strict=True)
    manifest = load_manifest(manifest_path)
    result = read_json(experiment / "result.json")
    method_dir = experiment / method
    method_result = read_json(method_dir / "result.json")
    if (result.get("trajectory_manifest") != str(manifest_path)
            or result.get("manifest_sha256") != sha256_file(manifest_path)
            or method_result.get("status") != "completed"
            or result.get("methods", {}).get(method, {}).get("status") != "completed"):
        raise ValueError("The selected baseline did not complete on the frozen train evidence")
    output = Path(output).resolve()
    if output.is_relative_to(experiment) or experiment.is_relative_to(output):
        raise ValueError("Final Skill output must be outside the optimization archive")
    if (output / "receipt.json").exists():
        _, saved = load_bundle(output, manifest_path)
        if saved["method"] != method or saved["experiment"] != str(experiment):
            raise ValueError("Frozen baseline selection changed")
        return saved
    if output.exists():
        raise ValueError("Partial final Skill output exists; preserve it and choose a new directory")
    sources = {}
    for path in (manifest_path, experiment / "plan.json", method_dir / "result.json",
                 experiment / "inputs/optimizer.json"):
        _pin(path, sources)
    optimization = method_dir / "optimization"
    if method == "skillopt":
        source = _pin(optimization / "best_skill.md", sources)
        _pin(optimization / "history.json", sources)
        files = {"SKILL.md": source}
        selection = "upstream best_skill.md; candidate rejection is preserved"
    else:
        state = read_json(_pin(optimization / "result.json", sources))
        source = (optimization / "skill").resolve(strict=True)
        if state.get("status") != "completed" or Path(state["skill_dir"]).resolve() != source:
            raise ValueError("Trace2Skill final directory differs from its completion receipt")
        skill_text(source)
        files = {path.relative_to(source).as_posix(): _pin(path, sources)
                 for path in source.rglob("*") if path.is_file()}
        _pin(optimization / "method_config.json", sources)
        selection = "completed upstream text-log evolution"
    source_hashes = {name: sha256_file(path) for name, path in files.items()}
    destination = output / "skill"
    destination.mkdir(parents=True, mode=0o700)
    for name, path in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    skill_text(destination)
    if tree_hashes(destination) != source_hashes:
        raise ValueError("Baseline Skill changed while exporting")
    receipt = {"schema_version": 1, "status": "frozen", "method": method, "benchmark": "appworld",
               "experiment": str(experiment), "selection": selection, "source_files": sources,
               "trajectory_manifest_sha256": sha256_file(manifest_path),
               "base_skill_version": manifest["initial_skill"]["sha256"],
               "skill_file_hashes": source_hashes, "test_feedback_used_for_optimization": False}
    write_json(output / "receipt.json", receipt)
    load_bundle(output, manifest_path)
    return receipt
