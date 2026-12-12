"""Validated, source-bound records; original Skill clauses are immutable."""
from typing import Dict, List, Literal, Optional, Tuple
import hashlib
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EVIDENCE_VERSION = 2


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
    observation_before: Optional[str] = None
    score_before: Optional[float] = None
    score_after: Optional[float] = None
    score_delta: Optional[float] = None
    done: Optional[bool] = None
    bad_step: Optional[bool] = None  # Runner heuristic, not an official diagnosis.
    execution_ok: Optional[bool] = None
    task_completed: Optional[bool] = None


class FeedbackCheck(Record):
    check_id: str
    description: str = Field(min_length=1)
    passed: bool


class TraceFeedback(Record):
    availability: Literal['unavailable', 'summary_only', 'checks'] = 'unavailable'
    summary: Dict[str, int] = Field(default_factory=dict)
    checks: Tuple[FeedbackCheck, ...] = ()
    source_path: str = ''
    source_sha256: str = ''
    source_kind: str = ''

    @model_validator(mode='after')
    def unique_checks(self):
        if len({c.check_id for c in self.checks}) != len(self.checks):
            raise ValueError('Duplicate feedback check identity')
        if self.checks and self.availability != 'checks':
            raise ValueError('Detailed checks need explicit availability')
        return self


class RolloutTrace(Record):
    trace_id: str
    task_id: str
    skill_id: str
    task_query: str
    steps: Tuple[TrajectoryStep, ...]
    tool_sequence: Tuple[str, ...] = ()
    success: bool
    score: float = Field(ge=0, le=1)
    initial_observation: str = ''
    task_family: str = ''
    error_summary: Optional[str] = None
    max_steps: Optional[int] = Field(default=None, ge=1)
    termination_reason: str = 'unknown'
    source_path: str = ''
    source_sha256: str = ''
    delivered_skill_sha256: str = ''
    feedback: TraceFeedback = Field(default_factory=TraceFeedback)
    split: str = ''
    task_completed: Optional[bool] = None
    execution_model: Optional[str] = None
    source_max_tokens: Optional[int] = None

    @model_validator(mode='after')
    def valid_steps(self):
        if [s.step_idx for s in self.steps] != list(range(1, len(self.steps) + 1)):
            raise ValueError('Trace steps must be contiguous and one-based')
        if self.success and self.score != 1:
            raise ValueError('Official successful trace must have full score')
        return self


class ReferenceSelection(Record):
    trace_ids: Tuple[str, ...]


class EvidenceWindow(Record):
    trace_id: str
    bounds: Tuple[int, int]


class FeedbackRef(Record):
    trace_id: str
    check_id: str


class Alignment(Record):
    anchor_id: Optional[str] = None
    fail_window: Optional[Tuple[int, int]] = None
    success_trace_id: Optional[str] = None
    success_window: Optional[Tuple[int, int]] = None
    note: str = ''
    evidence_windows: Tuple[EvidenceWindow, ...] = ()
    feedback_refs: Tuple[FeedbackRef, ...] = ()
    counterevidence: Tuple[str, ...] = ()
    uncertainty: Tuple[str, ...] = ()


class Window(Record):
    trace_id: str
    task_id: str
    task_query: str
    selected_range: Tuple[int, int]
    steps: Tuple[TrajectoryStep, ...]
    success: bool
    max_steps: Optional[int] = None
    termination_reason: str = 'unknown'
    score: Optional[float] = None
    feedback: TraceFeedback = Field(default_factory=TraceFeedback)


class EvidencePair(Record):
    failed: Window
    successful: Optional[Window] = None
    reference_type: Literal['same_task', 'cross_task', 'none']
    original: Optional[RolloutTrace] = None
    reruns: Tuple[RolloutTrace, ...] = ()
    references: Tuple[RolloutTrace, ...] = ()
    diagnosis: Optional[Alignment] = None
    additional_windows: Tuple[Window, ...] = ()


class AnchorEvidence(Record):
    evidence_version: Literal[2] = EVIDENCE_VERSION
    anchor_id: str
    anchor_text: str
    pairs: Tuple[EvidencePair, ...]
    skill_context: str = ''
    domain_key: str = ''

    @property
    def source_task_ids(self):
        return tuple(dict.fromkeys(p.failed.task_id for p in self.pairs))

    @property
    def bundle_dir_name(self) -> str:
        if not self.domain_key:
            return self.anchor_id
        slug = re.sub(r'[^a-z0-9_-]+', '-', self.domain_key.lower()).strip('-')[:40] or 'domain'
        return f'{self.anchor_id}__{slug}_{digest(self.domain_key)[7:15]}'


