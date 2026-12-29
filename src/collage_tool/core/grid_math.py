"""Deterministic grid and panorama coordinate math (SPEC.md section 3).

All values are expressed in canonical panorama pixels derived from the 4K
export resolution (panel 3840 x 4800) so that the editor and the exporter share
one source of truth.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

PANEL_WIDTH = 3840
PANEL_HEIGHT = 4800
GRID_HEIGHT_FACTOR = 1.05
GAP_FACTOR = 0.05
CELL_ASPECT = 1.5


@dataclass(frozen=True)
class Rect:
    """Axis-aligned rectangle in canonical panorama pixels."""

    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2.0

    @property
    def center_y(self) -> float:
        return self.y + self.height / 2.0

    def intersects_x(self, x0: float, x1: float) -> bool:
        return self.right > x0 and self.x < x1

    def intersects(self, other: "Rect") -> bool:
        return (
            self.right > other.x
            and self.x < other.right
            and self.bottom > other.y
            and self.y < other.bottom
        )

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x < self.right and self.y <= y < self.bottom


@dataclass(frozen=True)
class GridMetrics:
    """Computed grid metrics for a project (SPEC.md section 3.2)."""

    pages: int
    rows: int
    header_reserve: float
    panel_width: int
    panel_height: int
    width: float
    height: float
    cell_height: float
    cell_width: float
    gap: float
    columns: int
    grid_width: float
    grid_height: float
    margin_left: float
    margin_right: float
    margin_bottom: float
    grid_top: float

    @property
    def total_cells(self) -> int:
        return self.rows * self.columns

    @property
    def page_width(self) -> int:
        return self.panel_width

    @property
    def page_height(self) -> int:
        return self.panel_height


def compute_grid(
    pages: int = 20,
    rows: int = 7,
    header_reserve: float = 0.10,
    panel_width: int = PANEL_WIDTH,
    panel_height: int = PANEL_HEIGHT,
) -> GridMetrics:
    """Compute grid metrics from the project parameters (SPEC.md section 3.2)."""
    pages = int(pages)
    rows = int(rows)
    header_reserve = float(header_reserve)
    if pages < 1:
        raise ValueError("pages must be >= 1")
    if rows < 1:
        raise ValueError("rows must be >= 1")
    if not 0.0 <= header_reserve <= 0.5:
        raise ValueError("header_reserve must be within [0.0, 0.5]")

    height = float(panel_height)
    width = float(pages * panel_width)

    cell_height = height * (1.0 - header_reserve) / (GRID_HEIGHT_FACTOR * rows)
    cell_width = CELL_ASPECT * cell_height
    gap = GAP_FACTOR * cell_height

    columns = int(math.floor((width + gap) / (cell_width + gap)))
    if columns > 0:
        grid_width = columns * cell_width + (columns - 1) * gap
    else:
        # Degenerate settings (e.g. pages=1, rows=1) leave no room for a cell.
        grid_width = 0.0
    margin_left = (width - grid_width) / 2.0
    margin_right = margin_left

    margin_bottom = gap
    grid_height = rows * cell_height + (rows - 1) * gap
    grid_top = height - margin_bottom - grid_height

    return GridMetrics(
        pages=pages,
        rows=rows,
        header_reserve=header_reserve,
        panel_width=panel_width,
        panel_height=panel_height,
        width=width,
        height=height,
        cell_height=cell_height,
        cell_width=cell_width,
        gap=gap,
        columns=columns,
        grid_width=grid_width,
        grid_height=grid_height,
        margin_left=margin_left,
        margin_right=margin_right,
        margin_bottom=margin_bottom,
        grid_top=grid_top,
    )


def check_cell(metrics: GridMetrics, r: int, c: int) -> None:
    if not 0 <= r < metrics.rows:
        raise ValueError(f"row {r} out of range [0, {metrics.rows})")
    if not 0 <= c < metrics.columns:
        raise ValueError(f"column {c} out of range [0, {metrics.columns})")


def cell_rect(metrics: GridMetrics, r: int, c: int) -> Rect:
    """Bounding box of base cell (r, c) (SPEC.md section 3.3)."""
    check_cell(metrics, r, c)
    x = metrics.margin_left + c * (metrics.cell_width + metrics.gap)
    y = metrics.grid_top + r * (metrics.cell_height + metrics.gap)
    return Rect(x, y, metrics.cell_width, metrics.cell_height)


def region_rect(
    metrics: GridMetrics, r0: int, c0: int, r1: int, c1: int
) -> Rect:
    """Bounding box of a merged region spanning rows [r0, r1], cols [c0, c1]."""
    if r1 < r0 or c1 < c0:
        raise ValueError("invalid region bounds")
    check_cell(metrics, r0, c0)
    check_cell(metrics, r1, c1)
    x = metrics.margin_left + c0 * (metrics.cell_width + metrics.gap)
    y = metrics.grid_top + r0 * (metrics.cell_height + metrics.gap)
    ncols = c1 - c0 + 1
    nrows = r1 - r0 + 1
    width = ncols * metrics.cell_width + (ncols - 1) * metrics.gap
    height = nrows * metrics.cell_height + (nrows - 1) * metrics.gap
    return Rect(x, y, width, height)


def page_bounds(metrics: GridMetrics, page_index: int) -> tuple[float, float]:
    """Horizontal extent [x0, x1) of a 0-based page (panel)."""
    if not 0 <= page_index < metrics.pages:
        raise ValueError(f"page {page_index} out of range [0, {metrics.pages})")
    x0 = page_index * metrics.panel_width
    return float(x0), float(x0 + metrics.panel_width)


def page_index_at(metrics: GridMetrics, x: float) -> int:
    """Return the 0-based page index containing panorama x (clamped)."""
    idx = int(x // metrics.panel_width)
    return max(0, min(metrics.pages - 1, idx))


def cell_at(metrics: GridMetrics, x: float, y: float) -> tuple[int, int] | None:
    """Return the base cell (r, c) containing panorama point (x, y), or None."""
    if not (0.0 <= x < metrics.width and 0.0 <= y < metrics.height):
        return None
    stride_x = metrics.cell_width + metrics.gap
    stride_y = metrics.cell_height + metrics.gap
    c = int(math.floor((x - metrics.margin_left) / stride_x))
    r = int(math.floor((y - metrics.grid_top) / stride_y))
    if not (0 <= r < metrics.rows and 0 <= c < metrics.columns):
        return None
    rect = cell_rect(metrics, r, c)
    if rect.contains(x, y):
        return r, c
    return None
