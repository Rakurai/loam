"""Service-owned reviews. One handle retains one independently captured candidate."""

import asyncio
import re
import shutil
from pathlib import Path

from .adapter import Adapter, Basis, Companion, Context, Object, Prepared
from .client import Refused
from .models import Change
from .models import Companion as SavedCompanion
from .paths import project_file, project_path
from .reader import Reader
from .storage import basis, bindings, copy, diff, refs, uid


def error(field: str, message: str) -> Refused:
    return Refused([{"field": field, "message": message}])


def review_scratch(root: Path) -> Path:
    """Return the project's review scratch folder, refusing links that leave the project."""
    folder = root / ".loam" / "reviews"
    try:
        resolved = folder.resolve()
    except (OSError, RuntimeError) as exc:
        raise error("project", "Cannot resolve review scratch") from exc
    if resolved != folder:
        raise error("project", "Review scratch must stay inside the project")
    return folder


def shared_original(root: Path, scratch: Path, companion: Companion) -> Path:
    path = companion.path
    if (
        companion.role != "reference_image"
        or path.is_relative_to(scratch)
        or not path.is_relative_to(root)
        or project_file(root, path.relative_to(root).as_posix()) != path
    ):
        raise error("source.path", "Expected a stable project reference image")
    return path


def retained_companions(root: Path, change: Change, field: str) -> list[Companion]:
    try:
        return [
            Companion(c.role, project_path(root, c.path), shared=c.role == "reference_image")
            for c in change.companions
        ]
    except ValueError as exc:
        raise error(field, "Invalid retained companion path") from exc


class ReviewStore:
    """Captures live under each project's `.loam/reviews` and are cleaned when released."""

    def __init__(self) -> None:
        self.handles: dict[tuple[Path, str], tuple[str | None, Prepared]] = {}
        self.preparing: set[tuple[Path, str]] = set()

    async def _sweep(self, root: Path, scratch: Path) -> None:
        """One service owns the project. Only unclaimed capture directories are stale."""
        if not scratch.is_dir():
            return
        for entry in await asyncio.to_thread(lambda: list(scratch.iterdir())):
            key = (root, entry.name)
            if key in self.handles or key in self.preparing:
                continue
            if re.fullmatch(r"[0-9a-f]{32}", entry.name):
                await asyncio.to_thread(shutil.rmtree, entry, ignore_errors=True)

    async def prepare(
        self, root: Path, adapter: Adapter, settings: Object, source: Object, parent: Change | None
    ) -> Object:
        b = basis(root, parent)
        scratch = review_scratch(root)
        await self._sweep(root, scratch)
        handle = uid()
        folder = scratch / handle
        folder.mkdir(parents=True)
        key = (root, handle)
        self.preparing.add(key)
        try:
            p = await self._capture(root, folder, adapter, settings, source, b)
            result = {
                "handle": handle if p.artifact else None,
                "artifact": p.artifact,
                "inputs": refs(root, p.inputs),
                "controls": p.controls,
                "companions": [{"role": c.role, "path": c.path} for c in p.companions],
                "diff": diff(b.artifact if b else None, p.artifact) if p.artifact else [],
                "unresolved": p.unresolved,
                "warnings": p.warnings,
            }
            if p.artifact is not None:
                self.handles[key] = (parent.id if parent else None, p)
            return result
        finally:
            self.preparing.remove(key)
            if key not in self.handles:
                shutil.rmtree(folder, ignore_errors=True)

    async def _capture(
        self,
        root: Path,
        folder: Path,
        adapter: Adapter,
        settings: Object,
        source: Object,
        b: Basis | None,
    ) -> Prepared:
        if "submission_of" in source:
            c = Reader(root, snapshot=True).change(source["submission_of"])
            saved = c.submission.source.get("path")
            try:
                retained = project_path(root, saved) if saved else None
            except ValueError as exc:
                raise error("source.submission_of", "Invalid captured source") from exc
            if not retained or not retained.exists():
                raise error("source.submission_of", "Missing captured source")
            p = Prepared(
                retained,
                bindings(root, c.submission.inputs),
                c.submission.controls,
                retained_companions(root, c, "source.submission_of"),
            )
            if any(not x.path.exists() for x in p.companions):
                raise error("source.submission_of", "Missing captured companion")
        else:
            path = Path(source["path"])
            try:
                path = path.resolve() if path.is_absolute() else project_path(root, source["path"])
            except (ValueError, OSError, RuntimeError) as exc:
                raise error("source.path", "Invalid project source") from exc
            if not path.exists():
                raise error("source.path", "File not found")
            ctx = Context(
                settings,
                [path] + ([b.artifact] if b else []),
                [folder],
                {},
                None,
                asyncio.Event(),
                project_root=root,
            )
            p = await adapter.prepare(ctx, path, b)
        for companion in p.companions:
            if companion.shared:
                shared_original(root, folder.parent, companion)
        return p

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
        try:
            folder = review_scratch(root) / handle
        except Refused:
            return
        shutil.rmtree(folder, ignore_errors=True)

    def stage(self, root: Path, handle: str, change: Change) -> None:
        """Copy the capture into the change; the handle stays valid until consume."""
        prepared = self.get(root, handle, change.parent)
        assert prepared.artifact
        folder = root / "changes" / change.id / "companions"
        source = folder / "source" / prepared.artifact.name
        scratch = review_scratch(root)
        copy(prepared.artifact, source)
        change.submission.source = {"path": str(source.relative_to(root))}
        for i, c in enumerate(prepared.companions):
            if c.shared:
                target = shared_original(root, scratch, c)
            else:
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
        companions = retained_companions(root, change, "change")
        execution = change.submission.execution
        initial = execution.inputs if execution else {}
        ctx = Context(
            settings,
            [b.artifact] + [c.path for c in companions],
            [destination],
            {},
            None,
            asyncio.Event(),
            project_root=root,
            inputs=bindings(root, change.submission.inputs | initial),
        )
        destination.parent.mkdir(exist_ok=True, parents=True)
        try:
            issues = await adapter.editable_copy(ctx, b.artifact, companions, b.controls)
        except ValueError as exc:
            raise error("change.inputs", str(exc)) from exc
        return {"path": destination, "limitations": issues}
