"""One event-loop-owned view per project. No subscribers run on the work path."""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager

from .activity import (
    Activity,
    Event,
    Kind,
    Level,
    LiveItem,
    Message,
    Progress,
    Snapshot,
    Source,
    Wait,
)
from .adapter import ProgressStage
from .storage import now

HISTORY = 2000
BACKLOG = 256
STAGES: dict[ProgressStage, str] = {
    "submitting": "Submitting",
    "accepted": "Accepted by target",
    "queued": "Queued at target",
    "executing": "Executing",
    "executed": "Target completed",
    "cache": "Cache hit",
    "node": "Node started",
    "error": "Target error",
    "unavailable": "Node detail unavailable",
    "retrieving": "Retrieving results",
}


class Feed:
    def __init__(self) -> None:
        self.items: dict[str, LiveItem] = {}
        self.history: dict[int, Event] = {}
        self.details: deque[int] = deque()
        self.sequence = 0
        self.handing_off = False
        self.next_step = 0.0
        self.flush_step: asyncio.TimerHandle | None = None
        self.readers: set[asyncio.Queue[Message]] = set()

    @property
    def gap(self) -> bool:
        return self.sequence > HISTORY

    def snapshot(self) -> Snapshot:
        return Snapshot(
            items=list(self.items.values()), history=list(self.history.values()), gap=self.gap
        )

    async def messages(self) -> AsyncGenerator[Message]:
        queue: asyncio.Queue[Message] = asyncio.Queue(BACKLOG)
        self.readers.add(queue)
        try:
            yield self.snapshot()
            while queue in self.readers:
                yield await queue.get()
        finally:
            self.readers.discard(queue)

    def broadcast(self, message: Message) -> None:
        for queue in tuple(self.readers):
            if queue.full():
                self.readers.remove(queue)
            else:
                queue.put_nowait(message)

    @contextmanager
    def handoff(self) -> Iterator[None]:
        """Never expose an idle gap between run end and run-level scoring."""
        self.handing_off = True
        try:
            yield
        finally:
            self.handing_off = False
            self.replace()

    def replace(self) -> None:
        if self.handing_off:
            return
        if self.flush_step:
            self.flush_step.cancel()
            self.flush_step = None
        if self.readers:
            self.broadcast(Activity(items=list(self.items.values()), gap=self.gap))

    def event(
        self, id: str, kind: str, label: str, source: Source = "Loam", level: Level = "summary"
    ) -> None:
        item = self.items.get(id)
        if not item:
            return
        entry = Event(
            at=now(),
            id=id,
            root=item.root,
            change_id=item.change_id,
            source=source,
            level=level,
            kind=kind,
            label=label,
        )
        self.sequence += 1
        self.history[self.sequence] = entry
        if level == "detail":
            self.details.append(self.sequence)
        if len(self.history) > HISTORY:
            oldest = self.details.popleft() if self.details else next(iter(self.history))
            del self.history[oldest]
        self.broadcast(entry)

    def start(
        self, id: str, kind: Kind, root: str, accepted_at: str, change_id: str | None
    ) -> None:
        at = now()
        attached = id != root
        running = attached and kind == "run"
        phase = "Rendering" if running else "Queued"
        self.items[id] = LiveItem(
            id=id,
            kind=kind,
            root=root,
            change_id=change_id,
            accepted_at=accepted_at,
            state="active" if running else "queued",
            phase=phase,
            phase_at=at,
            updated_at=at,
        )
        self.event(
            id,
            "published" if attached else "accepted",
            f"{kind.title()} {'published' if attached else 'accepted'}",
        )
        self.replace()

    def end(self, id: str, outcome: str, elapsed: float) -> None:
        item = self.items[id]
        self.event(id, outcome, f"{item.kind.title()} {outcome} · {elapsed:.2f}s")
        del self.items[id]
        self.replace()

    def phase(
        self,
        id: str,
        kind: str,
        label: str,
        *,
        source: Source = "Loam",
        wait: Wait | None = None,
        level: Level = "summary",
        attempt: int | None = None,
        draw: int | None = None,
    ) -> None:
        item = self.items.get(id)
        if not item or item.state == "stopping":
            return
        at = now()
        self.items[id] = item.model_copy(
            update={
                "phase": label,
                "phase_at": at,
                "updated_at": at,
                "source": source,
                "state": "stopping" if kind == "stopping" else "queued" if wait else "active",
                "wait": wait,
                "attempt": attempt or item.attempt,
                "draw": draw,
                "progress": None,
            }
        )
        history = f"Sample {draw} · {label}" if draw is not None else label
        self.event(id, kind, history, source, level)
        self.replace()

    def progress(
        self,
        id: str,
        draw: int,
        stage: ProgressStage,
        label: str | None,
        value: int | None,
        maximum: int | None,
        adapter: Source = "Loam",
    ) -> None:
        item = self.items.get(id)
        if not item or item.state == "stopping":
            return
        if stage == "step":
            if (
                label
                and item.phase == label
                and item.draw == draw
                and value is not None
                and maximum is not None
            ):
                self.step(item, Progress(label=label, value=value, maximum=maximum))
            return

        target = stage not in ("submitting", "accepted", "retrieving", "unavailable")
        source: Source = "ComfyUI" if target and adapter == "comfy-opt" else adapter
        if stage == "unavailable" and item.wait == "target":
            self.event(id, stage, STAGES[stage], source)
            return
        phase = STAGES[stage]
        if label:
            phase = label if stage == "node" else f"{phase} · {label}"
        if item.phase == phase and item.draw == draw and item.source == source:
            return
        self.phase(
            id,
            stage,
            phase,
            source=source,
            draw=draw,
            wait="target" if stage == "queued" else None,
            level="detail" if stage in ("cache", "node") else "summary",
        )

    def step(self, item: LiveItem, reading: Progress) -> None:
        if item.progress == reading:
            return
        self.items[item.id] = item.model_copy(update={"progress": reading, "updated_at": now()})
        if not self.readers or self.flush_step:
            return
        loop = asyncio.get_running_loop()
        if loop.time() >= self.next_step:
            self.send_step()
        else:
            self.flush_step = loop.call_at(self.next_step, self.send_step)

    def send_step(self) -> None:
        self.next_step = asyncio.get_running_loop().time() + 0.25
        self.replace()
