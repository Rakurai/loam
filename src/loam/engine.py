"""Schedule independent requests in one service event loop."""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import models as m
from .adapter import Adapter, AgentAssignment, Context, Object
from .agents import AgentInfrastructure, AgentLimit, Facility
from .diagnostics import fault, log
from .reader import Reader
from .review import ReviewStore, error
from .storage import now, read_json, uid, write
from .validation import validate

type Item = m.Change | m.Run | m.Observation


class Engine:
    def __init__(self, settings: Object):
        self.settings = settings
        self.jobs: dict[tuple[Path, str], Job] = {}
        self.slots: dict[tuple[str, str] | tuple[str, Path, str], asyncio.Semaphore] = {}

    def models(self) -> Object:
        default = os.getenv("LOAM_MODEL", os.getenv("TRELLIS_BUILDER_MODEL", "qwen3.8-27b"))
        return {"builder": default, "judge": default, **self.settings.get("models", {})}

    def limits(self) -> Object:
        return {
            "defaults": {"seconds": 1800, "correction_rounds": 2, "agent_turns": 32}
            | self.settings.get("limits", {}).get("defaults", {}),
            "ceilings": {"seconds": 86400, "correction_rounds": 10, "agent_turns": 256},
            "capacity": {"executions_per_project": 1, "agents_per_model": 1}
            | self.settings.get("limits", {}).get("capacity", {}),
        }

    def configure(self, d: Object) -> None:
        current = self.limits()
        if d.get("limits"):
            v = d["limits"]
            for part, section in v.items():
                if part not in ("capacity", "defaults") or not isinstance(section, dict):
                    raise error(f"limits.{part}", "Expected capacity or defaults object")
            for k, n in v.get("capacity", {}).items():
                if k not in current["capacity"] or type(n) is not int or n <= 0:
                    raise error(f"limits.capacity.{k}", "Expected a positive integer capacity")
            for k, n in v.get("defaults", {}).items():
                if k not in current["ceilings"] or type(n) not in (int, float):
                    raise error(f"limits.defaults.{k}", "Outside effective limits")
                if k != "seconds" and type(n) is not int:
                    raise error(f"limits.defaults.{k}", "Expected an integer count")
                if (
                    not (n >= 0 if k == "correction_rounds" else n > 0)
                    or n > current["ceilings"][k]
                ):
                    raise error(f"limits.defaults.{k}", "Outside effective limits")
            saved = self.settings.get("limits", {})
            merged = {
                part: saved.get(part, {}) | v.get(part, {}) for part in ("defaults", "capacity")
            }
            if self.jobs and current["capacity"] | merged["capacity"] != current["capacity"]:
                raise error("limits.capacity", "Change capacity when the service is idle")
            self.settings["limits"] = merged
            if not self.jobs:
                self.slots.clear()
        if d.get("models"):
            self.settings["models"] = self.settings.get("models", {}) | {
                k: v
                for k, v in d["models"].items()
                if k in ("judge", "builder") and isinstance(v, str)
            }

    def activity(self, root: Path) -> list[Object]:
        return [
            {
                "id": i,
                "kind": kind,
                "state": "stopping"
                if job.signals[i].is_set()
                else "active"
                if item.started_at
                else "queued",
                "phase": "Retrying terminal write" if i in job.pending else item.phase,
            }
            for (p, i), job in self.jobs.items()
            if p == root
            for item, kind in [job.live[i]]
        ]

    def stop(self, root: Path, id: str) -> Object:
        job = self.jobs.get((root, id))
        targets = {id}
        if not job:
            r = Reader(root, snapshot=True)
            if any(c.id == id for c in r.changes()):
                job = next(
                    (j for (p, _), j in self.jobs.items() if p == root and j.primary.id == id), None
                )
            elif not any(o.id == id for o in r.observations()) and not any(
                x.id == id for c in r.changes() for x in r.runs(c.id)
            ):
                raise error("id", "Unknown target")
        if not job:
            return {"signaled": []}
        if isinstance(job.primary, m.Change) and id == job.primary.id:
            job.stop_all = True
            targets = set(job.live)
        targets.difference_update(job.pending)
        for target in targets:
            job.signals[target].set()
            item = job.live[target][0]
            if not item.started_at and item is job.primary:
                job.finish(item, "stopped")
                if job.task and not job.pending:
                    job.task.cancel()
            elif isinstance(item, m.Change) and target not in job.busy and job.task:
                job.task.cancel()
            elif isinstance(item, m.Observation):
                if not item.started_at:
                    job.finish(item, "stopped")
                if getattr(job, "dirty", None):
                    job.dirty.set()
        return {"signaled": sorted(targets)}

    def submit(
        self, r: Reader, a: Adapter, kind: str, request: Object, reviews: ReviewStore
    ) -> Object:
        root = r.root
        known = {c.id: c for c in r.changes()}
        review_controls = None
        if kind == "change" and isinstance(request, dict):
            request = request.copy()
            source = request.get("source")
            parent = request.get("parent")
            if (
                isinstance(source, dict)
                and source.get("kind") in ("import", "candidate")
                and isinstance(source.get("handle"), str)
            ):
                capture = reviews.get(root, source["handle"], parent)
                if capture.unresolved and not request.get("controls"):
                    raise error("controls", "Confirm the proposed controls before submitting")
                review_controls = capture.controls
                request.setdefault("controls", capture.controls)
            elif isinstance(parent, str) and parent in known and "controls" not in request:
                controls_path = known[parent].controls
                if controls_path:
                    request["controls"] = read_json(root / controls_path)
        d = validate(
            kind,
            request,
            root,
            a,
            r.project.settings,
            r.project.defaults,
            self.limits(),
            known,
            [x for c in known for x in r.runs(c)] if kind == "observe" else [],
            review_controls,
        )
        identity = m.Adapter(name=r.project.adapter, revision=a.describe()["revision"])
        common: dict[str, Any] = {
            "id": uid(),
            "adapter": identity,
            "accepted_at": now(),
            "phase": "Queued",
        }
        item: Item
        handle: str | None = None
        if kind == "change":
            source = d["source"].copy()
            tag = source.pop("kind")
            sub = m.Submission.model_validate(dict(d, kind=tag, source=source))
            item = m.Change.model_validate(
                dict(
                    common,
                    parent=d.get("parent"),
                    references=d.get("references", []),
                    submission=sub,
                    rubric=d.get("rubric", {}),
                    summary=d.get("summary"),
                )
            )
            if tag in ("candidate", "import"):
                handle = source["handle"]
        elif kind == "execute":
            e = m.ExecutionSpec.model_validate(d["execution"])
            item = m.Run(
                **common,
                origin="execute",
                change=d["change"],
                requested=e.count,
                inputs=e.inputs,
                settings={"limits": d["limits"], "scoring": e.model_dump()["scoring"]},
            )
        else:
            item = m.Observation.model_validate(
                dict(common, rubric=d["rubric"], subjects=d["subjects"])
            )
        from .work import Work

        job = Work(self, Reader(root), a, item, d["limits"])
        try:
            if handle and isinstance(item, m.Change):
                reviews.stage(root, handle, item)
            job.publish(item)
        except BaseException:
            if isinstance(item, m.Change):
                shutil.rmtree(root / "changes" / item.id, ignore_errors=True)
            raise
        if handle:
            reviews.consume(root, handle)
        job.task = asyncio.create_task(job.drive())
        return {"id": item.id}


