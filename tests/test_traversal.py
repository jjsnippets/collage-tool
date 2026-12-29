"""Tests for merge fill priority, unmerge, and multi-file drop traversal."""

from __future__ import annotations

import pytest

from collage_tool.core import models
from collage_tool.core.grid_math import GridMetrics, compute_grid
from collage_tool.core.models import Cell, MergedRegion, Project
from collage_tool.core.traversal import (
    choose_merge_source,
    drop_files_into_project,
    merge_fill_order,
    plan_drop,
)


@pytest.fixture()
def grid() -> GridMetrics:
    metrics = compute_grid(2, 3, 0.10)
    assert metrics.rows == 3
    assert metrics.columns == 3
    return metrics


def make_project() -> Project:
    return Project(name="T", pages=2, rows=3, header_reserve=0.10)


def put_cell(project: Project, r: int, c: int, media: str = "assets/a.jpg") -> Cell:
    cell = Cell(r=r, c=c, media=media, media_type="image")
    project.cells[(r, c)] = cell
    return cell


def put_merged(
    project: Project,
    r0: int,
    c0: int,
    r1: int,
    c1: int,
    media: str | None = "assets/m.jpg",
) -> MergedRegion:
    region = MergedRegion(
        r0=r0, c0=c0, r1=r1, c1=c1, media=media, media_type="image" if media else None
    )
    project.merged_regions.append(region)
    return region


# ---------------------------------------------------------------------------
# Merge fill priority
# ---------------------------------------------------------------------------


def test_merge_fill_order_sequence() -> None:
    assert merge_fill_order(0, 0, 2, 2) == [
        (0, 0),
        (1, 1),
        (2, 2),
        (0, 1),
        (0, 2),
        (1, 0),
        (1, 2),
        (2, 0),
        (2, 1),
    ]
    assert merge_fill_order(0, 0, 1, 2) == [
        (0, 0),
        (1, 1),
        (0, 1),
        (0, 2),
        (1, 0),
        (1, 2),
    ]


def test_merge_priority_top_left_wins() -> None:
    project = make_project()
    put_cell(project, 0, 0, "assets/tl.jpg")
    put_cell(project, 1, 1, "assets/diag.jpg")
    put_cell(project, 0, 1, "assets/other.jpg")
    chosen = choose_merge_source(project, 0, 0, 1, 1)
    assert chosen is not None and chosen.media == "assets/tl.jpg"


def test_merge_priority_diagonal_before_row_major() -> None:
    project = make_project()
    put_cell(project, 1, 1, "assets/diag.jpg")
    put_cell(project, 0, 1, "assets/row.jpg")
    chosen = choose_merge_source(project, 0, 0, 1, 1)
    assert chosen is not None and chosen.media == "assets/diag.jpg"


def test_merge_priority_row_major_fallback() -> None:
    project = make_project()
    put_cell(project, 0, 1, "assets/row.jpg")
    put_cell(project, 2, 0, "assets/late.jpg")
    chosen = choose_merge_source(project, 0, 0, 2, 1)
    assert chosen is not None and chosen.media == "assets/row.jpg"


def test_choose_merge_source_empty_returns_none() -> None:
    project = make_project()
    assert choose_merge_source(project, 0, 0, 1, 1) is None


# ---------------------------------------------------------------------------
# Merge / unmerge behavior
# ---------------------------------------------------------------------------


def test_merge_retains_top_left_media_and_resets_crop() -> None:
    project = make_project()
    cell = put_cell(project, 1, 1, "assets/tl.jpg")
    cell.zoom, cell.offset_x, cell.offset_y = 1.8, 0.2, -0.1
    put_cell(project, 0, 1, "assets/other.jpg")
    put_cell(project, 2, 2, "assets/outside.jpg")  # outside the block

    merged = models.merge_cells(project, 1, 1, 2, 2)
    assert merged is not None
    assert (merged.r0, merged.c0, merged.r1, merged.c1) == (1, 1, 2, 2)
    assert merged.media == "assets/tl.jpg"
    assert (merged.zoom, merged.offset_x, merged.offset_y) == (1.0, 0.0, 0.0)
    assert (1, 1) not in project.cells and (2, 2) not in project.cells
    assert (0, 1) in project.cells  # outside cell untouched
    assert project.merged_regions == [merged]


def test_merge_uses_diagonal_when_top_left_empty() -> None:
    project = make_project()
    put_cell(project, 1, 1, "assets/diag.jpg")
    put_cell(project, 0, 1, "assets/row.jpg")
    merged = models.merge_cells(project, 0, 0, 1, 1)
    assert merged is not None and merged.media == "assets/diag.jpg"
    assert project.cells == {}


