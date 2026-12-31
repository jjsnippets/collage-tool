"""Headless Qt UI smoke tests (startup dialog, main window, inspector, export dialog)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

# Headless Qt for CI/sandbox runs on Linux without a display server.
if (
    sys.platform.startswith("linux")
    and not os.environ.get("DISPLAY")
    and not os.environ.get("WAYLAND_DISPLAY")
):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter, QTextCursor, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QDialog, QGroupBox, QToolBar  # noqa: E402

from collage_tool.core import models, project_io  # noqa: E402
from collage_tool.core.grid_math import cell_rect, compute_grid  # noqa: E402
from collage_tool.core.models import Cell, Project  # noqa: E402
from collage_tool.media import importer  # noqa: E402
from collage_tool.rendering.exporter import ExportOptions  # noqa: E402
from collage_tool.ui.export_dialog import (  # noqa: E402
    ExportDialog,
    format_eta,
    format_progress_eta,
    load_export_dir,
)
from collage_tool.ui.inspector import CroppedVideoPreview  # noqa: E402
from collage_tool.ui.main_window import MainWindow, ToolbarSeparator  # noqa: E402
from collage_tool.ui.startup_dialog import (  # noqa: E402
    StartupDialog,
    load_recent_projects,
)

PROJECT_NAME = "Smoke"
IMAGE_SIZE = (600, 400)
IMAGE_COLOR = (200, 80, 40)
EXPORT_PRESET = "ultrafast"
EXPORT_FRAME_COUNT = 2
EXPORT_CRF = 30
EXPORT_TIMEOUT_SECONDS = 120.0
VIDEO_SIZE = (160, 90)
VIDEO_FPS = 24
VIDEO_SECONDS = 2
DROP_OVERFLOW_FILES = 12


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def ui_app(tmp_path_factory):
    settings_root = tmp_path_factory.mktemp("settings")
    for fmt in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):
        QSettings.setPath(fmt, QSettings.Scope.UserScope, str(settings_root))
    from collage_tool.main import create_app

    app = create_app([])
    yield app


def _make_image(
    path: Path, size: tuple[int, int] = IMAGE_SIZE, color=IMAGE_COLOR
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _make_video(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={VIDEO_SIZE[0]}x{VIDEO_SIZE[1]}:rate={VIDEO_FPS}:"
            f"duration={VIDEO_SECONDS}",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture
def window(ui_app, tmp_path):
    project_dir = tmp_path / "proj"
    project_io.ensure_project_dirs(project_dir)
    art = _make_image(tmp_path / "art.png")
    rel = importer.import_file(art, project_dir)
    project = Project(
        name=PROJECT_NAME,
        pages=2,
        rows=3,
        header_reserve=0.1,
        background_hex="#000000",
    )
    project.assets[rel] = importer.describe_asset(project_dir, rel)
    models.set_media_on_target(project, (0, 0, 0, 0), rel, "image")
    project_io.save_project(project, project_dir)
    win = MainWindow(project, project_dir)
    win.show()
    ui_app.processEvents()
    yield win
    win.close()
    ui_app.processEvents()


def _drag(ui_app, widget, start: QPoint, end: QPoint, steps: int = 3) -> None:
    QTest.mousePress(
        widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start
    )
    for step in range(1, steps + 1):
        point = QPoint(
            start.x() + (end.x() - start.x()) * step // steps,
            start.y() + (end.y() - start.y()) * step // steps,
        )
        QTest.mouseMove(widget, point)
        ui_app.processEvents()
    QTest.mouseRelease(
        widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end
    )
    ui_app.processEvents()


def _wheel(ui_app, widget, pos: QPoint, delta: int) -> None:
    event = QWheelEvent(
        QPointF(pos),
        QPointF(widget.mapToGlobal(pos)),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    ui_app.sendEvent(widget, event)
    ui_app.processEvents()


def _select_cell(win: MainWindow, r: int, c: int) -> None:
    win.canvas.selected_text_id = None
    win.canvas.selected_cells = {(r, c)}
    win.canvas._notify_selection_changed()


# ---------------------------------------------------------------------------
# Startup dialog
# ---------------------------------------------------------------------------


def test_startup_dialog_preview_metrics_and_create(ui_app, tmp_path):
    dialog = StartupDialog()
    assert dialog.bg_edit.text() == "#0D0F14"
    dialog.pages_spin.setValue(20)
    dialog.rows_spin.setValue(7)
    dialog.header_spin.setValue(10)
    dialog.bg_edit.setText("#123456")
    ui_app.processEvents()
    assert dialog.metric_labels["columns"].text() == "84"
    assert dialog.metric_labels["cells"].text() == "588"
    expected = compute_grid(20, 7, 0.1)
    assert dialog.metric_labels["cell_size"].text() == (
        f"{expected.cell_width:.1f} × {expected.cell_height:.1f}"
    )
    assert dialog.metric_labels["gap"].text() == f"{expected.gap:.1f}"
    assert dialog.metric_labels["margins"].text() == (
        f"{expected.margin_left:.1f} / {expected.margin_right:.1f}"
    )

    pixmap = dialog.preview.grab()
    assert not pixmap.isNull()
    assert pixmap.width() >= 100 and pixmap.height() >= 100
    before = pixmap.toImage()
    dialog.bg_edit.setText("#FF0000")
    ui_app.processEvents()
    after = dialog.preview.grab().toImage()
    assert before != after  # preview reflects background changes live

    # Degenerate C == 0 case renders without crashing.
    dialog.pages_spin.setValue(1)
    dialog.rows_spin.setValue(1)
    dialog.header_spin.setValue(0)
    ui_app.processEvents()
    assert dialog.metric_labels["columns"].text() == "0"
    assert dialog.metric_labels["cells"].text() == "0"
    assert not dialog.preview.grab().isNull()

    # Create a project through the form.
    dialog.name_edit.setText("PreviewProj")
    target_dir = tmp_path / "created_proj"
    dialog.dir_edit.setText(str(target_dir))
    dialog.pages_spin.setValue(2)
    dialog.rows_spin.setValue(2)
    dialog.header_spin.setValue(5)
    dialog.bg_edit.setText("#0A0B0C")
    dialog.create_btn.click()
    ui_app.processEvents()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.created_project is not None
    assert dialog.created_project.name == "PreviewProj"
    assert dialog.created_project.pages == 2
    assert dialog.created_project.rows == 2
    assert dialog.created_project.header_reserve == pytest.approx(0.05)
    assert dialog.created_project.background_hex == "#0A0B0C"
    assert dialog.created_project_dir == target_dir
    assert project_io.project_file_path(target_dir).exists()
    loaded, _ = project_io.load_project(target_dir)
    assert loaded.name == "PreviewProj"
    assert any(
        Path(p) == project_io.project_file_path(target_dir).resolve()
        for p in load_recent_projects()
    )
    dialog.close()

    # A fresh dialog lists the new project under recent projects.
    dialog2 = StartupDialog()
    assert dialog2.recent_list.count() >= 1
    dialog2.close()


# ---------------------------------------------------------------------------
# Main window + canvas + inspector
# ---------------------------------------------------------------------------


def test_main_window_loads_and_renders_canvas(ui_app, window):
    win = window
    metrics = compute_grid(2, 3, 0.1)
    assert win.windowTitle() == "Collage Tool — Smoke"
    assert win.canvas.metrics.columns == metrics.columns
    assert len(win.canvas._region_items) == 1
    assert win.info_label.text().startswith("No cell selected · ")
    assert "P=" not in win.info_label.text()
    assert "R=" not in win.info_label.text()
    assert "C=" not in win.info_label.text()
    assert (
        f"{metrics.total_cells} cells (1 with media, {metrics.total_cells - 1} empty)"
        in win.info_label.text()
    )
    assert win.page_combo.count() == 2

    # Canvas paints (items, empty outlines, page guides, background).
    view_pixmap = win.canvas.viewport().grab()
    assert not view_pixmap.isNull()
    assert view_pixmap.width() > 100 and view_pixmap.height() > 100
    view_image = view_pixmap.toImage()
    # The pasteboard outside the canvas differs from the project background,
    # which is itself painted inside the page area (here #000000 from fixture).
    corner_rgb = view_image.pixelColor(2, 2).getRgb()[:3]
    assert corner_rgb == (0x22, 0x25, 0x2C)
    empty_rect = cell_rect(metrics, 2, 0)
    empty_view = win.canvas.mapFromScene(
        QPointF(empty_rect.center_x, empty_rect.center_y)
    )
    assert win.canvas.viewport().rect().contains(empty_view)
    canvas_rgb = view_image.pixelColor(empty_view).getRgb()[:3]
    assert canvas_rgb == (0, 0, 0)

    # Selecting the populated cell updates inspector and actions.
    _select_cell(win, 0, 0)
    assert win.info_label.text().startswith("Row 1, Col 1 · ")
    info = win.inspector.cell_info.text()
    assert "art.png" in info
    assert "600 × 400 px" in info
    assert "Image" in info
    assert "Cell (row 1, col 1)" in info
    assert win.inspector.zoom_slider.isEnabled()
    assert win.inspector.replace_btn.isEnabled()
    assert win.inspector.current_tab == "cell"

    # Selecting an empty cell shows an empty-cell message.
    _select_cell(win, 1, 1)
    assert win.info_label.text().startswith("Row 2, Col 2 · ")
    assert "Empty cell (row 2, col 2)" in win.inspector.cell_info.text()
    assert not win.inspector.zoom_slider.isEnabled()

    # Canvas settings tab.
    win.inspector.show_tab("canvas")
    assert "Photos: 1" in win.inspector.project_info.text()
    assert "Videos: 0" in win.inspector.project_info.text()
    models.set_media_on_target(win.project, (1, 0, 1, 0), "photo2.png", "image")
    models.set_media_on_target(win.project, (1, 1, 1, 1), "clip.mp4", "video")
    win.inspector.refresh()
    assert "Photos: 2" in win.inspector.project_info.text()
    assert "Videos: 1" in win.inspector.project_info.text()
    win.inspector.background_field._line.setText("#123456")
    win.inspector.background_field._line.editingFinished.emit()
    ui_app.processEvents()
    assert win.project.background_hex == "#123456"
    win.undo_stack.undo()
    ui_app.processEvents()
    assert win.project.background_hex == "#000000"
    win.set_canvas_background("not-a-color")
    assert win.project.background_hex == "#000000"

    # View toggles stay in sync between toolbar actions and inspector.
    win.set_show_page_guides(False)
    assert win.canvas.show_page_guides is False
    assert win.guides_action.isChecked() is False
    assert win.inspector.page_guides_cb.isChecked() is False
    win.inspector.page_guides_cb.setChecked(True)
    assert win.canvas.show_page_guides is True
    assert win.guides_action.isChecked() is True
    win.set_show_empty_outlines(False)
    assert win.canvas.show_empty_outlines is False
    win.set_snap_enabled(False)
    assert win.canvas.snap_enabled is False
    assert win.snap_action.isChecked() is False
    win.inspector.snap_cb.setChecked(True)
    assert win.canvas.snap_enabled is True


def test_status_bar_shows_selection_row_and_col(ui_app, window):
    win = window
    canvas = win.canvas
    ui_app.processEvents()
    assert "No cell selected" in win.info_label.text()
    assert "P=" not in win.info_label.text()

    _select_cell(win, 0, 1)
    assert win.info_label.text().startswith("Row 1, Col 2 · ")

    canvas.selected_cells = {(0, 0), (0, 1), (1, 0), (1, 1)}
    canvas._notify_selection_changed()
    ui_app.processEvents()
    assert win.info_label.text().startswith("Rows 1–2, Cols 1–2 · ")

    canvas.selected_cells = {(0, 0), (1, 1)}
    canvas._notify_selection_changed()
    ui_app.processEvents()
    assert win.info_label.text().startswith("2 cells selected · ")
    assert "P=" not in win.info_label.text()
    assert "R=" not in win.info_label.text()
    assert "C=" not in win.info_label.text()


def test_missing_media_warning_is_non_modal(ui_app, tmp_path):
    project_dir = tmp_path / "missing_proj"
    project_io.ensure_project_dirs(project_dir)
    project = Project(name="Missing", pages=1, rows=2, header_reserve=0.1)
    project.cells[(0, 0)] = Cell(
        r=0, c=0, media="assets/gone.png", media_type="image"
    )
    project.assets["assets/gone.png"] = models.MediaAsset(
        path="assets/gone.png", media_type="image", width=100, height=100
    )
    project_io.save_project(project, project_dir)
    win = MainWindow(project, project_dir)
    win.show()
    ui_app.processEvents()
    assert win._missing_box is not None
    assert win._missing_box.isModal() is False
    assert "missing" in win._missing_box.text().lower()
    assert not win.canvas.viewport().grab().isNull()
    win._missing_box.close()
    win.close()
    ui_app.processEvents()


def test_toolbar_has_vertical_group_separators(ui_app, window):
    win = window
    ui_app.processEvents()
    toolbar = win.findChild(QToolBar, "main_toolbar")
    assert toolbar is not None
    separators = toolbar.findChildren(ToolbarSeparator)
    assert len(separators) == 6
    for separator in separators:
        assert separator.isVisible()
        assert separator.width() == 13
        assert separator.height() > 0
    actions = toolbar.actions()
    widget_actions = [
        a
        for a in actions
        if isinstance(toolbar.widgetForAction(a), ToolbarSeparator)
    ]
    assert len(widget_actions) == len(separators)
    assert not isinstance(toolbar.widgetForAction(actions[0]), ToolbarSeparator)
    assert actions[0].text().endswith("Open Project…")
    assert actions[-1].text().endswith("Export Videos…")


def test_text_box_inspector_controls_and_undo(ui_app, window):
    win = window
    win.add_text_box()
    ui_app.processEvents()
    tb = win.canvas.selected_textbox()
    assert tb is not None
    assert win.inspector.current_tab == "text"
    assert win.inspector.text_controls.isEnabled()
    assert win.inspector.font_combo.count() > 0

    def current():
        box = win.canvas.selected_textbox()
        assert box is not None
        return box

    # Text typing merges consecutive edits into one undo command.
    base_index = win.undo_stack.index()
    win.inspector.text_edit.setPlainText("Hello\nWorld")
    win.inspector.text_edit.moveCursor(QTextCursor.MoveOperation.End)
    ui_app.processEvents()
    win.inspector.text_edit.insertPlainText("!")
    ui_app.processEvents()
    assert current().text == "Hello\nWorld!"
    assert win.undo_stack.index() == base_index + 1

    win.inspector.bold_cb.setChecked(True)
    win.inspector.italic_cb.setChecked(True)
    win.inspector.underline_cb.setChecked(True)
    win.inspector.strikeout_cb.setChecked(True)
    box = current()
    assert box.bold and box.italic and box.underline and box.strikeout

    win.inspector.font_size_spin.setValue(96.0)
    assert current().font_size == pytest.approx(96.0)

    win.inspector.text_color._line.setText("#112233")
    win.inspector.text_color._line.editingFinished.emit()
    assert current().color == "#112233"
    win.inspector.text_opacity.setValue(50)
    assert current().opacity == pytest.approx(0.5)
    opacity_labels = win.inspector.text_opacity.parentWidget().findChildren(
        type(win.inspector.zoom_label)
    )
    assert opacity_labels and opacity_labels[0].text() == "50%"

    win.inspector.gradient_group.setChecked(True)
    win.inspector.gradient_color._line.setText("#AABBCC")
    win.inspector.gradient_color._line.editingFinished.emit()
    win.inspector.gradient_angle.setValue(45.0)
    win.inspector.gradient_opacity.setValue(80)
    box = current()
    assert box.gradient_enabled is True
    assert box.gradient_color == "#AABBCC"
    assert box.gradient_angle == pytest.approx(45.0)
    assert box.gradient_opacity == pytest.approx(0.8)

    win.inspector.outline_group.setChecked(True)
    win.inspector.outline_size.setValue(6.0)
    win.inspector.outline_color._line.setText("#FF00FF")
    win.inspector.outline_color._line.editingFinished.emit()
    win.inspector.outline_opacity.setValue(70)
    box = current()
    assert box.outline_enabled is True
    assert box.outline_size == pytest.approx(6.0)
    assert box.outline_color == "#FF00FF"
    assert box.outline_opacity == pytest.approx(0.7)

    win.inspector.bg_color._line.setText("#FFAA00")
    win.inspector.bg_color._line.editingFinished.emit()
    win.inspector.bg_opacity.setValue(25)
    box = current()
    assert box.background_color == "#FFAA00"
    assert box.background_opacity == pytest.approx(0.25)

    win.inspector.h_align_combo.setCurrentIndex(
        win.inspector.h_align_combo.findData("center")
    )
    win.inspector.v_align_combo.setCurrentIndex(
        win.inspector.v_align_combo.findData("bottom")
    )
    win.inspector.custom_extents_cb.setChecked(True)
    win.inspector.width_spin.setValue(1200.0)
    win.inspector.height_spin.setValue(333.0)
    win.inspector.word_wrap_cb.setChecked(False)
    box = current()
    assert box.h_align == "center" and box.v_align == "bottom"
    assert box.custom_extents is True
    assert box.width == pytest.approx(1200.0)
    assert box.height == pytest.approx(333.0)
    assert box.word_wrap is False

    win.inspector.spacing_mode_combo.setCurrentIndex(
        win.inspector.spacing_mode_combo.findData("condensed")
    )
    win.inspector.spacing_spin.setValue(2.5)
    box = current()
    assert box.letter_spacing_mode == "condensed"
    assert box.letter_spacing_pt == pytest.approx(2.5)

    # Refreshing from the model keeps widgets in sync.
    win.inspector.refresh()
    assert win.inspector.text_edit.toPlainText() == "Hello\nWorld!"
    assert win.inspector.h_align_combo.currentData() == "center"
    assert win.inspector.v_align_combo.currentData() == "bottom"
    assert win.inspector.spacing_spin.value() == pytest.approx(2.5)
    assert win.inspector.outline_size.value() == pytest.approx(6.0)
    assert win.inspector.custom_extents_cb.isChecked() is True

    # Delete button removes the text box; undo brings it back.
    text_id = box.id
    win.inspector.delete_text_btn.click()
    ui_app.processEvents()
    assert win.project.find_textbox(text_id) is None
    assert win.canvas.selected_text_id is None
    win.undo_stack.undo()
    ui_app.processEvents()
    assert win.project.find_textbox(text_id) is not None


def test_canvas_text_drag_resize_snap_and_delete(ui_app, window):
    win = window
    canvas = win.canvas
    win.add_text_box()
    ui_app.processEvents()
    win.edit_selected_textbox(
        {"x": 600.0, "y": 800.0, "width": 800.0, "height": 200.0, "text": "Drag"}
    )
    ui_app.processEvents()
    tb = canvas.selected_textbox()
    assert tb is not None
    metrics = canvas.metrics
    row_bottom = metrics.grid_top + metrics.cell_height
    drag_px = 6.0
    dy_scene = drag_px / canvas._view_scale()
    # Start with the bottom edge dy_scene below row 0's bottom minus 5 px, so
    # after dragging down 6 screen px the bottom is ~5 scene px from the snap target.
    initial_y = row_bottom - 200.0 - dy_scene + 5.0
    win.edit_selected_textbox({"x": 600.0, "y": initial_y})
    ui_app.processEvents()
    tb = canvas.selected_textbox()
    center_scene = QPointF(tb.x + tb.width / 2.0, tb.y + tb.height / 2.0)
    start_view = canvas.mapFromScene(center_scene)
    before_index = win.undo_stack.index()
    QTest.mousePress(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        start_view,
    )
    QTest.mouseMove(canvas.viewport(), start_view + QPoint(0, 3))
    QTest.mouseMove(canvas.viewport(), start_view + QPoint(0, 4))
    QTest.mouseMove(canvas.viewport(), start_view + QPoint(0, 5))
    QTest.mouseMove(canvas.viewport(), start_view + QPoint(0, 6))
    ui_app.processEvents()
    assert ("h", row_bottom) in canvas._text_guides
    QTest.mouseRelease(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        start_view + QPoint(0, 6),
    )
    ui_app.processEvents()
    tb = canvas.selected_textbox()
    assert tb.y + tb.height == pytest.approx(row_bottom, abs=1e-6)
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(win.undo_stack.index() - 1).text() == "Move Text Box"
    moved_y = tb.y
    win.undo_stack.undo()
    ui_app.processEvents()
    assert canvas.selected_textbox().y == pytest.approx(initial_y)
    win.undo_stack.redo()
    ui_app.processEvents()
    assert canvas.selected_textbox().y == pytest.approx(moved_y)

    # Resize via the bottom-right handle.
    tb = canvas.selected_textbox()
    handle = canvas._text_handle_rect(tb.id)
    assert handle is not None
    handle_view = canvas.mapFromScene(handle.center())
    before_index = win.undo_stack.index()
    _drag(ui_app, canvas.viewport(), handle_view, handle_view + QPoint(30, 15))
    tb = canvas.selected_textbox()
    assert tb.width > 800.0 and tb.height > 200.0
    assert win.undo_stack.index() == before_index + 1
    assert (
        win.undo_stack.command(win.undo_stack.index() - 1).text() == "Resize Text Box"
    )

    # Delete key removes the selected text box.
    QTest.keyClick(canvas, Qt.Key.Key_Delete)
    ui_app.processEvents()
    assert win.project.find_textbox(tb.id) is None

    # Wheel zoom scales the view.
    scale_before = canvas.transform().m11()
    _wheel(ui_app, canvas.viewport(), canvas.viewport().rect().center(), 120)
    assert canvas.transform().m11() > scale_before


def test_text_box_copy_paste_duplicates_content_and_formatting(ui_app, window):
    win = window
    canvas = win.canvas
    ui_app.clipboard().clear()
    ui_app.processEvents()
    assert win.paste_text_action.isEnabled() is False

    win.add_text_box()
    ui_app.processEvents()
    win.edit_selected_textbox(
        {
            "text": "Copy me",
            "x": 200.0,
            "y": 400.0,
            "width": 900.0,
            "height": 250.0,
            "font_size": 72.0,
            "bold": True,
            "italic": True,
            "underline": True,
            "strikeout": True,
            "color": "#123456",
            "opacity": 0.75,
            "gradient_enabled": True,
            "gradient_color": "#ABCDEF",
            "gradient_opacity": 0.6,
            "gradient_angle": 30.0,
            "outline_enabled": True,
            "outline_size": 5.0,
            "outline_color": "#FEDCBA",
            "outline_opacity": 0.9,
            "background_color": "#112233",
            "background_opacity": 0.4,
            "h_align": "center",
            "v_align": "bottom",
            "custom_extents": True,
            "word_wrap": False,
            "letter_spacing_mode": "expanded",
            "letter_spacing_pt": 3.5,
        }
    )
    ui_app.processEvents()
    source = canvas.selected_textbox()
    assert source is not None
    source_id = source.id
    source_snapshot = source.to_dict()

    assert win.copy_text_action.isEnabled() is True
    assert win.copy_selected_textbox() is True
    ui_app.processEvents()
    assert win.paste_text_action.isEnabled() is True

    before_index = win.undo_stack.index()
    assert win.paste_textbox() is True
    ui_app.processEvents()
    assert len(win.project.text_boxes) == 2
    pasted = canvas.selected_textbox()
    assert pasted is not None
    assert pasted.id != source_id
    assert pasted.text == "Copy me"
    assert pasted.x == pytest.approx(source_snapshot["x"] + 24.0)
    assert pasted.y == pytest.approx(source_snapshot["y"] + 24.0)
    for field in models.TextBoxFields:
        if field in {"id", "x", "y"}:
            continue
        assert getattr(pasted, field) == source_snapshot[field]
    assert win.project.find_textbox(source_id).to_dict() == source_snapshot
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(before_index).text() == "Add Text Box"
    assert win.inspector.current_tab == "text"

    pasted_id = pasted.id
    win.undo_stack.undo()
    ui_app.processEvents()
    assert win.project.find_textbox(pasted_id) is None
    assert win.project.find_textbox(source_id) is not None
    win.undo_stack.redo()
    ui_app.processEvents()
    assert win.project.find_textbox(pasted_id) is not None

    # Ctrl+C / Ctrl+V on the focused canvas use the same copy/paste actions.
    canvas.select_text(source_id)
    ui_app.processEvents()
    ui_app.clipboard().clear()
    ui_app.processEvents()
    assert win.paste_text_action.isEnabled() is False
    canvas.setFocus()
    ui_app.processEvents()
    QTest.keyClick(canvas, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    ui_app.processEvents()
    assert win.paste_text_action.isEnabled() is True
    QTest.keyClick(canvas, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    ui_app.processEvents()
    assert len(win.project.text_boxes) == 3
    assert canvas.selected_textbox() is not None


def test_text_box_format_painter_applies_style_and_esc_cancels(ui_app, window):
    win = window
    canvas = win.canvas
    win.add_text_box()
    ui_app.processEvents()
    win.edit_selected_textbox(
        {
            "text": "Source",
            "x": 200.0,
            "y": 350.0,
            "width": 700.0,
            "height": 160.0,
            "font_size": 88.0,
            "bold": True,
            "italic": True,
            "underline": True,
            "color": "#00FF00",
            "background_color": "#112233",
            "background_opacity": 0.5,
            "h_align": "center",
            "v_align": "bottom",
            "custom_extents": True,
            "word_wrap": False,
            "letter_spacing_mode": "expanded",
            "letter_spacing_pt": 4.0,
        }
    )
    ui_app.processEvents()
    source = canvas.selected_textbox()
    assert source is not None
    source_id = source.id
    source_snapshot = source.to_dict()

    win.add_text_box()
    ui_app.processEvents()
    win.edit_selected_textbox(
        {
            "text": "Target",
            "x": 300.0,
            "y": 1800.0,
            "width": 500.0,
            "height": 120.0,
            "font_size": 28.0,
            "bold": False,
            "italic": False,
            "underline": False,
            "color": "#FFFFFF",
            "background_opacity": 0.0,
            "h_align": "left",
            "v_align": "top",
            "custom_extents": False,
            "word_wrap": True,
            "letter_spacing_mode": "normal",
            "letter_spacing_pt": 0.0,
        }
    )
    ui_app.processEvents()
    target = canvas.selected_textbox()
    assert target is not None
    target_id = target.id
    target_position = (target.x, target.y)
    before_snapshot = target.to_dict()

    canvas.select_text(source_id)
    ui_app.processEvents()
    assert win.format_painter_action.isEnabled() is True
    win.format_painter_action.trigger()
    ui_app.processEvents()
    assert win.format_painter_action.isChecked() is True
    assert canvas.format_painter_active is True
    assert win.format_painter_action.isEnabled() is True

    # Clicking the source box keeps the painter armed; clicking the target applies.
    source_center = QPointF(
        source_snapshot["x"] + source_snapshot["width"] / 2.0,
        source_snapshot["y"] + source_snapshot["height"] / 2.0,
    )
    QTest.mouseClick(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        canvas.mapFromScene(source_center),
    )
    ui_app.processEvents()
    assert win.format_painter_action.isChecked() is True
    assert canvas.format_painter_active is True

    before_index = win.undo_stack.index()
    target_center = QPointF(
        before_snapshot["x"] + before_snapshot["width"] / 2.0,
        before_snapshot["y"] + before_snapshot["height"] / 2.0,
    )
    QTest.mouseClick(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        canvas.mapFromScene(target_center),
    )
    ui_app.processEvents()
    applied = win.project.find_textbox(target_id)
    assert applied is not None
    assert applied.text == "Target"
    assert (applied.x, applied.y) == pytest.approx(target_position)
    for field in models.TextBoxFields:
        if field in {"id", "text", "x", "y"}:
            continue
        assert getattr(applied, field) == source_snapshot[field]
    assert win.project.find_textbox(source_id).to_dict() == source_snapshot
    assert canvas.selected_text_id == target_id
    assert win.inspector.current_tab == "text"
    assert win.format_painter_action.isChecked() is False
    assert canvas.format_painter_active is False
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(before_index).text() == "Format Painter"

    win.undo_stack.undo()
    ui_app.processEvents()
    undone = win.project.find_textbox(target_id)
    assert undone is not None
    for field in models.TextBoxFields:
        assert getattr(undone, field) == before_snapshot[field]
    win.undo_stack.redo()
    ui_app.processEvents()
    reapplied = win.project.find_textbox(target_id)
    assert reapplied is not None
    assert reapplied.font_size == pytest.approx(88.0)
    assert reapplied.color == "#00FF00"

    # Escape cancels the armed painter without clearing the current selection.
    canvas.select_text(source_id)
    ui_app.processEvents()
    win.format_painter_action.trigger()
    ui_app.processEvents()
    assert win.format_painter_action.isChecked() is True
    assert canvas.format_painter_active is True
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    ui_app.processEvents()
    assert win.format_painter_action.isChecked() is False
    assert canvas.format_painter_active is False
    assert canvas.selected_text_id == source_id


def test_canvas_multi_text_select_move_edit_and_delete(ui_app, window):
    win = window
    canvas = win.canvas

    def add_box(text: str, x: float, y: float, font_size: float) -> str:
        win.add_text_box()
        ui_app.processEvents()
        win.edit_selected_textbox(
            {
                "text": text,
                "x": x,
                "y": y,
                "width": 500.0,
                "height": 220.0,
                "font_size": font_size,
            }
        )
        ui_app.processEvents()
        box = canvas.selected_textbox()
        assert box is not None
        return box.id

    a_id = add_box("A", 700.0, 700.0, 30.0)
    b_id = add_box("B", 1400.0, 700.0, 40.0)
    c_id = add_box("C", 2100.0, 700.0, 50.0)
    all_ids = {a_id, b_id, c_id}

    def click_box(text_id: str, modifier=Qt.KeyboardModifier.NoModifier) -> None:
        box = win.project.find_textbox(text_id)
        assert box is not None
        center = QPointF(box.x + box.width / 2.0, box.y + box.height / 2.0)
        QTest.mouseClick(
            canvas.viewport(),
            Qt.MouseButton.LeftButton,
            modifier,
            canvas.mapFromScene(center),
        )
        ui_app.processEvents()

    canvas.select_text(a_id)
    ui_app.processEvents()
    click_box(b_id, Qt.KeyboardModifier.ShiftModifier)
    assert canvas.selected_text_ids == {a_id, b_id}
    assert canvas.selected_text_id == b_id
    click_box(c_id, Qt.KeyboardModifier.ControlModifier)
    assert canvas.selected_text_ids == all_ids
    assert len(canvas.selected_textboxes()) == 3
    assert win.inspector.current_tab == "text"
    assert win.inspector.delete_text_btn.text() == "Delete Text Boxes"

    # Ctrl/Shift-click toggles an already selected box out and back in.
    click_box(b_id, Qt.KeyboardModifier.ControlModifier)
    assert canvas.selected_text_ids == {a_id, c_id}
    click_box(b_id, Qt.KeyboardModifier.ShiftModifier)
    assert canvas.selected_text_ids == all_ids

    # Dragging one selected box moves every selected box by the same offset.
    win.set_snap_enabled(False)
    origin = {tb.id: (tb.x, tb.y) for tb in win.project.text_boxes}
    a = win.project.find_textbox(a_id)
    assert a is not None
    start_scene = QPointF(a.x + a.width / 2.0, a.y + a.height / 2.0)
    start_view = canvas.mapFromScene(start_scene)
    before_index = win.undo_stack.index()
    _drag(ui_app, canvas.viewport(), start_view, start_view + QPoint(40, 24))
    assert canvas.selected_text_ids == all_ids
    moved = {tb.id: (tb.x, tb.y) for tb in win.project.text_boxes}
    dx = moved[a_id][0] - origin[a_id][0]
    dy = moved[a_id][1] - origin[a_id][1]
    assert abs(dx) > 1.0 and abs(dy) > 1.0
    for tid in all_ids:
        assert moved[tid][0] - origin[tid][0] == pytest.approx(dx)
        assert moved[tid][1] - origin[tid][1] == pytest.approx(dy)
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(before_index).text() == "Move Text Boxes"
    win.undo_stack.undo()
    ui_app.processEvents()
    for tid in all_ids:
        box = win.project.find_textbox(tid)
        assert (box.x, box.y) == pytest.approx(origin[tid])
    win.undo_stack.redo()
    ui_app.processEvents()
    for tid in all_ids:
        box = win.project.find_textbox(tid)
        assert (box.x, box.y) == pytest.approx(moved[tid])

    # Editing an inspector field applies to all selected boxes in one command.
    canvas.select_text(a_id)
    canvas.select_text(b_id, additive=True)
    canvas.select_text(c_id, additive=True)
    ui_app.processEvents()
    assert canvas.selected_text_ids == all_ids
    before_index = win.undo_stack.index()
    win.inspector.font_size_spin.setValue(55.0)
    ui_app.processEvents()
    win.inspector.font_size_spin.setValue(60.0)
    ui_app.processEvents()
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(before_index).text() == "Edit Text Boxes"
    for tid in all_ids:
        assert win.project.find_textbox(tid).font_size == pytest.approx(60.0)
    win.undo_stack.undo()
    ui_app.processEvents()
    assert win.project.find_textbox(a_id).font_size == pytest.approx(30.0)
    assert win.project.find_textbox(b_id).font_size == pytest.approx(40.0)
    assert win.project.find_textbox(c_id).font_size == pytest.approx(50.0)
    win.undo_stack.redo()
    ui_app.processEvents()
    assert win.project.find_textbox(a_id).font_size == pytest.approx(60.0)

    win.inspector.bold_cb.setChecked(True)
    ui_app.processEvents()
    for tid in all_ids:
        assert win.project.find_textbox(tid).bold is True

    # Copy/paste duplicates the whole selection with one shared offset.
    ui_app.clipboard().clear()
    ui_app.processEvents()
    assert win.copy_selected_textbox() is True
    ui_app.processEvents()
    assert win.paste_text_action.isEnabled() is True
    originals = list(win.project.text_boxes)
    before_index = win.undo_stack.index()
    assert win.paste_textbox() is True
    ui_app.processEvents()
    assert len(win.project.text_boxes) == 6
    pasted = list(win.project.text_boxes[3:])
    assert canvas.selected_text_ids == {box.id for box in pasted}
    for original, copy_box in zip(originals, pasted):
        assert copy_box.id != original.id
        assert copy_box.text == original.text
        assert copy_box.x == pytest.approx(original.x + 24.0)
        assert copy_box.y == pytest.approx(original.y + 24.0)
        assert copy_box.font_size == pytest.approx(original.font_size)
        assert copy_box.bold is True
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(before_index).text() == "Add Text Boxes"
    win.undo_stack.undo()
    ui_app.processEvents()
    assert len(win.project.text_boxes) == 3
    win.undo_stack.redo()
    ui_app.processEvents()
    assert len(win.project.text_boxes) == 6
    win.undo_stack.undo()
    ui_app.processEvents()
    assert len(win.project.text_boxes) == 3

    # Clicking a member of a multi-selection without dragging collapses it.
    click_box(a_id)
    assert canvas.selected_text_ids == {a_id}

    # Delete removes every selected box in one undoable command.
    canvas.select_text(a_id)
    canvas.select_text(b_id, additive=True)
    canvas.select_text(c_id, additive=True)
    ui_app.processEvents()
    before_index = win.undo_stack.index()
    QTest.keyClick(canvas, Qt.Key.Key_Delete)
    ui_app.processEvents()
    assert win.project.text_boxes == []
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(before_index).text() == "Delete Text Boxes"
    win.undo_stack.undo()
    ui_app.processEvents()
    assert [tb.text for tb in win.project.text_boxes] == ["A", "B", "C"]


def test_crop_mode_pan_wheel_outside_commit_and_reset(ui_app, window):
    win = window
    canvas = win.canvas
    metrics = canvas.metrics
    _select_cell(win, 0, 0)
    ui_app.processEvents()
    assert win.inspector.current_tab == "cell"
    base_index = win.undo_stack.index()

    win.inspector.edit_crop_btn.click()
    ui_app.processEvents()
    assert canvas.crop_mode_active
    assert canvas.crop_key == (0, 0, 0, 0)
    assert win.inspector.edit_crop_btn.text().startswith("Finish Crop")
    assert "Crop Mode" in win.status_label.text()

    cell = win.project.cells[(0, 0)]
    cell_center_scene = QPointF(
        metrics.margin_left + metrics.cell_width / 2.0,
        metrics.grid_top + metrics.cell_height / 2.0,
    )
    cell_center_view = canvas.mapFromScene(cell_center_scene)
    _wheel(ui_app, canvas.viewport(), cell_center_view, 120)
    cell = win.project.cells[(0, 0)]
    assert cell.zoom > 1.0
    zoomed = cell.zoom

    # Pan inside the cell changes offsets once zoomed in.
    win.preview_selected_crop(zoom=2.0)
    _drag(ui_app, canvas.viewport(), cell_center_view, cell_center_view + QPoint(15, 10))
    cell = win.project.cells[(0, 0)]
    assert abs(cell.offset_x) > 1e-6 or abs(cell.offset_y) > 1e-6
    # Still in crop mode (no command pushed yet).
    assert canvas.crop_mode_active
    assert win.undo_stack.index() == base_index

    # Clicking outside the grid exits crop mode and pushes one crop command.
    outside_view = canvas.mapFromScene(QPointF(5.0, 5.0))
    QTest.mouseClick(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        outside_view,
    )
    ui_app.processEvents()
    assert not canvas.crop_mode_active
    assert win.undo_stack.index() == base_index + 1
    command = win.undo_stack.command(win.undo_stack.index() - 1)
    assert command.text() == "Crop Cell"
    final_zoom = win.project.cells[(0, 0)].zoom
    assert final_zoom == pytest.approx(2.0)

    win.undo_stack.undo()
    ui_app.processEvents()
    cell = win.project.cells[(0, 0)]
    assert cell.zoom == pytest.approx(1.0)
    assert cell.offset_x == pytest.approx(0.0)
    assert cell.offset_y == pytest.approx(0.0)
    win.undo_stack.redo()
    ui_app.processEvents()
    assert win.project.cells[(0, 0)].zoom == pytest.approx(final_zoom)
    assert zoomed > 1.0

    # Inspector zoom slider does live preview and commits on release.
    _select_cell(win, 0, 0)
    ui_app.processEvents()
    before_index = win.undo_stack.index()
    win.inspector._on_zoom_pressed()
    win.inspector._on_zoom_moved(300)
    assert win.project.cells[(0, 0)].zoom == pytest.approx(3.0)
    assert win.undo_stack.index() == before_index
    win.inspector._on_zoom_released()
    ui_app.processEvents()
    assert win.undo_stack.index() == before_index + 1
    assert win.undo_stack.command(win.undo_stack.index() - 1).text() == "Crop Cell"

    # Reset button pushes a crop reset command that undo can restore.
    prev_zoom = win.project.cells[(0, 0)].zoom
    win.inspector.reset_crop_btn.click()
    ui_app.processEvents()
    cell = win.project.cells[(0, 0)]
    assert cell.zoom == pytest.approx(1.0)
    assert cell.offset_x == pytest.approx(0.0)
    assert cell.offset_y == pytest.approx(0.0)
    win.undo_stack.undo()
    ui_app.processEvents()
    assert win.project.cells[(0, 0)].zoom == pytest.approx(prev_zoom)


def test_merge_unmerge_and_multi_file_drop_overflow(ui_app, window, tmp_path):
    win = window
    _select_cell(win, 1, 0)
    win.canvas.selected_cells = {(1, 0), (1, 1)}
    win.canvas._notify_selection_changed()
    ui_app.processEvents()
    assert win.merge_action.isEnabled()
    assert win.inspector.merge_btn.isEnabled()
    win.merge_selection()
    ui_app.processEvents()
    assert len(win.project.merged_regions) == 1
    assert win.merge_action.isEnabled() is False
    assert win.unmerge_action.isEnabled()
    assert "Merged cells rows 2–2, columns 1–2" in win.status_label.text()
    _select_cell(win, 1, 0)
    assert (
        "Empty merged region rows 2–2, cols 1–2"
        in win.inspector.cell_info.text()
    )
    assert win.unmerge_action.isEnabled()
    win.unmerge_selected()
    ui_app.processEvents()
    assert len(win.project.merged_regions) == 0

    # Drop more files than the remaining empty cells.
    files = [
        _make_image(tmp_path / f"drop_{i:02d}.png", size=(60, 40), color=(i, i, i))
        for i in range(DROP_OVERFLOW_FILES)
    ]
    metrics = win.canvas.metrics
    occupied_before = sum(1 for cell in win.project.cells.values() if cell.media)
    before_index = win.undo_stack.index()
    win.handle_files_dropped(files, 0, 0)
    ui_app.processEvents()
    # Dropping at (0, 0) skips the occupied start cell and fills rows upward
    # in every later column: (C - 1) columns * R rows are available.
    available = (metrics.columns - 1) * metrics.rows
    expected_overflow = DROP_OVERFLOW_FILES - available
    assert expected_overflow > 0
    placed = sum(1 for cell in win.project.cells.values() if cell.media)
    assert placed == occupied_before + available
    assert f"{expected_overflow} file(s) could not fit" in win.status_label.text()
    assert win.undo_stack.index() == before_index + 1
    assert (
        win.undo_stack.command(win.undo_stack.index() - 1).text() == "Drop Media"
    )
    win.undo_stack.undo()
    ui_app.processEvents()
    remaining = sum(1 for cell in win.project.cells.values() if cell.media)
    assert remaining == occupied_before


def test_video_cell_inspector_controls(ui_app, window, tmp_path):
    win = window
    clip = _make_video(tmp_path / "clip.mp4")
    win.handle_files_dropped([clip], 2, 1)
    ui_app.processEvents()
    cell = win.project.cells.get((2, 1))
    assert cell is not None and cell.media_type == "video"
    _select_cell(win, 2, 1)
    ui_app.processEvents()
    ins = win.inspector
    assert ins.video_group.isHidden() is False
    assert "clip.mp4" in ins.video_info.text()
    assert ins.start_frame_spin.maximum() >= 55
    assert "freeze" in ins.video_warning.text().lower()

    ins.start_frame_spin.setValue(15)
    ui_app.processEvents()
    assert win.project.cells[(2, 1)].video_start_frame == 15
    assert ins.timecode_edit.text() == "00:00.500"
    assert "freeze" in ins.video_warning.text().lower()

    ins.timecode_edit.setText("00:01.000")
    ins._on_timecode_edited()
    ui_app.processEvents()
    assert win.project.cells[(2, 1)].video_start_frame == 30
    assert ins.start_frame_spin.value() == 30
    assert "1.00 s" in ins.video_warning.text()
    assert "freeze" in ins.video_warning.text().lower()

    ins._on_start_slider_pressed()
    ins.start_slider.setValue(45)
    ins._on_start_slider_released()
    ui_app.processEvents()
    assert win.project.cells[(2, 1)].video_start_frame == 45
    assert ins.timecode_edit.text() == "00:01.500"

    # Invalid timecode reverts to the current value.
    ins.timecode_edit.setText("not-a-time")
    ins._on_timecode_edited()
    assert win.project.cells[(2, 1)].video_start_frame == 45

    # Preview player (or graceful fallback on systems without multimedia).
    if ins._video_preview_failed:
        assert "unavailable" in ins.video_placeholder.text().lower()
    else:
        assert ins._video_player is not None
        ins.play_btn.setChecked(True)
        ui_app.processEvents()
        time.sleep(0.05)
        ui_app.processEvents()
        ins.play_btn.setChecked(False)
        ui_app.processEvents()

    # Undo restores the previous start frame.
    win.undo_stack.undo()
    ui_app.processEvents()
    assert win.project.cells[(2, 1)].video_start_frame == 30

    # Selecting an image cell hides the video group.
    _select_cell(win, 0, 0)
    ui_app.processEvents()
    assert ins.video_group.isHidden() is True


def test_video_preview_crops_to_selected_region(ui_app, window, tmp_path):
    win = window
    clip = _make_video(tmp_path / "crop_clip.mp4")
    win.handle_files_dropped([clip], 2, 1)
    ui_app.processEvents()
    _select_cell(win, 2, 1)
    ui_app.processEvents()
    ins = win.inspector
    if not ins._video_preview_failed:
        widget = ins._video_widget
        assert widget is not None
        assert widget is ins.video_preview
        assert isinstance(widget, CroppedVideoPreview)
        metrics = win.canvas.metrics
        rect = cell_rect(metrics, 2, 1)
        aspect = rect.width / rect.height
        assert widget.aspect_ratio() == pytest.approx(aspect)
        assert widget.width() / widget.height() == pytest.approx(aspect, rel=0.03)
        assert widget.height() <= 190
        assert widget.width() <= 300
        win.preview_crop(1.5, 0.2, -0.25)
        ui_app.processEvents()
        assert widget.zoom == pytest.approx(1.5)
        assert widget.offset_x == pytest.approx(0.2)
        assert widget.offset_y == pytest.approx(-0.25)

        # The preview fills the inspector width and follows panel resizes
        # while preserving the selected cell's aspect ratio.
        host_rect = ins.video_host.geometry()
        assert widget.x() == host_rect.x()
        assert widget.width() == host_rect.width()
        assert widget.height() == round(widget.width() / aspect)
        initial_width = widget.width()
        win.resizeDocks(
            [win.inspector_dock], [460], Qt.Orientation.Horizontal
        )
        ui_app.processEvents()
        assert widget.width() == ins.video_host.geometry().width()
        assert widget.x() == ins.video_host.geometry().x()
        assert widget.width() > initial_width
        assert widget.height() == round(widget.width() / aspect)
        assert widget.width() / widget.height() == pytest.approx(aspect, rel=0.03)
        win.resizeDocks(
            [win.inspector_dock], [280], Qt.Orientation.Horizontal
        )
        ui_app.processEvents()
        assert widget.width() == ins.video_host.geometry().width()
        assert widget.x() == ins.video_host.geometry().x()
        assert widget.width() < initial_width
        assert widget.height() == round(widget.width() / aspect)


def test_cropped_video_preview_paints_crop_window_only(ui_app):
    frame = QImage(200, 100, QImage.Format.Format_RGB32)
    frame.fill(QColor(255, 0, 0))
    painter = QPainter(frame)
    painter.fillRect(100, 0, 100, 100, QColor(0, 0, 255))
    painter.end()

    widget = CroppedVideoPreview()
    widget.set_region_aspect(1.0, 1.0)
    widget.set_frame(frame)
    widget.set_crop(1.0, 0.5, 0.0)
    widget.show()
    ui_app.processEvents()
    left = widget.grab().toImage()
    center = left.pixelColor(left.width() // 2, left.height() // 2)
    assert center.red() > 200 and center.blue() < 50

    widget.set_crop(1.0, -0.5, 0.0)
    ui_app.processEvents()
    right = widget.grab().toImage()
    center = right.pixelColor(right.width() // 2, right.height() // 2)
    assert center.blue() > 200 and center.red() < 50
    widget.close()


def test_group_box_titles_escape_ampersands(ui_app, window):
    titles = [group.title() for group in window.inspector.findChildren(QGroupBox)]
    assert "Video Trim && Preview" in titles
    assert "Color && Gradient" in titles
    assert "Alignment && Extents" in titles
    for title in titles:
        assert "&" not in title.replace("&&", "")


def test_export_dialog_runs_and_reports_progress(ui_app, window, tmp_path):
    win = window
    out_dir = tmp_path / "export_out"
    options = ExportOptions(
        output_dir=out_dir,
        frame_count=EXPORT_FRAME_COUNT,
        crf=EXPORT_CRF,
        preset=EXPORT_PRESET,
    )
    dialog = ExportDialog(
        win.project, win.project_dir, out_dir, options=options, parent=win, auto_start=False
    )
    # Every page is selected by default; the user can narrow the export set.
    assert dialog.selected_pages() == [0, 1]
    assert dialog.selection_label.text() == "2 of 2 selected"
    dialog.select_pages([1])
    assert dialog.selected_pages() == [1]
    assert dialog.selection_label.text() == "1 of 2 selected"
    dialog.start_export()
    deadline = time.time() + EXPORT_TIMEOUT_SECONDS
    while not dialog._finished and time.time() < deadline:
        ui_app.processEvents()
        time.sleep(0.01)
    ui_app.processEvents()

    assert dialog._finished, "export dialog did not finish in time"
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.progress_bar.value() == dialog.progress_bar.maximum()
    assert dialog.progress_bar.maximum() == EXPORT_FRAME_COUNT
    assert dialog.progress_bar.text() == "100% (0 min 00 sec)"
    assert not (out_dir / "1.mp4").exists()
    assert (out_dir / "2.mp4").is_file()
    assert dialog.written_files == [out_dir / "2.mp4"]
    assert "1 page" in dialog.status_label.text()
    dialog.close()


def test_export_dialog_page_selection_controls(ui_app, window, tmp_path):
    win = window
    out_dir = tmp_path / "selection_out"
    dialog = ExportDialog(
        win.project, win.project_dir, out_dir, parent=win, auto_start=False
    )
    layout = dialog.layout()
    assert layout.indexOf(dialog.destination_group) < layout.indexOf(dialog.page_group)
    assert layout.indexOf(dialog.page_group) < layout.indexOf(dialog.quality_group)
    assert not hasattr(dialog, "heading_label")
    items = [dialog.page_list.item(i) for i in range(dialog.page_list.count())]
    assert [item.text() for item in items] == ["Page 1", "Page 2"]
    assert dialog.selected_pages() == [0, 1]
    assert dialog.export_btn.isEnabled()
    assert "All pages are selected by default" in dialog.status_label.text()

    # HD is the default; higher and lower quality options are available.
    assert dialog.selected_quality() == (1080, 1350)
    assert dialog.quality_combo.currentText() == "HD / 1080p (1080 x 1350)"
    labels = [dialog.quality_combo.itemText(i) for i in range(dialog.quality_combo.count())]
    assert any("4K" in label for label in labels)
    assert any("720p" in label for label in labels)
    assert any("480p" in label for label in labels)
    dialog.set_quality(720, 900)
    assert dialog.selected_quality() == (720, 900)
    assert (dialog.options.width, dialog.options.height) == (720, 900)

    dialog.select_pages([])
    assert dialog.selected_pages() == []
    assert not dialog.export_btn.isEnabled()
    assert "Select at least one page" in dialog.status_label.text()
    dialog._select_all()
    assert dialog.selected_pages() == [0, 1]
    dialog._select_none()
    assert dialog.selected_pages() == []
    items[1].setCheckState(Qt.CheckState.Checked)
    assert dialog.selected_pages() == [1]
    assert dialog.export_btn.isEnabled()
    assert dialog.selection_label.text() == "1 of 2 selected"
    dialog.close()


def test_export_dialog_folder_clickable_and_main_window_default(
    ui_app, window, tmp_path, monkeypatch
):
    win = window
    import collage_tool.ui.export_dialog as export_dialog_mod
    import collage_tool.ui.main_window as main_window_mod

    dialog = ExportDialog(
        win.project, win.project_dir, win.project_dir, parent=win, auto_start=False
    )
    assert dialog.output_dir == win.project_dir
    assert dialog.output_dir_button.text() == str(win.project_dir)
    assert load_export_dir(win.project_dir) is None

    captured: dict[str, Path] = {}

    class FakeExportDialog:
        def __init__(
            self,
            project,
            project_dir,
            output_dir,
            parent=None,
            auto_start=False,
        ):
            captured["output_dir"] = Path(output_dir)
            captured["auto_start"] = auto_start
            self.output_dir = Path(output_dir)
            self.written_files = [Path(output_dir) / "1.mp4"]

        def exec(self):
            return QDialog.DialogCode.Accepted

        def result(self):
            return QDialog.DialogCode.Accepted

    def fail_folder_picker(*args, **kwargs):
        raise AssertionError("folder picker should open from the export dialog")

    monkeypatch.setattr(main_window_mod, "ExportDialog", FakeExportDialog)
    monkeypatch.setattr(
        main_window_mod.QFileDialog,
        "getExistingDirectory",
        staticmethod(fail_folder_picker),
    )
    win.export_videos()
    assert captured["output_dir"] == win.project_dir
    assert captured["auto_start"] is False
    assert f"Exported 1 page to {win.project_dir}" in win.status_label.text()
    assert not (win.project_dir / "export").exists()

    chosen = tmp_path / "changed_out"
    monkeypatch.setattr(
        export_dialog_mod.QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *args, **kwargs: str(chosen)),
    )
    dialog.output_dir_button.click()
    assert dialog.output_dir == chosen
    assert dialog.options.output_dir == chosen
    assert dialog.output_dir_button.text() == str(chosen)
    assert load_export_dir(win.project_dir) == chosen
    dialog.close()

    # Reopening from the main window now defaults to the remembered folder.
    win.export_videos()
    assert captured["output_dir"] == chosen
    assert f"Exported 1 page to {chosen}" in win.status_label.text()


def test_export_progress_shows_eta(ui_app, window, tmp_path, monkeypatch):
    win = window
    import collage_tool.ui.export_dialog as export_dialog_mod

    out_dir = tmp_path / "eta_out"
    options = ExportOptions(
        output_dir=out_dir,
        frame_count=5,
        crf=EXPORT_CRF,
        preset=EXPORT_PRESET,
    )
    dialog = ExportDialog(
        win.project, win.project_dir, out_dir, options=options, parent=win, auto_start=False
    )
    assert format_eta(65) == "1 min 05 sec"
    assert format_progress_eta(25, 65) == "25% (1 min 05 sec)"
    assert dialog.progress_bar.format() == "0% (0 min 00 sec)"

    clock = {"now": 100.0}
    monkeypatch.setattr(export_dialog_mod.time, "monotonic", lambda: clock["now"])
    dialog._export_started_at = 100.0
    clock["now"] = 110.0
    dialog._on_progress(0, 1, 2)
    assert dialog.progress_bar.format() == "10% (1 min 30 sec)"
    assert dialog.progress_bar.text() == "10% (1 min 30 sec)"

    clock["now"] = 190.0
    dialog._on_progress(1, 4, 2)
    assert dialog.progress_bar.format() == "90% (0 min 10 sec)"

    dialog._on_completed()
    assert dialog.progress_bar.format() == "100% (0 min 00 sec)"
    dialog.close()


def test_describe_asset_image_and_video(tmp_path):
    image_path = _make_image(tmp_path / "pic.png", size=(640, 480))
    image_asset = importer.describe_asset(tmp_path, "pic.png")
    assert image_asset.media_type == "image"
    assert (image_asset.width, image_asset.height) == (640, 480)
    assert image_asset.duration == 0.0
    assert len(image_asset.sha256) == 64

    clip = _make_video(tmp_path / "clip.mp4")
    video_asset = importer.describe_asset(tmp_path, clip.name)
    assert video_asset.media_type == "video"
    assert (video_asset.width, video_asset.height) == VIDEO_SIZE
    assert video_asset.duration == pytest.approx(VIDEO_SECONDS, abs=0.2)
    assert video_asset.fps == pytest.approx(VIDEO_FPS, abs=1.0)

    missing_asset = importer.describe_asset(tmp_path, "does_not_exist.png")
    assert missing_asset.media_type == "image"
    assert missing_asset.width == 0


def test_canvas_pasteboard_free_pan_zoom_and_page_sync(ui_app, window):
    win = window
    canvas = win.canvas
    metrics = canvas.metrics
    rect = canvas.sceneRect()
    assert rect.left() == pytest.approx(-2.0 * metrics.panel_width)
    assert rect.top() == pytest.approx(-2.0 * metrics.panel_height)
    assert rect.right() == pytest.approx(metrics.width + 2.0 * metrics.panel_width)
    assert rect.bottom() == pytest.approx(metrics.height + 2.0 * metrics.panel_height)

    # Fit-all sees both pages; jumping to the last page can still center it,
    # so the page combo and the viewport agree on Page 2 (not Page 1).
    canvas.fit_all()
    ui_app.processEvents()
    canvas.jump_to_page(1)
    ui_app.processEvents()
    assert canvas.current_page() == 1
    assert win.page_combo.currentIndex() == 1
    assert "Page 2/2" in win.info_label.text()

    # Zoom out and pan into the pasteboard outside the left/top canvas edges.
    for _ in range(3):
        canvas.zoom_out()
        ui_app.processEvents()
    canvas.horizontalScrollBar().setValue(canvas.horizontalScrollBar().minimum())
    canvas.verticalScrollBar().setValue(canvas.verticalScrollBar().minimum())
    ui_app.processEvents()
    center = canvas.mapToScene(canvas.viewport().rect().center())
    assert center.x() < 0.0 or center.y() < 0.0

    # Rendering at a compact zoom (compact page labels) still succeeds.
    for _ in range(8):
        canvas.zoom_out()
        ui_app.processEvents()
    assert not canvas.viewport().grab().isNull()
    canvas.fit_page(1)
    ui_app.processEvents()
    assert canvas.current_page() == 1
    assert win.page_combo.currentIndex() == 1


def test_merged_region_selection_highlights_whole_region(ui_app, window):
    win = window
    canvas = win.canvas
    _select_cell(win, 1, 0)
    canvas.selected_cells = {(1, 0), (1, 1)}
    canvas._notify_selection_changed()
    win.merge_selection()
    ui_app.processEvents()
    assert len(win.project.merged_regions) == 1
    merged = win.project.merged_regions[0]

    # Select only one base cell of the merged region; it still maps to the
    # whole merged bounding box for selection drawing.
    canvas.clear_selection()
    ui_app.processEvents()
    before = canvas.viewport().grab().toImage()
    _select_cell(win, 1, 0)
    ui_app.processEvents()
    touched = canvas._selected_region_bounds()
    assert touched == {(merged.r0, merged.c0, merged.r1, merged.c1)}

    metrics = canvas.metrics
    other_cell = cell_rect(metrics, 1, 1)
    view_point = canvas.mapFromScene(
        QPointF(other_cell.center_x, other_cell.center_y)
    )
    after = canvas.viewport().grab().toImage()
    assert before.pixelColor(view_point) != after.pixelColor(view_point)


def test_save_cleans_unused_assets_and_protects_undo(ui_app, window):
    win = window
    orphan_rel = "assets/orphan.png"
    orphan_path = win.project_dir / orphan_rel
    orphan_path.write_bytes(b"orphan")
    win.project.assets[orphan_rel] = models.MediaAsset(
        path=orphan_rel, media_type="image", width=10, height=10
    )
    assert win.save_now(silent=True) is True
    assert not orphan_path.exists()
    assert orphan_rel not in win.project.assets

    # A removed media file stays available while the undo history references it.
    original_rel = win.project.cells[(0, 0)].media
    original_path = win.project_dir / original_rel
    assert original_path.is_file()
    _select_cell(win, 0, 0)
    win.clear_selected_cells()
    ui_app.processEvents()
    assert (0, 0) not in win.project.cells
    assert win.save_now(silent=True) is True
    assert original_path.is_file()  # protected for undo
    assert original_rel in win.project.assets
    win.undo_stack.undo()
    ui_app.processEvents()
    assert win.project.cells[(0, 0)].media == original_rel

    # Once undo history is discarded, the next save removes the orphan file.
    _select_cell(win, 0, 0)
    win.clear_selected_cells()
    win.undo_stack.clear()
    assert win.save_now(silent=True) is True
    assert not original_path.exists()
    assert original_rel not in win.project.assets


def test_failed_save_keeps_unused_assets_on_disk(ui_app, window, monkeypatch):
    win = window
    orphan_rel = "assets/orphan.png"
    orphan_path = win.project_dir / orphan_rel
    orphan_path.write_bytes(b"orphan")
    win.project.assets[orphan_rel] = models.MediaAsset(
        path=orphan_rel, media_type="image", width=10, height=10
    )

    def fail_save(*_args, **_kwargs):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(project_io, "save_project", fail_save)
    assert win.save_now(silent=True) is False
    assert orphan_path.is_file()
    assert orphan_rel in win.project.assets


def test_app_icon_is_loaded(ui_app):
    from collage_tool.main import APP_ICON_PATH

    assert APP_ICON_PATH.is_file()
    assert APP_ICON_PATH.parent.name == "resources"
    assert not ui_app.windowIcon().isNull()
    assert not ui_app.windowIcon().pixmap(64, 64).isNull()
