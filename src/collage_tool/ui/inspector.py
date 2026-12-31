"""Right-hand context-sensitive inspector panel (SPEC.md section 6.1).

Tabs:
* **Canvas** - background color, page boundary / empty outline / snap toggles,
  project metrics.
* **Cell** - selected cell or merged region: media info, crop zoom slider,
  reset crop, Edit Crop toggle, replace / clear, merge / unmerge, and an
  embedded 5-second video preview with start-frame controls for videos.
* **Text** - full OBS-style text (GDI+) + PowerPoint character spacing
  controls for the selected text box.
"""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFontComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core import models
from ..core.grid_math import Rect, compute_grid, region_rect
from ..core.models import MergedRegion, Project
from ..media.importer import asset_path
from ..rendering import painter as render

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FPS = 30.0
CLIP_SECONDS = 5.0
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_TEXT_COLOR = "#FFFFFF"
DEFAULT_GRADIENT_COLOR = "#000000"
DEFAULT_OUTLINE_COLOR = "#000000"
DEFAULT_BACKGROUND_COLOR = "#0D0F14"
FONT_SIZE_MIN = 1.0
FONT_SIZE_MAX = 2000.0
OUTLINE_SIZE_MAX = 200.0
EXTENT_MIN = 1.0
EXTENT_MAX = 50000.0
SPACING_MAX = 100.0
GRADIENT_ANGLE_MAX = 360.0
ZOOM_SLIDER_MIN = 100
ZOOM_SLIDER_MAX = 500
VIDEO_PREVIEW_DEFAULT_WIDTH = 260
VIDEO_PREVIEW_BACKGROUND = "#000000"

ALIGN_H = (("Left", "left"), ("Center", "center"), ("Right", "right"))
ALIGN_V = (("Top", "top"), ("Center", "center"), ("Bottom", "bottom"))
SPACING_MODES = (("Normal", "normal"), ("Expanded", "expanded"), ("Condensed", "condensed"))


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def normalize_hex(value: str, fallback: str = "#FFFFFF") -> str:
    text = (value or "").strip()
    if HEX_COLOR_RE.match(text):
        return text.upper()
    return fallback.upper()


def format_timecode(seconds: float) -> str:
    """Format seconds as mm:ss.mmm (or hh:mm:ss.mmm for an hour or more)."""
    seconds = max(0.0, float(seconds))
    total_ms = int(round(seconds * 1000.0))
    hours, rem_ms = divmod(total_ms, 3_600_000)
    minutes, rem_ms = divmod(rem_ms, 60_000)
    secs, ms = divmod(rem_ms, 1000)
    if hours:
        return f"{hours:d}:{minutes:02d}:{secs:02d}.{ms:03d}"
    return f"{minutes:02d}:{secs:02d}.{ms:03d}"


def parse_timecode(text: str) -> float | None:
    """Parse ``ss``, ``mm:ss``, ``hh:mm:ss`` (optional fractional seconds)."""
    raw = (text or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) > 3:
        return None
    try:
        values = [float(p) for p in parts]
    except ValueError:
        return None
    if any(v < 0 for v in values):
        return None
    seconds = 0.0
    for value in values:
        seconds = seconds * 60.0 + value
    return seconds


class ColorField(QWidget):
    """Hex color line edit + swatch button opening a QColorDialog."""

    colorChanged = Signal(str)

    def __init__(self, initial: str = "#FFFFFF", parent=None) -> None:
        super().__init__(parent)
        self._last_valid = normalize_hex(initial, "#FFFFFF")
        self._line = QLineEdit(self._last_valid, self)
        self._line.setMaxLength(7)
        self._line.setFixedWidth(86)
        self._button = QPushButton("", self)
        self._button.setFixedSize(26, 22)
        self._button.setToolTip("Pick color…")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._line)
        layout.addWidget(self._button)
        layout.addStretch(1)
        self._line.editingFinished.connect(self._on_edited)
        self._button.clicked.connect(self._pick)
        self._update_swatch()

    def color(self) -> str:
        return self._last_valid

    def set_color(self, value: str) -> None:
        norm = normalize_hex(value, self._last_valid)
        self._last_valid = norm
        if not self._line.hasFocus() and self._line.text().upper() != norm:
            self._line.setText(norm)
        self._update_swatch()

    def _update_swatch(self) -> None:
        self._button.setStyleSheet(
            f"background-color: {self._last_valid}; border: 1px solid #888;"
        )

    def _on_edited(self) -> None:
        raw = self._line.text().strip()
        if not HEX_COLOR_RE.match(raw):
            self._line.setText(self._last_valid)
            return
        norm = raw.upper()
        self._line.setText(norm)
        if norm != self._last_valid:
            self._last_valid = norm
            self._update_swatch()
            self.colorChanged.emit(norm)

    def _pick(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._last_valid), self, "Choose Color")
        if chosen.isValid():
            norm = chosen.name().upper()
            self._line.setText(norm)
            self._last_valid = norm
            self._update_swatch()
            self.colorChanged.emit(norm)