def test_merge_absorbs_existing_merged_region_inside_selection() -> None:
    project = make_project()
    outer = put_merged(project, 0, 0, 0, 1, "assets/m.jpg")
    put_cell(project, 1, 1, "assets/later.jpg")

    merged = models.merge_cells(project, 0, 0, 1, 1)
    assert merged is not None
    assert merged.media == "assets/m.jpg"  # (0,0) belongs to existing merged region
    assert outer not in project.merged_regions
    assert project.merged_regions == [merged]


def test_merge_rejects_partial_overlap_with_merged_region() -> None:
    project = make_project()
    put_merged(project, 0, 0, 1, 0, "assets/m.jpg")
    put_cell(project, 0, 1, "assets/a.jpg")
    before = project.to_dict()

    assert models.selection_is_mergeable(project, 0, 0, 0, 1) is False
    assert models.merge_cells(project, 0, 0, 0, 1) is None
    assert project.to_dict() == before


def test_merge_requires_at_least_two_cells_and_not_already_merged() -> None:
    project = make_project()
    put_cell(project, 0, 0, "assets/a.jpg")
    assert models.selection_is_mergeable(project, 0, 0, 0, 0) is False
    assert models.merge_cells(project, 0, 0, 0, 0) is None

    merged = models.merge_cells(project, 0, 0, 0, 1)
    assert merged is not None
    # The exact same region cannot be merged again.
    assert models.selection_is_mergeable(project, 0, 0, 0, 1) is False
    assert models.merge_cells(project, 0, 0, 0, 1) is None


def test_unmerge_restores_media_to_top_left_base_cell() -> None:
    project = make_project()
    region = put_merged(project, 1, 0, 2, 1, "assets/pic.jpg")
    region.zoom, region.offset_x, region.offset_y, region.video_start_frame = 2.0, 0.3, 0.1, 12

    models.unmerge_region(project, region)
    assert project.merged_regions == []
    assert list(project.cells.keys()) == [(1, 0)]
    cell = project.cells[(1, 0)]
    assert cell.media == "assets/pic.jpg"
    assert cell.media_type == "image"
    assert (cell.zoom, cell.offset_x, cell.offset_y) == (1.0, 0.0, 0.0)
    assert cell.video_start_frame == 0


def test_unmerge_empty_merged_region_leaves_no_cells() -> None:
    project = make_project()
    region = put_merged(project, 0, 0, 0, 1, media=None)
    region.media_type = None
    models.unmerge_region(project, region)
    assert project.merged_regions == []
    assert project.cells == {}


def test_normalize_selection_expands_merged_regions() -> None:
    project = make_project()
    put_merged(project, 1, 0, 2, 0, "assets/m.jpg")
    # Selecting any constituent cell pulls in the whole merged region.
    assert models.normalize_selection(project, [(1, 0)]) == (1, 0, 2, 0)
    # Rectangle selection that includes the merged region stays a rectangle.
    assert models.normalize_selection(project, [(1, 0), (0, 1)]) is None
    assert models.normalize_selection(project, [(1, 0), (0, 0), (0, 1), (1, 1), (2, 0), (2, 1)]) == (
        0,
        0,
        2,
        1,
    )


# ---------------------------------------------------------------------------
# Multi-file drop traversal
# ---------------------------------------------------------------------------


def bounds(plan) -> list[tuple[int, int, int, int]]:
    return [t.bounds for t in plan.targets]


def test_drop_empty_grid_bottom_to_top_then_next_column(grid: GridMetrics) -> None:
    project = make_project()
    plan = plan_drop(project, grid, 1, 0, 4)
    assert bounds(plan) == [(1, 0, 1, 0), (0, 0, 0, 0), (2, 1, 2, 1), (1, 1, 1, 1)]
    assert plan.overflow == 0
    assert all(not t.merged for t in plan.targets)


def test_drop_wraps_through_all_columns_and_reports_overflow(grid: GridMetrics) -> None:
    project = make_project()
    plan = plan_drop(project, grid, 2, 0, 10)
    assert len(plan.targets) == 9
    assert plan.overflow == 1
    assert bounds(plan) == [
        (2, 0, 2, 0),
        (1, 0, 1, 0),
        (0, 0, 0, 0),
        (2, 1, 2, 1),
        (1, 1, 1, 1),
        (0, 1, 0, 1),
        (2, 2, 2, 2),
        (1, 2, 1, 2),
        (0, 2, 0, 2),
    ]


def test_drop_skips_occupied_cells(grid: GridMetrics) -> None:
    project = make_project()
    put_cell(project, 0, 0, "assets/occupied.jpg")
    plan = plan_drop(project, grid, 1, 0, 4)
    assert bounds(plan) == [
        (1, 0, 1, 0),
        (2, 1, 2, 1),
        (1, 1, 1, 1),
        (0, 1, 0, 1),
    ]
    assert plan.overflow == 0


