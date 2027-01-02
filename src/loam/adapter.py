"""Python values exchanged with installed loam.adapters factories."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from .client import Refused
from .models import Diagnostic, Method, Question, Subject

type Object = dict[str, Any]
type Bindings = dict[str, Path | list[Path]]


@dataclass
class AgentAssignment:
    role: str
    instructions: str
    files: list[Path]
    tools: list[Any]
    result_schema: Object
    system_prompt: str = ""
    images: list[tuple[str, Path]] = field(default_factory=list)


class AgentFacility(Protocol):
    async def commission(self, assignment: AgentAssignment) -> Object: ...
    @property
    def model(self) -> str: ...


@dataclass
class Context:
    settings: Object
    read_paths: list[Path]
    write_paths: list[Path]
    limits: Object
    deadline: datetime | None
    stop: asyncio.Event
    agents: AgentFacility | None = None
    queued: Callable[[bool], None] = lambda _: None
    source_kind: str = ""
    instruction: str = ""
    requested_controls: Object = field(default_factory=dict)
    inputs: Bindings = field(default_factory=dict)
    project_root: Path = field(kw_only=True)


@dataclass
class Basis:
    artifact: Path
    controls: Object


@dataclass
class Companion:
    role: str
    path: Path
    shared: bool = False


@dataclass
class Prepared:
    artifact: Path | None
    inputs: Bindings = field(default_factory=dict)
    controls: Object = field(default_factory=dict)
    companions: list[Companion] = field(default_factory=list)
    unresolved: list[Object] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Validation:
    checked: list[str] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Assignment:
    artifact: Path
    controls: Object
    inputs: Bindings
    count: int
    first_number: int
    submitted_dir: Path
    outputs_dir: Path
    output_scope: str
    prior_outputs: frozenset[Path] = frozenset()


@dataclass
class ExecutionResult:
    limitation: str | None = None
    diagnostic: Diagnostic | None = None


@dataclass
class Evidence:
    subject: Subject
    facts: Object
    files: list[Path]


type ProgressStage = Literal[
    "submitting",
    "accepted",
    "queued",
    "executing",
    "executed",
    "cache",
    "node",
    "step",
    "error",
    "unavailable",
    "retrieving",
]


class ExecuteReport(Protocol):
    async def progress(
        self,
        draw: int,
        stage: ProgressStage,
        label: str | None = None,
        value: int | None = None,
        maximum: int | None = None,
    ) -> None: ...
    async def submitted(self, draw: int, evidence: Object) -> None: ...
    async def output(self, draw: int, path: Path, media_type: str) -> None: ...
    async def late(self, draw: int, path: Path) -> None: ...
    async def finished(
        self, draw: int, outcome: str, facts: Object, diagnostics: list[Diagnostic]
    ) -> None: ...


class ObserveReport(Protocol):
    async def answer(
        self, subject: Subject, question: str, result: Object, method: Method
    ) -> None: ...


@dataclass(frozen=True)
class MediaSlot:
    node: str
    widget: str
    kind: Literal["image", "video"]
    binding: str


@dataclass(frozen=True)
class MediaSaver:
    node: str
    kind: Literal["image", "video"]
    minimum: int = 1


type MediaIssue = Literal[
    "unsupported", "decoder", "corrupt", "limit", "busy", "cancelled", "unavailable"
]


class MediaFrameError(ValueError):
    """Frame extraction failed with an operation-specific reason."""

    def __init__(self, issue: MediaIssue, reason: str):
        super().__init__(reason)
        self.issue = issue


@dataclass(frozen=True)
class MediaFacts:
    kind: str
    media_type: str
    width: int | None = None
    height: int | None = None
    duration_seconds: float | None = None
    codec: str | None = None
    has_audio: bool | None = None
    issue: MediaIssue | None = None
    reason: str | None = None
    frame_count: int | None = None


@dataclass(frozen=True)
class MediaFrame:
    content: bytes
    media_type: str
    time_seconds: float
    pts: int
    time_base: str


@runtime_checkable
class MediaInspector(Protocol):
    """Bounded read-only inspection of a file authorized by the caller."""

    async def inspect_media(self, path: Path) -> MediaFacts: ...
    async def media_frame(self, path: Path, time_seconds: float) -> MediaFrame: ...


@runtime_checkable
class WorkflowEditor(Protocol):
    """Optional read-only inspection of a workflow and its submitted samples."""

    async def scalar_fields(
        self, settings: Object, graph: Object, controls: Object
    ) -> tuple[list[Object], str | None]: ...
    def lock_controls(self, graph: Object, controls: Object, submitted: Object) -> Object: ...


@runtime_checkable
class WorkflowInspector(Protocol):
    """Optional read-only evidence about the effective workflow. Input values are basenames."""

    async def inspect_workflow(
        self,
        settings: Object,
        graph: Object,
        controls: Object,
        inputs: dict[str, str | list[str]],
    ) -> str: ...


class Adapter(Protocol):
    def describe(self) -> Object: ...
    def equipment(self, settings: Object) -> list[Object]: ...
    def must_keep(self, requested: Object, basis: Basis | None) -> Object: ...
    def check_request(self, kind: str, request: Object, settings: Object) -> list[Object]: ...
    async def prepare(self, ctx: Context, source: Path, basis: Basis | None) -> Prepared: ...
    async def editable_copy(
        self, ctx: Context, artifact: Path, companions: list[Companion], controls: Object
    ) -> list[str]: ...
    async def apply_edits(
        self,
        ctx: Context,
        candidate: Path,
        edits: list[Object],
        controls: Object,
        changes: Object | None = None,
        basis: Basis | None = None,
    ) -> tuple[Object, list[Diagnostic]]: ...
    async def validate(
        self, ctx: Context, candidate: Path, basis: Basis | None, controls: Object
    ) -> Validation: ...
    async def execute(
        self, ctx: Context, assignment: Assignment, report: ExecuteReport
    ) -> ExecutionResult: ...
    async def observe(
        self,
        ctx: Context,
        questions: list[Question],
        subjects: list[Evidence],
        report: ObserveReport,
    ) -> None: ...


async def workflow_summary(
    adapter: Adapter,
    settings: Object,
    graph: Object,
    controls: Object,
    inputs: dict[str, str | list[str]],
) -> str | None:
    """Keep optional inspection failures independent of workflow access and editing."""
    if not isinstance(adapter, WorkflowInspector):
        return None
    try:
        async with asyncio.timeout(5):
            summary = await adapter.inspect_workflow(settings, graph, controls, inputs)
            return summary.strip()[:8000] or None
    except Exception as exc:  # noqa: BLE001 - a failing inspector must not block editing
        logging.getLogger(__name__).warning(
            "Workflow inspection unavailable (%s)", type(exc).__name__
        )
        return None


@lru_cache
def load(name: str) -> Adapter:
    """Resolve the named installed adapter without starting the service."""
    matches = list(entry_points(group="loam.adapters", name=name))
    if len(matches) != 1:
        raise Refused([{"field": "adapter", "message": f"Missing or ambiguous adapter {name}"}])
    adapter: Adapter = matches[0].load()()
    return adapter
