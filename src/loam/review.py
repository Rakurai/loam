"""Service-owned reviews. One handle retains one independently captured candidate."""

import asyncio
import shutil
from pathlib import Path

from .adapter import Adapter, Companion, Context, Object, Prepared
from .client import Refused
from .models import Change
from .models import Companion as SavedCompanion
from .reader import Reader
from .storage import basis, bindings, copy, diff, refs, uid


def error(field: str, message: str) -> Refused:
    return Refused([{"field": field, "message": message}])


class ReviewStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self.handles: dict[tuple[Path, str], tuple[str | None, Prepared]] = {}

    async def prepare(
        self, root: Path, adapter: Adapter, settings: Object, source: Object, parent: Change | None
    ) -> Object:
        b = basis(root, parent)
        handle = uid()
        folder = self.directory / handle
        folder.mkdir(parents=True)
        if "submission_of" in source:
            c = Reader(root, snapshot=True).change(source["submission_of"])
            saved = c.submission.source.get("path")
            if not saved or not (root / saved).exists():
                raise error("source.submission_of", "Missing captured source")
            p = Prepared(
                root / saved,
                bindings(root, c.submission.inputs),
                c.submission.controls,
                [Companion(x.role, root / x.path) for x in c.companions],
            )
            if any(not x.path.exists() for x in p.companions):
                raise error("source.submission_of", "Missing captured companion")
        else:
            path = Path(source["path"]).resolve()
            if not path.exists():
                raise error("source.path", "File not found")
            ctx = Context(
                settings, [path] + ([b.artifact] if b else []), [folder], {}, None, asyncio.Event()
            )
            p = await adapter.prepare(ctx, path, b)
        if p.artifact is not None:
            self.handles[root, handle] = (parent.id if parent else None, p)
        return {
            "handle": handle if p.artifact else None,
            "artifact": p.artifact,
            "inputs": refs(root, p.inputs),
            "controls": p.controls,
            "companions": p.companions,
            "diff": diff(b.artifact if b else None, p.artifact) if p.artifact else [],
            "unresolved": p.unresolved,
            "warnings": p.warnings,
        }

    def get(self, root: Path, handle: str, parent: str | None) -> Prepared:
        capture = self.handles.get((root, handle))
        if not capture or capture[0] != parent:
            raise error("source.handle", "Review again for this project and parent")
        return capture[1]

    def discard(self, root: Path, handle: str) -> Object:
        if (root, handle) not in self.handles:
            raise error("handle", "Unknown preparation")
        self.consume(root, handle)
        return {}

    def consume(self, root: Path, handle: str) -> None:
        """Release a capture once its change record is durable."""
        self.handles.pop((root, handle), None)
        shutil.rmtree(self.directory / handle, ignore_errors=True)

    def stage(self, root: Path, handle: str, change: Change) -> None:
        """Copy the capture into the change; the handle stays valid until consume."""
        prepared = self.get(root, handle, change.parent)
        assert prepared.artifact
        folder = root / "changes" / change.id / "companions"
        source = folder / "source" / prepared.artifact.name
        copy(prepared.artifact, source)
        change.submission.source = {"path": str(source.relative_to(root))}
        for i, c in enumerate(prepared.companions):
            target = folder / str(i) / c.path.name
            copy(c.path, target)
            change.companions.append(
                SavedCompanion(role=c.role, path=str(target.relative_to(root)))
            )

    async def editable_copy(
        self, root: Path, adapter: Adapter, settings: Object, change: Change, destination: Path
    ) -> Object:
        if not change.ended_at or not change.artifact:
            raise error("change", "An ended change with artifact is required")
        if destination.exists():
            raise error("destination", "Use a fresh destination")
        b = basis(root, change)
        assert b
        companions = [Companion(c.role, root / c.path) for c in change.companions]
        execution = change.submission.execution
        initial = execution.inputs if execution else {}
        ctx = Context(
            settings,
            [b.artifact] + [c.path for c in companions],
            [destination],
            {},
            None,
            asyncio.Event(),
            inputs=bindings(root, change.submission.inputs | initial),
        )
        destination.parent.mkdir(exist_ok=True, parents=True)
        try:
            issues = await adapter.editable_copy(ctx, b.artifact, companions, b.controls)
        except ValueError as exc:
            raise error("change.inputs", str(exc)) from exc
        return {"path": destination, "limitations": issues}
