"""Tests for deterministic grid math (SPEC.md section 10.1)."""

from __future__ import annotations

import math

import pytest

from collage_tool.core.grid_math import (
    PANEL_HEIGHT,
    PANEL_WIDTH,
    cell_at,
    cell_rect,
    compute_grid,
    page_bounds,
    page_index_at,
    region_rect,
)


def test_spec_example_p20_r7_s010() -> None:
    metrics = compute_grid(20, 7, 0.10)
    assert metrics.cell_height == pytest.approx(587.7551, abs=1e-4)
    assert metrics.cell_width == pytest.approx(881.6327, abs=1e-4)
    assert metrics.gap == pytest.approx(29.3878, abs=1e-4)
    assert metrics.columns == 84
    assert metrics.total_cells == 588
    assert metrics.width == 76800.0
    assert metrics.height == 4800.0
    assert metrics.grid_top == pytest.approx(480.0, abs=1e-6)
    assert metrics.margin_left == pytest.approx(metrics.margin_right)
    assert metrics.margin_bottom == pytest.approx(metrics.gap)


@pytest.mark.parametrize("pages", [1, 2, 20, 50])
@pytest.mark.parametrize("rows", [1, 3, 7, 30])
@pytest.mark.parametrize("header_reserve", [0.0, 0.10, 0.25, 0.50])
def test_grid_formula_invariants(pages: int, rows: int, header_reserve: float) -> None:
    m = compute_grid(pages, rows, header_reserve)
    h_exp = PANEL_HEIGHT * (1.0 - header_reserve) / (1.05 * rows)
    w_exp = 1.5 * h_exp
    g_exp = 0.05 * h_exp
    W = pages * PANEL_WIDTH

    assert m.width == pytest.approx(W)
    assert m.height == pytest.approx(PANEL_HEIGHT)
    assert m.cell_height == pytest.approx(h_exp)
    assert m.cell_width == pytest.approx(w_exp)
    assert m.gap == pytest.approx(g_exp)
    assert m.columns == math.floor((W + g_exp) / (w_exp + g_exp))
    if m.columns == 0:
        # Settings such as pages=1, rows=1 leave no room for a single cell.
        assert m.total_cells == 0
        assert m.grid_width == 0.0
        assert m.margin_left == pytest.approx(W / 2.0)
        assert m.margin_left == pytest.approx(m.margin_right)
        assert m.grid_height == pytest.approx(
            rows * m.cell_height + (rows - 1) * m.gap
        )
        assert m.grid_top == pytest.approx(PANEL_HEIGHT * header_reserve, abs=1e-6)
        return
    assert m.total_cells == rows * m.columns

    assert m.grid_width == pytest.approx(
        m.columns * m.cell_width + (m.columns - 1) * m.gap
    )
    assert m.grid_width <= W + 1e-6
    assert m.margin_left == pytest.approx((W - m.grid_width) / 2.0)
    assert m.margin_left == pytest.approx(m.margin_right)
    assert m.margin_left >= -1e-9

    assert m.grid_height == pytest.approx(rows * m.cell_height + (rows - 1) * m.gap)
    assert m.margin_bottom == pytest.approx(m.gap)
    assert m.grid_top == pytest.approx(PANEL_HEIGHT * header_reserve, abs=1e-6)
    assert m.grid_height + m.margin_bottom + m.grid_top == pytest.approx(PANEL_HEIGHT)


def test_cell_and_region_rectangles() -> None:
    m = compute_grid(2, 3, 0.10)
    assert m.columns == 3

    first = cell_rect(m, 0, 0)
    assert first.x == pytest.approx(m.margin_left)
    assert first.y == pytest.approx(m.grid_top)
    assert first.width == pytest.approx(m.cell_width)
    assert first.height == pytest.approx(m.cell_height)

    r2c1 = cell_rect(m, 2, 1)
    assert r2c1.x == pytest.approx(m.margin_left + 1 * (m.cell_width + m.gap))
    assert r2c1.y == pytest.approx(m.grid_top + 2 * (m.cell_height + m.gap))

    last = cell_rect(m, m.rows - 1, m.columns - 1)
    assert last.right == pytest.approx(m.width - m.margin_right)
    assert last.bottom == pytest.approx(m.height - m.margin_bottom)

    merged = region_rect(m, 0, 0, 1, 1)
    assert merged.width == pytest.approx(2 * m.cell_width + m.gap)
    assert merged.height == pytest.approx(2 * m.cell_height + m.gap)
    # Merged region absorbs the internal gap between (0,0) and (1,1).
    assert merged.x == pytest.approx(first.x)
    assert merged.y == pytest.approx(first.y)
    assert merged.right == pytest.approx(cell_rect(m, 1, 1).right)
    assert merged.bottom == pytest.approx(cell_rect(m, 1, 1).bottom)

    wide = region_rect(m, 1, 0, 1, 2)
    assert wide.width == pytest.approx(3 * m.cell_width + 2 * m.gap)
    assert wide.height == pytest.approx(m.cell_height)


def test_page_helpers_and_cell_at() -> None:
    m = compute_grid(2, 3, 0.10)
    assert page_bounds(m, 0) == (0.0, 3840.0)
    assert page_bounds(m, 1) == (3840.0, 7680.0)
    assert page_index_at(m, 0.0) == 0
    assert page_index_at(m, 3839.9) == 0
    assert page_index_at(m, 3840.0) == 1
    assert page_index_at(m, 99999.0) == 1

    rect = cell_rect(m, 1, 1)
    assert cell_at(m, rect.center_x, rect.center_y) == (1, 1)
    # The middle of a gap between columns is not inside any cell.
    gap_x = rect.right + m.gap / 2.0
    assert cell_at(m, gap_x, rect.center_y) is None
    # The header reserve area is outside the grid.
    assert cell_at(m, rect.center_x, m.grid_top / 2.0) is None
    assert cell_at(m, -10.0, rect.center_y) is None


def test_invalid_parameters() -> None:
    with pytest.raises(ValueError):
        compute_grid(0, 7, 0.1)
    with pytest.raises(ValueError):
        compute_grid(1, 0, 0.1)
    with pytest.raises(ValueError):
        compute_grid(1, 7, -0.1)
    with pytest.raises(ValueError):
        compute_grid(1, 7, 0.51)

    m = compute_grid(1, 2, 0.1)
    with pytest.raises(ValueError):
        cell_rect(m, -1, 0)
    with pytest.raises(ValueError):
        cell_rect(m, 0, m.columns)
    with pytest.raises(ValueError):
        region_rect(m, 1, 0, 0, 0)
    with pytest.raises(ValueError):
        page_bounds(m, 5)