def _scroll_wrap(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setWidget(widget)
    return area


class CroppedVideoPreview(QWidget):
    """Preview widget showing the cell's cropped video region, not the frame."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._frame: QImage | None = None
        self.zoom = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self._aspect = 1.0
        policy = QSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setMinimumWidth(1)
        self._sync_height_for_width(self.width())

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return max(1, int(round(max(1, int(width)) / max(self._aspect, 1e-6))))

    def sizeHint(self) -> QSize:
        width = self.width() if self.width() > 1 else VIDEO_PREVIEW_DEFAULT_WIDTH
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        return QSize(1, 1)

    def _sync_height_for_width(self, width: int | None = None) -> None:
        actual_width = self.width() if width is None else width
        height = self.heightForWidth(actual_width)
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._sync_height_for_width(event.size().width())

    def set_region_aspect(self, width: float, height: float) -> None:
        if width <= 0 or height <= 0:
            return
        self._aspect = float(width) / float(height)
        self._sync_height_for_width()
        self.updateGeometry()
        self.update()

    def aspect_ratio(self) -> float:
        return self._aspect

    def set_crop(self, zoom: float, offset_x: float, offset_y: float) -> None:
        zoom = max(1.0, float(zoom))
        offset_x = float(offset_x)
        offset_y = float(offset_y)
        if (zoom, offset_x, offset_y) == (self.zoom, self.offset_x, self.offset_y):
            return
        self.zoom = zoom
        self.offset_x = offset_x
        self.offset_y = offset_y
        self.update()

    def set_frame(self, image: QImage | None) -> None:
        self._frame = image
        self.update()

    def clear_frame(self) -> None:
        if self._frame is not None:
            self._frame = None
            self.update()

    def frame_image(self) -> QImage | None:
        return self._frame

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor(VIDEO_PREVIEW_BACKGROUND))
            if self._frame is None or self._frame.isNull():
                return
            target = Rect(0.0, 0.0, float(self.width()), float(self.height()))
            render.draw_media(
                painter,
                target,
                self._frame,
                self.zoom,
                self.offset_x,
                self.offset_y,
            )
        finally:
            painter.end()


# ---------------------------------------------------------------------------
# Inspector panel
# ---------------------------------------------------------------------------


class InspectorPanel(QWidget):
    """Tabbed inspector bound to a MainWindow controller."""

    def __init__(self, window, parent=None) -> None:
        super().__init__(parent)
        self.window = window
        self.project: Project | None = None
        self.canvas = None
        self._updating = False
        self._last_context_kind: str | None = None

        self._video_player = None
        self._video_audio = None
        self._video_sink = None
        self._video_widget = None
        self.video_preview = None
        self._video_preview_failed = False
        self._preview_media_path: str | None = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(int(CLIP_SECONDS * 1000))
        self._preview_timer.timeout.connect(self._on_preview_window_end)

        self.tabs = QTabWidget(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.tabs)
        self.tab_canvas = QWidget()
        self.tab_cell = QWidget()
        self.tab_text = QWidget()
        self._tab_pages = {
            "canvas": _scroll_wrap(self.tab_canvas),
            "cell": _scroll_wrap(self.tab_cell),
            "text": _scroll_wrap(self.tab_text),
        }
        self.tabs.addTab(self._tab_pages["canvas"], "Canvas")
        self.tabs.addTab(self._tab_pages["cell"], "Cell")
        self.tabs.addTab(self._tab_pages["text"], "Text")

        self._build_canvas_tab()
        self._build_cell_tab()
        self._build_text_tab()

    # ------------------------------------------------------------------ API

    def set_context(self, project: Project, canvas) -> None:
        self.project = project
        self.canvas = canvas
        self._last_context_kind = None
        self.refresh()

    def refresh(self) -> None:
        if self.project is None or self.canvas is None:
            return
        self._updating = True
        try:
            self._refresh_canvas_tab()
            self._refresh_cell_tab()
            self._refresh_video_group()
            self._refresh_text_tab()
            self._select_context_tab()
        finally:
            self._updating = False

    def show_tab(self, key: str) -> None:
        """Switch to the ``"canvas"``, ``"cell"`` or ``"text"`` tab."""
        page = self._tab_pages.get(key)
        if page is not None:
            self.tabs.setCurrentWidget(page)

    @property
    def current_tab(self) -> str:
        current = self.tabs.currentWidget()
        for key, page in self._tab_pages.items():
            if page is current:
                return key
        return ""

    def _select_context_tab(self) -> None:
        if self.canvas.selected_text_id is not None:
            kind = "text"
        elif self.canvas.selected_cells:
            kind = "cell"
        else:
            kind = "canvas"
        if kind != self._last_context_kind:
            self._last_context_kind = kind
            self.show_tab(kind)

    # ----------------------------------------------------------- canvas tab

    def _build_canvas_tab(self) -> None:
        layout = QVBoxLayout(self.tab_canvas)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        self.project_info = QLabel("")
        self.project_info.setWordWrap(True)
        layout.addWidget(self.project_info)

        bg_group = QGroupBox("Canvas Background", self)
        bg_form = QFormLayout(bg_group)
        self.background_field = ColorField(DEFAULT_BACKGROUND_COLOR, bg_group)
        self.background_field.colorChanged.connect(self._on_background_changed)
        bg_form.addRow("Color", self.background_field)
        layout.addWidget(bg_group)

        guides_group = QGroupBox("Editor Guides", self)
        guides_layout = QVBoxLayout(guides_group)
        self.page_guides_cb = QCheckBox("Page Boundary Guides")
        self.empty_outlines_cb = QCheckBox("Empty Cell Outlines")
        self.snap_cb = QCheckBox("Snap Text Boxes (hold Alt to bypass)")
        for cb in (self.page_guides_cb, self.empty_outlines_cb, self.snap_cb):
            cb.setChecked(True)
            guides_layout.addWidget(cb)
        self.page_guides_cb.toggled.connect(self._on_page_guides_toggled)
        self.empty_outlines_cb.toggled.connect(self._on_empty_outlines_toggled)
        self.snap_cb.toggled.connect(self._on_snap_toggled)
        layout.addWidget(guides_group)
        layout.addStretch(1)

    def _refresh_canvas_tab(self) -> None:
        p = self.project
        assert p is not None
        m = compute_grid(p.pages, p.rows, p.header_reserve)
        if m.columns > 0:
            grid_line = (
                f"Columns (C): {m.columns}  ·  Base cells: {m.rows * m.columns}\n"
                f"Cell: {m.cell_width:.1f} × {m.cell_height:.1f} px  ·  Gap: {m.gap:.1f} px\n"
                f"Margins L/R: {m.margin_left:.1f} px  ·  Grid top: {m.grid_top:.1f} px"
            )
        else:
            grid_line = "No cells fit at this size (Columns = 0)."
        photo_count = 0
        video_count = 0
        for region in render.iter_media_regions(p):
            if region.media_type == "video":
                video_count += 1
            else:
                photo_count += 1
        self.project_info.setText(
            f"<b>{p.name or 'Untitled'}</b><br>"
            f"Pages (P): {p.pages}  ·  Rows (R): {p.rows}  ·  Header: {p.header_reserve * 100:.0f}%<br>"
            f"Photos: {photo_count}  ·  Videos: {video_count}<br>"
            f"{grid_line}"
        )
        self.background_field.set_color(p.background_hex)
        self.page_guides_cb.setChecked(bool(self.canvas.show_page_guides))
        self.empty_outlines_cb.setChecked(bool(self.canvas.show_empty_outlines))
        self.snap_cb.setChecked(bool(self.canvas.snap_enabled))

    def _on_background_changed(self, hex_color: str) -> None:
        if self._updating:
            return
        self.window.set_canvas_background(hex_color)

    def _on_page_guides_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self.window.set_show_page_guides(checked)

    def _on_empty_outlines_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self.window.set_show_empty_outlines(checked)

    def _on_snap_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self.window.set_snap_enabled(checked)

    # ------------------------------------------------------------- cell tab

    def _build_cell_tab(self) -> None:
        layout = QVBoxLayout(self.tab_cell)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        self.cell_info = QLabel("No cell selected.")
        self.cell_info.setWordWrap(True)
        layout.addWidget(self.cell_info)

        self.crop_info = QLabel("")
        self.crop_info.setWordWrap(True)
        layout.addWidget(self.crop_info)

        crop_group = QGroupBox("Crop", self)
        crop_form = QFormLayout(crop_group)
        zoom_row = QWidget(crop_group)
        zoom_layout = QHBoxLayout(zoom_row)
        zoom_layout.setContentsMargins(0, 0, 0, 0)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(ZOOM_SLIDER_MIN, ZOOM_SLIDER_MAX)
        self.zoom_slider.setValue(ZOOM_SLIDER_MIN)
        self.zoom_slider.setSingleStep(5)
        self.zoom_label = QLabel("100%")
        self.zoom_label.setMinimumWidth(44)
        self.zoom_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        zoom_layout.addWidget(self.zoom_slider, 1)
        zoom_layout.addWidget(self.zoom_label)
        crop_form.addRow("Zoom", zoom_row)
        self.zoom_slider.valueChanged.connect(
            lambda v: self.zoom_label.setText(f"{int(v)}%")
        )
        self.zoom_slider.sliderPressed.connect(self._on_zoom_pressed)
        self.zoom_slider.sliderMoved.connect(self._on_zoom_moved)
        self.zoom_slider.sliderReleased.connect(self._on_zoom_released)

        self.edit_crop_btn = QPushButton("Edit Crop")
        self.edit_crop_btn.setCheckable(True)
        self.edit_crop_btn.toggled.connect(self._on_edit_crop_toggled)
        crop_form.addRow(self.edit_crop_btn)
        self.reset_crop_btn = QPushButton("Reset to Center/Fill")
        self.reset_crop_btn.clicked.connect(self._on_reset_crop)
        crop_form.addRow(self.reset_crop_btn)
        layout.addWidget(crop_group)

        actions_group = QGroupBox("Cell Actions", self)
        actions_layout = QVBoxLayout(actions_group)
        row1 = QHBoxLayout()
        self.replace_btn = QPushButton("Replace Media…")
        self.replace_btn.clicked.connect(self._on_replace_media)
        self.clear_btn = QPushButton("Clear Media")
        self.clear_btn.clicked.connect(self._on_clear_media)
        row1.addWidget(self.replace_btn)
        row1.addWidget(self.clear_btn)
        actions_layout.addLayout(row1)
        row2 = QHBoxLayout()
        self.merge_btn = QPushButton("Merge Cells")
        self.merge_btn.clicked.connect(self._on_merge)
        self.unmerge_btn = QPushButton("Unmerge")
        self.unmerge_btn.clicked.connect(self._on_unmerge)
        row2.addWidget(self.merge_btn)
        row2.addWidget(self.unmerge_btn)
        actions_layout.addLayout(row2)
        layout.addWidget(actions_group)

        self.video_group = QGroupBox("Video Trim && Preview", self)
        video_layout = QVBoxLayout(self.video_group)
        video_layout.setSpacing(6)
        self.video_info = QLabel("")
        self.video_info.setWordWrap(True)
        video_layout.addWidget(self.video_info)
        self.video_host = QVBoxLayout()
        self.video_host.setContentsMargins(0, 0, 0, 0)
        self.video_placeholder = QLabel("Video preview loads when a video cell is selected.")
        self.video_placeholder.setWordWrap(True)
        self.video_host.addWidget(self.video_placeholder)
        video_layout.addLayout(self.video_host)
        self.play_btn = QPushButton("Play 5s Loop")
        self.play_btn.setCheckable(True)
        self.play_btn.toggled.connect(self._on_play_toggled)
        video_layout.addWidget(self.play_btn)

        frame_form = QFormLayout()
        self.start_frame_spin = QSpinBox()
        self.start_frame_spin.setRange(0, 0)
        self.start_frame_spin.setKeyboardTracking(False)
        self.start_frame_spin.setSuffix(" f")
        self.start_frame_spin.valueChanged.connect(self._on_start_frame_spin)
        frame_form.addRow("Start Frame", self.start_frame_spin)
        self.timecode_edit = QLineEdit("00:00.000")
        self.timecode_edit.editingFinished.connect(self._on_timecode_edited)
        frame_form.addRow("Start Timecode", self.timecode_edit)
        video_layout.addLayout(frame_form)

        self.start_slider = QSlider(Qt.Orientation.Horizontal)
        self.start_slider.setRange(0, 0)
        self.start_slider.sliderPressed.connect(self._on_start_slider_pressed)
        self.start_slider.valueChanged.connect(self._on_start_slider_changed)
        self.start_slider.sliderReleased.connect(self._on_start_slider_released)
        video_layout.addWidget(self.start_slider)

        self.video_warning = QLabel("")
        self.video_warning.setWordWrap(True)
        video_layout.addWidget(self.video_warning)

        layout.addWidget(self.video_group)
        layout.addStretch(1)

        self._slider_frame_dragging = False

    def _selected_region(self):
        if self.project is None or self.canvas is None:
            return None
        if not self.canvas.selected_cells:
            return None
        r, c = sorted(self.canvas.selected_cells)[0]
        region = models.owning_region(self.project, r, c)
        if region is None or region.media is None:
            return None
        return region

    def _selected_bounds(self) -> tuple[int, int, int, int] | None:
        region = self._selected_region()
        return models.region_bounds(region) if region is not None else None

    def _selected_merged(self) -> MergedRegion | None:
        if self.project is None or self.canvas is None or not self.canvas.selected_cells:
            return None
        first = sorted(self.canvas.selected_cells)[0]
        merged = models.owning_merged(self.project, *first)
        if merged is None:
            return None
        if all(merged.contains_cell(r, c) for r, c in self.canvas.selected_cells):
            return merged
        return None

    def _refresh_cell_tab(self) -> None:
        p = self.project
        c = self.canvas
        assert p is not None and c is not None
        region = self._selected_region()

        # Info text for any selected cell, including merged empty regions.
        if c.selected_cells:
            r, cidx = sorted(c.selected_cells)[0]
            merged = models.owning_merged(p, r, cidx)
            if region is not None:
                asset = p.assets.get(region.media or "")
                dims = (
                    f"{asset.width} × {asset.height} px"
                    if asset is not None and asset.width > 0
                    else "dimensions unknown"
                )
                kind = "Video" if region.media_type == "video" else "Image"
                if isinstance(region, MergedRegion):
                    area = (
                        f"Merged region rows {region.r0 + 1}–{region.r1 + 1}, "
                        f"cols {region.c0 + 1}–{region.c1 + 1} ({region.cell_count} cells)"
                    )
                else:
                    area = f"Cell (row {region.r0 + 1}, col {region.c0 + 1})"
                self.cell_info.setText(
                    f"<b>{Path(region.media or '').name}</b><br>"
                    f"{region.media} · {kind} · {dims}<br>{area}"
                )
            elif merged is not None:
                self.cell_info.setText(
                    f"Empty merged region rows {merged.r0 + 1}–{merged.r1 + 1}, "
                    f"cols {merged.c0 + 1}–{merged.c1 + 1} ({merged.cell_count} cells).<br>"
                    "Drop media here or unmerge."
                )
            else:
                self.cell_info.setText(
                    f"Empty cell (row {r + 1}, col {cidx + 1}).<br>Drop media here to fill it."
                )
        else:
            self.cell_info.setText("No cell selected.")

        has_region = region is not None
        bounds = models.region_bounds(region) if region is not None else None
        crop_active_here = bool(
            c.crop_mode_active and c.crop_key is not None and c.crop_key == bounds
        )

        self.zoom_slider.setEnabled(has_region)
        self.reset_crop_btn.setEnabled(has_region)
        self.edit_crop_btn.setEnabled(has_region)
        self.replace_btn.setEnabled(has_region)
        self.clear_btn.setEnabled(has_region)
        with QSignalBlocker(self.edit_crop_btn):
            self.edit_crop_btn.setChecked(crop_active_here)
        self.edit_crop_btn.setText("Finish Crop (Enter)" if crop_active_here else "Edit Crop")

        if has_region:
            zoom_pct = max(
                ZOOM_SLIDER_MIN,
                min(ZOOM_SLIDER_MAX, int(round(float(region.zoom) * 100.0))),
            )
            if not self.zoom_slider.isSliderDown():
                self.zoom_slider.setValue(zoom_pct)
                self.zoom_label.setText(f"{zoom_pct}%")
            self.crop_info.setText(
                f"Zoom {float(region.zoom) * 100:.0f}%  ·  "
                f"Offset X {float(region.offset_x):+.2f}  ·  "
                f"Offset Y {float(region.offset_y):+.2f}"
            )
        else:
            if not self.zoom_slider.isSliderDown():
                self.zoom_slider.setValue(ZOOM_SLIDER_MIN)
                self.zoom_label.setText("100%")
            self.crop_info.setText("")

        # Merge / unmerge availability.
        merge_ok = False
        if c.selected_cells:
            box = models.normalize_selection(p, list(c.selected_cells))
            if box is not None:
                merge_ok = models.selection_is_mergeable(p, *box)
        self.merge_btn.setEnabled(merge_ok)
        self.unmerge_btn.setEnabled(self._selected_merged() is not None)

    # crop slider handlers

    def _on_zoom_pressed(self) -> None:
        if self._updating:
            return
        if self.canvas.crop_mode_active:
            return
        self.window.begin_crop_edit()

    def _on_zoom_moved(self, value: int) -> None:
        if self._updating:
            return
        self.zoom_label.setText(f"{int(value)}%")
        self.window.preview_selected_crop(zoom=value / 100.0)

    def _on_zoom_released(self) -> None:
        if self._updating:
            return
        if self.canvas.crop_mode_active:
            return
        self.window.commit_crop_edit()

    def _on_edit_crop_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        if checked:
            bounds = self._selected_bounds()
            if bounds is not None and not self.canvas.crop_mode_active:
                self.canvas.enter_crop_mode(bounds)
        elif self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)

    def _on_reset_crop(self) -> None:
        if self._updating:
            return
        self.window.reset_selected_crop()

    def _on_replace_media(self) -> None:
        if self._updating:
            return
        self.window.replace_selected_media()

    def _on_clear_media(self) -> None:
        if self._updating:
            return
        self.window.clear_selected_cells()

    def _on_merge(self) -> None:
        if self._updating:
            return
        self.window.merge_selection()

    def _on_unmerge(self) -> None:
        if self._updating:
            return
        self.window.unmerge_selected()

    # --------------------------------------------------------- video preview

    def _ensure_video_preview(self) -> None:
        if self._video_widget is not None or self._video_preview_failed:
            return
        try:
            from PySide6.QtMultimedia import (
                QAudioOutput,
                QMediaPlayer,
                QVideoSink,
            )

            widget = CroppedVideoPreview(self.video_group)
            player = QMediaPlayer(self)
            audio = QAudioOutput(self)
            audio.setMuted(True)
            sink = QVideoSink(self)
            player.setAudioOutput(audio)
            player.setVideoOutput(sink)
            sink.videoFrameChanged.connect(self._on_video_frame)
            self._video_widget = widget
            self.video_preview = widget
            self._video_player = player
            self._video_audio = audio
            self._video_sink = sink
            self.video_placeholder.hide()
            self.video_host.addWidget(widget)
        except Exception:  # noqa: BLE001 - multimedia backend unavailable
            self._video_preview_failed = True
            self.video_placeholder.setText(
                "Video preview is unavailable on this system."
            )

    def _on_video_frame(self, frame) -> None:
        if self._video_widget is None or self._video_preview_failed:
            return
        try:
            image = frame.toImage()
        except Exception:  # noqa: BLE001 - ignore undecodable frames
            return
        if image is not None and not image.isNull():
            self._video_widget.set_frame(image)

    def _update_video_preview_region(self, region) -> None:
        if self._video_widget is None or self.canvas is None:
            return
        metrics = self.canvas.metrics
        if metrics is None and self.project is not None:
            metrics = compute_grid(
                self.project.pages,
                self.project.rows,
                self.project.header_reserve,
            )
        if metrics is not None:
            rect = region_rect(
                metrics, region.r0, region.c0, region.r1, region.c1
            )
            self._video_widget.set_region_aspect(rect.width, rect.height)
        self._video_widget.set_crop(
            region.zoom, region.offset_x, region.offset_y
        )

    def _refresh_video_group(self) -> None:
        region = self._selected_region()
        is_video = region is not None and region.media_type == "video"
        bounds = models.region_bounds(region) if region is not None else None
        crop_active_here = bool(
            self.canvas.crop_mode_active and self.canvas.crop_key == bounds
        )
        self.video_group.setVisible(is_video)
        if not is_video:
            self._stop_preview()
            return
        assert self.project is not None and region is not None
        if not crop_active_here:
            self._ensure_video_preview()
        self._update_video_preview_region(region)

        asset = self.project.assets.get(region.media or "")
        duration = float(asset.duration) if asset is not None else 0.0
        fps = float(asset.fps) if asset is not None and asset.fps > 0 else 0.0
        max_frame = max(0, int(round(duration * FPS))) if duration > 0 else 0
        start = max(0, min(int(region.video_start_frame), max_frame)) if max_frame else max(0, int(region.video_start_frame))

        dims = (
            f"{asset.width} × {asset.height} px"
            if asset is not None and asset.width > 0
            else "dimensions unknown"
        )
        fps_text = f"{fps:.2f} fps" if fps else "fps unknown"
        self.video_info.setText(
            f"{Path(region.media or '').name} · {dims} · {duration:.2f} s · {fps_text}"
        )

        with QSignalBlocker(self.start_frame_spin):
            self.start_frame_spin.setRange(0, max(max_frame, start))
            self.start_frame_spin.setValue(start)
        with QSignalBlocker(self.start_slider):
            self.start_slider.setRange(0, max(max_frame, start))
            self.start_slider.setValue(start)
        if not self.timecode_edit.hasFocus():
            self.timecode_edit.setText(format_timecode(start / FPS))

        remaining = duration - start / FPS if duration > 0 else 0.0
        if duration <= 0:
            self.video_warning.setText("Duration unknown; 5.0 s window assumed.")
        elif remaining < CLIP_SECONDS:
            self.video_warning.setText(
                f"Remaining clip {max(0.0, remaining):.2f} s is under 5.0 s — "
                "the last frame will freeze to fill the 5.0 s export."
            )
        else:
            self.video_warning.setText(
                f"Remaining clip {remaining:.2f} s covers the full 5.0 s window."
            )

        self._set_preview_source(region.media or "")

    def _set_preview_source(self, rel_path: str) -> None:
        if self._video_player is None or self.project is None:
            self._preview_media_path = rel_path
            return
        if (
            rel_path == self._preview_media_path
            and not self._video_player.source().isEmpty()
        ):
            return
        self._preview_media_path = rel_path
        self._stop_preview()
        if self._video_widget is not None:
            self._video_widget.clear_frame()
        assert self.canvas is not None
        project_dir = Path(self.canvas.project_dir)
        source = asset_path(project_dir, rel_path)
        if source.is_file():
            self._video_player.setSource(QUrl.fromLocalFile(str(source)))
        else:
            self._video_player.setSource(QUrl())

    def _stop_preview(self) -> None:
        self._preview_timer.stop()
        with QSignalBlocker(self.play_btn):
            self.play_btn.setChecked(False)
        if self._video_player is not None:
            self._video_player.stop()

    def _current_start_frame(self) -> int:
        region = self._selected_region()
        return int(region.video_start_frame) if region is not None else 0

    def _on_play_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        if not checked:
            self._stop_preview()
            return
        if self._video_player is None:
            self._ensure_video_preview()
        if self._video_player is None:
            with QSignalBlocker(self.play_btn):
                self.play_btn.setChecked(False)
            return
        self._start_preview_window()

    def _start_preview_window(self) -> None:
        if self._video_player is None:
            return
        start_ms = int(round(self._current_start_frame() / FPS * 1000.0))
        self._video_player.setPosition(start_ms)
        self._video_player.play()
        self._preview_timer.start()

    def _on_preview_window_end(self) -> None:
        if self._video_player is None or not self.play_btn.isChecked():
            return
        self._start_preview_window()

    def _seek_preview_to_frame(self, frame: int) -> None:
        if self._video_player is None or self._video_player.source().isEmpty():
            return
        self._video_player.setPosition(int(round(frame / FPS * 1000.0)))
        if self.play_btn.isChecked():
            self._preview_timer.start()

    def _on_start_frame_spin(self, value: int) -> None:
        if self._updating:
            return
        self.timecode_edit.setText(format_timecode(value / FPS))
        with QSignalBlocker(self.start_slider):
            self.start_slider.setValue(value)
        self._seek_preview_to_frame(value)
        self.window.set_video_start_frame(int(value))

    def _on_timecode_edited(self) -> None:
        if self._updating:
            return
        seconds = parse_timecode(self.timecode_edit.text())
        if seconds is None:
            self.timecode_edit.setText(
                format_timecode(self._current_start_frame() / FPS)
            )
            return
        frame = int(round(seconds * FPS))
        frame = max(0, min(frame, self.start_frame_spin.maximum()))
        self.window.set_video_start_frame(frame)

    def _on_start_slider_pressed(self) -> None:
        self._slider_frame_dragging = True

    def _on_start_slider_changed(self, value: int) -> None:
        if self._updating:
            return
        self.timecode_edit.setText(format_timecode(value / FPS))
        with QSignalBlocker(self.start_frame_spin):
            self.start_frame_spin.setValue(value)
        self._seek_preview_to_frame(value)

    def _on_start_slider_released(self) -> None:
        if not self._slider_frame_dragging:
            return
        self._slider_frame_dragging = False
        if self._updating:
            return
        self.window.set_video_start_frame(int(self.start_slider.value()))

    # ------------------------------------------------------------- text tab

    def _build_text_tab(self) -> None:
        outer = QVBoxLayout(self.tab_text)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        self.text_hint = QLabel("Select or add a text box to edit its properties.")
        self.text_hint.setWordWrap(True)
        outer.addWidget(self.text_hint)

        self.text_controls = QWidget(self)
        layout = QVBoxLayout(self.text_controls)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        outer.addWidget(self.text_controls)
        outer.addStretch(1)

        # Content
        content_group = QGroupBox("Content", self.text_controls)
        content_layout = QVBoxLayout(content_group)
        self.text_edit = QPlainTextEdit()
        self.text_edit.setFixedHeight(110)
        self.text_edit.setPlaceholderText("Text content…")
        self.text_edit.textChanged.connect(self._on_text_changed)
        content_layout.addWidget(self.text_edit)
        layout.addWidget(content_group)

        # Font
        font_group = QGroupBox("Font", self.text_controls)
        font_form = QFormLayout(font_group)
        self.font_combo = QFontComboBox()
        self.font_combo.setEditable(False)
        self.font_combo.currentFontChanged.connect(self._on_font_changed)
        font_form.addRow("Family", self.font_combo)
        self.font_size_spin = QDoubleSpinBox()
        self.font_size_spin.setRange(FONT_SIZE_MIN, FONT_SIZE_MAX)
        self.font_size_spin.setDecimals(1)
        self.font_size_spin.setSingleStep(2.0)
        self.font_size_spin.setSuffix(" px")
        self.font_size_spin.setKeyboardTracking(False)
        self.font_size_spin.valueChanged.connect(
            lambda v: self._edit({"font_size": float(v)}, "font_size")
        )
        font_form.addRow("Size", self.font_size_spin)
        style_row = QWidget(font_group)
        style_layout = QHBoxLayout(style_row)
        style_layout.setContentsMargins(0, 0, 0, 0)
        self.bold_cb = QCheckBox("Bold")
        self.italic_cb = QCheckBox("Italic")
        self.underline_cb = QCheckBox("Underline")
        self.strikeout_cb = QCheckBox("Strikeout")
        for cb, field in (
            (self.bold_cb, "bold"),
            (self.italic_cb, "italic"),
            (self.underline_cb, "underline"),
            (self.strikeout_cb, "strikeout"),
        ):
            style_layout.addWidget(cb)
            cb.toggled.connect(
                lambda checked, f=field: self._edit({f: bool(checked)}, f)
            )
        font_form.addRow(style_row)
        layout.addWidget(font_group)

        # Color & gradient
        color_group = QGroupBox("Color && Gradient", self.text_controls)
        color_form = QFormLayout(color_group)
        self.text_color = ColorField(DEFAULT_TEXT_COLOR, color_group)
        self.text_color.colorChanged.connect(
            lambda value: self._edit({"color": value}, "color")
        )
        color_form.addRow("Text color", self.text_color)
        self.text_opacity, _ = self._add_percent_row(
            color_form, "Text opacity", "opacity"
        )

        self.gradient_group = QGroupBox("Gradient", self.text_controls)
        self.gradient_group.setCheckable(True)
        self.gradient_group.setChecked(False)
        self.gradient_group.toggled.connect(
            lambda checked: self._edit(
                {"gradient_enabled": bool(checked)}, "gradient_enabled"
            )
        )
        gradient_form = QFormLayout(self.gradient_group)
        self.gradient_color = ColorField(DEFAULT_GRADIENT_COLOR, self.gradient_group)
        self.gradient_color.colorChanged.connect(
            lambda value: self._edit({"gradient_color": value}, "gradient_color")
        )
        gradient_form.addRow("Second color", self.gradient_color)
        self.gradient_opacity, _ = self._add_percent_row(
            gradient_form, "Gradient opacity", "gradient_opacity"
        )
        self.gradient_angle = QDoubleSpinBox()
        self.gradient_angle.setRange(0.0, GRADIENT_ANGLE_MAX)
        self.gradient_angle.setDecimals(1)
        self.gradient_angle.setSingleStep(5.0)
        self.gradient_angle.setSuffix("°")
        self.gradient_angle.setKeyboardTracking(False)
        self.gradient_angle.valueChanged.connect(
            lambda v: self._edit({"gradient_angle": float(v)}, "gradient_angle")
        )
        gradient_form.addRow("Angle", self.gradient_angle)
        color_form.addRow(self.gradient_group)
        layout.addWidget(color_group)

        # Outline
        self.outline_group = QGroupBox("Outline", self.text_controls)
        self.outline_group.setCheckable(True)
        self.outline_group.setChecked(False)
        self.outline_group.toggled.connect(
            lambda checked: self._edit(
                {"outline_enabled": bool(checked)}, "outline_enabled"
            )
        )
        outline_form = QFormLayout(self.outline_group)
        self.outline_size = QDoubleSpinBox()
        self.outline_size.setRange(0.0, OUTLINE_SIZE_MAX)
        self.outline_size.setDecimals(1)
        self.outline_size.setSingleStep(1.0)
        self.outline_size.setSuffix(" px")
        self.outline_size.setKeyboardTracking(False)
        self.outline_size.valueChanged.connect(
            lambda v: self._edit({"outline_size": float(v)}, "outline_size")
        )
        outline_form.addRow("Size", self.outline_size)
        self.outline_color = ColorField(DEFAULT_OUTLINE_COLOR, self.outline_group)
        self.outline_color.colorChanged.connect(
            lambda value: self._edit({"outline_color": value}, "outline_color")
        )
        outline_form.addRow("Color", self.outline_color)
        self.outline_opacity, _ = self._add_percent_row(
            outline_form, "Opacity", "outline_opacity"
        )
        layout.addWidget(self.outline_group)

        # Background
        bg_group = QGroupBox("Background", self.text_controls)
        bg_form = QFormLayout(bg_group)
        self.bg_color = ColorField(DEFAULT_BACKGROUND_COLOR, bg_group)
        self.bg_color.colorChanged.connect(
            lambda value: self._edit({"background_color": value}, "background_color")
        )
        bg_form.addRow("Color", self.bg_color)
        self.bg_opacity, _ = self._add_percent_row(bg_form, "Opacity", "background_opacity")
        layout.addWidget(bg_group)

        # Alignment & extents
        align_group = QGroupBox("Alignment && Extents", self.text_controls)
        align_form = QFormLayout(align_group)
        self.h_align_combo = QComboBox()
        for label, value in ALIGN_H:
            self.h_align_combo.addItem(label, value)
        self.h_align_combo.currentIndexChanged.connect(
            lambda _i: self._edit({"h_align": self.h_align_combo.currentData()})
        )
        align_form.addRow("Horizontal", self.h_align_combo)
        self.v_align_combo = QComboBox()
        for label, value in ALIGN_V:
            self.v_align_combo.addItem(label, value)
        self.v_align_combo.currentIndexChanged.connect(
            lambda _i: self._edit({"v_align": self.v_align_combo.currentData()})
        )
        align_form.addRow("Vertical", self.v_align_combo)
        self.custom_extents_cb = QCheckBox("Custom Text Extents")
        self.custom_extents_cb.toggled.connect(
            lambda checked: self._edit(
                {"custom_extents": bool(checked)}, "custom_extents"
            )
        )
        align_form.addRow(self.custom_extents_cb)
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(EXTENT_MIN, EXTENT_MAX)
        self.width_spin.setDecimals(1)
        self.width_spin.setSingleStep(10.0)
        self.width_spin.setSuffix(" px")
        self.width_spin.setKeyboardTracking(False)
        self.width_spin.valueChanged.connect(
            lambda v: self._edit({"width": float(v)}, "width")
        )
        align_form.addRow("Width", self.width_spin)
        self.height_spin = QDoubleSpinBox()
        self.height_spin.setRange(EXTENT_MIN, EXTENT_MAX)
        self.height_spin.setDecimals(1)
        self.height_spin.setSingleStep(10.0)
        self.height_spin.setSuffix(" px")
        self.height_spin.setKeyboardTracking(False)
        self.height_spin.valueChanged.connect(
            lambda v: self._edit({"height": float(v)}, "height")
        )
        align_form.addRow("Height", self.height_spin)
        self.word_wrap_cb = QCheckBox("Word Wrap")
        self.word_wrap_cb.toggled.connect(
            lambda checked: self._edit({"word_wrap": bool(checked)}, "word_wrap")
        )
        align_form.addRow(self.word_wrap_cb)
        layout.addWidget(align_group)

        # Character spacing
        spacing_group = QGroupBox("Character Spacing", self.text_controls)
        spacing_form = QFormLayout(spacing_group)
        self.spacing_mode_combo = QComboBox()
        for label, value in SPACING_MODES:
            self.spacing_mode_combo.addItem(label, value)
        self.spacing_mode_combo.currentIndexChanged.connect(
            lambda _i: self._edit(
                {"letter_spacing_mode": self.spacing_mode_combo.currentData()},
                "letter_spacing_mode",
            )
        )
        spacing_form.addRow("Mode", self.spacing_mode_combo)
        self.spacing_spin = QDoubleSpinBox()
        self.spacing_spin.setRange(0.0, SPACING_MAX)
        self.spacing_spin.setDecimals(1)
        self.spacing_spin.setSingleStep(0.5)
        self.spacing_spin.setSuffix(" pt")
        self.spacing_spin.setKeyboardTracking(False)
        self.spacing_spin.valueChanged.connect(
            lambda v: self._edit({"letter_spacing_pt": float(v)}, "letter_spacing_pt")
        )
        spacing_form.addRow("Value", self.spacing_spin)
        layout.addWidget(spacing_group)

        self.delete_text_btn = QPushButton("Delete Text Box")
        self.delete_text_btn.clicked.connect(self._on_delete_text)
        layout.addWidget(self.delete_text_btn)

    def _add_percent_row(
        self, form: QFormLayout, label: str, field: str
    ) -> tuple[QSlider, QLabel]:
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        value_label = QLabel("100%")
        value_label.setMinimumWidth(42)
        value_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        row.addWidget(slider, 1)
        row.addWidget(value_label)
        slider.valueChanged.connect(
            lambda v, lbl=value_label: lbl.setText(f"{int(v)}%")
        )
        slider.valueChanged.connect(
            lambda v, f=field: self._edit({f: int(v) / 100.0}, f)
        )
        form.addRow(label, container)
        return slider, value_label

    def _edit(self, changes: dict, merge_key: str | None = None) -> None:
        if self._updating:
            return
        self.window.edit_selected_textbox(changes, merge_key=merge_key)

    def _on_text_changed(self) -> None:
        if self._updating:
            return
        self._edit({"text": self.text_edit.toPlainText()}, "text")

    def _on_font_changed(self, font: QFont) -> None:
        if self._updating:
            return
        self._edit({"font_family": font.family()}, "font_family")

    def _on_delete_text(self) -> None:
        if self._updating:
            return
        self.window.delete_selection()

    def _refresh_text_tab(self) -> None:
        c = self.canvas
        assert c is not None
        boxes = c.selected_textboxes()
        tb = c.selected_textbox()
        has = tb is not None
        self.text_controls.setEnabled(has)
        self.text_hint.setVisible(not has)
        self.delete_text_btn.setText(
            "Delete Text Boxes" if len(boxes) > 1 else "Delete Text Box"
        )
        if tb is None:
            return

        # Content (skip if equal so the cursor is preserved while typing).
        if self.text_edit.toPlainText() != tb.text:
            self.text_edit.setPlainText(tb.text)

        if self.font_combo.currentFont().family() != tb.font_family:
            with QSignalBlocker(self.font_combo):
                self.font_combo.setCurrentFont(QFont(tb.font_family))
        self._set_spin(self.font_size_spin, tb.font_size)
        self._set_check(self.bold_cb, tb.bold)
        self._set_check(self.italic_cb, tb.italic)
        self._set_check(self.underline_cb, tb.underline)
        self._set_check(self.strikeout_cb, tb.strikeout)

        self.text_color.set_color(tb.color)
        self._set_percent(self.text_opacity, tb.opacity)

        self._set_check(self.gradient_group, bool(tb.gradient_enabled))
        self.gradient_color.set_color(tb.gradient_color)
        self._set_percent(self.gradient_opacity, tb.gradient_opacity)
        self._set_spin(self.gradient_angle, tb.gradient_angle)

        self._set_check(self.outline_group, bool(tb.outline_enabled))
        self._set_spin(self.outline_size, tb.outline_size)
        self.outline_color.set_color(tb.outline_color)
        self._set_percent(self.outline_opacity, tb.outline_opacity)

        self.bg_color.set_color(tb.background_color)
        self._set_percent(self.bg_opacity, tb.background_opacity)

        self._set_combo(self.h_align_combo, tb.h_align)
        self._set_combo(self.v_align_combo, tb.v_align)
        self._set_check(self.custom_extents_cb, bool(tb.custom_extents))
        self._set_spin(self.width_spin, tb.width)
        self._set_spin(self.height_spin, tb.height)
        self._set_check(self.word_wrap_cb, bool(tb.word_wrap))

        self._set_combo(self.spacing_mode_combo, tb.letter_spacing_mode)
        self._set_spin(self.spacing_spin, tb.letter_spacing_pt)

    @staticmethod
    def _set_spin(spin: QDoubleSpinBox, value: float) -> None:
        if abs(float(spin.value()) - float(value)) > 1e-6:
            with QSignalBlocker(spin):
                spin.setValue(float(value))

    @staticmethod
    def _set_check(box: QCheckBox | QGroupBox, value: bool) -> None:
        if bool(box.isChecked()) != bool(value):
            with QSignalBlocker(box):
                box.setChecked(bool(value))

    @staticmethod
    def _set_percent(slider: QSlider, value: float) -> None:
        target = max(0, min(100, int(round(float(value) * 100.0))))
        if slider.value() != target:
            with QSignalBlocker(slider):
                slider.setValue(target)
        # Sync the sibling value label even when the slider was signalled.
        parent = slider.parentWidget()
        if parent is not None:
            for lbl in parent.findChildren(QLabel):
                if lbl.text().endswith("%"):
                    lbl.setText(f"{target}%")

    @staticmethod
    def _set_combo(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0 and combo.currentIndex() != index:
            with QSignalBlocker(combo):
                combo.setCurrentIndex(index)
