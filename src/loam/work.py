"""Construct, render and score in independently visible stages."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from . import models as m
from .adapter import (
    Assignment,
    Context,
    ProgressStage,
    Validation,
    WorkflowInspector,
    workflow_summary,
)
from .builder import BuilderHistory
from .catalog import effective_question
from .diagnostics import fault, log
from .job import Item, Job, Judge
from .media import text_file
from .paths import project_file, project_path
from .scoring import score, subjects
from .storage import atomic, basis, bindings, copy, diff, now, read_json, uid, write


class Work(Job):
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
            await self.observe(p)
            return
        if self.observing:
            await self.observing

    async def observe(self, o: m.Observation, source: m.Run | None = None) -> None:
        try:
            while True:
                self.guard(o)
                o.started_at = o.started_at or now()
                o.phase = "Observing"
                self.feed.phase(o.id, "scoring", "Scoring")
                self.save(o)
                self.active(o.id, True)
                ctx = self.context(o, [], [])
                ctx.agents = Judge(self, o, ctx)
                count = len(o.subjects)
                await score(self.root, self.adapter, ctx, o, lambda: self.save(o), source)
                self.active(o.id, False)
                self.guard(o)
                if count != len(o.subjects):
                    continue
                if source is None or source.ended_at:
                    break
                self.feed.phase(o.id, "waiting", "Waiting for more subjects", wait="samples")
                self.dirty.clear()
                await self.dirty.wait()
            self.finish(o, "completed")
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - keep failures scoped to the adapter or operation
            if self.signals[o.id].is_set() and not self.expired:
                self.finish(o, "stopped")
            else:
                self.finish(o, "failed", self.failure(exc))
        finally:
            self.active(o.id, False)

    def begin_correction(
        self, c: m.Change, stage: m.CorrectionStage, objections: list[m.Diagnostic]
    ) -> None:
        """Keep the failed stage even if the next Builder call never starts."""
        c.corrections.append(
            m.Correction(
                number=len(c.corrections) + 1,
                stage=stage,
                cause=objections[0],
                additional_causes=objections[1:],
                started_at=now(),
            )
        )
        c.phase = "Correcting"
        self.save(c)

    async def construct(self, c: m.Change) -> None:
        sub = c.submission
        folder = self.root / "changes" / c.id
        parent = self.reader.change(c.parent) if c.parent else None
        b = basis(self.root, parent)
        c.started_at = now()
        self.feed.phase(c.id, "constructing", "Constructing")
        c.phase = "Constructing"
        if sub.kind == "instruction":
            c.builder_batch = "none"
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
            controls, issues = await self.adapter.apply_edits(
                ctx, candidate, sub.source["edits"], controls, basis=b
            )
            if issues:
                c.diagnostics.extend(issues)
                self.finish(c, "failed")
                return

            self.feed.event(
                c.id, "edits", f"Applied {len(sub.source['edits'])} edits", level="detail"
            )

        async def check() -> Validation:
            if not candidate.exists():
                return Validation(
                    diagnostics=[
                        m.Diagnostic(category="candidate", message="No executable produced")
                    ]
                )
            return await self.adapter.validate(ctx, candidate, b, controls)

        objections: list[m.Diagnostic] = []
        history = BuilderHistory(f"parent {c.parent}" if c.parent else "")
        facility = None
        submissions = 0
        for attempt in range(self.limits.get("correction_rounds", 0) + 1):
            self.guard(c)
            repair = sub.kind == "instruction" and attempt < self.limits.get("correction_rounds", 0)
            invalid: list[m.Diagnostic] = []
            if sub.kind == "instruction":
                model = self.models["builder"]
                facility = facility or self.facility(c, model)
                before = folder / "attempts" / str(attempt) / candidate.name
                if attempt and candidate.exists():
                    copy(candidate, before)
                if not attempt:
                    c.phase = "Building"
                    self.save(c)
                self.feed.phase(
                    c.id,
                    "correction" if attempt else "building",
                    f"{c.phase} · attempt {attempt + 1}",
                    attempt=attempt + 1,
                )
                inspection = None
                if not attempt and b:
                    inspection = await self.inspect(ctx, sub, candidate)
                    self.guard(c)
                try:
                    async with self.slot(c.id, model, resume=ctx):
                        self.guard(c)
                        result_edit, start = await facility.build(
                            c,
                            candidate,
                            controls,
                            self.adapter.equipment(ctx.settings),
                            self.adapter.must_keep(sub.controls, b),
                            objections,
                            history,
                            inspection,
                        )
                    c.builder_batch = "submitted"
                    c.summary = result_edit["summary"]
                    c.warnings = []
                    self.save(c)
                    self.guard(c)
                    submissions += 1
                    ops = result_edit.get("ops", [])
                    if candidate.exists():
                        controls, invalid = await self.adapter.apply_edits(
                            ctx,
                            candidate,
                            ops,
                            controls,
                            result_edit.get("controls", {}),
                            basis=b,
                        )
                    else:
                        invalid = [
                            m.Diagnostic(
                                category="candidate",
                                message="Call start_from before submitting a new workflow.",
                            )
                        ]
                    c.builder_batch = "rejected" if invalid else "applied"
                    history.record(attempt + 1, start, ops, bool(invalid))
                    if not invalid:
                        self.feed.event(
                            c.id,
                            "edits",
                            f"Applied {len(ops)} edits",
                            level="detail",
                        )
                    for issue in invalid:
                        issue.details["not_applied"] = True
                finally:
                    retain()
                    if attempt:
                        c.corrections[-1].diff = diff(before, candidate)
                        c.corrections[-1].ended_at = now()
            else:
                retain()
            self.guard(c)
            c.phase = "Validating"
            self.feed.phase(
                c.id, "validation", "Validating", source=self.adapter_source, level="detail"
            )
            self.save(c)
            result = Validation(diagnostics=invalid) if invalid else await check()
            self.guard(c)
            c.warnings = result.warnings
            if result.diagnostics or result.deferred or result.warnings:
                self.feed.event(
                    c.id,
                    "warning",
                    "Validation reported issues, warnings or deferred checks",
                    self.adapter_source,
                )
            else:
                self.feed.event(
                    c.id, "validated", "Validation passed", self.adapter_source, level="detail"
                )
            objections = [x for x in result.diagnostics if x.category == "candidate"]
            if objections:
                if repair and submissions < 3:
                    c.diagnostics.extend(
                        d
                        for d in result.diagnostics
                        if d.category != "candidate" and d not in c.diagnostics
                    )
                    self.begin_correction(c, "application" if invalid else "validation", objections)
                    continue
                c.diagnostics.extend(d for d in result.diagnostics if d not in c.diagnostics)
                self.finish(c, "failed")
                return
            submissions = 0
            objections = await self.after_validation(c, result, repair)
            if not objections:
                return
            self.active(c.id, True)

    async def inspect(self, ctx: Context, sub: m.Submission, candidate: Path) -> str | None:
        """Optional adapter evidence about the inherited workflow. Failure leaves it out."""
        if not isinstance(self.adapter, WorkflowInspector):
            return None
        if not await asyncio.to_thread(text_file, candidate):
            return None
        try:
            graph = await asyncio.to_thread(read_json, candidate)
        except (OSError, ValueError, TypeError):
            return None  # An adapter's artifact need not be a JSON object.
        effective = sub.inputs | (sub.execution.inputs if sub.execution else {})
        names: dict[str, str | list[str]] = {
            k: [Path(r.path).name for r in v] if isinstance(v, list) else Path(v.path).name
            for k, v in effective.items()
        }
        call = asyncio.create_task(
            workflow_summary(self.adapter, ctx.settings, graph, sub.controls, names)
        )
        stop = asyncio.create_task(ctx.stop.wait())
        try:
            await asyncio.wait({call, stop}, return_when=asyncio.FIRST_COMPLETED)
            return call.result() if call.done() else None
        finally:
            call.cancel()
            stop.cancel()
            await asyncio.gather(call, stop, return_exceptions=True)

    async def after_validation(
        self, c: m.Change, result: Validation, repair: bool
    ) -> list[m.Diagnostic]:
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
        spec = c.submission.execution
        if not spec:
            c.diagnostics.extend(d for d in result.diagnostics if d not in c.diagnostics)
            self.finish(c, "completed")
            return []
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
        return await self.execute(c, run, repair, result.diagnostics)

    async def execute(
        self, c: m.Change, run: m.Run, repair: bool, blockers: list[m.Diagnostic] | None = None
    ) -> list[m.Diagnostic]:
        key = self.primary.id
        lock = self.engine.slots.setdefault(("change", self.root, c.id), asyncio.Semaphore(1))
        if lock.locked():
            self.feed.phase(key, "waiting", "Waiting for prior execution", wait="execution")
        async with lock, self.slot(key, str(self.root)):
            self.guard(self.primary)
            scoring = run.settings["scoring"]
            rubric = (
                c.rubric
                if scoring == "original"
                else m.Rubric()
                if scoring == "none"
                else m.Rubric.model_validate(scoring)
            )
            if scoring == "original" and (methods := self.adapter.describe().get("methods")):
                rubric = m.Rubric(
                    questions=[effective_question(methods, q) for q in rubric.questions],
                    summaries=rubric.summaries,
                )
            run.started_at = now()
            run.phase = "Rendering"
            record = c if run.origin == "construction" else run
            if record is run:
                self.save(run)
            b = basis(self.root, c)
            assert b
            runs = await asyncio.to_thread(self.reader.runs, c.id)
            self.guard(self.primary)
            n = 1 + max((s.number for r in runs for s in r.samples), default=0)
            prior = {self.root / o.path for r in runs for o in r.outputs}
            prior.update(self.root / p for r in runs for p in r.late_files)
            for correction in c.corrections:
                prior.update(project_path(self.root, p) for p in correction.cause.superseded_paths)
            path = self.root / "changes" / c.id / "runs" / run.id
            spec = Assignment(
                b.artifact,
                b.controls,
                bindings(self.root, c.submission.inputs | run.inputs),
                run.requested,
                n,
                path / "submitted",
                path / "outputs",
                prior_outputs=frozenset(prior),
                output_scope=uuid5(NAMESPACE_URL, f"{self.root.as_uri()}/{c.id}").hex,
            )
            spec.submitted_dir.mkdir(parents=True, exist_ok=True)
            ctx = self.context(record, [b.artifact], [path])
            report = RunReport(self, c, run, ctx, rubric, prior)
            ctx.inputs = spec.inputs
            if blockers and any(
                d.category in ("dependency", "infrastructure", "limit") for d in blockers
            ):
                run.diagnostics.extend(blockers)
            else:
                if blockers:
                    c.diagnostics.extend(d for d in blockers if d not in c.diagnostics)
                settlement = asyncio.timeout(None)
                try:
                    async with settlement:
                        self.execution = settlement
                        try:
                            res = await self.adapter.execute(ctx, spec, report)
                        finally:
                            self.execution = None
                    run.limitation = res.limitation
                    if res.limitation:
                        self.feed.event(
                            report.record_id, "warning", "Execution reported a limitation"
                        )
                    if res.diagnostic:
                        run.diagnostics.append(res.diagnostic)
                except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - keep failures scoped to the adapter or operation
                    if not ctx.stop.is_set():
                        run.diagnostics.append(fault("Execution", run.id, exc))
                    elif settlement.expired():
                        run.limitation = "Cancellation unconfirmed. External work may still finish."
                if self.expired and not any(
                    isinstance(d, m.Diagnostic) and d.category == "limit" for d in run.diagnostics
                ):
                    run.diagnostics.append(
                        m.Diagnostic(category="limit", message="Work allowance exhausted")
                    )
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
            if report.provisional:
                if repair and defects and not stopped and not self.expired:
                    c.diagnostics.extend(
                        d
                        for d in run.diagnostics
                        if isinstance(d, m.Diagnostic)
                        and d.category != "candidate"
                        and d not in c.diagnostics
                    )
                    target = (
                        path.parents[1] / "attempts" / str(len(c.corrections) + 1) / "execution"
                    )
                    target.parent.mkdir(exist_ok=True, parents=True)
                    excluded_paths = [o.path for o in run.outputs] + run.late_files
                    if excluded_paths:
                        defects[0].superseded_paths = excluded_paths
                    self.begin_correction(c, "execution", defects)
                    path.rename(target)
                    return defects
                c.diagnostics.append(m.DiagnosticRef(run=run.id))
                self.publish(run)
                self.finish(c, "stopped" if stopped else "failed" if defects else "completed")
            if not done and not stopped and not run.diagnostics:
                run.diagnostics.append(
                    m.Diagnostic(category="other", message=run.limitation or "No usable draw")
                )
            with self.feed.handoff():
                self.finish(run, "stopped" if stopped else "completed" if done else "failed")
                report.scoring()
            return []


class RunReport:
    """One execution, including the provisional phase before its first success."""

    def __init__(
        self,
        work: Work,
        change: m.Change,
        run: m.Run,
        ctx: Context,
        rubric: m.Rubric,
        prior: set[Path],
    ):
        self.seen = prior
        self.work = work
        self.change = change
        self.run = run
        self.ctx = ctx
        self.rubric = rubric
        self.provisional = run.origin == "construction"
        self.obs: m.Observation | None = None
        account = ctx.queued

        def queue(waiting: bool) -> None:
            account(waiting)
            item = work.feed.items.get(self.record_id)
            if not waiting and item and item.wait == "target":
                work.feed.phase(item.id, "queue_exit", "Awaiting target status", draw=item.draw)

        ctx.queued = queue

    def scoring(self) -> None:
        if self.work.stop_all or self.work.expired or not self.rubric.questions:
            return
        pairs = subjects(self.run, self.rubric)
        if not pairs:
            return
        if not self.obs:
            self.obs = m.Observation(
                id=uid(),
                adapter=self.run.adapter,
                accepted_at=now(),
                phase="Queued",
                source_run=self.run.id,
                rubric=self.rubric,
                subjects=pairs,
            )
            self.work.publish(self.obs)
            self.work.observing = asyncio.create_task(self.work.observe(self.obs, self.run))
        elif self.obs.unfinished:
            self.obs.subjects = pairs
            self.work.save(self.obs)
            self.work.dirty.set()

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

    async def progress(
        self,
        draw: int,
        stage: ProgressStage,
        label: str | None = None,
        value: int | None = None,
        maximum: int | None = None,
    ) -> None:
        try:
            self.work.feed.progress(
                self.record_id, draw, stage, label, value, maximum, self.work.adapter_source
            )
        except Exception as exc:  # noqa: BLE001 - optional telemetry cannot fail a draw
            log.warning("Progress unavailable for %s: %s", self.record_id, type(exc).__name__)

    @property
    def record_id(self) -> str:
        return self.change.id if self.provisional else self.run.id

    def save_progress(self) -> None:
        if not self.provisional:
            self.work.save(self.run)
            self.scoring()

    async def submitted(self, draw: int, evidence: dict[str, Any]) -> None:
        # A submission can resolve to a cached repeat. Allocate an identity only
        # on an output or finished report. Preserve the submission either way.
        self.run.settings.setdefault("unrealized_submissions", {})[str(draw)] = evidence
        self.save_progress()

    def claim(self, path: Path) -> str:
        relative = path.relative_to(self.work.root).as_posix()
        if path in self.seen or project_file(self.work.root, relative) != path:
            raise ValueError("Expected a fresh regular output file inside this project")
        self.seen.add(path)
        return relative

    async def late(self, draw: int, path: Path) -> None:
        self.run.late_files.append(self.claim(path))
        self.save_progress()

    async def output(self, draw: int, path: Path, media_type: str) -> None:
        if self.ctx.stop.is_set():
            await self.late(draw, path)
            return
        relative = self.claim(path)
        self.run.outputs.append(
            m.Output(
                id=uid(),
                sample=self.sample(draw).id,
                path=relative,
                media_type=media_type,
            )
        )
        self.save_progress()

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
            self.work.publish(self.run)
            self.work.signals[self.run.id] = self.ctx.stop
            self.work.finish(self.change, "completed")
        self.save_progress()
        if outcome == "completed":
            self.work.feed.phase(self.run.id, "sample_retained", "Retained", draw=draw)
        else:
            self.work.feed.phase(self.record_id, "sample_failed", "Failed", draw=draw)
