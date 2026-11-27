"""Prepare SkillLearnBench's Harbor tasks for the shared BenchFlow backend."""

from copy import deepcopy
from datetime import date, datetime, time
import json
import math
from pathlib import Path
import re
import shutil
import tomllib
from typing import Any

from .models import PreparedTask, RunRequest
from .skillsbench import SkillsBenchExecutionAdapter


def _toml_value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("SkillLearnBench task configuration contains a non-finite number")
        return repr(value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(
            f"{_toml_value(key)} = {_toml_value(item)}" for key, item in value.items()
        ) + " }"
    raise ValueError(f"Unsupported SkillLearnBench task configuration value: {type(value).__name__}")


def _render_toml(config: dict[str, Any]) -> str:
    """Write parsed TOML without an optional runtime or serialization dependency."""
    lines: list[str] = []

    def table(values: dict[str, Any], path: tuple[str, ...]) -> None:
        if path:
            lines.append("[" + ".".join(_toml_value(key) for key in path) + "]")
        for key, value in values.items():
            if not isinstance(value, dict):
                lines.append(f"{_toml_value(key)} = {_toml_value(value)}")
        lines.append("")
        for key, value in values.items():
            if isinstance(value, dict):
                table(value, (*path, key))

    table(config, ())
    return "\n".join(lines)


def _backend_config(source: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Translate benchmark-only fields without changing the official verifier."""
    config = deepcopy(source)
    for section in ("task", "evaluation", "metadata", "environment", "agent", "verifier", "solution"):
        if section in config and not isinstance(config[section], dict):
            raise ValueError(f"SkillLearnBench [{section}] must be a table")

    # SkillLearnBench's [task].name is a human label, not BenchFlow's org/name
    # package identity. Keep its complete task/evaluation metadata out of the
    # strict execution schema; the directory name remains the instance ID.
    extra = {key: config.pop(key) for key in ("task", "evaluation") if key in config}
    if extra:
        metadata = config.setdefault("metadata", {})
        if "skilllearnbench" in metadata:
            raise ValueError("metadata.skilllearnbench is reserved for upstream task metadata")
        metadata["skilllearnbench"] = extra

    environment = config.setdefault("environment", {})
    required = environment.pop("required_env", [])
    if not isinstance(required, list) or any(
        not isinstance(name, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None
        for name in required
    ):
        raise ValueError("environment.required_env must be an array of environment variable names")
    if required:
        env = environment.setdefault("env", {})
        if not isinstance(env, dict):
            raise ValueError("environment.env must be a table")
        for name in required:
            template = "${" + name + "}"
            if name in env and env[name] != template:
                raise ValueError(f"environment.env.{name} conflicts with required_env")
            env[name] = template
    return config, sorted(set(required))


class SkillLearnBenchExecutionAdapter(SkillsBenchExecutionAdapter):
    """Reuse snapshot provenance, Skill packs and reward/CTRF evaluation.

    Tasks stay in the split layout supported by excutor_runners/BenchFlow:
    instruction.md + task.toml + environment/ + tests/ + optional solution/.
    With-skill runs take an explicit per-task-family external Skill pack, as
    upstream does. Bundled environment/skills never becomes an implicit oracle.
    """

    benchmark = "skilllearnbench"
    task_document_name = "instruction.md"
    required_files = ("instruction.md", "task.toml", "environment/Dockerfile", "tests/test.sh")

    def prepare(self, request: RunRequest, destination: Path) -> PreparedTask:
        if request.skill_mode == "with-skill" and request.skills_dir is None:
            raise ValueError("SkillLearnBench with-skill requires an explicit external skills_dir")
        if request.skill_mode == "no-skill" and request.skills_dir is not None:
            raise ValueError("skills_dir cannot be combined with no-skill")
        return super().prepare(request, destination)

    def _validate_source(self, source: Path) -> None:
        # These names take precedence over split-layout inputs in BenchFlow.
        for name in ("task.md", "verifier", "oracle", ".skilllearnbench"):
            if (source / name).exists():
                raise ValueError(f"Ambiguous SkillLearnBench task layout: {source / name}")
        with (source / "task.toml").open("rb") as stream:
            config, _ = _backend_config(tomllib.load(stream))
        _render_toml(config)

    def _adapt_snapshot(self, task_dir: Path, request: RunRequest) -> dict[str, Any]:
        config_path = task_dir / "task.toml"
        with config_path.open("rb") as stream:
            config, required = _backend_config(tomllib.load(stream))
        upstream = task_dir / ".skilllearnbench" / "task.toml"
        upstream.parent.mkdir()
        shutil.copy2(config_path, upstream)
        config_path.write_text(_render_toml(config), encoding="utf-8")

        skills = task_dir / "environment" / "skills"
        if request.skill_mode == "no-skill" and skills.exists():
            if skills.is_dir():
                shutil.rmtree(skills)
            else:
                skills.unlink()
        # Official Dockerfiles COPY skills even for the no-skill condition.
        skills.mkdir(exist_ok=True)
        return {
            "format": "harbor",
            "original_config": upstream.relative_to(task_dir).as_posix(),
            "required_environment": required,
            "bundled_skills_used": False,
        }
