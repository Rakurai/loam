"""Translate retained records into adapter evidence without altering past answers."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .adapter import Adapter, Context, Evidence
from .catalog import identify
from .models import Answer, Method, Observation, Question, Rubric, Run, Subject
from .paths import project_file
from .reader import Reader
from .storage import now, uid


def subjects(run: Run, rubric: Rubric) -> list[Subject]:
    scopes = {q.scope for q in rubric.questions}
    items = []
    if "run" in scopes and run.ended_at:
        items.append(Subject(kind="run", id=run.id))
    if "sample" in scopes:
        items.extend(Subject(kind="sample", id=s.id) for s in run.samples if s.outcome)
    if "output" in scopes:
        items.extend(Subject(kind="output", id=f.id) for f in run.outputs)
    return items


def evidence(r: Reader, s: Subject, source: Run | None = None) -> Evidence:
    if s.kind == "run":
        # The final write may be waiting for repair. Attached scoring already
        # owns the computed result, even while disk still shows a live run.
        run = source if source and source.id == s.id else r.run(s.id)
        count = sum(x.outcome == "completed" for x in run.samples)
        return Evidence(
            s,
            {
                "requested": run.requested,
                "completed": count,
                "realized": count,
                "files": len(run.outputs),
                "outcome": run.outcome,
            },
            [p for f in run.outputs if (p := project_file(r.root, f.path))],
        )
    if s.kind == "sample":
        return Evidence(
            s,
            r.sample(s.id).facts,
            [
                p
                for f in r.sample_run(s.id).outputs
                if f.sample == s.id and (p := project_file(r.root, f.path))
            ],
        )
    f = r.output(s.id)
    path = project_file(r.root, f.path)
    return Evidence(s, {"media_type": f.media_type}, [path] if path else [])


def valid(q: Question, v: Any) -> bool:
    if (
        type(v)
        not in {"integer": (int,), "number": (int, float), "boolean": (bool,), "text": (str,)}[
            q.type
        ]
    ):
        return False
    if q.choices and v not in q.choices:
        return False
    return (q.min is None or v >= q.min) and (q.max is None or v <= q.max)


def resolve(root: Path, x: Any) -> Any:
    if isinstance(x, list):
        return [resolve(root, v) for v in x]
    if isinstance(x, dict):
        if x.get("location") in ("external", "project") and "path" in x:
            path = x["path"]
            if isinstance(path, str):
                if x["location"] == "project":
                    original = project_file(root, path)
                    if original is not None:
                        return str(original)
                elif Path(path).is_absolute():
                    return path
            raise LookupError("Reference file is missing or invalid")
        return {k: resolve(root, v) for k, v in x.items()}
    return x


async def score(
    root: Path,
    adapter: Adapter,
    ctx: Context,
    record: Observation,
    save: Callable[[], None],
    source: Run | None = None,
) -> None:
    qs = {q.id: q for q in record.rubric.questions}
    done = {(a.subject, a.question) for a in record.answers}
    pending = {(s, q.id) for s in record.subjects for q in qs.values() if q.scope == s.kind} - done

    class Report:
        async def answer(
            self, subject: Subject, question: str, result: dict[str, Any], method: Method
        ) -> None:
            if (subject, question) not in pending:
                return
            if not result.get("unavailable") and not valid(qs[question], result.get("value")):
                result = {"unavailable": "Answer outside declared bounds or type"}
            record.answers.append(
                Answer(
                    id=uid(), subject=subject, question=question, at=now(), method=method, **result
                )
            )
            pending.remove((subject, question))
            save()

    methods = adapter.describe().get("methods")
    report = Report()
    for q in record.rubric.questions:
        if methods is not None and identify(methods, q) is None:
            reason = f"Method unavailable: {q.measurement or q.type}"
        else:
            try:
                qs[q.id] = q.model_copy(update={"parameters": resolve(root, q.parameters)})
                continue
            except LookupError as exc:
                reason = str(exc)
        for subject in record.subjects:
            if (subject, q.id) in pending and not ctx.stop.is_set():
                await report.answer(subject, q.id, {"unavailable": reason}, Method())

    subjects = list(record.subjects)
    final = source if source and source.ended_at else None

    def collect() -> dict[tuple[str, ...], list[Evidence]]:
        reader = Reader(root, snapshot=True)
        groups: dict[tuple[str, ...], list[Evidence]] = {}
        for subject in subjects:
            names = tuple(k for k in qs if (subject, k) in pending)
            if names:
                groups.setdefault(names, []).append(evidence(reader, subject, final))
        return groups

    groups = await asyncio.to_thread(collect)
    for keys, items in groups.items():
        if ctx.stop.is_set():
            return
        ctx.read_paths = [p for e in items for p in e.files]
        await adapter.observe(ctx, [qs[k] for k in keys], items, report)
    if pending and not ctx.stop.is_set():
        raise ValueError("Observer left requested questions unanswered")
