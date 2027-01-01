"""A live reader can always discard earlier state and start again."""

import asyncio
from threading import Event as Gate

import httpx
import pytest
from fastapi.testclient import TestClient

from loam import service
from loam.activity import Activity, Event, Snapshot
from loam.feed import Feed
from loam.service import app
from loam.storage import now


def test_stream_refuses_invalid_scope_before_opening():
    with TestClient(app) as client:
        response = client.post("/activity/stream", json={"project": "relative"})
        assert response.status_code == 422 and response.json()["errors"][0]["field"] == "project"
        denied = client.post("/activity/stream", headers={"Origin": "https://example.org"})
        assert denied.status_code == 403


@pytest.mark.asyncio
async def test_blocked_stream_manifest_does_not_delay_other_requests(tmp_path, monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = Gate()
    reader = service.Reader

    def slow_reader(path):
        loop.call_soon_threadsafe(started.set)
        if not release.wait(3):
            raise TimeoutError("Manifest not released")
        return reader(path)

    monkeypatch.setattr(service, "Reader", slow_reader)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        stream = asyncio.create_task(
            client.post("/activity/stream", json={"project": str(tmp_path)})
        )
        try:
            await asyncio.wait_for(started.wait(), 2)
            limits = await client.post("/limits", json={})
            assert limits.status_code == 200 and not stream.done()
        finally:
            release.set()
        assert (await stream).status_code == 422


@pytest.mark.asyncio
async def test_new_node_replaces_a_burst_of_steps_without_restarting_the_clock():
    feed = Feed()
    feed.start("r", "run", "r", now(), "c")
    messages = feed.messages()
    snapshot = await anext(messages)
    assert isinstance(snapshot, Snapshot) and len(snapshot.items) == 1
    for node in ("Loader · node 1", "KSampler · node 2"):
        feed.progress("r", 1, "node", node, None, None, "comfy-opt")
    stage = feed.snapshot().items[0].phase_at
    for step in range(1, 51):
        feed.progress("r", 1, "step", "KSampler · node 2", step, 50)
    emitted = []
    values = []
    # Let the active subscriber receive the coalesced update before replacing the node.
    async with asyncio.timeout(3):
        async for message in messages:
            emitted.append(message)
            if isinstance(message, Activity) and message.items:
                [current] = message.items
                if current.progress:
                    assert current.phase_at == stage
                    assert current.progress.label == "KSampler · node 2"
                    values.append(current.progress.value)
                    if current.progress.value == 50:
                        break
    assert values and values[-1] == 50 and len(values) < 50
    feed.progress("r", 1, "node", "KSampler · node 3", None, None)
    feed.progress("r", 1, "step", "KSampler · node 2", 50, 50)
    assert feed.snapshot().items[0].progress is None
    feed.progress("r", 1, "step", "KSampler · node 3", 1, 10)
    feed.progress("r", 1, "unavailable", None, None, None)
    assert feed.snapshot().items[0].progress is None
    feed.end("r", "completed", 1)
    async for message in messages:
        emitted.append(message)
        if isinstance(message, Activity) and not message.items:
            break
    await messages.aclose()
    events = [m for m in emitted if isinstance(m, Event)]
    assert events[0].source == "ComfyUI"
    assert [e.kind for e in events] == ["node", "node", "node", "unavailable", "completed"]
    assert snapshot.history + events == feed.snapshot().history


@pytest.mark.asyncio
async def test_overflow_disconnects_lagging_reader_and_keeps_detail_after_summary_saturation():
    feed = Feed()
    feed.start("c", "change", "c", now(), "c")
    slow = feed.messages()
    await anext(slow)
    for i in range(5000):
        feed.event("c", "warning", f"Warning {i}")
    feed.event("c", "node", "Sampler", "ComfyUI", "detail")
    feed.end("c", "failed", 3)
    with pytest.raises(StopAsyncIteration):
        await anext(slow)
    fresh = feed.messages()
    snapshot = await anext(fresh)
    assert snapshot.gap and not snapshot.items
    assert len(snapshot.history) == 2000
    assert snapshot.history[0].label == "Warning 3002"
    assert snapshot.history[-2].label == "Sampler"
    assert snapshot.history[-1].kind == "failed"
    await fresh.aclose()
