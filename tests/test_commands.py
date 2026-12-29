"""Undo/redo command tests (SPEC.md section 5.3)."""

from __future__ import annotations

import os
import sys

if (
    sys.platform.startswith("linux")
    and not os.environ.get("DISPLAY")
    and not os.environ.get("WAYLAND_DISPLAY")
):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QUndoStack  # noqa: E402

from collage_tool.core import commands  # noqa: E402
from collage_tool.core.grid_math import compute_grid  # noqa: E402
from collage_tool.core.models import (  # noqa: E402
    Cell,
    MergedRegion,
    Project,
    TextBox,
)
from collage_tool.core.traversal import drop_files_into_project  # noqa: E402


@pytest.fixture
def project():
    project = Project(name="Cmd", pages=2, rows=3, header_reserve=0.10)
    project.cells[(0, 0)] = Cell(r=0, c=0, media="assets/a.png", media_type="image")
    project.cells[(0, 1)] = Cell(
        r=0, c=1, media="assets/b.png", media_type="image", zoom=1.5, offset_x=0.2
    )
    project.merged_regions.append(
        MergedRegion(r0=1, c0=0, r1=2, c1=0, media="assets/c.png", media_type="image")
    )
    return project


@pytest.fixture
def stack():
    return QUndoStack()


def test_set_media_undo_redo_preserves_project_identity(project, stack):
    calls = []
    pushed = commands.do_set_media(
        stack, project, (0, 2, 0, 2), "assets/new.png", "image",
        on_applied=lambda: calls.append("applied"),
    )
    assert pushed is True
    assert stack.count() == 1
    assert stack.undoText() == "Place Media"
    assert project.cells[(0, 2)].media == "assets/new.png"
    assert calls == ["applied"]

    same_object = project
    stack.undo()
    assert project is same_object
    assert (0, 2) not in project.cells
    assert calls == ["applied", "applied"]

    stack.redo()
    assert project is same_object
    assert project.cells[(0, 2)].media == "assets/new.png"
    assert calls == ["applied", "applied", "applied"]


def test_set_media_noop_does_not_push(project, stack):
    before = project.to_dict()
    # Setting identical media on an occupied cell resets crop -> changes state.
    pushed = commands.do_set_media(
        stack, project, (0, 0, 0, 0), "assets/a.png", "image"
    )
    assert pushed is False  # media identical, crop already default
    assert stack.count() == 0
    assert project.to_dict() == before
    # Clearing an already empty region pushes nothing.
    assert commands.do_clear_region(stack, project, 2, 2) is False
    assert stack.count() == 0


def test_clear_region_and_multiple_clear_undo(project, stack):
    assert commands.do_clear_region(stack, project, 1, 0) is True
    merged = project.merged_regions[0]
    assert merged.media is None
    stack.undo()
    assert project.merged_regions[0].media == "assets/c.png"

    # Multi-region clear in a single command.
    pushed = commands.do_clear_regions(
        stack, project, [(0, 0), (0, 1), (2, 0)]
    )
    assert pushed is True
    assert project.cells == {}  # (0,0) and (0,1) removed
    assert stack.count() == 1  # the undone first clear was replaced
    stack.undo()
    assert (0, 0) in project.cells and (0, 1) in project.cells
    assert project.merged_regions[0].media == "assets/c.png"


def test_set_media_replaces_merged_region_content(project, stack):
    pushed = commands.do_set_media(
        stack, project, (1, 0, 2, 0), "assets/d.mp4", "video"
    )
    assert pushed is True
    assert project.merged_regions[0].media == "assets/d.mp4"
    assert project.merged_regions[0].media_type == "video"
    stack.undo()
    assert project.merged_regions[0].media == "assets/c.png"
    assert project.merged_regions[0].media_type == "image"


def test_multidrop_traversal_single_undo(project, stack):
    metrics = compute_grid(project.pages, project.rows, project.header_reserve)
    files = [
        ("assets/x1.png", "image"),
        ("assets/x2.mp4", "video"),
        ("assets/x3.png", "image"),
    ]
    before = project.to_dict()
    pushed, overflow = commands.push_snapshot(
        stack,
        project,
        commands.SetCellMediaCommand,
        lambda: drop_files_into_project(project, metrics, 2, 2, files),
        text="Drop Media",
    )
    assert pushed is True
    assert overflow == 0
    # Starting at bottom row of column 2, going upward: (2,2), (1,2), (0,2).
    assert project.cells[(2, 2)].media == "assets/x1.png"
    assert project.cells[(1, 2)].media == "assets/x2.mp4"
    assert project.cells[(0, 2)].media == "assets/x3.png"
    assert stack.count() == 1
    assert stack.undoText() == "Drop Media"
    stack.undo()
    assert project.to_dict() == before
    stack.redo()
    assert project.cells[(1, 2)].media == "assets/x2.mp4"