def test_drop_visits_merged_region_at_bottom_left(grid: GridMetrics) -> None:
    project = make_project()
    put_merged(project, 1, 0, 2, 0, media=None)
    plan = plan_drop(project, grid, 2, 0, 3)
    assert bounds(plan) == [(1, 0, 2, 0), (0, 0, 0, 0), (2, 1, 2, 1)]
    assert plan.targets[0].merged is True


def test_drop_starting_on_top_of_merged_region_visits_it_first(grid: GridMetrics) -> None:
    project = make_project()
    put_merged(project, 1, 0, 2, 0, media=None)
    plan = plan_drop(project, grid, 1, 0, 2)
    assert bounds(plan) == [(1, 0, 2, 0), (0, 0, 0, 0)]
    assert [t.merged for t in plan.targets] == [True, False]


def test_drop_start_column_only_visits_rows_at_or_above_start(
    grid: GridMetrics,
) -> None:
    # In the starting column rows go from r_start upward to 0, so cells below
    # r_start are never visited there; the next column starts at the bottom.
    project = make_project()
    put_merged(project, 1, 0, 2, 0, media=None)
    plan = plan_drop(project, grid, 0, 0, 3)
    assert bounds(plan) == [(0, 0, 0, 0), (2, 1, 2, 1), (1, 1, 1, 1)]


def test_drop_later_column_visits_merged_region_at_bottom_left(
    grid: GridMetrics,
) -> None:
    project = make_project()
    put_merged(project, 0, 1, 1, 1, media=None)
    plan = plan_drop(project, grid, 2, 0, 5)
    assert bounds(plan) == [
        (2, 0, 2, 0),
        (1, 0, 1, 0),
        (0, 0, 0, 0),
        (2, 1, 2, 1),
        (0, 1, 1, 1),
    ]
    assert plan.targets[4].merged is True


def test_drop_right_of_wide_merged_region_never_visits_it(
    grid: GridMetrics,
) -> None:
    # The merged region's bottom-left cell is in column 1, left of c_start=2,
    # so traversal never visits it from later columns.
    project = make_project()
    put_merged(project, 0, 1, 1, 2, media=None)
    plan = plan_drop(project, grid, 2, 2, 2)
    assert bounds(plan) == [(2, 2, 2, 2)]
    assert plan.overflow == 1


def test_drop_skips_occupied_merged_region(grid: GridMetrics) -> None:
    project = make_project()
    put_merged(project, 1, 0, 2, 0, media="assets/m.jpg")
    plan = plan_drop(project, grid, 0, 0, 3)
    assert bounds(plan) == [(0, 0, 0, 0), (2, 1, 2, 1), (1, 1, 1, 1)]


def test_single_file_replaces_occupied_base_cell(grid: GridMetrics) -> None:
    project = make_project()
    put_cell(project, 2, 2, "assets/old.jpg")
    plan = plan_drop(project, grid, 2, 2, 1)
    assert bounds(plan) == [(2, 2, 2, 2)]
    assert plan.overflow == 0


def test_single_file_replaces_occupied_merged_region(grid: GridMetrics) -> None:
    project = make_project()
    put_merged(project, 0, 0, 1, 1, media="assets/m.jpg")
    plan = plan_drop(project, grid, 0, 0, 1)
    assert bounds(plan) == [(0, 0, 1, 1)]
    assert plan.targets[0].merged is True


def test_multi_file_drop_skips_occupied_start_cell(grid: GridMetrics) -> None:
    project = make_project()
    put_cell(project, 2, 2, "assets/old.jpg")
    plan = plan_drop(project, grid, 2, 2, 2)
    assert bounds(plan) == [(1, 2, 1, 2), (0, 2, 0, 2)]


def test_drop_files_into_project_applies_plan(grid: GridMetrics) -> None:
    project = make_project()
    files = [
        ("assets/one.jpg", "image"),
        ("assets/two.mp4", "video"),
        ("assets/three.png", "image"),
    ]
    overflow = drop_files_into_project(project, grid, 2, 2, files)
    assert overflow == 0
    assert project.cells[(2, 2)].media == "assets/one.jpg"
    assert project.cells[(1, 2)].media == "assets/two.mp4"
    assert project.cells[(1, 2)].media_type == "video"
    assert project.cells[(0, 2)].media == "assets/three.png"


def test_drop_out_of_range_start_reports_all_overflow(grid: GridMetrics) -> None:
    project = make_project()
    plan = plan_drop(project, grid, 99, 0, 2)
    assert plan.targets == ()
    assert plan.overflow == 2


def test_drop_zero_files_is_empty_plan(grid: GridMetrics) -> None:
    project = make_project()
    plan = plan_drop(project, grid, 0, 0, 0)
    assert plan.targets == ()
    assert plan.overflow == 0
