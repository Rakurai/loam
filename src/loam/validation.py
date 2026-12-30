"""Acceptance validation for Contract 3 (service) Change, Execute and Observe requests.

``validate`` checks one request and returns its cleaned, default-resolved JSON form, or
raises ``client.Refused`` with every independent field error. It reads project files only to
confirm presence, never checks preparation handles and never applies edits.

Request shapes are strict Pydantic models; what remains handwritten is semantics that need
other records or settings (references, scopes, summaries, limits, project files).
"""

from __future__ import annotations

import copy
import math
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, ConfigDict, Field, TypeAdapter, ValidationError

from .adapter import Adapter
from .client import Refused
from .models import Change, PathRef, Predicate, Question, Rubric, Run, Subject, Summary
from .models import Model as _Record

Errors = list[dict[str, str]]

KINDS = ("change", "execute", "observe")
LIMIT_KEYS = ("seconds", "correction_rounds", "agent_turns")

_STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def _nonblank(v: str) -> str:
    if not v.strip():
        raise ValueError("must be a nonempty string")
    return v


NonBlank = Annotated[str, AfterValidator(_nonblank)]
Positive = Annotated[int | float, Field(gt=0)]


class _Strict(_Record):
    model_config = _STRICT


class _PathRef(PathRef):
    model_config = _STRICT
    path: NonBlank


class _Question(Question):
    model_config = _STRICT
    id: NonBlank
    measurement: NonBlank | None = None


class _Predicate(Predicate):
    model_config = _STRICT


class _Summary(Summary):
    model_config = _STRICT
    id: NonBlank
    predicate: _Predicate | None = None


class _RubricShape(_Strict):
    questions: list[Any] = Field(default_factory=list)
    summaries: list[Any] = Field(default_factory=list)


class _ExecutionShape(_Strict):
    count: Annotated[int, Field(ge=1)]
    inputs: Any = Field(default_factory=dict)
    scoring: Any = "original"


class _LimitsShape(_Strict):
    seconds: Positive | None = None
    correction_rounds: Annotated[int, Field(ge=0)] | None = None
    agent_turns: Annotated[int, Field(gt=0)] | None = None
    adapter: dict[str, Any] | None = None


class _Instruction(_Strict):
    kind: Literal["instruction"]
    instruction: NonBlank


class _Edits(_Strict):
    kind: Literal["edits"]
    edits: Annotated[list[Any], Field(min_length=1)]


class _Handle(_Strict):
    kind: Literal["import", "candidate"]
    handle: NonBlank


_SOURCES: dict[str, type[_Strict]] = {
    "instruction": _Instruction,
    "edits": _Edits,
    "import": _Handle,
    "candidate": _Handle,
}


class _ChangeRequest(_Strict):
    parent: Any = None
    references: list[Any] = Field(default_factory=list)
    source: Any = None
    context: str | None = None
    inputs: Any = None
    controls: dict[str, Any] | None = None
    summary: str | None = None
    rubric: Any = None
    execution: Any = None
    limits: Any = None


class _ExecuteRequest(_Strict):
    change: NonBlank
    execution: dict[str, Any]
    limits: Any = None


class _ObserveRequest(_Strict):
    subjects: Annotated[list[Any], Field(min_length=1)]
    rubric: dict[str, Any]
    limits: Any = None


class _SubjectRef(Subject):
    model_config = _STRICT
    id: NonBlank


_NAMED = TypeAdapter(dict[str, Any], config=ConfigDict(strict=True))


def _err(errors: Errors, field: str, message: str) -> None:
    errors.append({"field": field, "message": message})


def _report(exc: ValidationError, prefix: str, errors: Errors) -> set[str]:
    """Add one error per Pydantic failure at its dotted path; return the failing top fields."""
    failed: set[str] = set()
    for e in exc.errors():
        path = prefix
        for part in e["loc"]:
            path += f"{'.' if path else ''}{part}"
        message = str(e["ctx"]["error"]) if e["type"] == "value_error" else e["msg"]
        _err(errors, path or "request", message)
        if e["loc"]:
            failed.add(str(e["loc"][0]))
    return failed


