"""Python values exchanged with installed loam.adapters factories."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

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


@dataclass
class Basis:
    artifact: Path
    controls: Object


@dataclass
class Companion:
    role: str
    path: Path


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
    async def finished(
        self, draw: int, outcome: str, facts: Object, diagnostics: list[Diagnostic]
    ) -> None: ...


class ObserveReport(Protocol):
    async def answer(
        self, subject: Subject, question: str, result: Object, method: Method
    ) -> None: ...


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
