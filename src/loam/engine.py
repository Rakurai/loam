"""Schedule independent requests in one service event loop."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import models as m
from .adapter import Adapter, Object
from .client import Refused
from .feed import Feed
from .job import Item, Job
from .reader import Reader
from .review import ReviewStore, error
from .storage import now, read_json, uid
from .validation import LIMIT_KEYS, validate, validate_limits
from .work import Work


def known_target(root: Path, id: str) -> bool:
    r = Reader(root, snapshot=True)
    changes = r.changes()
    return (
        any(c.id == id for c in changes)
        or any(o.id == id for o in r.observations())
        or any(x.id == id for c in changes for x in r.runs(c.id))
    )


def history(root: Path, kind: str) -> tuple[dict[str, m.Change], list[m.Run]]:
    reader = Reader(root, snapshot=True)
    changes = {c.id: c for c in reader.changes()}
    runs = [x for c in changes for x in reader.runs(c)] if kind == "observe" else []
    return changes, runs


class Engine:
    def __init__(self, settings: Object):
        self.settings = settings
        self.feeds: defaultdict[Path, Feed] = defaultdict(Feed)
        self.jobs: dict[tuple[Path, str], Job] = {}
        self.slots: dict[tuple[str, str] | tuple[str, Path, str], asyncio.Semaphore] = {}

    def models(self) -> Object:
        default = os.getenv("LOAM_MODEL", os.getenv("TRELLIS_BUILDER_MODEL", "qwen3.8-27b"))
        return {"builder": default, "judge": default, **self.settings.get("models", {})}

    def limits(self) -> Object:
        return {
            "defaults": {"seconds": 1800, "correction_rounds": 2, "agent_turns": 32}
            | self.settings.get("limits", {}).get("defaults", {}),
            "ceilings": {"seconds": 86400, "correction_rounds": 10, "agent_turns": 256},
            "capacity": {"executions_per_project": 1, "agents_per_model": 1}
            | self.settings.get("limits", {}).get("capacity", {}),
        }

    def configure(self, d: Object) -> None:
        current = self.limits()
        if d.get("limits"):
            v = d["limits"]
            for part, section in v.items():
                if part not in ("capacity", "defaults") or not isinstance(section, dict):
                    raise error(f"limits.{part}", "Expected capacity or defaults object")
            for k, n in v.get("capacity", {}).items():
                if k not in current["capacity"] or type(n) is not int or n <= 0:
                    raise error(f"limits.capacity.{k}", "Expected a positive integer capacity")
            errors: list[dict[str, str]] = []
            defaults = v.get("defaults", {})
            if "adapter" in defaults:
                raise error("limits.defaults.adapter", "Use adapter limits on individual requests")
            validate_limits(defaults, set(LIMIT_KEYS), {"ceilings": current["ceilings"]}, errors)
            if errors:
                for issue in errors:
                    issue["field"] = issue["field"].replace("limits.", "limits.defaults.", 1)
                raise Refused(errors)
            saved = self.settings.get("limits", {})
            merged = {
                part: saved.get(part, {}) | v.get(part, {}) for part in ("defaults", "capacity")
            }
            if self.jobs and current["capacity"] | merged["capacity"] != current["capacity"]:
                raise error("limits.capacity", "Change capacity when the service is idle")
            self.settings["limits"] = merged
            if not self.jobs:
                self.slots.clear()
        if d.get("models"):
            self.settings["models"] = self.settings.get("models", {}) | {
                k: v
                for k, v in d["models"].items()
                if k in ("judge", "builder") and isinstance(v, str)
            }

    def activity(self, root: Path) -> list[Object]:
        return [
            {
                "id": i,
                "kind": kind,
                "state": "stopping"
                if job.signals[i].is_set()
                else "active"
                if item.started_at
                else "queued",
                "phase": "Retrying terminal write" if i in job.pending else item.phase,
            }
            for (p, i), job in self.jobs.items()
            if p == root
            for item, kind in [job.live[i]]
        ]

    def owner(self, root: Path, id: str) -> Job | None:
        # A completed change may still own execution and observation work.
        return self.jobs.get((root, id)) or next(
            (
                j
                for (p, _), j in self.jobs.items()
                if p == root and isinstance(j.primary, m.Change) and j.primary.id == id
            ),
            None,
        )

    async def stop(self, root: Path, id: str) -> Object:
        job = self.owner(root, id)
        if not job:
            known = await asyncio.to_thread(known_target, root, id)
            job = self.owner(root, id)
            if not job:
                if known:
                    return {"signaled": []}
                raise error("id", "Unknown target")
        targets = {id}
        if isinstance(job.primary, m.Change) and id == job.primary.id:
            job.stop_all = True
            targets = set(job.live)
        targets.difference_update(job.pending)
        for target in targets:
            job.signals[target].set()
            job.feed.phase(target, "stopping", "Stopping")
            item = job.live[target][0]
            if not item.started_at and item is job.primary:
                job.finish(item, "stopped")
                if job.task and not job.pending:
                    job.task.cancel()
            elif isinstance(item, (m.Change, m.Run)) and job.settle_execution():
                continue
            elif isinstance(item, m.Change) and target not in job.busy and job.task:
                job.task.cancel()
            elif isinstance(item, m.Observation):
                if not item.started_at:
                    job.finish(item, "stopped")
                elif target not in job.busy:
                    # Cancel only this observation's wait. Semaphore acquisition is cancellable.
                    waiter = job.task if item is job.primary else job.observing
                    if waiter:
                        waiter.cancel()
                job.dirty.set()
        return {"signaled": sorted(targets)}

    async def submit(
        self, r: Reader, a: Adapter, kind: str, request: Object, reviews: ReviewStore
    ) -> Object:
        root = r.root
        known, runs = await asyncio.to_thread(history, root, kind)
        # Use current project settings and claim reviews only after the scan.
        live_reader = Reader(root)
        review_controls = None
        if kind == "change" and isinstance(request, dict):
            request = request.copy()
            source = request.get("source")
            parent = request.get("parent")
            if (
                isinstance(source, dict)
                and source.get("kind") in ("import", "candidate")
                and isinstance(source.get("handle"), str)
            ):
                capture = reviews.get(root, source["handle"], parent)
                if capture.unresolved and not request.get("controls"):
                    raise error("controls", "Confirm the proposed controls before submitting")
                review_controls = capture.controls
                request.setdefault("controls", capture.controls)
            elif isinstance(parent, str) and parent in known and "controls" not in request:
                controls_path = known[parent].controls
                if controls_path:
                    request["controls"] = read_json(root / controls_path)
        d = validate(
            kind,
            request,
            root,
            a,
            live_reader.project.settings,
            live_reader.project.defaults,
            self.limits(),
            known,
            runs,
            review_controls,
        )
        identity = m.Adapter(name=live_reader.project.adapter, revision=a.describe()["revision"])
        common: dict[str, Any] = {
            "id": uid(),
            "adapter": identity,
            "accepted_at": now(),
            "phase": "Queued",
        }
        item: Item
        handle: str | None = None
        if kind == "change":
            source = d["source"].copy()
            tag = source.pop("kind")
            sub = m.Submission.model_validate(dict(d, kind=tag, source=source))
            item = m.Change.model_validate(
                dict(
                    common,
                    parent=d.get("parent"),
                    references=d.get("references", []),
                    submission=sub,
                    rubric=d.get("rubric", {}),
                    summary=d.get("summary"),
                )
            )
            if tag in ("candidate", "import"):
                handle = source["handle"]
        elif kind == "execute":
            e = m.ExecutionSpec.model_validate(d["execution"])
            item = m.Run(
                **common,
                origin="execute",
                change=d["change"],
                requested=e.count,
                inputs=e.inputs,
                settings={"limits": d["limits"], "scoring": e.model_dump()["scoring"]},
            )
        else:
            item = m.Observation.model_validate(
                dict(common, rubric=d["rubric"], subjects=d["subjects"])
            )

        job = Work(self, live_reader, a, item, d["limits"])
        try:
            if handle and isinstance(item, m.Change):
                reviews.stage(root, handle, item)
            job.publish(item)
        except BaseException:
            if isinstance(item, m.Change):
                shutil.rmtree(root / "changes" / item.id, ignore_errors=True)
            raise
        if handle:
            reviews.consume(root, handle)
        job.task = asyncio.create_task(job.drive())
        return {"id": item.id}