def test_swap_regions_undo_and_crop_reset(project, stack):
    metrics = compute_grid(project.pages, project.rows, project.header_reserve)
    # Swap a 1x1 cell (0,1) [zoomed] with merged region (1..2, 0): aspects differ.
    pushed = commands.do_swap_regions(stack, project, metrics, 0, 1, 2, 0)
    assert pushed is True
    # Merged region now owns the zoomed image but crop was reset (aspect differs).
    merged = project.merged_regions[0]
    assert merged.media == "assets/b.png"
    assert merged.zoom == 1.0 and merged.offset_x == 0.0
    assert project.cells[(0, 1)].media == "assets/c.png"
    assert project.cells[(0, 1)].zoom == 1.0

    stack.undo()
    assert project.merged_regions[0].media == "assets/c.png"
    assert project.cells[(0, 1)].media == "assets/b.png"
    assert project.cells[(0, 1)].zoom == 1.5
    assert project.cells[(0, 1)].offset_x == 0.2


def test_set_crop_and_reset(project, stack):
    pushed = commands.do_set_crop(stack, project, 0, 0, 2.0, 0.25, -0.4)
    assert pushed is True
    cell = project.cells[(0, 0)]
    assert (cell.zoom, cell.offset_x, cell.offset_y) == (2.0, 0.25, -0.4)
    # Clamping happens in the model.
    commands.do_set_crop(stack, project, 0, 0, 0.2, 9.0, -9.0)
    cell = project.cells[(0, 0)]
    assert (cell.zoom, cell.offset_x, cell.offset_y) == (1.0, 0.5, -0.5)
    stack.undo()
    cell = project.cells[(0, 0)]
    assert (cell.zoom, cell.offset_x, cell.offset_y) == (2.0, 0.25, -0.4)
    stack.undo()
    cell = project.cells[(0, 0)]
    assert (cell.zoom, cell.offset_x, cell.offset_y) == (1.0, 0.0, 0.0)


def test_set_video_start_frame(project, stack):
    commands.do_set_media(stack, project, (0, 2, 0, 2), "assets/v.mp4", "video")
    stack.push(
        commands.SetVideoStartFrameCommand(
            project, project.to_dict(), project.to_dict()
        )
    )
    stack.undo()  # back to media-only state
    pushed = commands.do_set_start_frame(stack, project, 0, 2, 45)
    assert pushed is True
    assert project.cells[(0, 2)].video_start_frame == 45
    stack.undo()
    assert project.cells[(0, 2)].video_start_frame == 0
    # Not a video -> no-op.
    assert commands.do_set_start_frame(stack, project, 0, 0, 10) is False


def test_merge_and_unmerge_commands(project, stack):
    # Merge (0,0) and (0,1): top-left media (a.png) wins.
    pushed = commands.do_merge_cells(stack, project, 0, 0, 0, 1)
    assert pushed is True
    assert any(
        (m.r0, m.c0, m.r1, m.c1) == (0, 0, 0, 1) and m.media == "assets/a.png"
        for m in project.merged_regions
    )
    assert (0, 0) not in project.cells and (0, 1) not in project.cells

    stack.undo()
    assert (0, 0) in project.cells and (0, 1) in project.cells

    # Not mergeable (already merged single region): nothing pushed.
    count = stack.count()
    assert commands.do_merge_cells(stack, project, 1, 0, 2, 0) is False
    assert stack.count() == count

    # Unmerge the existing merged region.
    pushed = commands.do_unmerge_cells(stack, project, (1, 0, 2, 0))
    assert pushed is True
    assert not any(
        (m.r0, m.c0, m.r1, m.c1) == (1, 0, 2, 0) for m in project.merged_regions
    )
    assert project.cells[(1, 0)].media == "assets/c.png"
    assert project.cells[(1, 0)].zoom == 1.0
    stack.undo()
    assert any(
        (m.r0, m.c0, m.r1, m.c1) == (1, 0, 2, 0) for m in project.merged_regions
    )
    # Missing bounds -> no-op.
    assert commands.do_unmerge_cells(stack, project, (4, 4, 5, 5)) is False


