"""Read-only reader for Loam project directories (Contract 1, section 6).

No service, adapter or model is needed. By default every call re-reads the
files, so a refresh needs no reopening. ``Reader(root, snapshot=True)`` instead
reads each record once until ``refresh()``. Unreadable records are skipped and
listed by path in ``Reader.problems``; direct lookups of an unreadable record raise.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from loam.models import (
    Answer,
    Change,
    Construction,
    Files,
    Observation,
    Output,
    PersistedProject,
    Predicate,
    Problem,
    Project,
    Question,
    Request,
    Resolved,
    Rubric,
    Run,
    Sample,
    Subject,
    Summarized,
    Summary,
    Value,
)

from .paths import project_file, project_path

M = TypeVar("M", bound=BaseModel)


class ReaderError(Exception):
    def __init__(self, kind: str, reason: str, id: str | None = None, path: str | None = None):
        super().__init__(f"{kind}: {reason}" + (f" [{id or path}]" if id or path else ""))
        self.kind = kind
        self.reason = reason
        self.id = id
        self.path = path


def _component(value: str) -> bool:
    return value not in ("", ".", "..") and not any(c in value for c in ("/", "\\", "\0"))


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _newest_first[R: (Change, Run, Observation)](records: Iterable[R]) -> list[R]:
    by_id = sorted(records, key=lambda r: r.id)
    return sorted(by_id, key=lambda r: _ts(r.accepted_at), reverse=True)


def _is_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _available(a: Answer) -> bool:
    return a.value is not None and a.unavailable is None


class _Runs:
    def __init__(self, runs: Iterable[Run]):
        self.by_change: dict[str, list[Run]] = {}
        self.by_subject: dict[Subject, Run] = {}
        for run in _newest_first(runs):
            self.by_change.setdefault(run.change, []).append(run)
            self.by_subject[Subject(kind="run", id=run.id)] = run
            for s in run.samples:
                self.by_subject[Subject(kind="sample", id=s.id)] = run
            for output in run.outputs:
                self.by_subject[Subject(kind="output", id=output.id)] = run

    def owner(self, subject: Subject) -> Run:
        if subject not in self.by_subject:
            raise ReaderError("unknown_id", f"no such {subject.kind}", id=subject.id)
        return self.by_subject[subject]


class _Observations:
    def __init__(self, observations: Iterable[Observation]):
        self.records = _newest_first(observations)
        self.answers: dict[str, tuple[Observation, Answer]] = {}
        self.by_subject: dict[Subject, list[Observation]] = {}
        self.by_source: dict[str, list[Observation]] = {}
        for obs in self.records:
            if obs.source_run:
                self.by_source.setdefault(obs.source_run, []).append(obs)
            for subject in obs.subjects:
                self.by_subject.setdefault(subject, []).append(obs)
            for answer in obs.answers:
                self.answers[answer.id] = (obs, answer)

    def pair(self, id: str) -> tuple[Observation, Answer]:
        if id not in self.answers:
            raise ReaderError("unknown_id", "no such answer", id=id)
        return self.answers[id]

    def touching(self, subjects: Iterable[Subject], runs: Iterable[Run] = ()) -> list[Observation]:
        matching = {o.id: o for sub in subjects for o in self.by_subject.get(sub, ())}
        matching.update((o.id, o) for r in runs for o in self.by_source.get(r.id, ()))
        return _newest_first(matching.values())


class Reader:
    def __init__(self, project: Path | str, snapshot: bool = False):
        """With `snapshot`, each record is read once and each projection indexed
        once until `refresh()`. Without it, every call reads the files again."""
        self.root: Path = Path(project).expanduser().resolve()
        self.snapshot = snapshot
        self._records: dict[Path, BaseModel | ReaderError] = {}
        self._changes: list[Change] | None = None
        self._runs: _Runs | None = None
        self._observations: _Observations | None = None
        self._issues: dict[str, list[Problem]] = {}
        self.project: Project = self._open()

    @property
    def problems(self) -> list[Problem]:
        """Unreadable records met by the latest scan of each record kind, one per path."""
        return [p for _, found in sorted(self._issues.items()) for p in found]

    # ---- open / refresh -------------------------------------------------

    def _open(self) -> Project:
        manifest = self.root / "project.json"
        if not self.root.is_dir():
            raise ReaderError("missing_file", "project directory not found", path=str(self.root))
        if not manifest.is_file():
            raise ReaderError("missing_file", "project.json absent", path="project.json")
        return self._load(manifest, PersistedProject)

    def refresh(self) -> Project:
        self._records.clear()
        self._changes = self._runs = self._observations = None
        self._issues.clear()
        self.project = self._open()
        return self.project

    def _load(self, path: Path, model: type[M]) -> M:
        if self.snapshot and path in self._records:
            cached = self._records[path]
            if isinstance(cached, ReaderError):
                raise cached
            assert isinstance(cached, model)
            return cached
        rel = self._rel(path)
        try:
            record = model.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, ValidationError) as exc:
            error = ReaderError("invalid_record", str(exc).splitlines()[0], path=rel)
            if self.snapshot:
                self._records[path] = error
            raise error from exc
        if self.snapshot:
            self._records[path] = record
        return record

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def _scan(self, pattern: str, model: type[M]) -> list[tuple[Path, M]]:
        found: list[tuple[Path, M]] = []
        issues: dict[str, Problem] = {}
        for path in sorted(self.root.glob(pattern)):
            try:
                found.append((path, self._load(path, model)))
            except ReaderError as exc:
                issues[self._rel(path)] = Problem(
                    kind="invalid_record", path=self._rel(path), reason=exc.reason
                )
        self._issues[pattern] = list(issues.values())
        return found

    # ---- changes --------------------------------------------------------

    def changes(self) -> list[Change]:
        if self._changes is None or not self.snapshot:
            self._changes = _newest_first(c for _, c in self._scan("changes/*/change.json", Change))
        return list(self._changes)

    def roots(self) -> list[Change]:
        return [c for c in self.changes() if c.parent is None]

    def change(self, id: str) -> Change:
        path = self.root / "changes" / self._safe(id) / "change.json"
        if not path.is_file():
            raise ReaderError("unknown_id", "no such change", id=id)
        return self._load(path, Change)

    def parent(self, id: str) -> Change | None:
        pid = self.change(id).parent
        return None if pid is None else self._linked(pid, id)

    def references(self, id: str) -> list[Change]:
        return [self._linked(r, id) for r in self.change(id).references]

    def children(self, id: str) -> list[Change]:
        self.change(id)
        return [c for c in self.changes() if c.parent == id]

    def descendants(self, id: str) -> list[Change]:
        self.change(id)
        everything = self.changes()
        seen: set[str] = {id}
        frontier = [id]
        out: list[Change] = []
        while frontier:
            nxt = [c for c in everything if c.parent in frontier and c.id not in seen]
            seen.update(c.id for c in nxt)
            out.extend(nxt)
            frontier = [c.id for c in nxt]
        return _newest_first(out)

    def lineage(self, id: str) -> list[Change]:
        """Inclusive path from `id` (tip) to its root, following parent links only."""
        chain = [self.change(id)]
        seen = {id}
        while chain[-1].parent is not None and chain[-1].parent not in seen:
            seen.add(chain[-1].parent)
            chain.append(self._linked(chain[-1].parent, chain[-1].id))
        return chain

    def _linked(self, target: str, source: str) -> Change:
        try:
            return self.change(target)
        except ReaderError as exc:
            if exc.kind == "unknown_id":
                raise ReaderError("broken_link", f"{source} links to missing {target}", id=target)
            raise

    def has_artifact(self, id: str) -> bool:
        art = self.change(id).artifact
        return art is not None and (self.root / art).exists()

    def eligible_basis(self, id: str) -> bool:
        """Ended (any outcome) with a retained artifact on disk."""
        c = self.change(id)
        return (c.ended_at is not None or c.outcome is not None) and self.has_artifact(id)

    def submission(self, id: str) -> Request:
        c = self.change(id)
        return Request(
            change=c.id,
            parent=c.parent,
            references=c.references,
            rubric=c.rubric,
            submission=c.submission,
        )

    def construction(self, id: str) -> Construction:
        c = self.change(id)
        paths = [p for p in (c.artifact, c.controls) if p] + [x.path for x in c.companions]
        images = {x.path for x in c.companions if x.role == "reference_image"}
        src = c.submission.source.get("path")
        if isinstance(src, str):
            paths.append(src)

        def present(path: str) -> bool:
            if path in images:
                return project_file(self.root, path) is not None
            try:
                return project_path(self.root, path).exists()
            except ValueError:
                return False

        return Construction(
            change=c.id,
            artifact=c.artifact,
            controls=c.controls,
            companions=c.companions,
            diff=c.diff,
            summary=c.summary,
            builder_batch=c.builder_batch,
            warnings=c.warnings,
            corrections=c.corrections,
            diagnostics=c.diagnostics,
            missing=[p for p in dict.fromkeys(paths) if not present(p)],
        )

    # ---- runs -----------------------------------------------------------

    def _run_index(self) -> _Runs:
        if self._runs is None or not self.snapshot:
            self._runs = _Runs(r for _, r in self._scan("changes/*/runs/*/run.json", Run))
        return self._runs

    def runs(self, change: str) -> list[Run]:
        self.change(change)
        return list(self._run_index().by_change.get(change, []))

    def run(self, id: str) -> Run:
        return self._run_index().owner(Subject(kind="run", id=id))

    def sample_run(self, id: str) -> Run:
        return self._run_index().owner(Subject(kind="sample", id=id))

    def output_run(self, id: str) -> Run:
        return self._run_index().owner(Subject(kind="output", id=id))

    def sample(self, id: str) -> Sample:
        return next(s for s in self.sample_run(id).samples if s.id == id)

    def output(self, id: str) -> Output:
        return next(o for o in self.output_run(id).outputs if o.id == id)

    def submitted_file(self, sample_id: str) -> Resolved:
        """Locate an explicitly recorded submission in its owning run."""
        run = self.sample_run(sample_id)
        sample = next(s for s in run.samples if s.id == sample_id)
        name = sample.submitted.get("file")
        if name is None:
            raise ReaderError("missing_file", "no submitted file recorded", id=sample_id)
        if not isinstance(name, str) or not _component(name):
            raise ReaderError("invalid_record", "invalid submitted filename", id=sample_id)
        return self.resolve(
            f"changes/{self._safe(run.change)}/runs/{self._safe(run.id)}/submitted/{name}"
        )

    def resolve(self, path: str) -> Resolved:
        try:
            full = project_path(self.root, path)
        except ValueError as exc:
            raise ReaderError("invalid_record", "path must be project-relative", path=path) from exc
        return Resolved(path=path, absolute=str(full), present=full.exists())

    def files(self, run: str) -> Files:
        r = self.run(run)
        recorded = {o.path for o in r.outputs}
        out_dir = (
            self.root / "changes" / self._safe(r.change) / "runs" / self._safe(r.id) / "outputs"
        )
        extra = set(r.late_files)
        if out_dir.is_dir() and out_dir.resolve() == out_dir:
            extra.update(self._rel(p) for p in out_dir.rglob("*") if p.is_file())
        return Files(
            run=r.id,
            recorded=r.outputs,
            missing=[o.id for o in r.outputs if project_file(self.root, o.path) is None],
            unrecorded=sorted(p for p in extra - recorded if project_file(self.root, p)),
        )

    # ---- observations ---------------------------------------------------

    def _observation_index(self) -> _Observations:
        if self._observations is None or not self.snapshot:
            self._observations = _Observations(
                o for _, o in self._scan("observations/*.json", Observation)
            )
        return self._observations

    def observation(self, id: str) -> Observation:
        path = self.root / "observations" / (self._safe(id) + ".json")
        if not path.is_file():
            raise ReaderError("unknown_id", "no such observation", id=id)
        return self._load(path, Observation)

    def answer_observation(self, answer_id: str) -> Observation:
        return self._observation_index().pair(answer_id)[0]

    def answer(self, id: str) -> Answer:
        return self._observation_index().pair(id)[1]

    def _contained(self, runs: list[Run]) -> set[Subject]:
        subs: set[Subject] = set()
        for r in runs:
            subs.add(Subject(kind="run", id=r.id))
            subs.update(Subject(kind="sample", id=s.id) for s in r.samples)
            subs.update(Subject(kind="output", id=o.id) for o in r.outputs)
        return subs

    def observations(
        self,
        change: str | None = None,
        run: str | None = None,
        subjects: Iterable[Subject] | None = None,
    ) -> list[Observation]:
        """Each request once, newest first. Filters combine with AND.

        By change or run: observations of contained subjects, plus requests
        whose `source_run` names a matching run (pending ones included).
        """
        index = self._observation_index()
        runs = self.runs(change) if change is not None else None
        if run is not None:
            selected = self.run(run)
            if runs is not None and selected not in runs:
                return []
            runs = [selected]
        if runs is None:
            return list(index.records) if subjects is None else index.touching(subjects)
        result = index.touching(self._contained(runs), runs)
        if subjects is not None:
            wanted = set(subjects)
            result = [o for o in result if wanted.intersection(o.subjects)]
        return result

    # ---- matching, latest, summarize -------------------------------------

    @staticmethod
    def match(a: Question, b: Question) -> bool:
        exclude = {"id", "text"} if a.method == "measure" else {"id"}
        return _canon(a.model_dump(exclude=exclude)) == _canon(b.model_dump(exclude=exclude))

    @staticmethod
    def match_summary(a: Summary, b: Summary) -> bool:
        """Compare reductions after matching the underlying questions."""
        return a.operation == b.operation and _canon(a.model_dump()["predicate"]) == _canon(
            b.model_dump()["predicate"]
        )

    def _scoped(
        self,
        question: Question,
        subjects: Iterable[Subject],
        observations: Iterable[str] | None = None,
    ) -> list[tuple[Answer, str]]:
        wanted = {s for s in subjects if s.kind == question.scope}
        out: list[tuple[Answer, str]] = []
        named = (
            self._observation_index().touching(wanted)
            if observations is None
            else [self.observation(i) for i in dict.fromkeys(observations)]
        )
        for o in named:
            local = {q.id: q for q in o.rubric.questions}
            for a in o.answers:
                q = local.get(a.question)
                if q is not None and a.subject in wanted and self.match(q, question):
                    out.append((a, o.id))
        return out

    @staticmethod
    def _pick(answers: list[Answer]) -> dict[Subject, Answer]:
        best: dict[Subject, Answer] = {}
        for a in answers:
            cur = best.get(a.subject)
            if cur is None or (_ts(a.at), a.id) > (_ts(cur.at), cur.id):
                best[a.subject] = a
        return best

    def latest(
        self,
        question: Question,
        subjects: Iterable[Subject],
        observations: Iterable[str] | None = None,
    ) -> list[Answer]:
        """One available answer per subject: greatest time, ties to the greatest answer ID.

        Only the named observation IDs are considered when given; an unknown ID raises.
        A later unavailable answer never hides an earlier value; see `newer_unavailable`.
        """
        subjects = list(subjects)
        scoped = self._scoped(question, subjects, observations)
        picked = self._pick([a for a, _ in scoped if _available(a)])
        return [picked[s] for s in dict.fromkeys(subjects) if s in picked]

    def newer_unavailable(
        self,
        question: Question,
        subjects: Iterable[Subject],
        observations: Iterable[str] | None = None,
    ) -> list[Answer]:
        """Unavailable answers newer than the selected available one (or with none selected)."""
        subjects = list(subjects)
        observations = None if observations is None else list(observations)
        chosen = {a.subject: a for a in self.latest(question, subjects, observations)}
        out: list[Answer] = []
        for a, _ in self._scoped(question, subjects, observations):
            if _available(a):
                continue
            cur = chosen.get(a.subject)
            if cur is None or (_ts(a.at), a.id) > (_ts(cur.at), cur.id):
                out.append(a)
        return sorted(out, key=lambda a: (_ts(a.at), a.id))

    def summarize(
        self,
        rubric: Rubric,
        summary: str | Summary,
        subjects: Iterable[Subject],
        answers: Iterable[str],
    ) -> Summarized:
        sid = summary if isinstance(summary, str) else summary.id
        sdef = next((s for s in rubric.summaries if s.id == sid), None)
        if sdef is None:
            raise ReaderError("unknown_id", "summary not in rubric", id=sid)
        qdef = next((q for q in rubric.questions if q.id == sdef.question), None)
        if qdef is None:
            raise ReaderError("broken_link", "summary question not in rubric", id=sdef.question)
        if sdef.operation == "fraction" and sdef.predicate is None and qdef.type == "boolean":
            sdef = sdef.model_copy(update={"predicate": Predicate(op="eq", value=True)})
        self._check_summary(sdef, qdef)

        intended = list(dict.fromkeys(subjects))
        for s in intended:
            if s.kind != qdef.scope:
                raise ReaderError(
                    "invalid_record", f"subject {s.kind} outside scope {qdef.scope}", id=s.id
                )
        known = self._run_index().by_subject
        for s in intended:
            if s not in known:
                raise ReaderError("unknown_id", f"no such {s.kind}", id=s.id)
        answer_ids = list(dict.fromkeys(answers))
        by_subject: dict[Subject, Answer] = {}
        index = self._observation_index()
        intended_set = set(intended)
        for aid in answer_ids:
            obs, a = index.pair(aid)
            local = next((q for q in obs.rubric.questions if q.id == a.question), None)
            if local is None or not self.match(local, qdef):
                raise ReaderError("invalid_record", "answer definition does not match", id=aid)
            if a.subject not in intended_set:
                raise ReaderError("invalid_record", "answer subject not intended", id=aid)
            if a.subject in by_subject:
                raise ReaderError("invalid_record", "multiple answers for one subject", id=aid)
            by_subject[a.subject] = a

        contributing = [a for a in by_subject.values() if _available(a)]
        values: list[Value] = [a.value for a in contributing if a.value is not None]
        total, avail = len(intended), len(contributing)
        return Summarized(
            summary=sdef,
            question=qdef,
            subjects=intended,
            answer_ids=answer_ids,
            contributing_ids=[a.id for a in contributing],
            total=total,
            available=avail,
            missing=total - avail,
            value=self._reduce(sdef, values),
        )

    @staticmethod
    def _check_summary(s: Summary, q: Question) -> None:
        if (s.operation == "fraction") != (s.predicate is not None):
            raise ReaderError("invalid_record", "only a fraction takes a predicate", id=s.id)
        if s.operation in ("median", "range") and q.type not in ("integer", "number"):
            raise ReaderError("invalid_record", f"{s.operation} requires numbers", id=s.id)
        if s.predicate is not None:
            v = s.predicate.value
            if s.predicate.op not in ("eq", "ne") and not _is_num(v):
                raise ReaderError("invalid_record", "ordering requires numbers", id=s.id)
            ok = {
                "boolean": isinstance(v, bool),
                "integer": _is_num(v),
                "number": _is_num(v),
                "text": isinstance(v, str),
            }[q.type]
            if not ok:
                raise ReaderError("invalid_record", "predicate type mismatches question", id=s.id)

    @staticmethod
    def _reduce(s: Summary, values: list[Value]) -> float | int | None:
        if s.operation == "count":
            return len(values)
        if not values:
            return None
        if s.operation == "fraction":
            assert s.predicate is not None
            p, ref = s.predicate.op, s.predicate.value
            tests = {
                "eq": lambda v: v == ref,
                "ne": lambda v: v != ref,
                "lt": lambda v: v < ref,
                "le": lambda v: v <= ref,
                "gt": lambda v: v > ref,
                "ge": lambda v: v >= ref,
            }
            return sum(1 for v in values if tests[p](v)) / len(values)
        nums: list[float] = sorted(float(v) for v in values if _is_num(v))
        ints = all(isinstance(v, int) for v in values)
        if s.operation == "range":
            r = nums[-1] - nums[0]
            return int(r) if ints else r
        mid = len(nums) // 2
        if len(nums) % 2:
            return int(nums[mid]) if ints else nums[mid]
        return (nums[mid - 1] + nums[mid]) / 2

    @staticmethod
    def _safe(id: str) -> str:
        if not _component(id):
            raise ReaderError("unknown_id", "not a safe path component", id=id)
        return id
