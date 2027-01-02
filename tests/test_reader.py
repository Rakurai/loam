import shutil
from pathlib import Path

import pytest

from loam.models import Change, Question, Subject
from loam.reader import Reader, ReaderError

EX = Path(__file__).resolve().parents[1] / "docs/contracts/examples"


@pytest.fixture
def comfy(tmp_path: Path) -> Reader:
    shutil.copytree(EX / "comfy", tmp_path / "p")
    return Reader(tmp_path / "p")


@pytest.fixture
def program(tmp_path: Path) -> Reader:
    shutil.copytree(EX / "program", tmp_path / "p")
    return Reader(tmp_path / "p")


def ids(items):
    return [i.id for i in items]


def test_open(comfy: Reader):
    assert comfy.root.is_absolute()
    assert comfy.project.name == "Comfy"
    assert comfy.project.adapter == "comfy-opt"


def test_open_distinguishes_absent_and_invalid(tmp_path: Path):
    with pytest.raises(ReaderError) as e:
        Reader(tmp_path)
    assert e.value.kind == "missing_file"
    (tmp_path / "project.json").write_text("{nope")
    with pytest.raises(ReaderError) as e:
        Reader(tmp_path)
    assert e.value.kind == "invalid_record"


def test_lineage(comfy: Reader):
    assert ids(comfy.roots()) == ["C"]
    assert ids(comfy.children("C"))[:2] == ["E", "D"]
    assert ids(comfy.lineage("E")) == ["E", "C"]
    assert comfy.parent("C") is None
    assert isinstance(comfy.change("D"), Change)
    assert comfy.change("D").outcome == "failed"
    assert comfy.change("D").builder_batch is None
    assert comfy.submission("D").parent == "C"
    assert comfy.eligible_basis("C")
    with pytest.raises(ReaderError) as e:
        comfy.change("nope")
    assert e.value.kind == "unknown_id"


def test_runs_and_files(comfy: Reader):
    assert ids(comfy.runs("E")) == ["r2", "rE"]
    assert comfy.runs("E")[1].samples == []
    assert comfy.output("f2").sample == "s2"
    assert comfy.sample_run("s2").change == "E"
    f = comfy.files("r2")
    assert f.missing == [] and f.unrecorded == []


def test_submitted_file_uses_recorded_name_in_owning_run(comfy: Reader):
    run = comfy.run("r2")
    directory = comfy.root / "changes/E/runs/r2"
    with pytest.raises(ReaderError, match="no submitted file"):
        comfy.submitted_file("s2")
    run.samples[0].submitted = {"file": "actual.json"}
    (directory / "run.json").write_text(run.model_dump_json())
    assert not comfy.submitted_file("s2").present
    (directory / "submitted").mkdir(exist_ok=True)
    path = directory / "submitted/actual.json"
    path.write_text("{}")
    assert Path(comfy.submitted_file("s2").absolute) == path
    run.samples[0].submitted = {"file": "../run.json"}
    (directory / "run.json").write_text(run.model_dump_json())
    with pytest.raises(ReaderError, match="invalid submitted filename"):
        comfy.submitted_file("s2")


def test_file_presence(comfy: Reader):
    png = comfy.root / "changes/E/runs/r2/outputs/card_00001_.png"
    moved = png.with_name("other.png")
    png.rename(moved)
    f = comfy.files("r2")
    assert f.missing == ["f2"] and f.unrecorded == [moved.relative_to(comfy.root).as_posix()]
    assert comfy.output("f2").id == "f2"
    assert comfy.answer("a2").value == 16


def test_observations(comfy: Reader):
    assert ids(comfy.observations(change="E")) == ["o3", "o2"]
    assert ids(comfy.observations(subjects=[Subject(kind="output", id="f2")])) == ["o3", "o2"]
    assert comfy.observations(run="rE") == []
    assert comfy.observation("o3").outcome == "stopped"


