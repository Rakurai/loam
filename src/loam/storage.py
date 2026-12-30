"""Commit each portable record with one replacement."""

import difflib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .adapter import Basis, Bindings
from .models import Change, FileDelta, Inputs, Observation, PathRef, Project, Run


def now() -> str:
    return datetime.now(UTC).isoformat()


def uid() -> str:
    return uuid4().hex


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise TypeError("Expected a JSON object")
    return value


def atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    temp = path.with_name("." + uid())
    temp.write_text(json.dumps(data, indent=2, allow_nan=False, ensure_ascii=False) + "\n")
    temp.replace(path)


def write(root: Path, record: Project | Change | Run | Observation) -> None:
    if isinstance(record, Project):
        path = root / "project.json"
    elif isinstance(record, Change):
        path = root / "changes" / record.id / "change.json"
    elif isinstance(record, Run):
        path = root / "changes" / record.change / "runs" / record.id / "run.json"
    else:
        path = root / "observations" / f"{record.id}.json"
    atomic(path, record.model_dump(mode="json"))


def copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, destination)
    else:
        shutil.copy2(source, destination)


def _files(p: Path | None) -> dict[str, bytes]:
    if p is None or not p.exists():
        return {}
    if p.is_file():
        return {p.name: p.read_bytes()}
    return {str(f.relative_to(p)): f.read_bytes() for f in p.rglob("*") if f.is_file()}


def diff(parent: Path | None, artifact: Path) -> list[FileDelta]:
    a, b = _files(parent), _files(artifact)
    changes = []
    for name in sorted(a.keys() | b.keys()):
        if a.get(name) == b.get(name):
            continue
        try:
            patch = "".join(
                difflib.unified_diff(
                    a.get(name, b"").decode().splitlines(True),
                    b.get(name, b"").decode().splitlines(True),
                    "a/" + name,
                    "b/" + name,
                )
            )
        except UnicodeDecodeError:
            patch = None
        changes.append(
            FileDelta(
                path=name,
                action="remove" if name not in b else "add" if name not in a else "modify",
                patch=patch,
            )
        )
    return changes


def bindings(root: Path, inputs: Inputs) -> Bindings:
    return {
        k: [root / p.path for p in v] if isinstance(v, list) else root / v.path
        for k, v in inputs.items()
    }


def refs(root: Path, bindings: Bindings) -> Inputs:
    def ref(p: Path) -> PathRef:
        if p.is_relative_to(root):
            return PathRef(location="project", path=str(p.relative_to(root)))
        return PathRef(location="external", path=str(p))

    return {k: [ref(p) for p in v] if isinstance(v, list) else ref(v) for k, v in bindings.items()}


def basis(root: Path, change: Change | None) -> Basis | None:
    if change is None:
        return None
    if not change.artifact or not change.controls:
        raise ValueError("Change has no retained artifact")
    return Basis(root / change.artifact, read_json(root / change.controls))
