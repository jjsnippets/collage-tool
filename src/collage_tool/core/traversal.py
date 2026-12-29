"""Merge fill priority and multi-file drop traversal (SPEC.md sections 7.2-7.3)."""

from __future__ import annotations

from dataclasses import dataclass

from . import models
from .grid_math import GridMetrics
from .models import Cell, MergedRegion, Project


@dataclass(frozen=True)
class RegionTarget:
    """Identifies a placement target region (base cell or merged region)."""

    r0: int
    c0: int
    r1: int
    c1: int
    merged: bool = False

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        return self.r0, self.c0, self.r1, self.c1


@dataclass(frozen=True)
class DropPlan:
    """Ordered targets for a multi-file drop plus the unplaced file count."""

    targets: tuple[RegionTarget, ...]
    overflow: int


def merge_fill_order(r0: int, c0: int, r1: int, c1: int) -> list[tuple[int, int]]:
    """Deterministic cell visit order for merging (SPEC.md section 7.2).

    1. Top-left cell (r0, c0).
    2. Down-diagonal cells (r0 + d, c0 + d).
    3. Remaining cells in row-major order.
    """
    order: list[tuple[int, int]] = [(r0, c0)]
    d = 1
    while r0 + d <= r1 and c0 + d <= c1:
        order.append((r0 + d, c0 + d))
        d += 1
    seen = set(order)
    for r in range(r0, r1 + 1):
        for c in range(c0, c1 + 1):
            if (r, c) not in seen:
                order.append((r, c))
                seen.add((r, c))
    return order


def choose_merge_source(
    project: Project, r0: int, c0: int, r1: int, c1: int
) -> Cell | MergedRegion | None:
    """Return the region whose media is retained when merging the block."""
    for r, c in merge_fill_order(r0, c0, r1, c1):
        region = models.owning_region(project, r, c)
        if region is not None and region.media is not None:
            return region
    return None


def plan_drop(
    project: Project,
    metrics: GridMetrics,
    r_start: int,
    c_start: int,
    file_count: int,
) -> DropPlan:
    """Plan where a multi-file drop lands.

    Traversal (SPEC.md section 7.3): columns from c_start to C-1; within
    c_start rows go from r_start upward (decreasing r), later columns start at
    the bottom row R-1 and go upward. Merged regions are visited only at their
    bottom-left constituent cell (or when they are the starting target).
    Occupied regions are skipped, except a single file dropped directly onto
    an occupied region replaces it.
    """
    if file_count <= 0:
        return DropPlan(targets=(), overflow=0)
    if not (0 <= r_start < metrics.rows and 0 <= c_start < metrics.columns):
        return DropPlan(targets=(), overflow=file_count)

    targets: list[RegionTarget] = []
    visited: set[tuple[int, int, int, int]] = set()

    start_merged = models.owning_merged(project, r_start, c_start)

    for c in range(c_start, metrics.columns):
        rows = (
            range(r_start, -1, -1)
            if c == c_start
            else range(metrics.rows - 1, -1, -1)
        )
        for r in rows:
            merged = models.owning_merged(project, r, c)
            region: Cell | MergedRegion | None
            if merged is not None:
                key = (merged.r0, merged.c0, merged.r1, merged.c1)
                if key in visited:
                    continue
                is_bottom_left = r == merged.r1 and c == merged.c0
                is_start_region = merged is start_merged
                if not (is_bottom_left or is_start_region):
                    continue
                target = RegionTarget(
                    merged.r0, merged.c0, merged.r1, merged.c1, merged=True
                )
                region = merged
            else:
                cell = project.cells.get((r, c))
                target = RegionTarget(r, c, r, c, merged=False)
                key = target.bounds
                if key in visited:
                    continue
                region = cell

            visited.add(key)
            occupied = region is not None and region.media is not None

            if occupied:
                if file_count == 1:
                    # Single file dropped directly onto an occupied region replaces it.
                    is_drop_target = (
                        target.r0 <= r_start <= target.r1
                        and target.c0 <= c_start <= target.c1
                    )
                    if is_drop_target and not targets:
                        targets.append(target)
                        return DropPlan(targets=tuple(targets), overflow=0)
                continue

            targets.append(target)
            if len(targets) >= file_count:
                return DropPlan(targets=tuple(targets), overflow=0)

    return DropPlan(targets=tuple(targets), overflow=file_count - len(targets))


def drop_files_into_project(
    project: Project,
    metrics: GridMetrics,
    r_start: int,
    c_start: int,
    files: list[tuple[str, str]],
) -> int:
    """Apply a multi-file drop immediately. Returns the overflow count.

    ``files`` is a list of (media_relative_path, media_type) pairs.
    """
    plan = plan_drop(project, metrics, r_start, c_start, len(files))
    for target, (media, media_type) in zip(plan.targets, files):
        models.set_media_on_target(project, target.bounds, media, media_type)
    return plan.overflow