def test_latest_and_summarize_comfy(comfy: Reader):
    o2 = comfy.observation("o2")
    q = o2.rubric.questions[0]
    f2 = Subject(kind="output", id="f2")
    assert ids(comfy.latest(q, [f2])) == ["a2"]
    r = comfy.summarize(o2.rubric, "median", [f2], ["a2"])
    assert (r.value, r.total, r.available, r.missing) == (16, 1, 1, 0)


def test_program_summaries(program: Reader):
    o1 = program.observation("o1")
    subs = [Subject(kind="sample", id=i) for i in ("s1", "s2", "s3")]
    ans = ["a1", "a2", "a3"]
    r = {s: program.summarize(o1.rubric, s, subs, ans) for s in ("count", "median", "range")}
    assert r["count"].value == 2
    assert r["median"].value == 2
    assert r["range"].value == 4
    assert r["median"].contributing_ids == ["a1", "a2"]
    assert (r["median"].total, r["median"].available, r["median"].missing) == (3, 2, 1)


def test_program_latest_and_rejections(program: Reader):
    o1 = program.observation("o1")
    q = o1.rubric.questions[0]
    subs = [Subject(kind="sample", id=i) for i in ("s1", "s2", "s3")]
    assert set(ids(program.latest(q, subs))) == {"a4", "a2"}
    with pytest.raises(ReaderError):
        program.summarize(o1.rubric, "median", subs[:1], ["a1", "a4"])
    with pytest.raises(ReaderError):
        program.summarize(o1.rubric, "median", subs, ["zz"])
    with pytest.raises(ReaderError):
        program.summarize(o1.rubric, "median", subs[:1], ["a2"])
    only = program.summarize(o1.rubric, "median", subs[2:], ["a3"])
    assert only.value is None and only.available == 0 and only.missing == 1
    assert program.summarize(o1.rubric, "count", subs[2:], ["a3"]).value == 0


def test_match_ignores_id():
    a = Question(id="x", text="t", parameters={"a": 1, "b": 2})
    b = Question(id="y", text="t", parameters={"b": 2, "a": 1})
    assert Reader.match(a, b)
    b.text = "Different wording"
    assert Reader.match(a, b)
    assert not Reader.match(
        a.model_copy(update={"method": "judge"}), b.model_copy(update={"method": "judge"})
    )
    assert not Reader.match(a, b.model_copy(update={"unit": "px"}))


def test_missing_source_reported(comfy: Reader):
    (comfy.root / "changes/C/artifact/workflow.json").unlink()
    assert comfy.construction("C").missing == ["changes/C/artifact/workflow.json"]
    assert not comfy.has_artifact("C")


def test_boolean_fraction_uses_available_outputs_and_reports_full_coverage(comfy: Reader):
    from loam.models import Answer, Observation, Rubric, Summary
    from loam.storage import write

    run = comfy.run("r2")
    run.outputs = [run.outputs[0].model_copy(update={"id": f"image{i}"}) for i in range(4)]
    write(comfy.root, run)
    subjects = [Subject(kind="output", id=o.id) for o in run.outputs]
    rubric = Rubric(
        questions=[
            Question(id="q", scope="output", method="judge", text="One kite?", type="boolean")
        ],
        summaries=[Summary(id="share", question="q", operation="fraction")],
    )
    answers = [
        Answer(
            id=f"k{i}",
            subject=subject,
            question="q",
            at=run.accepted_at,
            value=value,
            unavailable="No reference" if value is None else None,
        )
        for i, (subject, value) in enumerate(zip(subjects, [True, True, False, None], strict=True))
    ]
    write(
        comfy.root,
        Observation(
            id="kites",
            adapter=run.adapter,
            accepted_at=run.accepted_at,
            subjects=subjects,
            answers=answers,
            rubric=rubric,
        ),
    )
    result = comfy.summarize(rubric, "share", subjects, ids(answers))
    assert (result.value, result.available, result.total) == (2 / 3, 3, 4)
    assert result.contributing_ids == ["k0", "k1", "k2"]
