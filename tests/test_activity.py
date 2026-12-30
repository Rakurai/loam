"""A live reader can always discard earlier state and start again."""

import pytest
from fastapi.testclient import TestClient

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
    [current] = feed.snapshot().items
    assert current.phase_at == stage and current.progress.value == 50
    feed.progress("r", 1, "node", "KSampler · node 3", None, None)
    feed.progress("r", 1, "step", "KSampler · node 2", 50, 50)
    assert feed.snapshot().items[0].progress is None
    feed.progress("r", 1, "step", "KSampler · node 3", 1, 10)
    feed.progress("r", 1, "unavailable", None, None, None)
    assert feed.snapshot().items[0].progress is None
    feed.end("r", "completed", 1)
    emitted = []
    async for message in messages:
        emitted.append(message)
        if isinstance(message, Activity) and not message.items:
            break
    await messages.aclose()
    events = [m for m in emitted if isinstance(m, Event)]
    assert events[0].source == "ComfyUI"
    assert [e.kind for e in events] == ["node", "node", "node", "unavailable", "completed"]
    assert snapshot.history + events == feed.snapshot().history
    assert sum(isinstance(m, Activity) for m in emitted) <= 7


@pytest.mark.asyncio
async def test_overflow_disconnects_lagging_reader_and_retains_major_history():
    feed = Feed()
    feed.start("c", "change", "c", now(), "c")
    slow = feed.messages()
    await anext(slow)
    for i in range(5000):
        feed.event("c", "node", f"Node {i}", "ComfyUI", "detail")
    feed.end("c", "failed", 3)
    with pytest.raises(StopAsyncIteration):
        await anext(slow)
    fresh = feed.messages()
    snapshot = await anext(fresh)
    assert snapshot.gap and not snapshot.items
    assert len(snapshot.history) == 2000
    assert snapshot.history[0].kind == "accepted"
    assert snapshot.history[-1].kind == "failed"
    await fresh.aclose()
