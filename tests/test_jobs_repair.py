import asyncio
import json
import shutil
from pathlib import Path

import pytest

from loam import job as job_module
from loam.adapter import Prepared
from loam.client import Refused
from loam.engine import Engine
from loam.reader import Reader
from loam.review import ReviewStore
from loam.storage import write as real_write
from loam.work import Work

EX = Path(__file__).resolve().parents[1] / "docs/contracts/examples"


class Quiet:
    def describe(self) -> dict:
        return {"revision": "1"}

    def check_request(self, kind: str, request: dict, settings: dict) -> list:
        return []


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    shutil.copytree(EX / "comfy", tmp_path / "p")

    async def idle(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(Work, "perform", idle)
    reader = Reader(tmp_path / "p")
    reviews = ReviewStore()
    artifact = reader.root / ".loam" / "reviews" / "h" / "workflow.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{}")
    reviews.handles[reader.root, "h"] = (None, Prepared(artifact))
    return Engine({}), reader, reviews


async def accept(engine: Engine, reader: Reader, reviews: ReviewStore) -> str:
    request = {"source": {"kind": "import", "handle": "h"}}
    return (await engine.submit(reader, Quiet(), "change", request, reviews))["id"]  # type: ignore[arg-type]


def fail_change_writes(monkeypatch: pytest.MonkeyPatch, failing: list[bool]) -> None:
    def write(root, record):
        if failing and failing[0] and record.__class__.__name__ == "Change":
            raise OSError("disk full")
        real_write(root, record)

    monkeypatch.setattr(job_module, "write", write)


def test_failed_acceptance_keeps_handle_and_leaves_no_job(world, monkeypatch):
    engine, reader, reviews = world

    async def scenario():
        failing = [True]
        fail_change_writes(monkeypatch, failing)
        with pytest.raises(OSError):
            await accept(engine, reader, reviews)
        assert not engine.activity(reader.root)
        seeded = {x.name for x in (EX / "comfy/changes").iterdir()}
        assert {x.name for x in (reader.root / "changes").iterdir()} == seeded
        reviews.get(reader.root, "h", None)
        failing[0] = False
        change_id = await accept(engine, reader, reviews)
        assert engine.activity(reader.root)[0]["id"] == change_id
        with pytest.raises(Refused):
            reviews.get(reader.root, "h", None)
        source = reader.root / reader.change(change_id).submission.source["path"]
        assert json.loads(source.read_text()) == {}
        engine.jobs[reader.root, change_id].task.cancel()

    asyncio.run(scenario())


def test_terminal_write_failure_is_retried_in_memory(world, monkeypatch):
    engine, reader, reviews = world

    async def scenario():
        change_id = await accept(engine, reader, reviews)
        job = engine.jobs[reader.root, change_id]
        item = job.primary
        item.started_at = item.accepted_at
        failing = [True]
        fail_change_writes(monkeypatch, failing)
        job.finish(item, "completed")
        assert engine.activity(reader.root)[0]["id"] == change_id
        assert Reader(reader.root).change(change_id).outcome is None
        failing[0] = False
        job.flush()
        assert not engine.activity(reader.root)
        assert Reader(reader.root).change(change_id).outcome == "completed"
        job.task.cancel()

    asyncio.run(scenario())


def test_configure_merges_partial_values_and_validates_counts():
    engine = Engine({})
    turns = engine.limits()["defaults"]["agent_turns"]
    engine.configure({"limits": {"defaults": {"seconds": 60}}, "models": {"judge": "j"}})
    engine.configure({"limits": {"defaults": {"correction_rounds": 0}}, "models": {"builder": "b"}})
    limits = engine.limits()["defaults"]
    assert limits["seconds"] == 60 and limits["correction_rounds"] == 0
    assert limits["agent_turns"] == turns
    assert engine.models()["judge"] == "j" and engine.models()["builder"] == "b"
    for bad in (
        {"seconds": 0},
        {"seconds": float("nan")},
        {"correction_rounds": 1.5},
        {"correction_rounds": True},
        {"agent_turns": 0},
    ):
        with pytest.raises(Refused):
            engine.configure({"limits": {"defaults": bad}})
    assert engine.limits()["defaults"] == limits


@pytest.mark.asyncio
async def test_attached_answer_survives_failed_terminal_publication(tmp_path, monkeypatch):
    from loam.adapter import ExecutionResult
    from loam.models import Method, Run

    shutil.copytree(EX / "comfy", tmp_path / "p")
    reader = Reader(tmp_path / "p")
    engine = Engine({})
    rejected = []

    def fail_once(root, record):
        if isinstance(record, Run) and record.ended_at and not rejected:
            rejected.append(record.id)
            raise OSError("disk full")
        real_write(root, record)

    class Completion(Quiet):
        async def execute(self, ctx, assignment, report):
            await report.finished(assignment.first_number, "completed", {}, [])
            return ExecutionResult()

        async def observe(self, ctx, questions, subjects, report):
            [run] = subjects
            value = run.facts["outcome"] == "completed"
            await report.answer(run.subject, questions[0].id, {"value": value}, Method())

    monkeypatch.setattr(job_module, "write", fail_once)
    question = {"id": "done", "scope": "run", "measurement": "done", "type": "boolean"}
    request = {"change": "E", "execution": {"count": 1, "scoring": {"questions": [question]}}}
    result = await engine.submit(reader, Completion(), "execute", request, ReviewStore())
    rid = result["id"]
    await asyncio.wait_for(engine.jobs[reader.root, rid].task, 4)

    reopened = Reader(reader.root)
    assert rejected == [rid]
    assert not engine.activity(reader.root)
    assert reopened.run(rid).outcome == "completed"
    [obs] = [o for o in reopened.observations() if o.source_run == rid]
    assert obs.outcome == "completed"
    assert [(a.subject.id, a.question, a.value) for a in obs.answers] == [(rid, "done", True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("request_kind", ["stop", "execute"])
async def test_active_stop_does_not_wait_for_history(world, monkeypatch, request_kind):
    from threading import Event

    engine, reader, reviews = world
    cid = await accept(engine, reader, reviews)
    loop = asyncio.get_running_loop()
    scanning = asyncio.Event()
    release = Event()
    changes = Reader.changes

    def blocked(self):
        loop.call_soon_threadsafe(scanning.set)
        if not release.wait(4):
            raise TimeoutError("History scan blocked Stop")
        return changes(self)

    monkeypatch.setattr(Reader, "changes", blocked)
    request = {"change": "E", "execution": {"count": 1}}
    pending = asyncio.create_task(
        engine.stop(reader.root, "r2")
        if request_kind == "stop"
        else engine.submit(reader, Quiet(), "execute", request, reviews)
    )
    try:
        await asyncio.wait_for(scanning.wait(), 2)
        assert (await engine.stop(reader.root, cid))["signaled"] == [cid]
        assert reader.change(cid).outcome == "stopped"
    finally:
        release.set()
    result = await pending
    if request_kind == "stop":
        assert result == {"signaled": []}
    else:
        await engine.stop(reader.root, result["id"])
