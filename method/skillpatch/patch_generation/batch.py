"""Batch Stage 2 generation shared by all datasets and induction strategies."""

from concurrent.futures import ThreadPoolExecutor

from excutor.executor_adapter.storage import jsonable, sha256_file
from method.skillpatch.artifacts import freeze, next_attempt
from method.skillpatch.patch_generation.models import INDUCTIONS, NoteExamplePatch, SkillPatch
from method.skillpatch.patch_generation import pipeline as generation_pipeline
from method.skillpatch.patch_generation.source import load_patch
from method_input_adapters.archive import read_json

TERMINAL_GENERATION = {"generated", "insufficient_evidence", "unpatchable"}


def generation_prompts(config, environment, induction):
    if induction == "standard":
        return {"generation": config.agent_config(environment).prompt_path}
    return config.induction_prompts(environment)


def batch_generation(root, jobs, config, environment, workers, *, induction, client=None):
    if induction not in INDUCTIONS or type(workers) is not int or workers < 1:
        raise ValueError("Expected a known induction strategy and positive workers")
    agent = jsonable(config.agent_config(environment).agent)
    prompts = {name: sha256_file(path) for name, path in generation_prompts(config, environment, induction).items()}
    patch_type = NoteExamplePatch if induction == "boundary-aware" else SkillPatch

    def generate(job):
        index, ((task_id, issue_id), archive) = job
        folder = root / f"issue-{index:04d}"
        attempt, state = next_attempt(folder, TERMINAL_GENERATION)
        if state is None:
            state = generation_pipeline.run_stage2(
                archive, issue_id, config, attempt, environment, induction=induction, client=client,
                progress=lambda message: print(f"[{task_id} {issue_id}] {message}", flush=True),
            )
        status = state["status"]
        print(f"{task_id} {issue_id}: {status}", flush=True)
        if status == "cancelled":
            raise KeyboardInterrupt
        if status not in TERMINAL_GENERATION:
            raise ValueError(f"Generation failed for {task_id} {issue_id}. See {attempt / 'result.json'}")
        if (state.get("induction", "standard") != induction or state.get("issue_id") != issue_id
                or state.get("diagnosis_dir") != str(archive.diagnosis_dir)
                or state.get("source_input_digest") != archive.context.input_digest):
            raise ValueError(f"Generation archive differs from its planned issue: {attempt}")

        if induction == "standard":
            sessions = [(attempt / "generation", prompts["generation"])]
        else:
            sessions = [(attempt / "boundary_induction/initial", prompts["initial"])]
            if status == "generated" or state["revision"] == 1:
                sessions.append((attempt / "boundary_induction/cases", prompts["cases"]))
            if state["revision"] == 1:
                sessions.append((attempt / "generation", prompts["initial"]))
        for session, digest in sessions:
            if (sha256_file(session / "prompt.md") != digest
                    or read_json(session / "config.json")["agent"] != agent):
                raise ValueError(f"Generation session differs from the planned prompt or model: {session}")
        if status != "generated":
            return None
        path = (attempt / "generation/patch.json").resolve(strict=True)
        patch, source, _ = load_patch(path)
        if (not isinstance(patch, patch_type) or source.context.task_id != task_id
                or patch.conflict_id != issue_id):
            raise ValueError(f"Expected a {induction} patch for {task_id}: {path}")
        return {"task_id": task_id, "issue_id": issue_id, "diagnosis_dir": str(archive.diagnosis_dir),
                "patch_id": patch.patch_id, "patch_path": str(path)}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(generate, enumerate(jobs.items(), 1)))
    candidates = [row for row in rows if row is not None]
    if not candidates:
        raise ValueError(f"Stage 2 produced no supported {induction} candidates")
    if len({row["patch_id"] for row in candidates}) != len(candidates):
        raise ValueError("Duplicate Stage 2 patch IDs")
    manifest = root / "candidates.json"
    freeze(manifest, candidates)
    return manifest, candidates

