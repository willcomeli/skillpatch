"""Immutable artifacts and atomic, serial publication of accepted patch versions."""
from pathlib import Path
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import tempfile
from .schemas import RolloutTrace, SkillDocument, SkillPatch, digest


def encode(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_once(path, value):
    content = encode(value)
    path = Path(path)
    if path.exists():
        if path.read_bytes() != content:
            raise ValueError("Immutable artifact changed: " + str(path))
    else:
        atomic_write(path, content)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class PatchStore:
    def __init__(self, root, skill: SkillDocument, initial_traces=()):
        self.root, self.skill = Path(root), skill
        self.root.mkdir(parents=True, exist_ok=True)
        skill.assert_immutable()
        write_once(self.root / "skill.json", skill)
        raw = self.root / "base_skill.md"
        if raw.exists() and raw.read_bytes() != skill.raw_text.encode("utf-8"):
            raise ValueError("Stored original Skill changed")
        if not raw.exists():
            atomic_write(raw, skill.raw_text.encode("utf-8"))
            raw.chmod(0o444)
        if initial_traces:
            write_once(self.root / "initial_traces.json", [t.model_dump(mode="json") for t in initial_traces])
        initial_successes = {}
        for trace in initial_traces:
            self.save_trace(trace)
            if trace.success:
                initial_successes[trace.task_id] = trace.trace_id
        state = self.root / "active.json"
        if not state.exists():
            atomic_write(state, encode({"skill_checksum": skill.checksum, "active": [],
                                      "success_trace_ids": initial_successes, "decisions": {}}))
        self.state()

    def state(self):
        self.skill.assert_immutable()
        if self.root.joinpath("base_skill.md").read_bytes() != self.skill.raw_text.encode("utf-8"):
            raise ValueError("Original Skill snapshot was modified")
        state = read_json(self.root / "active.json")
        if state["skill_checksum"] != self.skill.checksum:
            raise ValueError("Patch store belongs to another original Skill")
        return state

    def trace_path(self, trace_id):
        return self.root / "traces" / (digest(trace_id)[7:] + ".json")

    def save_trace(self, trace):
        if trace.skill_id != self.skill.skill_id:
            raise ValueError("Trace belongs to another Skill")
        write_once(self.trace_path(trace.trace_id), trace)

    def get_success_pool(self):
        result = []
        for task_id, trace_id in sorted(self.state()["success_trace_ids"].items()):
            trace = RolloutTrace.model_validate(read_json(self.trace_path(trace_id)))
            if not trace.success or trace.task_id != task_id or trace.trace_id != trace_id:
                raise ValueError("Success pool reference is inconsistent")
            result.append(trace)
        return result

    def get_active_patches(self, anchor_clause_id=None):
        result = []
        for reference in self.state()["active"]:
            p = self.root / "patches" / reference["patch_id"] / f"v{reference['version']:04d}.json"
            if "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest() != reference["sha256"]:
                raise ValueError("Committed patch changed")
            patch = SkillPatch.model_validate(read_json(p))
            if patch.status != "active" or patch.skill_id != self.skill.skill_id:
                raise ValueError("Invalid active patch")
            self.skill.clause(patch.anchor_clause_id)
            if anchor_clause_id is None or patch.anchor_clause_id == anchor_clause_id:
                result.append(patch)
        return result

    def active_digest(self):
        return digest(encode([p.model_dump(mode="json") for p in self.get_active_patches()]).decode())

    @contextmanager
    def locked(self):
        with (self.root / ".store.lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    def commit_patch(self, bundle_id, patch, expected_active_digest, successful_traces=()):
        with self.locked():
            state = self.state()
            if bundle_id in state["decisions"]:
                return self.get_active_patches()
            if expected_active_digest != self.active_digest():
                raise ValueError("Active patch set changed since candidate validation")
            if patch.status != "calibrated":
                raise ValueError("Only a calibrated and gated candidate may be committed")
            active = self.get_active_patches()
            previous = next((p for p in active if p.patch_id == patch.patch_id), None)
            if patch.replaces_patch_id:
                if previous is None or patch.replaces_patch_id != previous.patch_id or patch.version != previous.version + 1:
                    raise ValueError("Merge does not follow the current committed version")
            elif previous is not None or patch.version != 1:
                raise ValueError("New patch ID or version collides")
            committed = SkillPatch.model_validate({**patch.model_dump(), "status": "active"})
            path = self.root / "patches" / patch.patch_id / f"v{patch.version:04d}.json"
            write_once(path, committed)
            state["active"] = [r for r in state["active"] if r["patch_id"] != patch.patch_id]
            state["active"].append({"patch_id": patch.patch_id, "version": patch.version,
                                    "sha256": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()})
            state["active"].sort(key=lambda r: r["patch_id"])
            for trace in successful_traces:
                if trace.success:
                    self.save_trace(trace)
                    state["success_trace_ids"][trace.task_id] = trace.trace_id
            state["decisions"][bundle_id] = {"status": "active", "patch_id": patch.patch_id, "version": patch.version}
            atomic_write(self.root / "active.json", encode(state))
            return self.get_active_patches()

    def log_rejected(self, bundle_id, patch, reason):
        with self.locked():
            state = self.state()
            if bundle_id in state["decisions"]:
                return
            rejected = SkillPatch.model_validate({**patch.model_dump(), "status": "rejected"})
            record = {"patch": rejected.model_dump(mode="json"), "reason": reason}
            write_once(self.root / "rejected" / (bundle_id + ".json"), record)
            state["decisions"][bundle_id] = {"status": "rejected", "patch_id": patch.patch_id, "reason": reason}
            atomic_write(self.root / "active.json", encode(state))
