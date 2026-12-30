"""Transient live activity, independent of published project evidence."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

HISTORY = 2000

type Source = Literal["Loam", "Agents", "comfy-opt", "ComfyUI"]
type Wait = Literal["model", "execution", "target", "samples"]
type Kind = Literal["change", "run", "observation"]
type Level = Literal["summary", "detail"]


class Fact(BaseModel):
    model_config = ConfigDict(frozen=True)


class Progress(Fact):
    label: str
    value: int
    maximum: int


class Reference(Fact):
    id: str
    root: str
    change_id: str | None
    source: Source = "Loam"


class LiveItem(Reference):
    kind: Kind
    state: Literal["queued", "active", "stopping"]
    phase: str
    accepted_at: str
    phase_at: str
    updated_at: str
    wait: Wait | None = None
    attempt: int | None = None
    draw: int | None = None
    progress: Progress | None = None


class Event(Reference):
    type: Literal["event"] = "event"
    at: str
    level: Level
    kind: str
    label: str


class Current(Fact):
    scope: Literal["project"] = "project"
    health: Literal["live"] = "live"
    items: list[LiveItem]
    gap: bool


class Activity(Current):
    type: Literal["activity"] = "activity"


class Snapshot(Current):
    type: Literal["snapshot"] = "snapshot"
    history: list[Event]


type Message = Snapshot | Activity | Event
