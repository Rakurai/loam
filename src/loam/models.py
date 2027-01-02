"""Public record models for Contract 1 (project and inspection).

Every model ignores unknown fields. Nullable, list and dict fields default so
records can be constructed tersely; identity and acceptance fields are required.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from .paths import relative_path

Value = bool | int | float | str
Outcome = Literal["completed", "failed", "stopped"]


def _offset_timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("Use an ISO 8601 timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError("Include a UTC offset in the timestamp")
    return value


Timestamp = Annotated[str, AfterValidator(_offset_timestamp)]


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Adapter(Model):
    name: str
    revision: str = ""


class Project(Model):
    name: str
    adapter: str
    settings: dict[str, Any] = Field(default_factory=dict)
    defaults: dict[str, Any] = Field(default_factory=dict)


class PersistedProject(Project):
    """A project as read from disk, where both identifying facts are nonblank."""

    name: str = Field(pattern=r"\S")
    adapter: str = Field(pattern=r"\S")


class PathRef(Model):
    location: Literal["project", "external"]
    path: str


Inputs = dict[str, PathRef | list[PathRef]]


def _output_path(value: str) -> str:
    path = PurePosixPath(value)
    if not path.parts or path.as_posix() != value:
        raise ValueError("Expected a project file")
    return relative_path(value)


_excluded = TypeAdapter(list[Annotated[str, AfterValidator(_output_path)]])


class Diagnostic(Model):
    category: Literal["candidate", "dependency", "infrastructure", "limit", "stop", "other"]
    message: str = ""
    subject: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @property
    def superseded_paths(self) -> list[str]:
        return _excluded.validate_python(self.details.get("superseded_paths", []), strict=True)

    @superseded_paths.setter
    def superseded_paths(self, paths: list[str]) -> None:
        self.details["superseded_paths"] = _excluded.validate_python(paths, strict=True)

    @field_validator("details")
    @classmethod
    def _validate_paths(cls, details: dict[str, Any]) -> dict[str, Any]:
        if "superseded_paths" in details:
            _excluded.validate_python(details["superseded_paths"], strict=True)
        return details


class DiagnosticRef(Model):
    """Change-only pointer to its construction run for the cause."""

    run: str


class Usage(Model):
    role: str = ""
    model: str | None = None
    elapsed_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


class Record(Model):
    """Fields common to change, run and observation."""

    id: str
    adapter: Adapter
    accepted_at: Timestamp
    started_at: Timestamp | None = None
    ended_at: Timestamp | None = None
    outcome: Outcome | None = None
    phase: str = ""
    diagnostics: list[Diagnostic | DiagnosticRef] = Field(default_factory=list)
    usage: list[Usage] = Field(default_factory=list)

    @model_validator(mode="after")
    def _lifecycle(self) -> Record:
        if (self.ended_at is None) != (self.outcome is None):
            raise ValueError("A record has both ended_at and outcome, or neither")
        if self.ended_at is not None:
            if self.started_at is None:
                if self.outcome != "stopped":
                    raise ValueError("Only a stopped record can end without starting")
            elif datetime.fromisoformat(self.ended_at) < datetime.fromisoformat(self.started_at):
                raise ValueError("ended_at precedes started_at")
        return self

    @property
    def unfinished(self) -> bool:
        return self.ended_at is None and self.outcome is None


# --- rubric -----------------------------------------------------------------


class Question(Model):
    id: str
    text: str = ""
    scope: Literal["run", "sample", "output"] = "sample"
    type: Literal["boolean", "integer", "number", "text"] = "text"
    method: Literal["measure", "judge"] = "measure"
    measurement: str | None = None
    unit: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    min: float | None = None
    max: float | None = None
    choices: list[Value] = Field(default_factory=list)


class Predicate(Model):
    op: Literal["eq", "ne", "lt", "le", "gt", "ge"]
    value: Value


class Summary(Model):
    id: str
    question: str
    operation: Literal["count", "median", "range", "fraction"]
    predicate: Predicate | None = None


class Rubric(Model):
    questions: list[Question] = Field(default_factory=list)
    summaries: list[Summary] = Field(default_factory=list)


# --- construction -----------------------------------------------------------


class ExecutionSpec(Model):
    count: int = 1
    inputs: Inputs = Field(default_factory=dict)
    scoring: Literal["original", "none"] | Rubric = "original"


class Submission(Model):
    kind: Literal["import", "instruction", "edits", "candidate"]
    source: dict[str, Any] = Field(default_factory=dict)
    context: str = ""
    inputs: Inputs = Field(default_factory=dict)
    controls: dict[str, Any] = Field(default_factory=dict)
    limits: dict[str, Any] = Field(default_factory=dict)
    summary: str | None = None
    execution: ExecutionSpec | None = None


class Companion(Model):
    role: str
    path: str


class FileDelta(Model):
    path: str
    action: Literal["add", "modify", "remove"]
    patch: str | None = None


CorrectionStage = Literal["application", "validation", "execution"]


class Correction(Model):
    stage: CorrectionStage | None = None
    number: int
    cause: Diagnostic
    additional_causes: list[Diagnostic] = Field(default_factory=list)
    diff: list[FileDelta] = Field(default_factory=list)
    started_at: Timestamp
    ended_at: Timestamp | None = None


BuilderBatch = Literal["none", "submitted", "rejected", "applied"]


class Change(Record):
    parent: str | None = None
    references: list[str] = Field(default_factory=list)
    submission: Submission
    rubric: Rubric = Field(default_factory=Rubric)
    artifact: str | None = None
    controls: str | None = None
    companions: list[Companion] = Field(default_factory=list)
    diff: list[FileDelta] = Field(default_factory=list)
    summary: str | None = None
    builder_batch: BuilderBatch | None = None
    warnings: list[str] = Field(default_factory=list)
    corrections: list[Correction] = Field(default_factory=list)


# --- runs -------------------------------------------------------------------


class Sample(Model):
    id: str
    number: int
    outcome: Literal["completed", "failed"] | None = None
    submitted: dict[str, Any] = Field(default_factory=dict)
    facts: dict[str, Any] = Field(default_factory=dict)


class Output(Model):
    id: str
    sample: str
    path: str
    media_type: str = ""


class Run(Record):
    change: str
    origin: Literal["construction", "execute"]
    requested: int = 0
    inputs: Inputs = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)
    samples: list[Sample] = Field(default_factory=list)
    outputs: list[Output] = Field(default_factory=list)
    late_files: list[str] = Field(default_factory=list)
    limitation: str | None = None


# --- observations -----------------------------------------------------------


class Subject(Model):
    kind: Literal["run", "sample", "output"]
    id: str

    def __hash__(self) -> int:
        return hash((self.kind, self.id))


class Method(Model):
    model: str | None = None
    revision: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class Answer(Model):
    id: str
    subject: Subject
    question: str
    at: Timestamp
    method: Method = Field(default_factory=Method)
    value: Value | None = None
    unavailable: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _one_outcome(self) -> Answer:
        if (self.value is None) == (self.unavailable is None):
            raise ValueError("Give either a value or an unavailable reason, not both or neither")
        return self


class Observation(Record):
    source_run: str | None = None
    rubric: Rubric = Field(default_factory=Rubric)
    subjects: list[Subject] = Field(default_factory=list)
    answers: list[Answer] = Field(default_factory=list)


# --- reader results ---------------------------------------------------------


class Summarized(Model):
    summary: Summary
    question: Question
    subjects: list[Subject] = Field(default_factory=list)
    answer_ids: list[str] = Field(default_factory=list)
    contributing_ids: list[str] = Field(default_factory=list)
    total: int = 0
    available: int = 0
    missing: int = 0
    value: float | int | None = None


class Files(Model):
    """Recorded outputs with presence, plus known late and isolated unrecorded files."""

    run: str
    recorded: list[Output] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)  # output IDs whose file is absent
    unrecorded: list[str] = Field(default_factory=list)  # project-relative paths


class Resolved(Model):
    path: str
    absolute: str
    present: bool


class Construction(Model):
    change: str
    artifact: str | None = None
    controls: str | None = None
    companions: list[Companion] = Field(default_factory=list)
    diff: list[FileDelta] = Field(default_factory=list)
    summary: str | None = None
    builder_batch: BuilderBatch | None = None
    warnings: list[str] = Field(default_factory=list)
    corrections: list[Correction] = Field(default_factory=list)
    diagnostics: list[Diagnostic | DiagnosticRef] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)  # referenced paths absent on disk


class Problem(Model):
    """A distinct reader finding: unreadable record, broken link, missing file."""

    kind: Literal["unknown_id", "invalid_record", "broken_link", "missing_file"]
    id: str | None = None
    path: str | None = None
    reason: str = ""


class Request(Model):
    """The original reusable request for a change (Submission(id))."""

    change: str
    parent: str | None = None
    references: list[str] = Field(default_factory=list)
    rubric: Rubric = Field(default_factory=Rubric)
    submission: Submission
