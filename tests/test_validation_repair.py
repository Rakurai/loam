"""Acceptance validation keeps precise field paths and accepts valid requests unchanged."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from loam.client import Refused
from loam.validation import (
    LIMIT_KEYS,
    validate,
    validate_inputs,
    validate_limits,
    validate_rubric,
)


class _Adapter:
    def check_request(self, kind: str, request: dict[str, Any], settings: dict[str, Any]) -> list:
        return []


def _fields(errors: list[dict[str, str]]) -> set[str]:
    return {e["field"] for e in errors}


def _refused(kind: str, request: dict[str, Any], root: Path) -> set[str]:
    with pytest.raises(Refused) as caught:
        validate(kind, request, root, _Adapter(), {}, {}, {}, {}, [])  # type: ignore[arg-type]
    return _fields(caught.value.errors)


def test_input_errors_name_the_list_index_and_field(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x")
    errors: list[dict[str, str]] = []
    out = validate_inputs(
        {
            "ok": {"location": "project", "path": "a.txt"},
            "many": [
                {"location": "project", "path": "a.txt"},
                {"location": "elsewhere", "path": "a.txt"},
                {"location": "project", "path": "missing.txt"},
                {"location": "external", "path": "relative"},
            ],
            "extra": {"location": "project", "path": "a.txt", "mode": "r"},
        },
        "inputs",
        tmp_path,
        errors,
    )
    assert _fields(errors) == {
        "inputs.many.1.location",
        "inputs.many.2.path",
        "inputs.many.3.path",
        "inputs.extra.mode",
    }
    assert out["ok"] == {"location": "project", "path": "a.txt"}
    assert out["many"] == [{"location": "project", "path": "a.txt"}]


def test_rubric_reports_each_question_and_summary_independently() -> None:
    errors: list[dict[str, str]] = []
    validate_rubric(
        {
            "questions": [
                {"id": "q1", "type": "integer", "measurement": "m", "min": 1.5},
                {"id": "q2", "type": "complex"},
                {"id": "q3", "type": "text", "measurement": "m", "choices": ["a", 3]},
            ],
            "summaries": [
                {"id": "s1", "question": "q3", "operation": "median"},
                {"id": "s2", "question": "q2", "operation": "count"},
                {"id": "s3", "question": "q1", "operation": "fraction", "predicate": {"op": "eq"}},
            ],
        },
        "rubric",
        errors,
    )
    assert _fields(errors) == {
        "rubric.questions.0.min",
        "rubric.questions.1.type",
        "rubric.questions.2.choices.1",
        "rubric.summaries.0.operation",
        "rubric.summaries.2.predicate.value",
    }


def test_valid_rubric_round_trips() -> None:
    rubric = {
        "questions": [{"id": "n", "type": "number", "measurement": "m", "min": 0, "max": 2}],
        "summaries": [{"id": "s", "question": "n", "operation": "median"}],
    }
    errors: list[dict[str, str]] = []
    cleaned = validate_rubric(rubric, "rubric", errors)
    assert errors == []
    assert cleaned["questions"][0]["id"] == "n"
    assert cleaned["summaries"][0]["operation"] == "median"


def test_zero_correction_rounds_is_kept_and_ceilings_apply() -> None:
    config = {"defaults": {"seconds": 30}, "ceilings": {"seconds": 60}}
    errors: list[dict[str, str]] = []
    applicable = set(LIMIT_KEYS)
    out = validate_limits({"correction_rounds": 0}, applicable, config, errors)
    assert errors == []
    assert out == {"seconds": 30, "correction_rounds": 0}

    out = validate_limits(
        {"seconds": 90, "agent_turns": 0, "bogus": 1}, {"seconds"}, config, errors
    )
    assert _fields(errors) == {"limits.seconds", "limits.agent_turns", "limits.bogus"}
    assert out == {}


def test_change_request_paths_cover_source_and_references(tmp_path: Path) -> None:
    fields = _refused(
        "change",
        {
            "source": {"kind": "edits", "edits": []},
            "references": ["nope"],
            "context": 3,
            "controls": [],
            "bogus": 1,
        },
        tmp_path,
    )
    assert fields == {"source.edits", "references.0", "context", "controls", "bogus"}


def test_observe_reports_bad_subject_by_index(tmp_path: Path) -> None:
    rubric = {"questions": [{"id": "q", "measurement": "m"}]}
    fields = _refused(
        "observe",
        {"subjects": [{"kind": "run", "id": "r1"}, {"kind": "file", "id": "x"}], "rubric": rubric},
        tmp_path,
    )
    assert fields == {"subjects.0", "subjects.1.kind"}


def test_execute_requires_change_and_execution(tmp_path: Path) -> None:
    assert _refused("execute", {}, tmp_path) == {"change", "execution"}