class Job:
    dirty: asyncio.Event
    observing: asyncio.Task[None] | None = None

    def __init__(self, engine: Engine, r: Reader, a: Adapter, primary: Item, limits: Object):
        self.engine, self.reader, self.adapter, self.primary, self.limits = (
            engine,
            r,
            a,
            primary,
            limits,
        )
        self.root = r.root
        self.models = engine.models()
        self.live: dict[str, tuple[Item, str]] = {}
        self.pending: dict[str, Item] = {}
        self.signals: dict[str, asyncio.Event] = {}
        self.stop_all = False
        self.task: asyncio.Task[None] | None = None
        self.spent = 0.0
        self.start = 0.0
        self.busy: set[str] = set()
        self.expired = False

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
        item.outcome = outcome
        self.pending[item.id] = item
        self.flush()

    def flush(self) -> None:
        """Publish computed terminal results; failures stay in memory for retry."""
        for item in list(self.pending.values()):
            try:
                write(self.root, item)
            except OSError as exc:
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
    async def slot(self, key: str, name: str, identity: str) -> AsyncIterator[None]:
        count = self.engine.limits()["capacity"][name]
        sem = self.engine.slots.setdefault((name, identity), asyncio.Semaphore(count))
        self.active(key, False)
        async with sem:
            self.active(key, True)
            try:
                yield
            finally:
                self.active(key, False)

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
        )
        if isinstance(self.primary, m.Change):
            ctx.source_kind = self.primary.submission.kind
            ctx.requested_controls = self.primary.submission.controls
        return ctx

    def guard(self, item: Item) -> None:
        if self.expired:
            raise TimeoutError("Work allowance exhausted")
        if self.signals[item.id].is_set():
            raise asyncio.CancelledError()

    async def watch(self) -> None:
        while self.live.keys() - self.pending.keys():
            if self.remaining() <= 0:
                self.expired = True
                for s in self.signals.values():
                    s.set()
                dirty = getattr(self, "dirty", None)
                if dirty:
                    dirty.set()
                for task in (self.observing, self.task):
                    if task:
                        task.cancel()
                return
            self.flush()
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
                if self.expired:
                    self.finish(item, "failed", self.failure(exc))
                elif self.signals[item.id].is_set():
                    self.finish(item, "stopped")
                else:
                    self.finish(item, "failed", self.failure(exc))
        finally:
            watcher.cancel()
            await self.republish()

    async def perform(self) -> None:
        raise NotImplementedError


class Judge:
    def __init__(self, job: Job, item: m.Observation):
        self.job, self.item = job, item
        self.model = job.models["judge"]

    async def commission(self, assignment: AgentAssignment) -> Object:

        j, o = self.job, self.item
        model = j.models["judge"]
        async with j.slot(o.id, "agents_per_model", model):
            j.guard(o)
            agent = Facility(j.root, o, model, j.limits, j.signals[o.id])
            try:
                return await agent.commission(assignment)
            finally:
                self.model = agent.model
                j.active(o.id, True)
