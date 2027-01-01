"""Resolve portable records relative to the project open now."""

from pathlib import Path, PurePosixPath


def project_path(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or "\\" in relative:
        raise ValueError("Expected a project-relative path")
    try:
        target = (root / path).resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("Cannot resolve project path") from exc
    if not target.is_relative_to(root):
        raise ValueError("Path outside project")
    return target


def project_file(root: Path, relative: str) -> Path | None:
    try:
        target = project_path(root, relative)
        return target if target.is_file() else None
    except (ValueError, OSError):
        return None
