import asyncio
import shutil
from pathlib import Path

import pytest

from loam import engine as engine_module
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
    reviews = ReviewStore(tmp_path / "reviews")
    artifact = tmp_path / "reviews" / "h" / "workflow.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{}")
    reviews.handles[reader.root, "h"] = (None, Prepared(artifact))
    return Engine({}), reader, reviews


def accept(engine: Engine, reader: Reader, reviews: ReviewStore) -> str:
    request = {"source": {"kind": "import", "handle": "h"}}
    return engine.submit(reader, Quiet(), "change", request, reviews)["id"]  # type: ignore[arg-type]


def fail_change_writes(monkeypatch: pytest.MonkeyPatch, failing: list[bool]) -> None:
    def write(root, record):
        if failing and failing[0] and record.__class__.__name__ == "Change":
            raise OSError("disk full")
        real_write(root, record)

    monkeypatch.setattr(engine_module, "write", write)


def test_failed_acceptance_keeps_handle_and_leaves_no_job(world, monkeypatch):
    engine, reader, reviews = world

    async def scenario():
        failing = [True]
        fail_change_writes(monkeypatch, failing)
        with pytest.raises(OSError):
            accept(engine, reader, reviews)
        assert not engine.jobs
        seeded = {x.name for x in (EX / "comfy/changes").iterdir()}
        assert {x.name for x in (reader.root / "changes").iterdir()} == seeded
        reviews.get(reader.root, "h", None)
        failing[0] = False
        change_id = accept(engine, reader, reviews)
        assert (reader.root, change_id) in engine.jobs
        with pytest.raises(Refused):
            reviews.get(reader.root, "h", None)
        assert (reader.root / "changes" / change_id / "companions/source/workflow.json").exists()
        engine.jobs[reader.root, change_id].task.cancel()

    asyncio.run(scenario())


def test_terminal_write_failure_is_retried_in_memory(world, monkeypatch):
    engine, reader, reviews = world

    async def scenario():
        change_id = accept(engine, reader, reviews)
        job = engine.jobs[reader.root, change_id]
        item = job.primary
        item.started_at = item.accepted_at
        failing = [True]
        fail_change_writes(monkeypatch, failing)
        job.finish(item, "completed")
        assert item.outcome == "completed" and (reader.root, change_id) in engine.jobs
        assert engine.activity(reader.root)[0]["id"] == change_id
        assert Reader(reader.root).change(change_id).outcome is None
        failing[0] = False
        job.flush()
        assert not engine.jobs
        assert Reader(reader.root).change(change_id).outcome == "completed"
        job.task.cancel()

    asyncio.run(scenario())


def test_expiry_cancels_attached_scoring_and_preserves_stop_scope(world):
    engine, reader, reviews = world

    async def scenario():
        job = engine.jobs[reader.root, accept(engine, reader, reviews)]
        job.dirty = asyncio.Event()
        job.observing = asyncio.create_task(job.dirty.wait())
        job.limits = {"seconds": 0}
        await job.watch()
        await asyncio.gather(job.observing, return_exceptions=True)
        assert job.expired and not job.stop_all
        assert job.dirty.is_set() and job.observing.cancelled()
        assert all(s.is_set() for s in job.signals.values())
        assert job.task and job.task.cancelling()

    asyncio.run(scenario())


def test_configure_merges_partial_values_and_validates_counts():
    engine = Engine({})
    engine.configure({"limits": {"defaults": {"seconds": 60}}, "models": {"judge": "j"}})
    engine.configure({"limits": {"defaults": {"correction_rounds": 0}}, "models": {"builder": "b"}})
    limits = engine.limits()["defaults"]
    assert limits["seconds"] == 60 and limits["correction_rounds"] == 0
    assert limits["agent_turns"] == 32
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
