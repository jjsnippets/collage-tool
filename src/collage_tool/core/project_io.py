"""JSON schema v1 project load/save with atomic writes (SPEC.md section 5)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .models import Project

SCHEMA_VERSION = 1
PROJECT_FILENAME = "project.collage.json"
ASSETS_DIRNAME = "assets"
CACHE_DIRNAME = ".cache"


class ProjectIOError(Exception):
    """Raised when a project file cannot be read or is invalid."""


def project_file_path(project_dir: str | Path) -> Path:
    return Path(project_dir) / PROJECT_FILENAME


def ensure_project_dirs(project_dir: str | Path) -> Path:
    """Create the project root, assets/ and .cache/ directories."""
    root = Path(project_dir)
    (root / ASSETS_DIRNAME).mkdir(parents=True, exist_ok=True)
    (root / CACHE_DIRNAME / "thumbs").mkdir(parents=True, exist_ok=True)
    (root / CACHE_DIRNAME / "posters").mkdir(parents=True, exist_ok=True)
    return root


def _fsync_dir(directory: Path) -> None:
    """Best-effort directory fsync (not supported on Windows)."""
    if os.name == "nt":
        return
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def project_to_json(project: Project) -> dict[str, Any]:
    data: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    data.update(project.to_dict())
    return data


def save_project(project: Project, project_dir: str | Path) -> Path:
    """Atomically write project.collage.json.

    Writes to ``project.collage.json.tmp``, flushes and fsyncs it, then
    atomically replaces the destination via :func:`os.replace`.
    """
    root = Path(project_dir)
    root.mkdir(parents=True, exist_ok=True)
    target = project_file_path(root)
    tmp = target.with_name(target.name + ".tmp")
    data = project_to_json(project)
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        _fsync_dir(root)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return target


def _resolve_project_file(path: str | Path) -> Path:
    candidate = Path(path)
    if candidate.is_dir():
        return project_file_path(candidate)
    return candidate


def load_project(path: str | Path) -> tuple[Project, Path]:
    """Load a project from a project directory or a project JSON file.

    Returns ``(project, project_dir)``. Raises :class:`ProjectIOError` on
    malformed JSON, unsupported schema versions, or invalid project data.
    """
    file_path = _resolve_project_file(path)
    try:
        raw = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProjectIOError(f"Cannot read project file: {file_path} ({exc})") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProjectIOError(f"Invalid project JSON in {file_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProjectIOError("Project file root must be a JSON object")
    version = data.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ProjectIOError(
            f"Unsupported schema_version {version!r}; expected {SCHEMA_VERSION}"
        )
    try:
        project = Project.from_dict(data)
    except Exception as exc:  # noqa: BLE001 - normalized to ProjectIOError
        raise ProjectIOError(f"Invalid project data in {file_path}: {exc}") from exc
    if project.pages < 1 or project.rows < 1:
        raise ProjectIOError("Project pages and rows must be >= 1")
    if not 0.0 <= project.header_reserve <= 0.5:
        raise ProjectIOError("Project header_reserve must be within [0.0, 0.5]")
    return project, file_path.parent


def missing_assets(project: Project, project_dir: str | Path) -> list[str]:
    """Return sorted relative paths referenced by the project but missing on disk."""
    root = Path(project_dir)
    referenced: set[str] = set()
    for cell in project.cells.values():
        if cell.media:
            referenced.add(cell.media)
    for merged in project.merged_regions:
        if merged.media:
            referenced.add(merged.media)
    missing = [rel for rel in referenced if not (root / rel).is_file()]
    return sorted(missing)
