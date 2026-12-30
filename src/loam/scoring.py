"""Translate retained records into adapter evidence without altering past answers."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .adapter import Adapter, Context, Evidence
from .catalog import identify
from .models import Answer, Method, Observation, Question, Rubric, Run, Subject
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


def evidence(r: Reader, s: Subject) -> Evidence:
    if s.kind == "run":
        run = r.run(s.id)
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
            [r.root / f.path for f in run.outputs],
        )
    if s.kind == "sample":
        return Evidence(
            s,
            r.sample(s.id).facts,
            [r.root / f.path for f in r.sample_run(s.id).outputs if f.sample == s.id],
        )
    f = r.output(s.id)
    return Evidence(s, {"media_type": f.media_type}, [r.root / f.path])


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
            return str(root / x["path"])
        return {k: resolve(root, v) for k, v in x.items()}
    return x


async def score(
    root: Path, adapter: Adapter, ctx: Context, record: Observation, save: Callable[[], None]
) -> None:
    r = Reader(root, snapshot=True)
    qs = {
        q.id: q.model_copy(update={"parameters": resolve(root, q.parameters)})
        for q in record.rubric.questions
    }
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
    if methods is not None:
        report = Report()
        for q in qs.values():
            if identify(methods, q) is None:
                for subject in record.subjects:
                    if (subject, q.id) in pending and not ctx.stop.is_set():
                        await report.answer(
                            subject,
                            q.id,
                            {"unavailable": f"Method unavailable: {q.measurement or q.type}"},
                            Method(),
                        )

    groups: dict[tuple[str, ...], list[Evidence]] = {}
    for s in record.subjects:
        names = tuple(k for k in qs if (s, k) in pending)
        if names:
            groups.setdefault(names, []).append(evidence(r, s))
    for keys, items in groups.items():
        ctx.read_paths = [p for e in items for p in e.files]
        await adapter.observe(ctx, [qs[k] for k in keys], items, Report())
    if pending and not ctx.stop.is_set():
        raise ValueError("Observer left requested questions unanswered")
