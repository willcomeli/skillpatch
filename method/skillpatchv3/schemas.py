"""Validated, source-bound records; original Skill clauses are immutable."""
from typing import Dict, List, Literal, Optional, Tuple
import hashlib

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SkillClause(Record):
    clause_id: str = Field(pattern=r"^c_[0-9]+$")
    index: int = Field(ge=0)
    section: str
    text: str = Field(min_length=1)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class SkillDocument(Record):
    skill_id: str
    raw_text: str
    clauses: Tuple[SkillClause, ...]
    checksum: str

    def assert_immutable(self):
        if digest(self.raw_text) != self.checksum:
            raise ValueError("Original Skill checksum changed")
        ids, previous_end = set(), 0
        for clause in self.clauses:
            if clause.clause_id in ids or clause.start_char < previous_end:
                raise ValueError("Duplicate or overlapping Skill clauses")
            if not clause.start_char < clause.end_char <= len(self.raw_text):
                raise ValueError("Invalid source offsets")
            if self.raw_text[clause.start_char:clause.end_char] != clause.text:
                raise ValueError("Original clause text differs from its frozen source")
            ids.add(clause.clause_id)
            previous_end = clause.end_char

    def clause(self, clause_id: str) -> SkillClause:
        self.assert_immutable()
        found = [c for c in self.clauses if c.clause_id == clause_id]
        if len(found) != 1:
            raise ValueError("Unknown Skill clause: " + clause_id)
        return found[0]


class TrajectoryStep(Record):
    step_idx: int = Field(ge=1)
    thought: Optional[str] = None
    action: str
    observation: str


class RolloutTrace(Record):
    trace_id: str
    task_id: str
    skill_id: str
    task_query: str
    steps: Tuple[TrajectoryStep, ...]
    tool_sequence: Tuple[str, ...]
    success: bool
    error_summary: Optional[str] = None
    initial_observation: str = ""
    score: float = Field(ge=0, le=1)
    task_family: str = ""
    source_path: str = ""
    source_sha256: str = ""
    delivered_skill_sha256: str = ""

    @model_validator(mode="after")
    def ordered_steps(self):
        if [s.step_idx for s in self.steps] != list(range(1, len(self.steps) + 1)):
            raise ValueError("Trace steps must be contiguous and start at 1")
        if self.success and self.score != 1:
            raise ValueError("Successful traces require a full official score")
        return self


class AttributionResult(Record):
    is_execution_slip: bool
    slip_reason: Optional[str] = None
    anchor_clause_id: Optional[str] = None
    fail_step_range: Optional[Tuple[int, int]] = None
    best_succ_trace_id: Optional[str] = None
    succ_step_range: Optional[Tuple[int, int]] = None
    observed_gap: str
    confidence: float = Field(ge=0, le=1)


class RerankResult(Record):
    trace_ids: List[str]


class DivergenceSnippet(Record):
    fail_trace_id: str
    succ_trace_id: Optional[str] = None
    anchor_clause_id: str
    fail_step_range: Tuple[int, int]
    succ_step_range: Optional[Tuple[int, int]] = None
    fail_excerpt: str
    succ_excerpt: Optional[str] = None
    observed_gap: str
    confidence: float = Field(ge=0, le=1)


class AnchorEvidenceBundle(Record):
    bundle_id: str
    skill_id: str
    anchor_clause_id: str
    anchor_text: str
    snippets: Tuple[DivergenceSnippet, ...]
    fail_task_ids: Tuple[str, ...]
    contrastive_succ_task_ids: Tuple[str, ...]


class PatchText(Record):
    trigger_scope: str = Field(min_length=1, max_length=1000)
    clarification: str = Field(min_length=1, max_length=2000)
    exclusion_note: str = Field(min_length=1, max_length=1000)

    @field_validator("trigger_scope", "clarification", "exclusion_note")
    @classmethod
    def bounded_text(cls, value, info):
        limit = 60 if info.field_name == "clarification" else 35
        if len(value.split()) > limit:
            raise ValueError(f"{info.field_name} exceeds {limit} words")
        if any(x in value for x in ("\n", "\r", "\x00", "skillpatchv3:")):
            raise ValueError("Patch fields must be single-line text without renderer markers")
        if not value.strip():
            raise ValueError("Empty patch field")
        return value


class PatchSynthesisOutput(PatchText):
    action: Literal["create_new", "merge_with_existing"]
    target_patch_id: Optional[str] = None


class SkillPatch(PatchText):
    patch_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    skill_id: str
    anchor_clause_id: str
    version: int = Field(default=1, ge=1)
    status: Literal["candidate", "calibrated", "active", "rejected"] = "candidate"
    provenance_task_ids: Tuple[str, ...] = ()
    replaces_patch_id: Optional[str] = None


class PatchConflict(Record):
    other_patch_id: str
    kind: Literal["contradiction", "redundancy"]
    explanation: str


class ConflictResult(Record):
    conflicts: List[PatchConflict]


class CalibrationTrial(Record):
    iteration: int
    patch: SkillPatch
    pos_fixed: Tuple[str, ...]
    pos_failed: Tuple[str, ...]
    neg_regressed: Tuple[str, ...]
    score: float


class CalibrationResult(Record):
    patch: Optional[SkillPatch]
    trials: Tuple[CalibrationTrial, ...]
    reason: str
    positive_task_ids: Tuple[str, ...]
    negative_task_ids: Tuple[str, ...]
    selected_traces: Tuple[RolloutTrace, ...] = ()


class GateResult(Record):
    accepted: bool
    reason: str
    patch: SkillPatch
    regression_task_ids: Tuple[str, ...] = ()
    global_traces: Tuple[RolloutTrace, ...] = ()
    local_traces: Tuple[RolloutTrace, ...] = ()