class PatchText(Record):
    clarification: str = Field(min_length=1, max_length=4000)
    example: str = Field(min_length=1, max_length=4000)

    @field_validator('clarification', 'example')
    @classmethod
    def safe_text(cls, value):
        if not value.strip() or 'skillpatchv4:' in value or '\x00' in value:
            raise ValueError('Empty text or reserved renderer marker')
        return value


class PatchDraft(PatchText):
    source_task_ids: Tuple[str, ...] = Field(min_length=1)


class InductionOutput(Record):
    patches: Tuple[PatchDraft, ...] = Field(min_length=1, max_length=3)


class Patch(PatchDraft):
    patch_id: str = Field(pattern=r'^[A-Za-z0-9_-]+$')
    anchor_id: str
    version: int = Field(default=0, ge=0)
    parent_patch_ids: Tuple[str, ...] = ()


class HistoryStep(Record):
    observation: str = ''
    action: str
    next_observation: str


class ProbeInput(Record):
    """Only this object can reach the execution Agent; it has no expected answer."""
    task: str = Field(min_length=1)
    observation: str = ''
    history: Tuple[HistoryStep, ...] = ()
    task_family: str = ''
    supervisor: Dict[str, str] = Field(default_factory=dict)
    datetime: str = ''
    app_descriptions: Tuple[Dict[str, str], ...] = ()


class CaseDraft(Record):
    type: Literal['INV', 'CON']
    input: ProbeInput
    expected_behavior: str = Field(min_length=1)
    changed_condition: str = Field(min_length=1)


class ContrastiveCase(CaseDraft):
    case_id: str


class CasesOutput(Record):
    cases: Tuple[CaseDraft, ...]


class CaseObservation(Record):
    case_id: str
    thought: str
    action: str
    kind: Literal['local_behavior_probe'] = 'local_behavior_probe'


class CalibrationOutput(PatchText):
    rationale: str
    invalid_case_ids: Tuple[str, ...] = ()


class RevisionOutput(PatchText):
    hypothesis: str = Field(min_length=1)
    rationale: str = Field(min_length=1)


class ReplayResult(Record):
    patch_id: str
    task_id: str
    success: bool
    score: float
    trace_id: str
    source_path: str
    delivered_skill_sha256: str
    feedback: TraceFeedback = Field(default_factory=TraceFeedback)
    termination_reason: str = 'unknown'


class ReplayIterationRecord(Record):
    iteration: int = Field(ge=1)
    patch: Patch
    replays: Tuple[ReplayResult, ...]
    regression_replays: Tuple[ReplayResult, ...] = ()
    hypothesis: str = ''
    rationale: str = ''
    source_mean_score: float = 0.0
    score_gain: float = 0.0
    regression_passed: bool = True
    qualifies_for_retention: bool = False


class VerifiedPatch(Record):
    patch: Patch
    replays: Tuple[ReplayResult, ...]
    regression_replays: Tuple[ReplayResult, ...] = ()
    iterations_run: int = Field(default=1, ge=1)
    selected_iteration: int = Field(default=1, ge=1)
    retained_reason: str = ''
    initial_mean_score: Optional[float] = None
    replay_mean_score: Optional[float] = None

    @property
    def repaired_task_ids(self):
        return tuple(dict.fromkeys(r.task_id for r in self.replays if r.success))

    @property
    def regression_task_ids(self):
        return tuple(dict.fromkeys(r.task_id for r in self.regression_replays))

    @property
    def regression_passed(self) -> bool:
        return all(r.success for r in self.regression_replays)


class MergeProposal(PatchText):
    patch_ids: Tuple[str, ...] = Field(min_length=1)
    anchor_id: str
    rationale: str


class ConsolidationOutput(Record):
    merges: Tuple[MergeProposal, ...] = ()


class FinalBundle(Record):
    patches: Tuple[Patch, ...]
    repaired_tasks: Dict[str, Tuple[str, ...]]
    consolidation_log: Tuple[dict, ...] = ()
    regression_tasks: Dict[str, Tuple[str, ...]] = Field(default_factory=dict)