def _shape(model: type[_Strict], value: Any, prefix: str, errors: Errors) -> set[str]:
    try:
        model.model_validate(value)
    except ValidationError as exc:
        return _report(exc, prefix, errors)
    return set()


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def _is_str(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _value_ok(v: object, type_: str) -> bool:
    if type_ == "boolean":
        return isinstance(v, bool)
    if type_ == "integer":
        return _is_int(v)
    if type_ == "number":
        return _is_num(v)
    return isinstance(v, str)


def _ended(c: Change | Run) -> bool:
    return c.ended_at is not None or c.outcome is not None


def _present(root: Path, rel: str) -> bool:
    """True when a project-relative path names an existing file or directory inside root."""
    try:
        base = root.resolve()
        target = (base / rel).resolve()
        target.relative_to(base)
        return target.exists()
    except (OSError, ValueError):
        return False


# --- shared pieces -----------------------------------------------------------


def validate_inputs(value: Any, field: str, root: Path, errors: Errors) -> dict[str, Any]:
    try:
        named = _NAMED.validate_python(value)
    except ValidationError as exc:
        _report(exc, field, errors)
        return {}
    out: dict[str, Any] = {}
    for name, ref in named.items():
        at = f"{field}.{name}"
        if not name:
            _err(errors, field, "input names must be nonempty strings")
        elif isinstance(ref, list):
            if not ref:
                _err(errors, at, "must not be an empty list")
            items = [_ref(r, f"{at}.{i}", root, errors) for i, r in enumerate(ref)]
            out[name] = [r for r in items if r is not None]
        elif (r := _ref(ref, at, root, errors)) is not None:
            out[name] = r
    return out


def _ref(ref: Any, field: str, root: Path, errors: Errors) -> dict[str, str] | None:
    try:
        checked = _PathRef.model_validate(ref)
    except ValidationError as exc:
        _report(exc, field, errors)
        return None
    path = checked.path
    if checked.location == "external":
        if not Path(path).is_absolute():
            _err(errors, f"{field}.path", "external paths must be absolute")
            return None
    else:
        pure = PurePosixPath(path)
        if pure.is_absolute() or ".." in pure.parts or "\\" in path:
            _err(errors, f"{field}.path", "project paths must be relative with forward slashes")
            return None
        if not _present(root, path):
            _err(errors, f"{field}.path", f"project file not found: {path}")
            return None
    return {"location": checked.location, "path": path}


def validate_rubric(value: Any, field: str, errors: Errors) -> dict[str, Any]:
    empty = Rubric().model_dump(mode="json")
    try:
        shape = _RubricShape.model_validate(value)
    except ValidationError as exc:
        _report(exc, field, errors)
        return empty
    questions: dict[str, _Question] = {}
    unusable: set[str] = set()  # ids of questions whose own shape failed
    for i, raw in enumerate(shape.questions):
        at = f"{field}.questions.{i}"
        try:
            q = _Question.model_validate(raw)
        except ValidationError as exc:
            _report(exc, at, errors)
            if isinstance(raw, dict) and _is_str(raw.get("id")):
                unusable.add(raw["id"])
            continue
        if q.id in questions:
            _err(errors, f"{at}.id", f"duplicate question id {q.id!r}")
            continue
        questions[q.id] = q
        _question(q, at, errors)
    summaries: list[_Summary] = []
    seen: set[str] = set()
    for i, raw in enumerate(shape.summaries):
        at = f"{field}.summaries.{i}"
        try:
            s = _Summary.model_validate(raw)
        except ValidationError as exc:
            _report(exc, at, errors)
            continue
        if s.id in seen:
            _err(errors, f"{at}.id", f"duplicate summary id {s.id!r}")
            continue
        seen.add(s.id)
        summaries.append(s)
        if s.question not in unusable:
            _summary(s, at, questions, errors)
    return Rubric(questions=list(questions.values()), summaries=summaries).model_dump(mode="json")


def _question(q: _Question, at: str, errors: Errors) -> None:
    if q.method == "measure" and q.measurement is None:
        _err(errors, f"{at}.measurement", "a measure question must name its measurement")
    for name, bound in (("min", q.min), ("max", q.max)):
        if bound is None:
            continue
        if q.type in ("boolean", "text"):
            _err(errors, f"{at}.{name}", f"not applicable to a {q.type} question")
        elif q.type == "integer" and not bound.is_integer():
            _err(errors, f"{at}.{name}", "must be a whole number for an integer question")
    if q.min is not None and q.max is not None and q.min > q.max:
        _err(errors, f"{at}.min", "min exceeds max")
    for j, c in enumerate(q.choices):
        if not _value_ok(c, q.type):
            _err(errors, f"{at}.choices.{j}", f"must be a {q.type} value")
        elif (
            isinstance(c, int | float)
            and q.type in ("integer", "number")
            and ((q.min is not None and c < q.min) or (q.max is not None and c > q.max))
        ):
            _err(errors, f"{at}.choices.{j}", "lies outside min and max")
    if len({repr(c) for c in q.choices}) != len(q.choices):
        _err(errors, f"{at}.choices", "must not repeat a value")


def _summary(s: _Summary, at: str, questions: dict[str, _Question], errors: Errors) -> None:
    q = questions.get(s.question)
    if q is None:
        _err(errors, f"{at}.question", f"unknown question {s.question!r}")
        return
    numeric = q.type in ("integer", "number")
    pred = s.predicate
    if s.operation != "fraction":
        if pred is not None:
            _err(errors, f"{at}.predicate", "only a fraction summary has a predicate")
        if s.operation in ("median", "range") and not numeric:
            _err(errors, f"{at}.operation", f"{s.operation} requires an integer or number question")
        return
    if pred is None:
        _err(errors, f"{at}.predicate", "a fraction summary requires a predicate")
        return
    if not _value_ok(pred.value, q.type):
        _err(errors, f"{at}.predicate.value", f"must be a {q.type} value")
    if pred.op not in ("eq", "ne") and not numeric:
        _err(
            errors,
            f"{at}.predicate.op",
            f"ordering comparison requires a number question, not {q.type}",
        )


def _has_judge(rubric: dict[str, Any]) -> bool:
    return any(q.get("method") == "judge" for q in rubric.get("questions", []))


def validate_limits(
    value: Any,
    applicable: set[str],
    config: dict[str, Any],
    errors: Errors,
) -> dict[str, Any]:
    """Resolve request limits: reject unsupported or inapplicable keys and out-of-range values."""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        _err(errors, "limits", "must be an object")
        return {}
    defaults = config.get("defaults") or {}
    ceilings = config.get("ceilings") or {}
    chosen: dict[str, Any] = {}
    for key in value:
        if value[key] is None:
            _err(errors, f"limits.{key}", "expected a value")
        elif key == "adapter":
            chosen[key] = value[key]
        elif key not in LIMIT_KEYS:
            _err(errors, f"limits.{key}", "unsupported limit")
        elif key not in applicable:
            _err(errors, f"limits.{key}", "does not apply to this request")
        else:
            chosen[key] = value[key]
    for key in LIMIT_KEYS:
        if key in applicable and key not in value and defaults.get(key) is not None:
            chosen[key] = defaults[key]
    failed: set[str] = set()
    try:
        _LimitsShape.model_validate(chosen)
    except ValidationError as exc:
        failed = _report(exc, "limits", errors)
    out: dict[str, Any] = {}
    for key in LIMIT_KEYS:
        if key not in chosen or key in failed:
            continue
        ceiling = ceilings.get(key)
        if _is_num(ceiling) and chosen[key] > ceiling:
            _err(errors, f"limits.{key}", f"exceeds the ceiling of {ceiling}")
        else:
            out[key] = chosen[key]
    if "adapter" in chosen and "adapter" not in failed:
        out["adapter"] = copy.deepcopy(chosen["adapter"])
    return out


def _execution(
    value: Any,
    field: str,
    defaults: dict[str, Any],
    root: Path,
    errors: Errors,
) -> dict[str, Any]:
    if isinstance(value, dict) and "count" not in value:
        value = {**value, "count": defaults.get("count", defaults.get("samples", 1))}
    try:
        shape = _ExecutionShape.model_validate(value)
    except ValidationError as exc:
        failed = _report(exc, field, errors)
        if not isinstance(value, dict):
            return {}
        count = 1
        inputs_in, scoring = value.get("inputs", {}), value.get("scoring", "original")
        if "scoring" in failed:
            scoring = "original"
    else:
        count, inputs_in, scoring = shape.count, shape.inputs, shape.scoring
    inputs = validate_inputs(inputs_in, f"{field}.inputs", root, errors)
    if scoring is None:
        scoring = "original"
    if isinstance(scoring, dict):
        scoring = validate_rubric(scoring, f"{field}.scoring", errors)
    elif scoring not in ("original", "none"):
        _err(errors, f"{field}.scoring", "must be 'original', 'none' or a rubric")
        scoring = "original"
    return {"count": count, "inputs": inputs, "scoring": scoring}


def usable_basis(
    id_: Any, field: str, known: dict[str, Change], root: Path, errors: Errors
) -> Change | None:
    if not _is_str(id_):
        _err(errors, field, "must be a change ID")
        return None
    c = known.get(id_)
    if c is None:
        _err(errors, field, f"unknown change {id_!r}")
        return None
    if not _ended(c):
        _err(errors, field, f"change {id_!r} has not ended")
        return None
    if not c.artifact or not _present(root, c.artifact):
        _err(errors, field, f"change {id_!r} retains no artifact")
        return None
    return c


# --- kinds -------------------------------------------------------------------


def _change(
    req: dict[str, Any],
    root: Path,
    defaults: dict[str, Any],
    limits: dict[str, Any],
    known: dict[str, Change],
    errors: Errors,
) -> dict[str, Any]:
    failed = _shape(_ChangeRequest, req, "", errors)

    parent_id = req.get("parent")
    parent = None
    if parent_id is not None:
        parent = usable_basis(parent_id, "parent", known, root, errors)

    refs_in = [] if "references" in failed else req.get("references", [])
    refs: list[str] = []
    for i, r in enumerate(refs_in):
        if usable_basis(r, f"references.{i}", known, root, errors) is None:
            continue
        if r in refs:
            _err(errors, f"references.{i}", f"duplicate reference {r!r}")
        else:
            refs.append(r)

    source = _source(req.get("source"), errors)
    kind = source.get("kind")
    delegated = kind == "instruction"
    if kind == "import":
        if parent_id is not None:
            _err(errors, "parent", "an import has no parent")
        if refs_in:
            _err(errors, "references", "an import has no references")
        if req.get("execution") is not None:
            _err(errors, "execution", "an import has no execution")

    context = "" if "context" in failed else req.get("context") or ""
    controls = {} if "controls" in failed else req.get("controls") or {}
    summary = None if "summary" in failed else req.get("summary")

    inputs_in = req.get("inputs")
    if inputs_in is None and parent is not None:
        inputs: dict[str, Any] = copy.deepcopy(parent.submission.model_dump(mode="json")["inputs"])
    else:
        inputs = validate_inputs({} if inputs_in is None else inputs_in, "inputs", root, errors)

    rubric_in = req.get("rubric")
    if rubric_in is None:
        rubric = (
            parent.rubric.model_dump(mode="json") if parent is not None else Rubric().model_dump()
        )
    else:
        rubric = validate_rubric(rubric_in, "rubric", errors)

    execution = None
    if req.get("execution") is not None and kind != "import":
        execution = _execution(req["execution"], "execution", defaults, root, errors)

    judged = _has_judge(rubric) or (
        execution is not None
        and (
            _has_judge(execution["scoring"])
            if isinstance(execution.get("scoring"), dict)
            else execution.get("scoring") == "original" and _has_judge(rubric)
        )
    )
    applicable = {"seconds"}
    if delegated:
        applicable |= {"correction_rounds", "agent_turns"}
    elif judged and execution is not None:
        applicable.add("agent_turns")
    resolved = validate_limits(req.get("limits"), applicable, limits, errors)

    return {
        "parent": parent_id,
        "references": refs,
        "source": source,
        "context": context,
        "inputs": inputs,
        "controls": copy.deepcopy(controls),
        "summary": summary,
        "rubric": rubric,
        "execution": execution,
        "limits": resolved,
    }


def _source(src: Any, errors: Errors) -> dict[str, Any]:
    kind = src.get("kind") if isinstance(src, dict) else None
    model = _SOURCES.get(kind) if isinstance(kind, str) else None
    if model is None:
        _err(errors, "source.kind", f"must be one of {', '.join(_SOURCES)}")
        return {}
    try:
        return model.model_validate(src).model_dump(mode="json")
    except ValidationError as exc:
        _report(exc, "source", errors)
        return {"kind": kind}


def _execute(
    req: dict[str, Any],
    root: Path,
    defaults: dict[str, Any],
    limits: dict[str, Any],
    known: dict[str, Change],
    errors: Errors,
) -> dict[str, Any]:
    failed = _shape(_ExecuteRequest, req, "", errors)
    cid = None if "change" in failed else req.get("change")
    change = known.get(cid) if isinstance(cid, str) else None
    if isinstance(cid, str):
        if change is None:
            _err(errors, "change", f"unknown change {cid!r}")
        elif change.outcome != "completed":
            _err(errors, "change", f"change {cid!r} has not completed")
        elif not change.artifact or not _present(root, change.artifact):
            _err(errors, "change", f"change {cid!r} retains no artifact")
    execution: dict[str, Any] = {}
    if "execution" not in failed:
        execution = _execution(req["execution"], "execution", defaults, root, errors)
    scoring = execution.get("scoring")
    judged = False
    if isinstance(scoring, dict):
        judged = _has_judge(scoring)
    elif scoring == "original" and change is not None:
        judged = _has_judge(change.rubric.model_dump(mode="json"))
    applicable = {"seconds"} | ({"agent_turns"} if judged else set())
    resolved = validate_limits(req.get("limits"), applicable, limits, errors)
    return {"change": cid, "execution": execution, "limits": resolved}


def _observe(
    req: dict[str, Any],
    limits: dict[str, Any],
    runs: list[Run],
    errors: Errors,
) -> dict[str, Any]:
    failed = _shape(_ObserveRequest, req, "", errors)
    if "rubric" in failed:
        rubric = Rubric().model_dump(mode="json")
    else:
        rubric = validate_rubric(req["rubric"], "rubric", errors)

    by_run = {r.id: r for r in runs}
    tables = {
        "run": by_run,
        "sample": {s.id: r for r in runs for s in r.samples},
        "output": {o.id: r for r in runs for o in r.outputs},
    }

    subjects: list[dict[str, str]] = []
    scopes: list[str] = []
    seen: set[tuple[str, str]] = set()
    for i, raw in enumerate([] if "subjects" in failed else req["subjects"]):
        at = f"subjects.{i}"
        try:
            s = _SubjectRef.model_validate(raw)
        except ValidationError as exc:
            _report(exc, at, errors)
            continue
        if (s.kind, s.id) in seen:
            _err(errors, at, f"duplicate subject {s.kind} {s.id!r}")
            continue
        seen.add((s.kind, s.id))
        if s.id not in tables[s.kind]:
            _err(errors, at, f"unknown {s.kind} {s.id!r}")
        elif s.kind == "run" and not _ended(by_run[s.id]):
            _err(errors, at, f"run {s.id!r} has not ended; run questions need an ended run")
        else:
            subjects.append(s.model_dump(mode="json"))
            scopes.append(s.kind)

    if "rubric" not in failed:
        questions = rubric.get("questions", [])
        if not questions:
            _err(errors, "rubric", "needs at least one question")
        elif scopes and not any(q.get("scope") in scopes for q in questions):
            _err(
                errors, "rubric", "no question applies to any subject; match question scope to kind"
            )

    applicable = {"seconds"} | ({"agent_turns"} if _has_judge(rubric) else set())
    resolved = validate_limits(req.get("limits"), applicable, limits, errors)
    return {"subjects": subjects, "rubric": rubric, "limits": resolved}


def validate(
    kind: str,
    request: dict[str, Any],
    root: Path,
    adapter: Adapter,
    settings: dict[str, Any],
    defaults: dict[str, Any],
    limits: dict[str, Any],
    known: dict[str, Change],
    runs: list[Run],
    review_controls: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the cleaned request for ``kind`` or raise ``Refused`` with all field errors.

    ``limits`` is ``{defaults: {...}, ceilings: {...}}``. The adapter's ``check_request`` is
    consulted only once the shared checks pass, so it always sees a well-formed cleaned request.
    """
    errors: Errors = []
    if kind not in KINDS:
        raise Refused([{"field": "request", "message": f"unknown request kind {kind!r}"}])
    if not isinstance(request, dict):
        raise Refused([{"field": "request", "message": "must be an object"}])

    if kind == "change":
        cleaned = _change(request, root, defaults, limits, known, errors)
    elif kind == "execute":
        cleaned = _execute(request, root, defaults, limits, known, errors)
    else:
        cleaned = _observe(request, limits, runs, errors)

    if not errors:
        check = copy.deepcopy(cleaned)
        if review_controls is not None:
            check["review_controls"] = review_controls
        for item in adapter.check_request(kind, check, settings):
            field = str(item.get("field") or "request")
            _err(errors, field, str(item.get("message", "")))
    if errors:
        raise Refused(errors)
    return cleaned
