"""Acceptance validation for Contract 3 (service) Change, Execute and Observe requests.

``validate`` checks one request and returns its cleaned, default-resolved JSON form, or
raises ``client.Refused`` with every independent field error. It reads project files only to
confirm presence, never checks preparation handles and never applies edits.
"""

from __future__ import annotations

import copy
import math
from pathlib import Path, PurePosixPath
from typing import Any

from .adapter import Adapter
from .client import Refused
from .models import Change, Rubric, Run, Subject

Errors = list[dict[str, str]]

KINDS = ("change", "execute", "observe")
LIMIT_KEYS = ("seconds", "correction_rounds", "agent_turns")
SCOPES = ("run", "sample", "output")
TYPES = ("boolean", "integer", "number", "text")
METHODS = ("measure", "judge")
OPERATIONS = ("count", "median", "range", "fraction")
OPS = ("eq", "ne", "lt", "le", "gt", "ge")
SOURCE_KINDS = ("instruction", "edits", "import", "candidate")

CHANGE_FIELDS = {
    "parent",
    "references",
    "source",
    "context",
    "inputs",
    "controls",
    "summary",
    "rubric",
    "execution",
    "limits",
}


def _err(errors: Errors, field: str, message: str) -> None:
    errors.append({"field": field, "message": message})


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


def _inputs(value: Any, field: str, root: Path, errors: Errors) -> dict[str, Any]:
    if not isinstance(value, dict):
        _err(errors, field, "must be an object mapping input names to path references")
        return {}
    out: dict[str, Any] = {}
    for name, ref in value.items():
        at = f"{field}.{name}"
        if not isinstance(name, str) or not name:
            _err(errors, field, "input names must be nonempty strings")
            continue
        if isinstance(ref, list):
            if not ref:
                _err(errors, at, "must not be an empty list")
            items = [_ref(r, f"{at}[{i}]", root, errors) for i, r in enumerate(ref)]
            out[name] = [r for r in items if r is not None]
        else:
            r = _ref(ref, at, root, errors)
            if r is not None:
                out[name] = r
    return out


def _ref(ref: Any, field: str, root: Path, errors: Errors) -> dict[str, str] | None:
    if not isinstance(ref, dict):
        _err(errors, field, "must be a path reference {location, path}")
        return None
    extra = sorted(set(ref) - {"location", "path"})
    if extra:
        _err(errors, field, f"unknown fields: {', '.join(map(str, extra))}")
    location, path = ref.get("location"), ref.get("path")
    if location not in ("project", "external"):
        _err(errors, f"{field}.location", "must be 'project' or 'external'")
        return None
    if not _is_str(path):
        _err(errors, f"{field}.path", "must be a nonempty string")
        return None
    assert isinstance(path, str)
    if location == "external":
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
    return {"location": location, "path": path}


def _rubric(value: Any, field: str, errors: Errors) -> dict[str, Any]:
    empty = Rubric().model_dump(mode="json")
    if not isinstance(value, dict):
        _err(errors, field, "must be an object {questions, summaries}")
        return empty
    extra = sorted(set(value) - {"questions", "summaries"})
    if extra:
        _err(errors, field, f"unknown fields: {', '.join(map(str, extra))}")
    questions = value.get("questions", [])
    summaries = value.get("summaries", [])
    if not isinstance(questions, list):
        _err(errors, f"{field}.questions", "must be a list")
        questions = []
    if not isinstance(summaries, list):
        _err(errors, f"{field}.summaries", "must be a list")
        summaries = []
    by_id: dict[str, dict[str, Any]] = {}
    for i, q in enumerate(questions):
        at = f"{field}.questions[{i}]"
        if not isinstance(q, dict):
            _err(errors, at, "must be an object")
            continue
        qid = q.get("id")
        if not _is_str(qid):
            _err(errors, f"{at}.id", "must be a nonempty string")
        elif qid in by_id:
            _err(errors, f"{at}.id", f"duplicate question id {qid!r}")
        else:
            by_id[str(qid)] = q
        _question(q, at, errors)
    seen: set[str] = set()
    for i, s in enumerate(summaries):
        at = f"{field}.summaries[{i}]"
        if not isinstance(s, dict):
            _err(errors, at, "must be an object")
            continue
        sid = s.get("id")
        if not _is_str(sid):
            _err(errors, f"{at}.id", "must be a nonempty string")
        elif sid in seen:
            _err(errors, f"{at}.id", f"duplicate summary id {sid!r}")
        else:
            seen.add(str(sid))
        _summary(s, at, by_id, errors)
    try:
        return Rubric.model_validate(value).model_dump(mode="json")
    except ValueError:
        return empty  # field errors above already explain the problem