def test_textbox_add_remove_edit_move(project, stack):
    box = TextBox(id="", text="Hello", x=100.0, y=100.0, width=600.0, height=200.0)
    commands.do_add_textbox(stack, project, box)
    assert len(project.text_boxes) == 1
    text_id = project.text_boxes[0].id
    assert text_id == box.id
    stack.undo()
    assert project.text_boxes == []
    stack.redo()
    assert project.text_boxes[0].text == "Hello"

    # Edit merges consecutive edits with the same key into one stack entry.
    count = stack.count()
    assert commands.do_edit_textbox(
        stack, project, text_id, {"text": "Hell"}, merge_key=f"{text_id}:text"
    )
    assert commands.do_edit_textbox(
        stack, project, text_id, {"text": "Hello W"}, merge_key=f"{text_id}:text"
    )
    assert commands.do_edit_textbox(
        stack, project, text_id, {"text": "Hello World"}, merge_key=f"{text_id}:text"
    )
    assert stack.count() == count + 1
    assert project.find_textbox(text_id).text == "Hello World"
    stack.undo()
    assert project.find_textbox(text_id).text == "Hello"
    stack.redo()
    assert project.find_textbox(text_id).text == "Hello World"

    # Different merge key -> separate undo step.
    assert commands.do_edit_textbox(
        stack, project, text_id, {"font_size": 96.0}, merge_key=f"{text_id}:font_size"
    )
    assert stack.count() == count + 2
    assert project.find_textbox(text_id).font_size == 96.0
    # Unsupported field / unchanged value -> no-op.
    assert commands.do_edit_textbox(stack, project, text_id, {"bogus": 1}) is False
    assert commands.do_edit_textbox(stack, project, text_id, {"font_size": 96.0}) is False

    # Move + resize commands via push_applied_snapshot.
    before = commands.snapshot(project)
    tb = project.find_textbox(text_id)
    tb.x, tb.y = 250.0, 300.0
    assert commands.push_applied_snapshot(
        stack, project, commands.MoveTextBoxCommand, before
    )
    assert stack.undoText() == "Move Text Box"
    stack.undo()
    assert (project.find_textbox(text_id).x, project.find_textbox(text_id).y) == (
        100.0,
        100.0,
    )
    stack.redo()
    assert (project.find_textbox(text_id).x, project.find_textbox(text_id).y) == (
        250.0,
        300.0,
    )

    before = commands.snapshot(project)
    tb = project.find_textbox(text_id)
    tb.width, tb.height = 900.0, 350.0
    assert commands.push_applied_snapshot(
        stack, project, commands.ResizeTextBoxCommand, before
    )
    assert stack.undoText() == "Resize Text Box"
    stack.undo()
    assert project.find_textbox(text_id).width == 600.0

    # No change -> no command.
    before = commands.snapshot(project)
    assert (
        commands.push_applied_snapshot(
            stack, project, commands.ResizeTextBoxCommand, before
        )
        is False
    )

    assert commands.do_remove_textbox(stack, project, text_id) is True
    assert project.text_boxes == []
    stack.undo()
    assert project.find_textbox(text_id) is not None
    assert commands.do_remove_textbox(stack, project, "missing-id") is False


def test_background_command(project, stack):
    assert commands.do_set_background(stack, project, "#112233") is True
    assert project.background_hex == "#112233"
    assert commands.do_set_background(stack, project, "#112233") is False
    stack.undo()
    assert project.background_hex == "#0D0F14"
    stack.redo()
    assert project.background_hex == "#112233"


def test_swap_to_empty_cell_removes_emptied_source_cell(project, stack):
    metrics = compute_grid(project.pages, project.rows, project.header_reserve)
    pushed = commands.do_swap_regions(stack, project, metrics, 0, 0, 2, 2)
    assert pushed is True
    # The source cell moved to (2, 2); its old slot is truly empty again (no
    # orphan Cell left behind to suppress empty-cell outlines).
    assert (0, 0) not in project.cells
    assert project.cells[(2, 2)].media == "assets/a.png"
    assert project.cells[(2, 2)].media_type == "image"
    stack.undo()
    assert project.cells[(0, 0)].media == "assets/a.png"
    assert (2, 2) not in project.cells
    stack.redo()
    assert (0, 0) not in project.cells
    assert project.cells[(2, 2)].media == "assets/a.png"


def test_long_undo_redo_sequence_roundtrips(project, stack):
    initial = project.to_dict()
    commands.do_set_media(stack, project, (0, 2, 0, 2), "assets/n.png", "image")
    commands.do_set_crop(stack, project, 0, 0, 1.8, 0.1, -0.2)
    commands.do_merge_cells(stack, project, 0, 0, 0, 1)
    commands.do_set_background(stack, project, "#ABCDEF")
    box = TextBox(text="Note", x=10.0, y=20.0)
    commands.do_add_textbox(stack, project, box)
    commands.do_edit_textbox(
        stack, project, box.id, {"font_size": 80.0}, merge_key=f"{box.id}:size"
    )
    commands.do_unmerge_cells(stack, project, (1, 0, 2, 0))
    final = project.to_dict()
    assert stack.count() == 7

    while stack.canUndo():
        stack.undo()
    assert project.to_dict() == initial

    while stack.canRedo():
        stack.redo()
    assert project.to_dict() == final
