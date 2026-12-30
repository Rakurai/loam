"""Behavior through real Loam acceptance, scheduling, transcripts and disk records."""

import asyncio

import pytest
from claude_agent_sdk import ResultMessage
from fastapi.testclient import TestClient

from loam import agents, service
from loam.adapter import ExecutionResult, Validation
from loam.engine import Engine
from loam.models import Project
from loam.reader import Reader
from loam.review import ReviewStore
from loam.storage import write


class Adapter:
    def describe(self):
        return {"revision": "1"}

    def check_request(self, kind, request, settings):
        return []

    def equipment(self, settings):
        return []

    async def validate(self, ctx, candidate, basis, controls):
        return Validation()


class Builder:
    """An SDK substitute. The builder corrects its malformed controls on resume."""

    def __init__(self, options):
        self.resume = options.resume

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def query(self, prompt):
        if self.resume:
            assert "controls file" in prompt
            self.controls.write_text("{}")
            self.candidate.write_text("corrected")
        else:
            self.controls.write_text("{")
            self.candidate.write_text("draft")

    async def receive_response(self):
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="builder",
            usage={"input_tokens": 3, "output_tokens": 1},
            structured_output={"summary": "made a change"},
        )


@pytest.fixture
def project(tmp_path, monkeypatch):
    write(tmp_path, Project(name="Test", adapter="test"))
    monkeypatch.delenv("LOAM_FALLBACK_MODEL", raising=False)
    monkeypatch.setattr(agents, "ClaudeSDKClient", Builder)
    return Engine({}), Reader(tmp_path), ReviewStore(tmp_path / "reviews")


def start(project, adapter, **request):
    engine, reader, reviews = project
    request["source"] = {"kind": "instruction", "instruction": "build"}
    cid = engine.submit(reader, adapter, "change", request, reviews)["id"]
    job = engine.jobs[reader.root, cid]
    folder = reader.root / "changes" / cid / "artifact"
    Builder.candidate = folder / "workflow.json"
    Builder.controls = folder / "workflow.json.controls.json"
    return cid, job.task


@pytest.mark.asyncio
async def test_one_correction_preserves_usage_and_cached_submission(project):
    class Cached(Adapter):
        async def execute(self, ctx, assignment, report):
            await report.submitted(1, {"seed": 12})
            await report.finished(1, "completed", {}, [])
            await report.submitted(2, {"seed": 12})
            return ExecutionResult(limitation="cached")

    engine, reader, _ = project
    cid, task = start(project, Cached(), execution={"count": 2})
    await task
    [change] = reader.changes()
    assert change.id == cid and change.outcome == "completed"
    [correction] = change.corrections
    assert "controls file" in correction.cause.message
    assert "+corrected" in correction.diff[0].patch
    assert [row.input_tokens for row in change.usage] == [3, 3]
    [run] = reader.runs(cid)
    assert run.limitation == "cached"
    [sample] = run.samples
    assert sample.outcome == "completed" and sample.submitted == {"seed": 12}
    assert run.settings["unrealized_submissions"] == {"2": {"seed": 12}}
    assert not engine.activity(reader.root)


@pytest.mark.asyncio
async def test_expiry_during_attached_scoring_ends_both_records(project):
    scoring = asyncio.Event()

    class Busy(Adapter):
        async def execute(self, ctx, assignment, report):
            await report.finished(1, "completed", {}, [])
            await asyncio.Event().wait()

        async def observe(self, ctx, questions, subjects, report):
            scoring.set()
            await asyncio.Event().wait()

    engine, reader, _ = project
    cid, task = start(
        project,
        Busy(),
        execution={"count": 2},
        rubric={"questions": [{"id": "q", "measurement": "label"}]},
    )
    async with asyncio.timeout(3):
        await scoring.wait()
        [run] = reader.runs(cid)
        engine.jobs[reader.root, run.id].limits["seconds"] = 0
        await task
    assert reader.change(cid).outcome == "completed"
    [observation] = reader.observations(change=cid)
    assert observation.outcome == "failed"
    assert observation.diagnostics[-1].category == "limit"
    assert reader.run(run.id).samples[0].outcome == "completed"
    assert not engine.activity(reader.root)


def test_service_rejects_bad_input_and_distinguishes_bugs(monkeypatch, caplog):
    def broken(name):
        raise KeyError("private input")

    monkeypatch.setattr(service, "load", broken)
    with TestClient(service.app) as client:
        bad = client.post("/describe", json={})
        assert bad.status_code == 422 and bad.json()["errors"][0]["field"] == "adapter"
        fault = client.post("/describe", json={"adapter": "broken"})
    assert fault.status_code == 500 and "KeyError" in fault.text
    assert "private input" not in fault.text + caplog.text


@pytest.mark.asyncio
async def test_stop_keeps_usage_from_the_last_agent_result(project, monkeypatch):
    ready, stop = asyncio.Event(), asyncio.Event()

    class Interrupted(Builder):
        async def receive_response(self):
            ready.set()
            await stop.wait()
            async for message in super().receive_response():
                yield message

        async def interrupt(self):
            stop.set()

    monkeypatch.setattr(agents, "ClaudeSDKClient", Interrupted)
    engine, reader, _ = project
    cid, task = start(project, Adapter())
    async with asyncio.timeout(3):
        await ready.wait()
        engine.stop(reader.root, cid)
        await task
    change = reader.change(cid)
    assert change.outcome == "stopped"
    [usage] = change.usage
    assert (usage.input_tokens, usage.output_tokens) == (3, 1)
