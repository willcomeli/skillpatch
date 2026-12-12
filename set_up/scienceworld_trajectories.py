"""Verified ScienceWorld source trajectories shared with baseline methods."""
from pathlib import Path

from excutor.executor_adapter.storage import sha256_file
from method_input_adapters.archive import load_archive, read_json
from set_up.native_config import load_native_config
from set_up.scienceworld_evaluation import execution_settings, index_tasks, variant


def load_manifest(path):
    path = Path(path).resolve(strict=True)
    manifest = read_json(path)
    if manifest.get("benchmark") != "scienceworld" or manifest.get("schema_version") != 1:
        raise ValueError("Expected a frozen ScienceWorld trajectory manifest")
    for name, digest in manifest["source_files"].items():
        if sha256_file(Path(name)) != digest:
            raise ValueError("Frozen ScienceWorld source changed: " + name)
    if sha256_file(Path(manifest["initial_skill"]["path"])) != manifest["initial_skill"]["sha256"]:
        raise ValueError("Initial ScienceWorld Skill changed")
    refs = index_tasks(manifest["tasks"], "train")
    rows = manifest["rows"]
    if len(rows) != len(refs) or {r["task_id"] for r in rows} != set(refs):
        raise ValueError("Frozen ScienceWorld cohort differs from its sources")
    for row in rows:
        source = Path(row["source"])
        saved = load_archive(source)
        if (sha256_file(source) != row["sha256"] or saved.benchmark != "scienceworld"
                or saved.task_id != row["task_id"] or saved.success != row["success"]
                or saved.score != row["score"] or variant(read_json(source)) != variant(refs[row["task_id"]])):
            raise ValueError("Frozen ScienceWorld trajectory is invalid")
    return manifest


def bind_skillopt(adapter):
    """Fill the existing adapter contract without changing AppWorld binding."""
    if sha256_file(adapter._frozen_manifest_path) != adapter._frozen_manifest_sha256:
        raise ValueError("Frozen trajectory manifest changed after binding")
    manifest = load_manifest(adapter._frozen_manifest_path)
    frozen_skill = Path(manifest["initial_skill"]["path"]).read_text()
    if adapter._initial_skill_path.read_text() != frozen_skill:
        raise ValueError("Initial Skill differs from the frozen ScienceWorld sources")
    refs = index_tasks(manifest["tasks"], "train")
    sources = {row["task_id"]: row for row in manifest["rows"]}
    matched, identities = {}, set()
    for entry in adapter.tasks:
        ref = entry.get("task_ref")
        if not isinstance(ref, dict):
            raise ValueError("ScienceWorld tasks require full task references")
        if entry["split"] != "train":
            if variant(ref) in {variant(r) for r in refs.values()}:
                raise ValueError("Validation/test variants overlap frozen training")
            continue
        task_id = ref.get("task_id")
        if task_id in identities or task_id not in sources or ref != refs[task_id]:
            raise ValueError("Selected ScienceWorld training task differs from its frozen source")
        config = load_native_config(Path(entry["config"]))
        if (execution_settings(config) != manifest["execution_settings"]
                or config.skill_path is None or config.skill_path.read_text() != frozen_skill):
            raise ValueError("ScienceWorld training model, budget or Skill changed")
        endpoint = config.base_url or adapter.bridge.environment.get(config.base_url_env)
        if endpoint != manifest["execution_endpoint"]:
            raise ValueError("ScienceWorld execution endpoint changed")
        identities.add(task_id)
        matched[entry["id"]] = {"entry": entry.copy(), "source": sources[task_id]}
    if not matched:
        raise ValueError("No frozen ScienceWorld training tasks selected")
    adapter._frozen_skill = frozen_skill
    adapter._frozen_sources = matched
    adapter._frozen_archive_root = adapter._frozen_manifest_path.parent
    adapter._frozen_execution_root = Path(manifest["original_training_root"])
