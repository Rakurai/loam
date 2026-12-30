import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from loam.models import Answer, PersistedProject, Project, Subject
from loam.reader import Reader, ReaderError

EX = Path(__file__).resolve().parents[1] / "docs/contracts/examples"


@pytest.fixture
def program(tmp_path: Path) -> Path:
    shutil.copytree(EX / "program", tmp_path / "p")
    return tmp_path / "p"


def ids(items):
    return [i.id for i in items]


def edit(path: Path, **changes) -> None:
    data = json.loads(path.read_text())
    data.update(changes)
    path.write_text(json.dumps(data))


def test_default_reader_sees_new_files_but_snapshot_waits_for_refresh(program: Path):
    live, frozen = Reader(program), Reader(program, snapshot=True)
    assert len(frozen.observations()) == len(live.observations())
    before = len(live.observations())
    obs = json.loads((program / "observations/o1.json").read_text())
    (program / "observations/o9.json").write_text(json.dumps(dict(obs, id="o9")))
    assert len(live.observations()) == before + 1
    assert len(frozen.observations()) == before
    frozen.refresh()
    assert len(frozen.observations()) == before + 1


def test_snapshot_reads_each_record_once(program: Path):
    reader = Reader(program, snapshot=True)
    reader.observations()
    reader.changes()
    (program / "observations/o1.json").write_text("{")
    assert reader.observation("o1").id == "o1"
    assert reader.problems == []
    reader.refresh()
    assert [p.path for p in reader.problems] == []
    reader.observations()
    assert [p.path for p in reader.problems] == ["observations/o1.json"]


def test_problems_list_each_unreadable_path_once(program: Path):
    (program / "observations/bad.json").write_text("{")
    (program / "changes/P/runs/r1/run.json").write_text("{")
    reader = Reader(program)
    reader.observations()
    reader.observations()
    reader.changes()
    reader.runs("P")
    assert sorted(p.path or "" for p in reader.problems) == [
        "changes/P/runs/r1/run.json",
        "observations/bad.json",
    ]


def test_latest_limited_to_named_observations_in_subject_order(program: Path):
    reader = Reader(program)
    q = reader.observation("o1").rubric.questions[0]
    subs = [Subject(kind="sample", id=i) for i in ("s2", "s1")]
    everything = reader.latest(q, subs)
    only = reader.latest(q, subs, observations=["o1"])
    assert [a.subject.id for a in only] == [a.subject.id for a in everything]
    assert reader.latest(q, subs, observations=[]) == []
    with pytest.raises(ReaderError) as e:
        reader.latest(q, subs, observations=["o1", "nope"])
    assert e.value.kind == "unknown_id"


def test_summarize_rejects_unknown_subject_but_counts_unanswered_known_one(program: Path):
    reader = Reader(program)
    rubric = reader.observation("o1").rubric
    ghost = Subject(kind="sample", id="ghost")
    with pytest.raises(ReaderError) as e:
        reader.summarize(rubric, "median", [ghost], [])
    assert e.value.kind == "unknown_id"
    known = Subject(kind="sample", id="s3")
    result = reader.summarize(rubric, "median", [known], [])
    assert (result.total, result.available, result.missing) == (1, 0, 1)


def test_persisted_project_requires_facts_but_creation_defaults_stay():
    assert Project(name="", adapter="a").settings == {}
    with pytest.raises(ValidationError):
        Project.model_validate({"adapter": "a"})
    with pytest.raises(ValidationError):
        PersistedProject(name=" ", adapter="a")
    assert PersistedProject(name="n", adapter="a").name == "n"


def test_reader_rejects_blank_project_fact(program: Path):
    edit(program / "project.json", adapter="")
    with pytest.raises(ReaderError) as e:
        Reader(program)
    assert e.value.kind == "invalid_record"


@pytest.mark.parametrize(
    "fields",
    [
        {"accepted_at": "2026-01-01T00:00:00"},
        {"accepted_at": "yesterday"},
        {"ended_at": "2026-01-01T00:00:00+00:00", "outcome": None},
        {"outcome": "completed", "ended_at": None},
        {
            "started_at": "2026-01-02T00:00:00+00:00",
            "ended_at": "2026-01-01T00:00:00+00:00",
            "outcome": "failed",
        },
        {"started_at": None, "ended_at": "2026-01-01T00:00:00Z", "outcome": "completed"},
    ],
)
def test_record_with_bad_time_or_lifecycle_is_unreadable(program: Path, fields: dict):
    path = program / "observations/o1.json"
    edit(path, **fields)
    reader = Reader(program)
    assert "o1" not in ids(reader.observations())
    assert [p.path for p in reader.problems] == ["observations/o1.json"]


def test_valid_lifecycles_and_offsets_read(program: Path):
    edit(
        program / "observations/o1.json",
        started_at=None,
        ended_at="2026-01-01T00:00:00Z",
        outcome="stopped",
        accepted_at="2026-01-01T02:00:00+02:00",
    )
    assert "o1" in ids(Reader(program).observations())


def test_answer_has_exactly_one_of_value_or_reason():
    base = {"id": "a", "subject": Subject(kind="run", id="r"), "question": "q"}
    at = "2026-01-01T00:00:00+00:00"
    assert Answer(**base, at=at, value=False).value is False
    assert Answer(**base, at=at, unavailable="no file").unavailable == "no file"
    for extra in ({}, {"value": 1, "unavailable": "x"}, {"value": False, "unavailable": "x"}):
        with pytest.raises(ValidationError):
            Answer(**base, at=at, **extra)
    with pytest.raises(ValidationError):
        Answer(**base, at=at, unavailable="")