def _question(q: dict[str, Any], at: str, errors: Errors) -> None:
    scope, type_, method = (
        q.get("scope", "sample"),
        q.get("type", "text"),
        q.get("method", "measure"),
    )
    if scope not in SCOPES:
        _err(errors, f"{at}.scope", f"must be one of {', '.join(SCOPES)}")
    if type_ not in TYPES:
        _err(errors, f"{at}.type", f"must be one of {', '.join(TYPES)}")
        type_ = None
    if method not in METHODS:
        _err(errors, f"{at}.method", f"must be one of {', '.join(METHODS)}")
    if not isinstance(q.get("text", ""), str):
        _err(errors, f"{at}.text", "must be a string")
    measurement = q.get("measurement")
    if measurement is not None and not _is_str(measurement):
        _err(errors, f"{at}.measurement", "must be a nonempty string or null")
    if method == "measure" and not _is_str(measurement):
        _err(errors, f"{at}.measurement", "a measure question must name its measurement")
    if q.get("unit") is not None and not isinstance(q["unit"], str):
        _err(errors, f"{at}.unit", "must be a string or null")
    if not isinstance(q.get("parameters", {}), dict):
        _err(errors, f"{at}.parameters", "must be an object")
    lo, hi = q.get("min"), q.get("max")
    for name, bound in (("min", lo), ("max", hi)):
        if bound is None:
            continue
        if not _is_num(bound):
            _err(errors, f"{at}.{name}", "must be a finite number or null")
        elif type_ in ("boolean", "text"):
            _err(errors, f"{at}.{name}", f"not applicable to a {type_} question")
        elif type_ == "integer" and not float(bound).is_integer():
            _err(errors, f"{at}.{name}", "must be a whole number for an integer question")
    if lo is not None and hi is not None and _is_num(lo) and _is_num(hi) and lo > hi:
        _err(errors, f"{at}.min", "min exceeds max")
    choices = q.get("choices", [])
    if not isinstance(choices, list):
        _err(errors, f"{at}.choices", "must be a list")
    elif type_ is not None:
        for j, c in enumerate(choices):
            if not _value_ok(c, type_):
                _err(errors, f"{at}.choices[{j}]", f"must be a {type_} value")
            elif type_ in ("integer", "number") and (
                (lo is not None and c < lo) or (hi is not None and c > hi)
            ):
                _err(errors, f"{at}.choices[{j}]", "lies outside min and max")
        if len({repr(c) for c in choices}) != len(choices):
            _err(errors, f"{at}.choices", "must not repeat a value")


def _summary(
    s: dict[str, Any], at: str, questions: dict[str, dict[str, Any]], errors: Errors
) -> None:
    op = s.get("operation")
    if op not in OPERATIONS:
        _err(errors, f"{at}.operation", f"must be one of {', '.join(OPERATIONS)}")
    ref = s.get("question")
    q = questions.get(ref) if isinstance(ref, str) else None
    if q is None:
        _err(errors, f"{at}.question", f"unknown question {ref!r}")
        return
    qtype = q.get("type", "text")
    numeric = qtype in ("integer", "number")
    pred = s.get("predicate")
    if op != "fraction":
        if pred is not None:
            _err(errors, f"{at}.predicate", "only a fraction summary has a predicate")
        if op in ("median", "range") and not numeric:
            _err(errors, f"{at}.operation", f"{op} requires an integer or number question")
        return
    if not isinstance(pred, dict):
        _err(errors, f"{at}.predicate", "a fraction summary requires a predicate")
        return
    pop, pval = pred.get("op"), pred.get("value")
    if pop not in OPS:
        _err(errors, f"{at}.predicate.op", f"must be one of {', '.join(OPS)}")
        return
    if not isinstance(pval, bool | int | float | str) or (
        isinstance(pval, float) and not math.isfinite(pval)
    ):
        _err(errors, f"{at}.predicate.value", "must be a boolean, finite number or string")
    elif qtype in ("integer", "number"):
        if not _is_num(pval):
            _err(errors, f"{at}.predicate.value", f"must be a number for a {qtype} question")
    elif not _value_ok(pval, qtype):
        _err(errors, f"{at}.predicate.value", f"must be a {qtype} value")
    if pop not in ("eq", "ne") and not numeric:
        _err(
            errors,
            f"{at}.predicate.op",
            f"ordering comparison requires a number question, not {qtype}",
        )


def _has_judge(rubric: dict[str, Any]) -> bool:
    return any(q.get("method") == "judge" for q in rubric.get("questions", []))


