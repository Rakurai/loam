"""Construct, render and score in independently visible stages."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from . import models as m
from .adapter import Assignment, Validation
from .agents import AgentInfrastructure, AgentLimit, Facility, InvalidControls
from .diagnostics import fault
from .engine import Item, Job, Judge
from .scoring import score, subjects
from .storage import atomic, basis, bindings, copy, diff, now, uid, write


class Work(Job):
    obs: m.Observation | None = None
    observing: asyncio.Task[None] | None = None
    run: m.Run
    rubric: m.Rubric

    def save(self, item: Item) -> None:
        write(self.root, item)

    async def perform(self) -> None:
        p = self.primary
        self.guard(p)
        if isinstance(p, m.Change):
            await self.construct(p)
        elif isinstance(p, m.Run):
            c = self.reader.change(p.change)
            await self.execute(c, p, False)
        else:
            self.obs = p
            await self.observe(p)
            return
        if self.observing:
            await self.observing

    async def observe(self, o: m.Observation) -> None:
        try:
            while True:
                self.guard(o)
                o.started_at = o.started_at or now()
                o.phase = "Observing"
                self.save(o)
                self.active(o.id, True)
                ctx = self.context(o, [], [])
                ctx.agents = Judge(self, o)
                count = len(o.subjects)
                await score(self.root, self.adapter, ctx, o, lambda: self.save(o))
                self.active(o.id, False)
                self.guard(o)
                if count != len(o.subjects):
                    continue
                if not o.source_run or self.run.ended_at:
                    break
                self.dirty.clear()
                await self.dirty.wait()
            self.finish(o, "completed")
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - keep failures scoped to the adapter or operation
            if self.signals[o.id].is_set() and not self.expired:
                self.finish(o, "stopped")
            else:
                if self.expired or isinstance(exc, AgentLimit):
                    issue = m.Diagnostic(
                        category="limit", message="Observation allowance exhausted"
                    )
                elif isinstance(exc, AgentInfrastructure):
                    issue = m.Diagnostic(category="infrastructure", message=str(exc))
                else:
                    issue = fault("Observation", o.id, exc)
                self.finish(o, "failed", issue)
        finally:
            self.active(o.id, False)

    def scoring(self) -> None:
        if self.stop_all or self.expired or not self.rubric.questions:
            return
        pairs = subjects(self.run, self.rubric)
        if not pairs:
            return
        if not self.obs:
            self.dirty = asyncio.Event()
            self.obs = m.Observation(
                id=uid(),
                adapter=self.run.adapter,
                accepted_at=now(),
                phase="Queued",
                source_run=self.run.id,
                rubric=self.rubric,
                subjects=pairs,
            )
            self.publish(self.obs)
            self.observing = asyncio.create_task(self.observe(self.obs))
        elif self.obs.unfinished:
            self.obs.subjects = pairs
            self.save(self.obs)
            self.dirty.set()

    async def construct(self, c: m.Change) -> None:
        sub = c.submission
        folder = self.root / "changes" / c.id
        parent = self.reader.change(c.parent) if c.parent else None
        b = basis(self.root, parent)
        c.started_at = now()
        c.phase = "Constructing"
        self.save(c)
        self.active(c.id, True)
        if sub.kind in ("candidate", "import"):
            source = self.root / sub.source["path"]
        else:
            source = b.artifact if b else None
        candidate = (
            folder
            / "artifact"
            / (
                source.name
                if source
                else self.adapter.describe().get("artifact_name", "workflow.json")
            )
        )
        candidate.parent.mkdir(parents=True, exist_ok=True)
        if source:
            copy(source, candidate)
        controls = sub.controls.copy()
        controls_file = folder / "controls.json"

        def retain() -> None:
            if candidate.exists():
                atomic(controls_file, controls)
                c.artifact = str(candidate.relative_to(self.root))
                c.controls = str(controls_file.relative_to(self.root))
                c.diff = diff(b.artifact if b else None, candidate)

        ctx = self.context(c, [b.artifact] if b else [], [candidate])
        ctx.inputs = bindings(self.root, sub.inputs)
        if sub.kind == "edits":
            issues = await self.adapter.apply_edits(ctx, candidate, sub.source["edits"])
            if issues:
                c.diagnostics.extend(issues)
                self.finish(c, "failed")
                return

        async def check() -> Validation:
            if not candidate.exists():
                return Validation(
                    diagnostics=[
                        m.Diagnostic(category="candidate", message="No executable produced")
                    ]
                )
            return await self.adapter.validate(ctx, candidate, b, controls)

        objections: list[m.Diagnostic] = []
        facility = None
        for attempt in range(self.limits.get("correction_rounds", 0) + 1):
            self.guard(c)
            repair = sub.kind == "instruction" and attempt < self.limits.get("correction_rounds", 0)
            invalid: m.Diagnostic | None = None
            if sub.kind == "instruction":
                model = self.models["builder"]
                facility = facility or Facility(
                    self.root, c, model, self.limits, self.signals[c.id]
                )
                before = folder / "attempts" / str(attempt) / candidate.name
                if attempt and candidate.exists():
                    copy(candidate, before)
                started = now()
                c.phase = "Correcting" if attempt else "Building"
                self.save(c)
                try:
                    async with self.slot(c.id, "agents_per_model", model):
                        self.guard(c)
                        c.summary = await facility.build(
                            c,
                            candidate,
                            controls,
                            self.adapter.equipment(ctx.settings),
                            check,
                            objections,
                        )
                except InvalidControls as exc:
                    invalid = m.Diagnostic(category="candidate", message=str(exc))
                finally:
                    self.active(c.id, True)
                    retain()
                    if attempt:
                        c.corrections.append(
                            m.Correction(
                                number=attempt,
                                cause=objections[0],
                                diff=diff(before, candidate),
                                started_at=started,
                                ended_at=now(),
                            )
                        )
            retain()
            self.guard(c)
            c.phase = "Validating"
            self.save(c)
            result = Validation(diagnostics=[invalid]) if invalid else await check()
            self.guard(c)
            objections = [x for x in result.diagnostics if x.category == "candidate"]
            if objections:
                if repair:
                    continue
                c.diagnostics.extend(result.diagnostics)
                self.finish(c, "failed")
                return
            if result.deferred:
                if result.diagnostics:
                    result.diagnostics[0].details["deferred"] = result.deferred
                else:
                    result.diagnostics.append(
                        m.Diagnostic(
                            category="other",
                            message="Checks deferred",
                            details={"deferred": result.deferred},
                        )
                    )
            spec = sub.execution
            if not spec:
                c.diagnostics.extend(result.diagnostics)
                self.finish(c, "completed")
                return
            run = m.Run(
                id=uid(),
                adapter=c.adapter,
                accepted_at=now(),
                origin="construction",
                change=c.id,
                requested=spec.count,
                inputs=spec.inputs,
                settings={"scoring": spec.model_dump()["scoring"]},
            )
            c.phase = "Executing"
            self.save(c)
            self.active(c.id, False)
            objections = await self.execute(c, run, repair, result.diagnostics)
            if not objections:
                return
            self.active(c.id, True)

    async def execute(
        self, c: m.Change, run: m.Run, repair: bool, blockers: list[m.Diagnostic] | None = None
    ) -> list[m.Diagnostic]:
        key = self.primary.id
        lock = self.engine.slots.setdefault(("change", self.root, c.id), asyncio.Semaphore(1))
        async with lock, self.slot(key, "executions_per_project", str(self.root)):
            self.guard(self.primary)
            self.run = run
            scoring = run.settings["scoring"]
            self.rubric = (
                c.rubric
                if scoring == "original"
                else m.Rubric()
                if scoring == "none"
                else m.Rubric.model_validate(scoring)
            )
            self.provisional = run.origin == "construction"
            self.change = c
            run.started_at = now()
            run.phase = "Rendering"
            record = c if self.provisional else run
            if not self.provisional:
                self.save(run)
            b = basis(self.root, c)
            assert b
            n = 1 + max((s.number for r in self.reader.runs(c.id) for s in r.samples), default=0)
            path = self.root / "changes" / c.id / "runs" / run.id
            spec = Assignment(
                b.artifact,
                b.controls,
                bindings(self.root, c.submission.inputs | run.inputs),
                run.requested,
                n,
                path / "submitted",
                path / "outputs",
                output_scope=uuid5(NAMESPACE_URL, f"{self.root.as_uri()}/{c.id}").hex,
            )
            for p in [spec.submitted_dir, spec.outputs_dir]:
                p.mkdir(parents=True, exist_ok=True)
            ctx = self.context(record, [b.artifact], [path])
            self.ctx = ctx
            ctx.inputs = spec.inputs
            if blockers and any(
                d.category in ("dependency", "infrastructure", "limit") for d in blockers
            ):
                run.diagnostics.extend(blockers)
            else:
                if blockers:
                    c.diagnostics.extend(blockers)
                try:
                    res = await self.adapter.execute(ctx, spec, self)
                    run.limitation = res.limitation
                    if res.diagnostic:
                        run.diagnostics.append(res.diagnostic)
                except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - keep failures scoped to the adapter or operation
                    if self.expired:
                        run.diagnostics.append(
                            m.Diagnostic(category="limit", message="Work allowance exhausted")
                        )
                    elif not ctx.stop.is_set():
                        run.diagnostics.append(fault("Execution", run.id, exc))
            for sample in run.samples:
                if sample.outcome is None:
                    sample.outcome = "failed"
                    run.diagnostics.append(
                        m.Diagnostic(
                            category="limit"
                            if self.expired
                            else "stop"
                            if ctx.stop.is_set()
                            else "other",
                            subject=sample.id,
                            message="Draw interrupted before completion",
                        )
                    )
            done = any(s.outcome == "completed" for s in run.samples)
            defects = [
                x
                for x in run.diagnostics
                if isinstance(x, m.Diagnostic) and x.category == "candidate"
            ]
            stopped = ctx.stop.is_set() and not self.expired
            if self.provisional:
                if repair and defects and not stopped and not self.expired:
                    target = (
                        path.parents[1] / "attempts" / str(len(c.corrections) + 1) / "execution"
                    )
                    target.parent.mkdir(exist_ok=True, parents=True)
                    path.rename(target)
                    return defects
                c.diagnostics.append(m.DiagnosticRef(run=run.id))
                self.publish(run)
                self.finish(c, "stopped" if stopped else "failed" if defects else "completed")
            if not done and not stopped and not run.diagnostics:
                run.diagnostics.append(
                    m.Diagnostic(category="other", message=run.limitation or "No usable draw")
                )
            self.finish(run, "stopped" if stopped else "completed" if done else "failed")
            self.scoring()
            return []

    def sample(self, draw: int) -> m.Sample:
        for s in self.run.samples:
            if s.number == draw:
                return s
        submissions = self.run.settings.get("unrealized_submissions", {})
        s = m.Sample(id=uid(), number=draw, submitted=submissions.pop(str(draw), {}))
        if not submissions:
            self.run.settings.pop("unrealized_submissions", None)
        self.run.samples.append(s)
        return s

    def progress(self) -> None:
        if not self.provisional:
            self.save(self.run)
            self.scoring()

    async def submitted(self, draw: int, evidence: dict[str, Any]) -> None:
        # A submission can resolve to a cached repeat. Allocate an identity only
        # on an output or finished report. Preserve the submission either way.
        self.run.settings.setdefault("unrealized_submissions", {})[str(draw)] = evidence
        self.progress()

    async def output(self, draw: int, path: Path, media_type: str) -> None:
        self.run.outputs.append(
            m.Output(
                id=uid(),
                sample=self.sample(draw).id,
                path=str(path.relative_to(self.root)),
                media_type=media_type,
            )
        )
        self.progress()

    async def finished(
        self, draw: int, outcome: str, facts: dict[str, Any], diagnostics: list[m.Diagnostic]
    ) -> None:
        s = self.sample(draw)
        s.outcome = "completed" if outcome == "completed" else "failed"
        s.facts = facts
        for d in diagnostics:
            d.subject = s.id
            self.run.diagnostics.append(d)
        if self.provisional and outcome == "completed":
            self.provisional = False
            self.publish(self.run)
            self.signals[self.run.id] = self.ctx.stop
            self.finish(self.change, "completed")
        self.progress()
