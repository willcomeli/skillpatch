"""One dataset profile, explicit model/prompt paths, bounded replay iteration and budgets."""
from pathlib import Path
from typing import Literal
import tomllib
from pydantic import Field, model_validator
from .schemas import Record

ROOT = Path(__file__).resolve().parents[2]


class Models(Record):
    execution_config: str
    execution_env_file: str
    method_config: str
    method_env_file: str


class ExecutionSettings(Record):
    max_tokens: int = Field(default=0, ge=0)
    stream: bool = True
    train_port: int = Field(ge=1024, le=65000)
    test_port: int = Field(ge=1024, le=65000)
    unscored_retries: int = Field(default=2, ge=0, le=5)

    @model_validator(mode='after')
    def isolated_ports(self):
        if abs(self.train_port - self.test_port) < 2:
            raise ValueError('Train/test ports and their companion ports must be distinct')
        return self


class LocalizationSettings(Record):
    max_reference_rollouts: int = Field(default=2, ge=0, le=2)
    top_k_success_references: int = Field(default=3, ge=1)
    max_obs_chars: int = Field(default=1200, ge=100)
    group_by_family: bool = True


class CaseSettings(Record):
    inv_count: int = Field(default=2, ge=1, le=10)
    con_count: int = Field(default=2, ge=1, le=10)


class PatchBudgetSettings(Record):
    max_clarification_chars: int = Field(default=500, ge=100, le=4000)
    max_example_chars: int = Field(default=300, ge=80, le=4000)


class ReplaySettings(Record):
    max_iterations: int = Field(default=3, ge=1, le=5)
    retain_on_score_gain: float = Field(default=0.25, ge=0.0, le=1.0)
    min_score_for_partial_retain: float = Field(default=0.5, ge=0.0, le=1.0)
    regression_samples_per_family: int = Field(default=2, ge=0, le=5)
    max_regression_drop: float = Field(default=0.0, ge=0.0, le=1.0)
    verify_composed_skill: bool = True
    enable_consolidation: bool = True


class Settings(Record):
    benchmark: Literal['scienceworld', 'appworld']
    test_manifest: str
    prompts_dir: str = '../../prompts/skillpatchv4'
    models: Models
    execution: ExecutionSettings
    localization: LocalizationSettings = LocalizationSettings()
    cases: CaseSettings = CaseSettings()
    patch_budget: PatchBudgetSettings = PatchBudgetSettings()
    replay: ReplaySettings = ReplaySettings()


def settings(path):
    with Path(path).open('rb') as file:
        return Settings.model_validate(tomllib.load(file))


def resolve(profile, value):
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (Path(profile).resolve().parent / path).resolve()