def _limits(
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
    for key in value:
        if key == "adapter":
            continue
        if key not in LIMIT_KEYS:
            _err(errors, f"limits.{key}", "unsupported limit")
        elif key not in applicable:
            _err(errors, f"limits.{key}", "does not apply to this request")
    if "adapter" in value and not isinstance(value["adapter"], dict):
        _err(errors, "limits.adapter", "must be an object")
    out: dict[str, Any] = {}
    for key in LIMIT_KEYS:
        if key not in applicable:
            continue
        v = value.get(key, defaults.get(key))
        if v is None:
            if key in value:
                _err(errors, f"limits.{key}", "must not be null")
            continue
        at = f"limits.{key}"
        if key == "seconds":
            ok = _is_num(v) and v > 0
            need = "a positive finite number of seconds"
        elif key == "correction_rounds":
            ok = _is_int(v) and v >= 0
            need = "a nonnegative integer"
        else:
            ok = _is_int(v) and v > 0
            need = "a positive integer"
        if not ok:
            _err(errors, at, f"must be {need}")
            continue
        ceiling = ceilings.get(key)
        if ceiling is not None and _is_num(ceiling) and v > ceiling:
            _err(errors, at, f"exceeds the ceiling of {ceiling}")
            continue
        out[key] = v
    if isinstance(value.get("adapter"), dict):
        out["adapter"] = copy.deepcopy(value["adapter"])
    return out


def _execution(
    value: Any,
    field: str,
    defaults: dict[str, Any],
    root: Path,
    errors: Errors,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        _err(errors, field, "must be an object {count, inputs, scoring}")
        return {}
    extra = sorted(set(value) - {"count", "inputs", "scoring"})
    if extra:
        _err(errors, field, f"unknown fields: {', '.join(map(str, extra))}")
    count = value.get("count")
    if count is None:
        count = defaults.get("count", defaults.get("samples", 1))
    if not _is_int(count) or count < 1:
        _err(errors, f"{field}.count", "must be a positive integer")
        count = 1
    inputs = _inputs(value.get("inputs", {}), f"{field}.inputs", root, errors)
    scoring = value.get("scoring", "original")
    if scoring is None:
        scoring = "original"
    if isinstance(scoring, dict):
        scoring = _rubric(scoring, f"{field}.scoring", errors)
    elif scoring not in ("original", "none"):
        _err(errors, f"{field}.scoring", "must be 'original', 'none' or a rubric")
        scoring = "original"
    return {"count": count, "inputs": inputs, "scoring": scoring}


def _usable_basis(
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
    extra = sorted(set(req) - CHANGE_FIELDS)
    if extra:
        _err(errors, "request", f"unknown fields: {', '.join(map(str, extra))}")

    parent_id = req.get("parent")
    parent = None
    if parent_id is not None:
        parent = _usable_basis(parent_id, "parent", known, root, errors)

    refs_in = req.get("references", [])
    refs: list[str] = []
    if not isinstance(refs_in, list):
        _err(errors, "references", "must be a list of change IDs")
    else:
        for i, r in enumerate(refs_in):
            if _usable_basis(r, f"references[{i}]", known, root, errors) is None:
                continue
            if r in refs:
                _err(errors, f"references[{i}]", f"duplicate reference {r!r}")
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

    context = req.get("context", "")
    if context is None:
        context = ""
    if not isinstance(context, str):
        _err(errors, "context", "must be a string")
        context = ""

    inputs_in = req.get("inputs")
    if inputs_in is None and parent is not None:
        inputs: dict[str, Any] = copy.deepcopy(parent.submission.model_dump(mode="json")["inputs"])
    else:
        inputs = _inputs({} if inputs_in is None else inputs_in, "inputs", root, errors)

    controls = req.get("controls", {})
    if controls is None:
        controls = {}
    if not isinstance(controls, dict):
        _err(errors, "controls", "must be an object")
        controls = {}

    summary = req.get("summary")
    if summary is not None and not isinstance(summary, str):
        _err(errors, "summary", "must be a string or null")
        summary = None

    rubric_in = req.get("rubric")
    if rubric_in is None:
        rubric = (
            parent.rubric.model_dump(mode="json") if parent is not None else Rubric().model_dump()
        )
    else:
        rubric = _rubric(rubric_in, "rubric", errors)

    execution = None
    if req.get("execution") is not None and kind != "import":
        execution = _execution(req["execution"], "execution", defaults, root, errors)

    judged = _has_judge(rubric) or (
        execution is not None
        and (
            _has_judge(execution["scoring"])
            if isinstance(execution["scoring"], dict)
            else execution["scoring"] == "original" and _has_judge(rubric)
        )
    )
    applicable = {"seconds"}
    if delegated:
        applicable |= {"correction_rounds", "agent_turns"}
    elif judged and execution is not None:
        applicable.add("agent_turns")
    resolved = _limits(req.get("limits"), applicable, limits, errors)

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
    if not isinstance(src, dict):
        _err(errors, "source", "must be an object with a kind")
        return {}
    kind = src.get("kind")
    if kind not in SOURCE_KINDS:
        _err(errors, "source.kind", f"must be one of {', '.join(SOURCE_KINDS)}")
        return {}
    wanted = {"instruction": "instruction", "edits": "edits"}.get(kind, "handle")
    extra = sorted(set(src) - {"kind", wanted})
    if extra:
        _err(errors, "source", f"unknown fields for {kind}: {', '.join(map(str, extra))}")
    value = src.get(wanted)
    if kind == "instruction":
        if not _is_str(value):
            _err(errors, "source.instruction", "must be a nonempty string")
    elif kind == "edits":
        if not isinstance(value, list) or not value:
            _err(errors, "source.edits", "must be a nonempty list of edits")
    elif not _is_str(value):
        _err(errors, "source.handle", "must be a nonempty handle string")
    return {"kind": kind, wanted: copy.deepcopy(value)}


def _execute(
    req: dict[str, Any],
    root: Path,
    defaults: dict[str, Any],
    limits: dict[str, Any],
    known: dict[str, Change],
    errors: Errors,
) -> dict[str, Any]:
    extra = sorted(set(req) - {"change", "execution", "limits"})
    if extra:
        _err(errors, "request", f"unknown fields: {', '.join(map(str, extra))}")
    cid = req.get("change")
    change = known.get(cid) if isinstance(cid, str) else None
    if not _is_str(cid):
        _err(errors, "change", "must be a change ID")
    elif change is None:
        _err(errors, "change", f"unknown change {cid!r}")
    elif change.outcome != "completed":
        _err(errors, "change", f"change {cid!r} has not completed")
    elif not change.artifact or not _present(root, change.artifact):
        _err(errors, "change", f"change {cid!r} retains no artifact")
    if req.get("execution") is None:
        _err(errors, "execution", "required")
        execution: dict[str, Any] = {}
    else:
        execution = _execution(req["execution"], "execution", defaults, root, errors)
    scoring = execution.get("scoring")
    judged = False
    if isinstance(scoring, dict):
        judged = _has_judge(scoring)
    elif scoring == "original" and change is not None:
        judged = _has_judge(change.rubric.model_dump(mode="json"))
    applicable = {"seconds"} | ({"agent_turns"} if judged else set())
    resolved = _limits(req.get("limits"), applicable, limits, errors)
    return {"change": cid, "execution": execution, "limits": resolved}


def _observe(
    req: dict[str, Any],
    limits: dict[str, Any],
    runs: list[Run],
    errors: Errors,
) -> dict[str, Any]:
    extra = sorted(set(req) - {"subjects", "rubric", "limits"})
    if extra:
        _err(errors, "request", f"unknown fields: {', '.join(map(str, extra))}")
    rubric = _rubric(req["rubric"], "rubric", errors) if req.get("rubric") is not None else None
    if rubric is None:
        _err(errors, "rubric", "required")
        rubric = Rubric().model_dump()

    by_run = {r.id: r for r in runs}
    samples = {s.id: r for r in runs for s in r.samples}
    outputs = {o.id: r for r in runs for o in r.outputs}

    subjects_in = req.get("subjects")
    subjects: list[dict[str, str]] = []
    scopes: list[str] = []
    if not isinstance(subjects_in, list) or not subjects_in:
        _err(errors, "subjects", "must be a nonempty list of subjects")
    else:
        seen: set[tuple[str, str]] = set()
        for i, s in enumerate(subjects_in):
            at = f"subjects[{i}]"
            if not isinstance(s, dict) or set(s) - {"kind", "id"}:
                _err(errors, at, "must be an object {kind, id}")
                continue
            kind, sid = s.get("kind"), s.get("id")
            if kind not in SCOPES or not _is_str(sid):
                _err(errors, at, "needs kind run, sample or output and a nonempty id")
                continue
            assert isinstance(sid, str)
            if (kind, sid) in seen:
                _err(errors, at, f"duplicate subject {kind} {sid!r}")
                continue
            seen.add((kind, sid))
            table = {"run": by_run, "sample": samples, "output": outputs}[kind]
            owner = table.get(sid)
            if owner is None:
                _err(errors, at, f"unknown {kind} {sid!r}")
                continue
            if kind == "run" and not _ended(by_run[sid]):
                _err(errors, at, f"run {sid!r} has not ended; run questions need an ended run")
                continue
            subjects.append(Subject(kind=kind, id=sid).model_dump(mode="json"))
            scopes.append(kind)

    questions = rubric.get("questions", [])
    if not questions:
        _err(errors, "rubric", "needs at least one question")
    elif scopes and not any(q.get("scope") in scopes for q in questions):
        _err(errors, "rubric", "no question applies to any subject; match question scope to kind")

    applicable = {"seconds"} | ({"agent_turns"} if _has_judge(rubric) else set())
    resolved = _limits(req.get("limits"), applicable, limits, errors)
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
