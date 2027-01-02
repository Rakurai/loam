"""Lifecycle, deadlines and agent capacity for one accepted request."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from . import models as m
from .activity import Kind, Source
from .adapter import Adapter, AgentAssignment, Context, Object
from .agents import AgentInfrastructure, AgentLimit, AgentOutputError, Facility
from .diagnostics import fault, log
from .reader import Reader
from .storage import now, write

if TYPE_CHECKING:
    from .engine import Engine

type Item = m.Change | m.Run | m.Observation

# Allow a dispatched adapter to cancel a known target and report late evidence.
EXECUTION_SETTLEMENT_SECONDS = 6.0


class Job:
    def __init__(self, engine: Engine, r: Reader, a: Adapter, primary: Item, limits: Object):
        self.engine = engine
        self.reader = r
        self.adapter = a
        self.adapter_source: Source = "comfy-opt" if primary.adapter.name == "comfy-opt" else "Loam"
        self.primary = primary
        self.limits = limits
        self.dirty = asyncio.Event()
        self.observing: asyncio.Task[None] | None = None
        self.root = r.root
        self.models = engine.models()
        self.feed = engine.feeds[self.root]
        self.live: dict[str, tuple[Item, Kind]] = {}
        self.pending: dict[str, Item] = {}
        self.signals: dict[str, asyncio.Event] = {}
        self.stop_all = False
        self.task: asyncio.Task[None] | None = None
        self.spent = 0.0
        self.start = 0.0
        self.busy: set[str] = set()
        self.expired = False
        self.execution: asyncio.Timeout | None = None

    def publish(self, item: Item) -> None:
        write(self.root, item)
        log.info("Started %s %s", type(item).__name__, item.id)
        self.live[item.id] = (
            item,
            "observation"
            if isinstance(item, m.Observation)
            else "change"
            if isinstance(item, m.Change)
            else "run",
        )
        self.engine.jobs[self.root, item.id] = self
        self.signals[item.id] = asyncio.Event()
        change_id = (
            self.primary.id
            if isinstance(self.primary, m.Change)
            else self.primary.change
            if isinstance(self.primary, m.Run)
            else None
        )
        self.feed.start(
            item.id, self.live[item.id][1], self.primary.id, self.primary.accepted_at, change_id
        )

    def finish(
        self, item: Item, outcome: m.Outcome, diagnostic: m.Diagnostic | None = None
    ) -> None:
        if item.ended_at:
            return
        if diagnostic:
            item.diagnostics.append(diagnostic)
        if outcome == "stopped":
            item.diagnostics.append(
                m.Diagnostic(category="stop", message=f"Stopped during {item.phase}")
            )
        item.ended_at = now()
        if isinstance(item, m.Change) and item.corrections and not item.corrections[-1].ended_at:
            item.corrections[-1].ended_at = item.ended_at
        item.outcome = outcome
        self.pending[item.id] = item
        self.flush()

    def flush(self) -> None:
        """Publish computed terminal results; failures stay in memory for retry."""
        for item in list(self.pending.values()):
            try:
                write(self.root, item)
            except OSError as exc:
                if self.feed.items[item.id].phase != "Retrying terminal write":
                    self.feed.phase(item.id, "warning", "Retrying terminal write")
                log.error("Terminal write of %s failed: %s", item.id, type(exc).__name__)
                continue
            elapsed = (
                datetime.fromisoformat(item.ended_at or now())
                - datetime.fromisoformat(item.accepted_at)
            ).total_seconds()
            causes = [d.category for d in item.diagnostics if isinstance(d, m.Diagnostic)]
            log.info(
                "Ended %s %s %s %.3fs causes=%s",
                type(item).__name__,
                item.id,
                item.outcome,
                elapsed,
                causes,
            )
            if causes:
                self.feed.event(
                    item.id, "diagnostic", "Diagnostics · " + ", ".join(sorted(set(causes)))
                )
            self.feed.end(item.id, item.outcome or "failed", elapsed)
            del self.pending[item.id]
            self.live.pop(item.id, None)
            self.engine.jobs.pop((self.root, item.id), None)

    async def republish(self) -> None:
        while self.pending:
            await asyncio.sleep(1)
            self.flush()

    def failure(self, exc: BaseException) -> m.Diagnostic:
        if self.expired:
            return m.Diagnostic(category="limit", message="Work allowance exhausted")
        if isinstance(exc, AgentOutputError):
            return m.Diagnostic(category="other", message=str(exc))
        if not isinstance(exc, (AgentLimit, AgentInfrastructure)):
            return fault("Operation", self.primary.id, exc)
        category = "limit" if isinstance(exc, AgentLimit) else "infrastructure"
        return m.Diagnostic(category=category, message=str(exc) or "Assignment cancelled")

    def active(self, key: str, value: bool) -> None:
        t = time.monotonic()
        if value:
            if not self.busy:
                self.start = t
            self.busy.add(key)
        elif key in self.busy:
            self.busy.remove(key)
            if not self.busy:
                self.spent += t - self.start

    def remaining(self) -> float:
        return (
            float(self.limits["seconds"])
            - self.spent
            - (time.monotonic() - self.start if self.busy else 0)
        )

    @asynccontextmanager
    async def slot(
        self, key: str, identity: str, *, resume: Context | None = None
    ) -> AsyncIterator[None]:
        name = "agents_per_model" if resume else "executions_per_project"
        count = self.engine.limits()["capacity"][name]
        sem = self.engine.slots.setdefault((name, identity), asyncio.Semaphore(count))
        self.active(key, False)
        if sem.locked():
            self.feed.phase(
                key,
                "waiting",
                "Waiting for model capacity" if resume else "Waiting for execution capacity",
                wait="model" if resume else "execution",
            )
        async with sem:
            self.active(key, True)
            if resume:
                role = "Builder" if isinstance(self.live[key][0], m.Change) else "Judge"
                self.feed.phase(key, "assigned", f"{role} assigned", source="Agents")
            else:
                self.feed.phase(key, "rendering", "Rendering")
            try:
                yield
            finally:
                if resume:
                    # Resume the caller with a deadline excluding the capacity wait.
                    resume.queued(False)
                else:
                    self.active(key, False)

    def facility(self, item: Item, model: str) -> Facility:
        def notify(kind: str, label: str) -> None:
            if kind in {"usage", "skill", "warning"}:
                self.feed.event(
                    item.id, kind, label, "Agents", "summary" if kind == "warning" else "detail"
                )
            else:
                self.feed.phase(item.id, kind, label, source="Agents", level="detail")

        return Facility(self.root, item, model, self.limits, self.signals[item.id], notify)

    def context(self, item: Item, paths: list[Path], writes: list[Path]) -> Context:
        def queued(value: bool) -> None:
            self.active(item.id, not value)
            ctx.deadline = (
                None if value else datetime.now(UTC) + timedelta(seconds=self.remaining())
            )

        ctx = Context(
            self.reader.project.settings,
            paths,
            writes,
            self.limits,
            datetime.now(UTC) + timedelta(seconds=self.remaining()),
            self.signals[item.id],
            queued=queued,
            project_root=self.root,
        )
        if isinstance(self.primary, m.Change):
            ctx.source_kind = self.primary.submission.kind
            if ctx.source_kind == "instruction":
                ctx.instruction = self.primary.submission.source["instruction"]
            ctx.requested_controls = self.primary.submission.controls
        return ctx

    def guard(self, item: Item) -> None:
        if self.expired:
            raise TimeoutError("Work allowance exhausted")
        if self.signals[item.id].is_set():
            raise asyncio.CancelledError()

    def settle_execution(self) -> bool:
        """Bound cooperative cleanup once, independently of capacity accounting."""
        if self.execution is None:
            return False
        if self.execution.when() is None:
            self.execution.reschedule(
                asyncio.get_running_loop().time() + EXECUTION_SETTLEMENT_SECONDS
            )
        return True

    async def watch(self) -> None:
        while self.live.keys() - self.pending.keys():
            if self.remaining() <= 0:
                self.expired = True
                for key, signal in self.signals.items():
                    signal.set()
                    self.feed.phase(key, "stopping", "Stopping · time limit")
                self.dirty.set()
                if self.observing:
                    self.observing.cancel()
                if self.task and not self.settle_execution():
                    self.task.cancel()
                return
            await asyncio.sleep(0.1)

    async def drive(self) -> None:
        watcher = asyncio.create_task(self.watch())
        try:
            if self.primary.id not in self.pending:
                await self.perform()
        except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001 - keep failures scoped to the adapter or operation
            if self.observing and not self.observing.done():
                self.observing.cancel()
                await asyncio.gather(self.observing, return_exceptions=True)
            for item, _ in list(self.live.values()):
                if item.ended_at:
                    continue
                if self.signals[item.id].is_set() and not self.expired:
                    self.finish(item, "stopped")
                else:
                    self.finish(item, "failed", self.failure(exc))
        finally:
            watcher.cancel()
            await self.republish()

    async def perform(self) -> None:
        raise NotImplementedError


class Judge:
    def __init__(self, job: Job, item: m.Observation, context: Context):
        self.context = context
        self.job, self.item = job, item
        self.model = job.models["judge"]

    async def commission(self, assignment: AgentAssignment) -> Object:

        j, o = self.job, self.item
        j.guard(o)
        model = j.models["judge"]
        async with j.slot(o.id, model, resume=self.context):
            j.guard(o)
            agent = j.facility(o, model)
            try:
                return await agent.commission(assignment)
            finally:
                self.model = agent.model
                j.feed.phase(o.id, "scoring", "Scoring", level="detail")
