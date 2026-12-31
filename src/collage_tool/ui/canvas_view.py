"""Panoramic QGraphicsView canvas (SPEC.md sections 6-8).

Handles pan/zoom, cell and text selection, rubber-band and Shift-click
selection, mergeable highlights, drag-to-swap, PowerPoint-style crop mode,
text drag/resize with 6-screen-px snapping, empty-cell outlines, page
boundary guides, and OS file drag-and-drop (delegated to the main window).
"""

from __future__ import annotations

import math
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Iterable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QPainter,
    QPen,
    QPolygonF,
    QRegion,
)
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView

from ..core import commands as cmd
from ..core import models
from ..core.grid_math import (
    GridMetrics,
    Rect,
    cell_at,
    cell_rect,
    compute_grid,
    page_bounds,
    page_index_at,
    region_rect,
)
from ..core.models import Cell, MergedRegion, Project, TextBox
from ..media.cache import MediaCache
from ..media.importer import is_supported, register_heif
from ..rendering import painter as render

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SELECTION_COLOR = QColor("#3DA5FF")
SNAP_GUIDE_COLOR = QColor("#00E5FF")
CROP_OUTLINE_COLOR = QColor("#FFC857")
PAGE_GUIDE_COLOR = QColor(255, 255, 255, 110)
EMPTY_OUTLINE_COLOR = QColor(255, 255, 255, 40)
MERGED_EMPTY_OUTLINE_COLOR = QColor(255, 255, 255, 90)
MISSING_BG = QColor("#2B1518")
MISSING_FG = QColor("#FF8A80")
CROP_DIM_OPACITY = 0.28
SNAP_THRESHOLD_PX = 6.0
DRAG_THRESHOLD_PX = 4.0
HANDLE_SIZE_PX = 12.0
TEXT_MIN_WIDTH = 40.0
TEXT_MIN_HEIGHT = 20.0
MIN_CROP_ZOOM = 1.0
MAX_CROP_ZOOM = 5.0
ZOOM_STEP = 1.0015
MIN_VIEW_SCALE = 0.015
MAX_VIEW_SCALE = 4.0
CLICK_ZOOM_STEP = 1.25
THUMB_CACHE_SIZE = 256

# Pasteboard / canvas presentation.
PASTEBOARD_COLOR = QColor("#22252C")
CANVAS_BORDER_COLOR = QColor("#7A869A")
CANVAS_BORDER_WIDTH = 1.5
SCENE_PAD_PAGES_X = 2.0
SCENE_PAD_PAGES_Y = 2.0
FIT_MARGIN_PX = 12.0
PAGE_GUIDE_BLEED_PX = 24.0
PAGE_LABEL_TOP_BAND_PX = 36.0
PAGE_LABEL_HEIGHT_PX = 20.0
PAGE_LABEL_PAD_X = 8.0
PAGE_LABEL_GAP_PX = 6.0
PAGE_LABEL_FONT_PX = 11
PAGE_LABEL_COMPACT_WIDTH_PX = 96.0
PAGE_LABEL_MIN_PAGE_WIDTH_PX = 28.0
PAGE_LABEL_BG = QColor(35, 39, 48, 230)
PAGE_LABEL_BORDER = QColor(255, 255, 255, 45)
PAGE_LABEL_TEXT = QColor("#C8CFDB")

Box = tuple[int, int, int, int]


def _cosmetic_pen(
    color: QColor, width: float = 1.0, style: Qt.PenStyle = Qt.PenStyle.SolidLine
) -> QPen:
    pen = QPen(color)
    pen.setCosmetic(True)
    pen.setWidthF(width)
    pen.setStyle(style)
    return pen


def _rectf(rect: Rect) -> QRectF:
    return QRectF(rect.x, rect.y, rect.width, rect.height)


# ---------------------------------------------------------------------------
# Scene items
# ---------------------------------------------------------------------------


class RegionItem(QGraphicsItem):
    """Paints one populated base cell or merged region with its media."""

    def __init__(
        self,
        region: Cell | MergedRegion,
        rect: Rect,
        image: QImage | None,
        media_type: str | None,
    ) -> None:
        super().__init__()
        self.region = region
        self.rect = rect
        self.image = image
        self.media_type = media_type
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(1.0)

    def boundingRect(self) -> QRectF:  # noqa: N802 - Qt API
        return _rectf(self.rect)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.save()
        try:
            if self.image is None or self.image.isNull():
                self._paint_missing(painter)
            else:
                render.draw_media(
                    painter,
                    self.rect,
                    self.image,
                    self.region.zoom,
                    self.region.offset_x,
                    self.region.offset_y,
                )
                if self.media_type == "video":
                    self._paint_video_badge(painter)
        finally:
            painter.restore()

    def _paint_missing(self, painter: QPainter) -> None:
        rect = _rectf(self.rect)
        painter.fillRect(rect, MISSING_BG)
        painter.setPen(_cosmetic_pen(MISSING_FG, 1.2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect.adjusted(1, 1, -1, -1))
        label_size = max(12.0, min(self.rect.height * 0.09, self.rect.width * 0.08))
        painter.setPen(MISSING_FG)
        font = QFont()
        font.setPixelSize(int(label_size))
        font.setBold(True)
        painter.setFont(font)
        name = Path(self.region.media or "").name
        text = f"Missing Media\n{name}" if name else "Missing Media"
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)

    def _paint_video_badge(self, painter: QPainter) -> None:
        radius = max(8.0, min(self.rect.width, self.rect.height) * 0.055)
        cx = self.rect.x + self.rect.width - radius * 1.9
        cy = self.rect.y + radius * 1.9
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 150))
        painter.drawEllipse(QPointF(cx, cy), radius, radius)
        triangle = QPolygonF(
            [
                QPointF(cx - radius * 0.30, cy - radius * 0.48),
                QPointF(cx - radius * 0.30, cy + radius * 0.48),
                QPointF(cx + radius * 0.52, cy),
            ]
        )
        painter.setBrush(QColor(255, 255, 255, 235))
        painter.drawPolygon(triangle)


class TextBoxItem(QGraphicsItem):
    """Delegates entirely to the shared ``render_textbox`` renderer."""

    def __init__(self, textbox: TextBox) -> None:
        super().__init__()
        self.textbox = textbox
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(2.0)

    def boundingRect(self) -> QRectF:  # noqa: N802 - Qt API
        tb = self.textbox
        return QRectF(tb.x, tb.y, tb.width, tb.height)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        render.render_textbox(painter, self.textbox)


# ---------------------------------------------------------------------------
# Canvas view
# ---------------------------------------------------------------------------


class CanvasView(QGraphicsView):
    """Panoramic collage canvas."""

    @property
    def selected_text_id(self) -> str | None:
        return self._selected_text_id

    @selected_text_id.setter
    def selected_text_id(self, value: str | None) -> None:
        self._selected_text_id = value
        if value is None:
            self.selected_text_ids = set()
        elif not hasattr(self, "selected_text_ids"):
            self.selected_text_ids = {value}
        elif value not in self.selected_text_ids:
            self.selected_text_ids = {value}

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        register_heif()
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setBackgroundBrush(QBrush(PASTEBOARD_COLOR))
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.project: Project | None = None
        self.project_dir: Path | None = None
        self.undo_stack = None
        self.cache: MediaCache | None = None
        self.metrics: GridMetrics | None = None

        self.selected_cells: set[tuple[int, int]] = set()
        self.selected_text_ids: set[str] = set()
        self._selected_text_id: str | None = None
        self.crop_key: Box | None = None

        self.snap_enabled = True
        self.show_empty_outlines = True
        self.show_page_guides = True

        # Callbacks wired by MainWindow.
        self.on_status: Callable[[str], None] | None = None
        self.on_selection_changed: Callable[[], None] | None = None
        self.on_command_applied: Callable[[], None] | None = None
        self.on_live_changed: Callable[[], None] | None = None
        self.on_drop_files: Callable[[list[Path], int, int], None] | None = None
        self.on_begin_crop: Callable[[Box], None] | None = None
        self.on_crop_preview: Callable[[float, float, float], None] | None = None
        self.on_commit_crop: Callable[[], None] | None = None
        self.on_view_changed: Callable[[], None] | None = None
        self.on_text_format_target: Callable[[str], bool] | None = None
        self.on_format_painter_cancel: Callable[[], None] | None = None
        self.format_painter_active = False

        self._region_items: dict[Box, RegionItem] = {}
        self._text_items: dict[str, TextBoxItem] = {}
        # Items removed from the scene are retired here instead of being
        # dropped immediately: destroying a QGraphicsItem synchronously while
        # Qt is still processing an input event can crash later painting.
        self._retired_items: list[QGraphicsItem] = []
        self._thumb_cache: OrderedDict[tuple[str, int], QImage | None] = OrderedDict()

        # Interaction state.
        self._mode: str | None = None
        self._press_scene = QPointF()
        self._press_view = QPointF()
        self._last_pan_view = QPointF()
        self._before_state: dict | None = None
        self._drag_text_id: str | None = None
        self._drag_orig: tuple[float, ...] = ()
        self._drag_origins: dict[str, tuple[float, float, float, float]] = {}
        self._pending_collapse_text_id: str | None = None
        self._drag_cell: tuple[int, int] | None = None
        self._swap_target: Box | None = None
        self._swap_target_cell: tuple[int, int] | None = None
        self._rubber_start = QPointF()
        self._rubber_rect: QRectF | None = None
        self._rubber_click_cell: tuple[int, int] | None = None
        self._rubber_additive = False
        self._moved = False
        self._text_guides: list[tuple[str, float]] = []
        self._space_down = False

        self.horizontalScrollBar().valueChanged.connect(self._on_scroll_changed)
        self.horizontalScrollBar().rangeChanged.connect(
            self._on_scroll_range_changed
        )

    # -- context ---------------------------------------------------------

    def set_context(
        self,
        project: Project,
        project_dir: str | Path,
        undo_stack=None,
        cache: MediaCache | None = None,
    ) -> None:
        self.end_crop_mode(commit=False)
        self.project = project
        self.project_dir = Path(project_dir)
        self.undo_stack = undo_stack
        self.cache = cache or MediaCache(self.project_dir)
        self.metrics = compute_grid(
            project.pages, project.rows, project.header_reserve
        )
        self._region_items.clear()
        self._text_items.clear()
        self._retired_items.clear()
        self._thumb_cache.clear()
        self._scene.clear()
        self.selected_cells = set()
        self.selected_text_ids = set()
        self._selected_text_id = None
        self._drag_origins = {}
        self._pending_collapse_text_id = None
        self.crop_key = None
        self._mode = None
        self.format_painter_active = False
        self._scene.setSceneRect(self._padded_scene_rect())
        self.sync_from_project()
        self.fit_page(0)
        self._notify_selection_changed()

    # -- project sync ----------------------------------------------------

    def sync_from_project(self) -> None:
        if self.project is None:
            return
        self.metrics = compute_grid(
            self.project.pages, self.project.rows, self.project.header_reserve
        )
        self._scene.setSceneRect(self._padded_scene_rect())

        desired: dict[Box, tuple[Cell | MergedRegion, Rect]] = {}
        for region in render.iter_media_regions(self.project):
            bounds = models.region_bounds(region)
            desired[bounds] = (
                region,
                region_rect(self.metrics, *bounds),
            )

        for key in list(self._region_items):
            if key not in desired:
                item = self._region_items.pop(key)
                self._scene.removeItem(item)
                self._retired_items.append(item)
        for key, (region, rect) in desired.items():
            image = self._load_thumb(region)
            item = self._region_items.get(key)
            if item is None:
                item = RegionItem(region, rect, image, region.media_type)
                self._region_items[key] = item
                self._scene.addItem(item)
            else:
                item.region = region
                item.rect = rect
                item.image = image
                item.media_type = region.media_type
                item.update()

        desired_text = {tb.id: tb for tb in self.project.text_boxes}
        for tid in list(self._text_items):
            if tid not in desired_text:
                item = self._text_items.pop(tid)
                self._scene.removeItem(item)
                self._retired_items.append(item)
        for tid, tb in desired_text.items():
            item = self._text_items.get(tid)
            if item is None:
                item = TextBoxItem(tb)
                self._text_items[tid] = item
                self._scene.addItem(item)
            else:
                item.textbox = tb
                item.prepareGeometryChange()
                item.update()

        # Prune stale selection / crop state.
        if self.metrics.columns > 0:
            valid = {
                (r, c)
                for r in range(self.metrics.rows)
                for c in range(self.metrics.columns)
            }
            self.selected_cells &= valid
        else:
            self.selected_cells = set()
        self.selected_text_ids &= set(desired_text)
        if self._selected_text_id not in desired_text:
            self._selected_text_id = None
        if self._selected_text_id is None and self.selected_text_ids:
            ordered = [
                tb.id for tb in self.project.text_boxes
                if tb.id in self.selected_text_ids
            ]
            self._selected_text_id = ordered[-1] if ordered else None
        elif (
            self._selected_text_id is not None
            and self._selected_text_id not in self.selected_text_ids
        ):
            self.selected_text_ids.add(self._selected_text_id)
        if self.crop_key is not None and self.crop_key not in desired:
            self.crop_key = None
        self.viewport().update()

    def refresh_live(self) -> None:
        """Refresh item visuals after in-place live edits (crop/slider)."""
        bounds = self.crop_key or self.selected_region_bounds()
        if bounds is not None:
            item = self._region_items.get(bounds)
            if item is not None:
                item.update()
        for item in self._text_items.values():
            item.update()
        self.viewport().update()

    def _load_thumb(self, region: Cell | MergedRegion) -> QImage | None:
        media = region.media or ""
        is_video = region.media_type == "video"
        start = int(region.video_start_frame) if is_video else 0
        key = (media, start)
        if key in self._thumb_cache:
            self._thumb_cache.move_to_end(key)
            return self._thumb_cache[key]
        path: Path | None = None
        if self.cache is not None and media:
            try:
                path = self.cache.get_thumbnail_path(
                    media, "video" if is_video else "image", start
                )
            except Exception:  # noqa: BLE001 - unreadable media -> placeholder
                path = None
        image = render.load_qimage(path) if path is not None else None
        if image is not None and image.isNull():
            image = None
        self._thumb_cache[key] = image
        if len(self._thumb_cache) > THUMB_CACHE_SIZE:
            self._thumb_cache.popitem(last=False)
        return image

    # -- selection helpers ----------------------------------------------

    def clear_selection(self) -> None:
        changed = (
            bool(self.selected_cells)
            or bool(self.selected_text_ids)
            or self._selected_text_id is not None
        )
        self.selected_cells = set()
        self.selected_text_ids = set()
        self._selected_text_id = None
        if changed:
            self._notify_selection_changed()
        self.viewport().update()

    def select_text(self, text_id: str, additive: bool = False) -> None:
        if self.project is None or self.project.find_textbox(text_id) is None:
            return
        changed = False
        if additive:
            if self.selected_cells:
                self.selected_cells = set()
                changed = True
            if text_id in self.selected_text_ids:
                self.selected_text_ids.discard(text_id)
                if self._selected_text_id == text_id:
                    ordered = [
                        tb.id for tb in self.project.text_boxes
                        if tb.id in self.selected_text_ids
                    ]
                    self._selected_text_id = ordered[-1] if ordered else None
                changed = True
            else:
                self.selected_text_ids.add(text_id)
                self._selected_text_id = text_id
                changed = True
        else:
            if self.selected_cells:
                self.selected_cells = set()
                changed = True
            if (
                self.selected_text_ids != {text_id}
                or self._selected_text_id != text_id
            ):
                self.selected_text_ids = {text_id}
                self._selected_text_id = text_id
                changed = True
        if changed:
            self._notify_selection_changed()
        self.viewport().update()

    def select_texts(
        self, text_ids: Iterable[str], primary: str | None = None
    ) -> None:
        if self.project is None:
            return
        wanted = set(text_ids)
        ordered = [tb.id for tb in self.project.text_boxes if tb.id in wanted]
        if not ordered:
            return
        new_set = set(ordered)
        new_primary = primary if primary in new_set else ordered[-1]
        changed = False
        if self.selected_cells:
            self.selected_cells = set()
            changed = True
        if self.selected_text_ids != new_set or self._selected_text_id != new_primary:
            self.selected_text_ids = new_set
            self._selected_text_id = new_primary
            changed = True
        if changed:
            self._notify_selection_changed()
        self.viewport().update()

    def selected_textboxes(self) -> list[TextBox]:
        if self.project is None:
            return []
        ids = set(self.selected_text_ids)
        if self._selected_text_id is not None:
            ids.add(self._selected_text_id)
        if not ids:
            return []
        return [tb for tb in self.project.text_boxes if tb.id in ids]

    def _single_selected_text_id(self) -> str | None:
        if len(self.selected_text_ids) == 1:
            return next(iter(self.selected_text_ids))
        return None

    def selected_region_bounds(self) -> Box | None:
        """Bounds of the primary region touched by the cell selection."""
        if self.project is None or not self.selected_cells:
            return None
        r, c = sorted(self.selected_cells)[0]
        merged = models.owning_merged(self.project, r, c)
        if merged is not None:
            return models.region_bounds(merged)
        return (r, c, r, c)

    def selected_textbox(self) -> TextBox | None:
        if self.project is None or self.selected_text_id is None:
            return None
        return self.project.find_textbox(self.selected_text_id)

    def _notify_selection_changed(self) -> None:
        if self.on_selection_changed is not None:
            self.on_selection_changed()
        self.viewport().update()

    def _status(self, message: str) -> None:
        if self.on_status is not None:
            self.on_status(message)

    def _notify_live(self) -> None:
        if self.on_live_changed is not None:
            self.on_live_changed()

    # -- geometry helpers -------------------------------------------------

    def _padded_scene_rect(self) -> QRectF:
        m = self.metrics
        if m is None:
            return QRectF()
        pad_x = max(1.0, float(m.panel_width)) * SCENE_PAD_PAGES_X
        pad_y = max(1.0, float(m.panel_height)) * SCENE_PAD_PAGES_Y
        return QRectF(
            -pad_x,
            -pad_y,
            float(m.width) + 2.0 * pad_x,
            float(m.height) + 2.0 * pad_y,
        )

    def _after_view_change(self) -> None:
        self.viewport().update()
        if self.on_view_changed is not None:
            self.on_view_changed()

    def _on_scroll_changed(self, _value: int) -> None:
        self._after_view_change()

    def _on_scroll_range_changed(self, _minimum: int, _maximum: int) -> None:
        self._after_view_change()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if self.project is not None and self.metrics is not None:
            self._after_view_change()

    def _to_scene(self, view_pos: QPointF) -> QPointF:
        inverted, ok = self.viewportTransform().inverted()
        if ok:
            return inverted.map(view_pos)
        return self.mapToScene(view_pos.toPoint())

    def _view_scale(self) -> float:
        return max(1e-6, abs(float(self.transform().m11())))

    def _region_for_bounds(self, bounds: Box) -> Cell | MergedRegion | None:
        if self.project is None:
            return None
        r0, c0, r1, c1 = bounds
        if (r0, c0) == (r1, c1):
            merged = models.owning_merged(self.project, r0, c0)
            if merged is not None and models.region_bounds(merged) == bounds:
                return merged
            return self.project.cells.get((r0, c0))
        for merged in self.project.merged_regions:
            if models.region_bounds(merged) == bounds:
                return merged
        return None

    def _region_bounds_for_cell(self, r: int, c: int) -> Box:
        assert self.project is not None
        merged = models.owning_merged(self.project, r, c)
        if merged is not None:
            return models.region_bounds(merged)
        return (r, c, r, c)

    def _occupied_bounds_at(self, scene: QPointF) -> Box | None:
        if self.project is None or self.metrics is None:
            return None
        cell = cell_at(self.metrics, scene.x(), scene.y())
        if cell is None:
            return None
        region = models.owning_region(self.project, cell[0], cell[1])
        if region is None or region.media is None:
            return None
        return models.region_bounds(region)

    def _text_at(self, scene: QPointF) -> str | None:
        if self.project is None:
            return None
        for tb in reversed(self.project.text_boxes):
            if (
                tb.x <= scene.x() <= tb.x + tb.width
                and tb.y <= scene.y() <= tb.y + tb.height
            ):
                return tb.id
        return None

    def _text_handle_rect(self, text_id: str) -> QRectF | None:
        if self.project is None:
            return None
        tb = self.project.find_textbox(text_id)
        if tb is None:
            return None
        half = HANDLE_SIZE_PX / self._view_scale() / 2.0
        return QRectF(
            tb.x + tb.width - half, tb.y + tb.height - half, half * 2, half * 2
        )

    def _visible_cells(self, rect: QRectF) -> Iterable[tuple[int, int]]:
        m = self.metrics
        if m is None or m.columns <= 0:
            return
        step_x = m.cell_width + m.gap
        step_y = m.cell_height + m.gap
        if step_x <= 0 or step_y <= 0:
            return
        c0 = max(0, int(math.floor((rect.left() - m.margin_left) / step_x)))
        c1 = min(
            m.columns - 1,
            int(math.floor((rect.right() - m.margin_left) / step_x)),
        )
        r0 = max(0, int(math.floor((rect.top() - m.grid_top) / step_y)))
        r1 = min(
            m.rows - 1, int(math.floor((rect.bottom() - m.grid_top) / step_y))
        )
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                yield (r, c)

    def _cells_in_rect(self, rect: QRectF) -> set[tuple[int, int]]:
        if self.metrics is None:
            return set()
        wanted = Rect(rect.x(), rect.y(), rect.width(), rect.height())
        found: set[tuple[int, int]] = set()
        for r, c in self._visible_cells(rect):
            if cell_rect(self.metrics, r, c).intersects(wanted):
                found.add((r, c))
        return found

    # -- view navigation --------------------------------------------------

    def _fit_rect(self, rect: QRectF, top_band_px: float = 0.0) -> None:
        vw = max(1, self.viewport().width())
        vh = max(1, self.viewport().height())
        avail_w = max(1.0, vw - 2.0 * FIT_MARGIN_PX)
        avail_h = max(1.0, vh - 2.0 * FIT_MARGIN_PX - top_band_px)
        scale = min(
            avail_w / max(rect.width(), 1e-6),
            avail_h / max(rect.height(), 1e-6),
        )
        scale = max(MIN_VIEW_SCALE, min(MAX_VIEW_SCALE, scale))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        try:
            self.resetTransform()
            self.scale(scale, scale)
            center = rect.center()
            # Leave room above the canvas for the page labels.
            self.centerOn(
                center.x(),
                center.y() - top_band_px / (2.0 * scale),
            )
        finally:
            self.setTransformationAnchor(
                QGraphicsView.ViewportAnchor.AnchorUnderMouse
            )
        self._after_view_change()

    def fit_page(self, page_index: int = 0) -> None:
        if self.project is None or self.metrics is None:
            return
        idx = max(0, min(self.metrics.pages - 1, int(page_index)))
        x0, x1 = page_bounds(self.metrics, idx)
        self._fit_rect(
            QRectF(x0, 0.0, x1 - x0, self.metrics.height),
            top_band_px=PAGE_LABEL_TOP_BAND_PX,
        )

    def fit_all(self) -> None:
        if self.project is None or self.metrics is None:
            return
        self._fit_rect(
            QRectF(0.0, 0.0, self.metrics.width, self.metrics.height),
            top_band_px=PAGE_LABEL_TOP_BAND_PX,
        )

    def _zoom_by(self, factor: float) -> None:
        if self.project is None:
            return
        scale = self._view_scale()
        new_scale = max(MIN_VIEW_SCALE, min(MAX_VIEW_SCALE, scale * factor))
        if abs(new_scale - scale) < 1e-9:
            return
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.scale(new_scale / scale, new_scale / scale)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self._after_view_change()

    def _clamp_zoom(self) -> None:
        scale = self._view_scale()
        clamped = max(MIN_VIEW_SCALE, min(MAX_VIEW_SCALE, scale))
        if abs(clamped - scale) > 1e-9:
            self.scale(clamped / scale, clamped / scale)

    def zoom_in(self) -> None:
        self._zoom_by(CLICK_ZOOM_STEP)

    def zoom_out(self) -> None:
        self._zoom_by(1.0 / CLICK_ZOOM_STEP)

    def jump_to_page(self, page_index: int) -> None:
        if self.project is None or self.metrics is None:
            return
        idx = max(0, min(self.metrics.pages - 1, int(page_index)))
        x0, x1 = page_bounds(self.metrics, idx)
        self.centerOn((x0 + x1) / 2.0, self.metrics.height / 2.0)
        self._after_view_change()

    def current_page(self) -> int:
        if self.project is None or self.metrics is None:
            return 0
        center = self.mapToScene(self.viewport().rect().center())
        return page_index_at(self.metrics, center.x())

    def zoom_percent(self) -> int:
        return int(round(self._view_scale() * 100.0))

    # -- crop mode ----------------------------------------------------------

    @property
    def crop_mode_active(self) -> bool:
        return self.crop_key is not None

    def enter_crop_mode(self, bounds: Box) -> None:
        if self.project is None or bounds not in self._region_items:
            return
        self.crop_key = bounds
        self._mode = None
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        if self.on_begin_crop is not None:
            self.on_begin_crop(bounds)
        self._status(
            "Crop Mode: drag to pan, mouse wheel or slider to zoom, "
            "Enter/Esc or click outside to finish"
        )
        self._notify_selection_changed()
        self.viewport().update()

    def end_crop_mode(self, commit: bool = True) -> None:
        if self.crop_key is None:
            return
        was_active = True
        self.crop_key = None
        self._mode = None
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        if commit and self.on_commit_crop is not None:
            self.on_commit_crop()
        if was_active:
            self._status("Crop Mode finished")
        self._notify_selection_changed()
        self.viewport().update()

    def exit_crop_mode(self, commit: bool = True) -> None:
        self.end_crop_mode(commit=commit)

    def set_crop_zoom_slider(self, zoom: float) -> None:
        """Called by the inspector slider while editing crop."""
        if self.crop_key is None:
            return
        region = self._region_for_bounds(self.crop_key)
        if region is None:
            return
        zoom = max(MIN_CROP_ZOOM, min(MAX_CROP_ZOOM, float(zoom)))
        if self.on_crop_preview is not None:
            self.on_crop_preview(zoom, region.offset_x, region.offset_y)

    # -- selection actions --------------------------------------------------

    def delete_selection(self) -> None:
        if self.project is None or self.undo_stack is None:
            return
        if self.crop_key is not None:
            self.end_crop_mode(commit=True)
            return
        selected_textboxes = self.selected_textboxes()
        if selected_textboxes:
            text_ids = [tb.id for tb in selected_textboxes]
            self.selected_text_ids = set()
            self._selected_text_id = None
            if len(text_ids) == 1:
                cmd.do_remove_textbox(
                    self.undo_stack,
                    self.project,
                    text_ids[0],
                    on_applied=self.on_command_applied,
                )
            else:
                cmd.do_remove_textboxes(
                    self.undo_stack,
                    self.project,
                    text_ids,
                    on_applied=self.on_command_applied,
                )
            self._notify_selection_changed()
            return
        if self.selected_cells:
            pushed = cmd.do_clear_regions(
                self.undo_stack,
                self.project,
                sorted(self.selected_cells),
                on_applied=self.on_command_applied,
            )
            if not pushed:
                self._status("Nothing to clear in the selection")

    # -- snapping -----------------------------------------------------------

    def _apply_snap(
        self,
        textbox: TextBox,
        nx: float,
        ny: float,
        exclude_ids: set[str] | None = None,
    ) -> tuple[float, float]:
        assert self.metrics is not None and self.project is not None
        threshold = SNAP_THRESHOLD_PX / self._view_scale()
        m = self.metrics
        x_targets: list[float] = [
            m.margin_left + c * (m.cell_width + m.gap) for c in range(m.columns)
        ]
        y_targets: list[float] = [
            m.grid_top + r * (m.cell_height + m.gap) + m.cell_height
            for r in range(m.rows)
        ]
        excluded = set(exclude_ids or ())
        excluded.add(textbox.id)
        for other in self.project.text_boxes:
            if other.id in excluded:
                continue
            x_targets.append(other.x)
            y_targets.append(other.y + other.height)

        best_dx: float | None = None
        best_tx: float | None = None
        for tx in x_targets:
            d = tx - nx
            if abs(d) <= threshold and (best_dx is None or abs(d) < abs(best_dx)):
                best_dx, best_tx = d, tx
        if best_tx is not None:
            nx = best_tx
            self._text_guides.append(("v", best_tx))

        bottom = ny + textbox.height
        best_dy: float | None = None
        best_ty: float | None = None
        for ty in y_targets:
            d = ty - bottom
            if abs(d) <= threshold and (best_dy is None or abs(d) < abs(best_dy)):
                best_dy, best_ty = d, ty
        if best_ty is not None:
            ny = best_ty - textbox.height
            self._text_guides.append(("h", best_ty))
        return nx, ny

    # -- mouse events -------------------------------------------------------

    def _drag_exceeded(self, view_pos: QPointF) -> bool:
        delta = view_pos - self._press_view
        return math.hypot(delta.x(), delta.y()) >= DRAG_THRESHOLD_PX

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if self.project is None or self.metrics is None:
            super().mousePressEvent(event)
            return
        view_pos = event.position()
        scene = self._to_scene(view_pos)
        button = event.button()
        mods = event.modifiers()

        if button == Qt.MouseButton.MiddleButton or (
            button == Qt.MouseButton.LeftButton and self._space_down
        ):
            self._mode = "pan"
            self._last_pan_view = view_pos
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if button != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        self._press_scene = scene
        self._press_view = view_pos
        self._before_state = None
        self._moved = False
        self._pending_collapse_text_id = None
        self._text_guides = []

        if self.crop_key is not None:
            cell = cell_at(self.metrics, scene.x(), scene.y())
            inside = (
                cell is not None
                and self.crop_key[0] <= cell[0] <= self.crop_key[2]
                and self.crop_key[1] <= cell[1] <= self.crop_key[3]
            )
            if inside:
                region = self._region_for_bounds(self.crop_key)
                if region is not None:
                    self._mode = "crop_pan"
                    self._drag_orig = (
                        float(region.offset_x),
                        float(region.offset_y),
                        float(region.zoom),
                    )
                    self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
                    event.accept()
                    return
            self.end_crop_mode(commit=True)
            event.accept()
            return

        if self.format_painter_active:
            text_id = self._text_at(scene)
            if text_id is not None:
                if self.on_text_format_target is not None:
                    self.on_text_format_target(text_id)
                event.accept()
                return
            if self.on_format_painter_cancel is not None:
                self.on_format_painter_cancel()

        # Resize handle of the single selected text box.
        single_text_id = self._single_selected_text_id()
        if single_text_id is not None:
            handle = self._text_handle_rect(single_text_id)
            tb = self.project.find_textbox(single_text_id)
            if handle is not None and tb is not None and handle.contains(scene):
                self._mode = "text_resize"
                self._drag_text_id = tb.id
                self._drag_orig = (tb.x, tb.y, tb.width, tb.height)
                self._before_state = cmd.snapshot(self.project)
                event.accept()
                return

        # Text box hit (topmost first).
        text_id = self._text_at(scene)
        if text_id is not None:
            tb = self.project.find_textbox(text_id)
            if tb is not None:
                additive = bool(
                    mods
                    & (
                        Qt.KeyboardModifier.ShiftModifier
                        | Qt.KeyboardModifier.ControlModifier
                    )
                )
                if additive:
                    self.select_text(text_id, additive=True)
                    event.accept()
                    return
                collapse_single = (
                    len(self.selected_text_ids) > 1
                    and text_id in self.selected_text_ids
                )
                if self.selected_cells or text_id not in self.selected_text_ids:
                    self.select_text(text_id)
                elif self._selected_text_id != text_id:
                    self._selected_text_id = text_id
                    self._notify_selection_changed()
                if collapse_single:
                    self._pending_collapse_text_id = text_id
                selected = self.selected_textboxes()
                self._drag_origins = {
                    box.id: (box.x, box.y, box.width, box.height)
                    for box in selected
                }
                if tb.id not in self._drag_origins:
                    self._drag_origins[tb.id] = (tb.x, tb.y, tb.width, tb.height)
                self._mode = "text_move"
                self._drag_text_id = text_id
                self._drag_orig = (tb.x, tb.y, tb.width, tb.height)
                self._before_state = cmd.snapshot(self.project)
                self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
                event.accept()
                return

        cell = cell_at(self.metrics, scene.x(), scene.y())
        if cell is not None:
            r, c = cell
            if mods & Qt.KeyboardModifier.ShiftModifier:
                self.selected_text_id = None
                if (r, c) in self.selected_cells:
                    self.selected_cells.discard((r, c))
                else:
                    self.selected_cells.add((r, c))
                self._notify_selection_changed()
                event.accept()
                return
            bounds = self._occupied_bounds_at(scene)
            if bounds is not None:
                if self.selected_text_id is not None or self.selected_cells != {(r, c)}:
                    self.selected_text_id = None
                    self.selected_cells = {(r, c)}
                    self._notify_selection_changed()
                self._mode = "swap_pending"
                self._before_state = cmd.snapshot(self.project)
                self._drag_cell = (r, c)
                self._swap_target = None
                self._swap_target_cell = None
                event.accept()
                return
            # Empty grid cell: click-select or rubber-band start.
            self._mode = "rubber_pending"
            self._rubber_start = scene
            self._rubber_click_cell = (r, c)
            self._rubber_additive = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            self._rubber_rect = None
            event.accept()
            return

        # Outside the grid: rubber-band / clear selection.
        self._mode = "rubber_pending"
        self._rubber_start = scene
        self._rubber_click_cell = None
        self._rubber_additive = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        self._rubber_rect = None
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt API
        if (
            self.project is None
            or self.metrics is None
            or event.button() != Qt.MouseButton.LeftButton
        ):
            super().mouseDoubleClickEvent(event)
            return
        if self.crop_key is not None:
            self.end_crop_mode(commit=True)
            event.accept()
            return
        scene = self._to_scene(event.position())
        self._mode = None
        bounds = self._occupied_bounds_at(scene)
        if bounds is not None and self._text_at(scene) is None:
            cell = cell_at(self.metrics, scene.x(), scene.y())
            if cell is not None:
                self.selected_text_id = None
                self.selected_cells = {cell}
                self.enter_crop_mode(bounds)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.project is None or self.metrics is None:
            super().mouseMoveEvent(event)
            return
        view_pos = event.position()
        scene = self._to_scene(view_pos)
        mods = event.modifiers()

        if self._mode == "pan":
            delta = view_pos - self._last_pan_view
            self._last_pan_view = view_pos
            hbar = self.horizontalScrollBar()
            vbar = self.verticalScrollBar()
            hbar.setValue(hbar.value() - int(round(delta.x())))
            vbar.setValue(vbar.value() - int(round(delta.y())))
            event.accept()
            return
        if self._mode == "crop_pan":
            self._handle_crop_pan(scene)
            event.accept()
            return
        if self._mode == "text_move":
            self._handle_text_move(view_pos, scene, mods)
            event.accept()
            return
        if self._mode == "text_resize":
            self._handle_text_resize(view_pos, scene)
            event.accept()
            return
        if self._mode in ("swap_pending", "swap"):
            self._handle_swap_drag(view_pos, scene)
            event.accept()
            return
        if self._mode in ("rubber_pending", "rubber"):
            self._handle_rubber_drag(view_pos, scene, mods)
            event.accept()
            return

        self._update_hover_cursor(scene)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.project is None or self.metrics is None:
            super().mouseReleaseEvent(event)
            return
        if self._mode == "pan":
            self._end_pan()
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        scene = self._to_scene(event.position())
        mode = self._mode

        if mode == "crop_pan":
            self._mode = None
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            self._notify_live()
            event.accept()
            return
        if mode in ("text_move", "text_resize"):
            self._finish_text_drag(mode)
            event.accept()
            return
        if mode == "swap":
            target_cell = self._swap_target_cell
            source_cell = self._drag_cell
            self._mode = None
            self._swap_target = None
            self._swap_target_cell = None
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
            self.viewport().update()
            if (
                target_cell is not None
                and source_cell is not None
                and self._region_bounds_for_cell(*source_cell)
                != self._region_bounds_for_cell(*target_cell)
                and self.undo_stack is not None
            ):
                pushed = cmd.do_swap_regions(
                    self.undo_stack,
                    self.project,
                    self.metrics,
                    source_cell[0],
                    source_cell[1],
                    target_cell[0],
                    target_cell[1],
                    on_applied=self.on_command_applied,
                )
                if pushed:
                    self._status("Swapped media between cells")
            event.accept()
            return
        if mode == "swap_pending":
            self._mode = None
            self._drag_cell = None
            self._before_state = None
            event.accept()
            return
        if mode == "rubber_pending":
            self._mode = None
            if not self._moved:
                self.selected_text_id = None
                if self._rubber_click_cell is not None:
                    self.selected_cells = {self._rubber_click_cell}
                else:
                    self.selected_cells = set()
                self._notify_selection_changed()
            self._rubber_rect = None
            self._rubber_click_cell = None
            self.viewport().update()
            event.accept()
            return
        if mode == "rubber":
            rect = self._rubber_rect
            cells = self._cells_in_rect(rect) if rect is not None else set()
            additive = self._rubber_additive
            self._mode = None
            self._rubber_rect = None
            self._rubber_click_cell = None
            self.selected_text_id = None
            if cells:
                if additive:
                    self.selected_cells |= cells
                else:
                    self.selected_cells = set(cells)
            elif not additive:
                self.selected_cells = set()
            self._notify_selection_changed()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.project is None or self.metrics is None:
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta == 0:
            event.accept()
            return
        if self.crop_key is not None:
            region = self._region_for_bounds(self.crop_key)
            if region is not None and self.on_crop_preview is not None:
                factor = 1.1 ** (delta / 120.0)
                zoom = max(
                    MIN_CROP_ZOOM,
                    min(MAX_CROP_ZOOM, float(region.zoom) * factor),
                )
                if abs(zoom - float(region.zoom)) > 1e-9:
                    self.on_crop_preview(zoom, region.offset_x, region.offset_y)
            event.accept()
            return
        scale = self._view_scale()
        new_scale = scale * (ZOOM_STEP ** delta)
        new_scale = max(MIN_VIEW_SCALE, min(MAX_VIEW_SCALE, new_scale))
        factor = new_scale / scale
        if abs(factor - 1.0) < 1e-7:
            event.accept()
            return
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.scale(factor, factor)
        self._after_view_change()
        self._status(f"Zoom {self.zoom_percent()}%")
        event.accept()

    # -- drag handlers -------------------------------------------------------

    def _end_pan(self) -> None:
        self._mode = None
        if self._space_down:
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)

    def _handle_crop_pan(self, scene: QPointF) -> None:
        if self.crop_key is None or self.on_crop_preview is None:
            return
        region = self._region_for_bounds(self.crop_key)
        item = self._region_items.get(self.crop_key)
        if region is None or item is None or item.image is None:
            return
        rect = region_rect(self.metrics, *self.crop_key)
        dx = scene.x() - self._press_scene.x()
        dy = scene.y() - self._press_scene.y()
        ox0, oy0, zoom = self._drag_orig
        _, _, sw, sh = render.media_draw_rect(
            rect, item.image.width(), item.image.height(), zoom, ox0, oy0
        )
        overflow_x = max(0.0, sw - rect.width)
        overflow_y = max(0.0, sh - rect.height)
        ox = ox0 if overflow_x <= 1e-6 else ox0 + dx / overflow_x
        oy = oy0 if overflow_y <= 1e-6 else oy0 + dy / overflow_y
        ox = max(-0.5, min(0.5, ox))
        oy = max(-0.5, min(0.5, oy))
        if abs(ox - ox0) < 1e-9 and abs(oy - oy0) < 1e-9:
            return
        self.on_crop_preview(zoom, ox, oy)

    def _handle_text_move(
        self, view_pos: QPointF, scene: QPointF, mods: Qt.KeyboardModifier
    ) -> None:
        if not self._moved:
            if not self._drag_exceeded(view_pos):
                return
            self._moved = True
        if self._drag_text_id is None or self.project is None:
            return
        tb = self.project.find_textbox(self._drag_text_id)
        if tb is None:
            return
        dx = scene.x() - self._press_scene.x()
        dy = scene.y() - self._press_scene.y()
        origins = dict(self._drag_origins)
        if tb.id not in origins:
            origins[tb.id] = (tb.x, tb.y, tb.width, tb.height)
        primary_orig = origins[tb.id]
        nx = primary_orig[0] + dx
        ny = primary_orig[1] + dy
        self._text_guides = []
        if self.snap_enabled and not (mods & Qt.KeyboardModifier.AltModifier):
            nx, ny = self._apply_snap(
                tb, nx, ny, exclude_ids=set(origins.keys())
            )
        eff_dx = nx - primary_orig[0]
        eff_dy = ny - primary_orig[1]
        for tid, (ox, oy, _ow, _oh) in origins.items():
            other = self.project.find_textbox(tid)
            if other is None:
                continue
            other.x = ox + eff_dx
            other.y = oy + eff_dy
            item = self._text_items.get(tid)
            if item is not None:
                item.prepareGeometryChange()
                item.update()
        self.viewport().update()
        self._notify_live()

    def _handle_text_resize(self, view_pos: QPointF, scene: QPointF) -> None:
        if not self._moved:
            if not self._drag_exceeded(view_pos):
                return
            self._moved = True
        if self._drag_text_id is None or self.project is None:
            return
        tb = self.project.find_textbox(self._drag_text_id)
        if tb is None:
            return
        dx = scene.x() - self._press_scene.x()
        dy = scene.y() - self._press_scene.y()
        tb.width = max(TEXT_MIN_WIDTH, self._drag_orig[2] + dx)
        tb.height = max(TEXT_MIN_HEIGHT, self._drag_orig[3] + dy)
        item = self._text_items.get(tb.id)
        if item is not None:
            item.prepareGeometryChange()
            item.update()
        self.viewport().update()
        self._notify_live()

    def _finish_text_drag(self, mode: str) -> None:
        self._mode = None
        self._text_guides = []
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        moved = self._moved
        before = self._before_state
        was_multi = len(self._drag_origins) > 1
        pending_collapse = self._pending_collapse_text_id
        self._before_state = None
        self._drag_text_id = None
        self._drag_origins = {}
        self._pending_collapse_text_id = None
        self._moved = False
        self.viewport().update()
        if moved and before is not None and self.undo_stack is not None:
            cls = (
                cmd.MoveTextBoxCommand
                if mode == "text_move"
                else cmd.ResizeTextBoxCommand
            )
            label = (
                "Move Text Boxes"
                if mode == "text_move" and was_multi
                else None
            )
            pushed = cmd.push_applied_snapshot(
                self.undo_stack,
                self.project,
                cls,
                before,
                text=label,
                on_applied=self.on_command_applied,
            )
            if not pushed:
                self._notify_live()
        elif pending_collapse is not None and mode == "text_move":
            self.select_text(pending_collapse)
        else:
            self._notify_live()

    def _handle_swap_drag(self, view_pos: QPointF, scene: QPointF) -> None:
        if not self._moved:
            if not self._drag_exceeded(view_pos):
                return
            self._moved = True
            self._mode = "swap"
            self.viewport().setCursor(Qt.CursorShape.DragMoveCursor)
        cell = cell_at(self.metrics, scene.x(), scene.y())
        self._swap_target_cell = cell
        self._swap_target = (
            self._region_bounds_for_cell(*cell) if cell is not None else None
        )
        self.viewport().update()

    def _handle_rubber_drag(
        self, view_pos: QPointF, scene: QPointF, mods: Qt.KeyboardModifier
    ) -> None:
        if not self._moved:
            if not self._drag_exceeded(view_pos):
                return
            self._moved = True
            self._mode = "rubber"
            if mods & Qt.KeyboardModifier.ShiftModifier:
                self._rubber_additive = True
        x0 = min(self._rubber_start.x(), scene.x())
        y0 = min(self._rubber_start.y(), scene.y())
        w = abs(scene.x() - self._rubber_start.x())
        h = abs(scene.y() - self._rubber_start.y())
        self._rubber_rect = QRectF(x0, y0, w, h)
        self.viewport().update()

    def _update_hover_cursor(self, scene: QPointF) -> None:
        if self._space_down:
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
            return
        if self.crop_key is not None:
            cell = cell_at(self.metrics, scene.x(), scene.y())
            inside = (
                cell is not None
                and self.crop_key[0] <= cell[0] <= self.crop_key[2]
                and self.crop_key[1] <= cell[1] <= self.crop_key[3]
            )
            self.viewport().setCursor(
                Qt.CursorShape.ClosedHandCursor
                if inside
                else Qt.CursorShape.ArrowCursor
            )
            return
        if self.format_painter_active:
            has_text = self._text_at(scene) is not None
            self.viewport().setCursor(
                Qt.CursorShape.CrossCursor
                if has_text
                else Qt.CursorShape.ArrowCursor
            )
            return
        single_text_id = self._single_selected_text_id()
        if single_text_id is not None:
            handle = self._text_handle_rect(single_text_id)
            if handle is not None and handle.contains(scene):
                self.viewport().setCursor(Qt.CursorShape.SizeFDiagCursor)
                return
        if self._text_at(scene) is not None:
            self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
            return
        if self._occupied_bounds_at(scene) is not None:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            return
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)

    # -- keyboard ------------------------------------------------------------

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if key == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_down = True
            if self._mode is None:
                self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.crop_key is not None:
                self.end_crop_mode(commit=True)
                event.accept()
                return
        if key == Qt.Key.Key_Escape:
            if self.format_painter_active:
                if self.on_format_painter_cancel is not None:
                    self.on_format_painter_cancel()
                event.accept()
                return
            if self.crop_key is not None:
                self.end_crop_mode(commit=True)
                event.accept()
                return
            if self.selected_cells or self.selected_text_id is not None:
                self.clear_selection()
                event.accept()
                return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_down = False
            if self._mode is None:
                self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().keyReleaseEvent(event)

    # -- drag & drop -----------------------------------------------------------

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.project is not None and self._mime_has_supported(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.project is not None and self._mime_has_supported(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.project is None or self.metrics is None:
            event.ignore()
            return
        paths = [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        files = [p for p in paths if is_supported(p)]
        if not files:
            event.ignore()
            return
        scene = self._to_scene(event.position())
        cell = cell_at(self.metrics, scene.x(), scene.y())
        if cell is None:
            self._status("Drop files onto a grid cell to place them")
            event.ignore()
            return
        if self.crop_key is not None:
            self.end_crop_mode(commit=True)
        if self.on_drop_files is not None:
            self.on_drop_files(files, cell[0], cell[1])
        event.acceptProposedAction()

    @staticmethod
    def _mime_has_supported(mime) -> bool:
        if mime is None or not mime.hasUrls():
            return False
        for url in mime.urls():
            if url.isLocalFile() and is_supported(Path(url.toLocalFile())):
                return True
        return False

    # -- foreground overlay ------------------------------------------------------

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(rect, PASTEBOARD_COLOR)
        if self.project is not None and self.metrics is not None:
            m = self.metrics
            background = QColor(self.project.background_hex)
            if not background.isValid():
                background = QColor("#0D0F14")
            painter.fillRect(
                QRectF(0.0, 0.0, float(m.width), float(m.height)), background
            )
        painter.restore()

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        super().drawForeground(painter, rect)
        if self.project is None or self.metrics is None:
            return
        m = self.metrics
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._draw_canvas_border(painter)
            if self.show_empty_outlines:
                self._draw_empty_outlines(painter, rect)
            if self.show_page_guides:
                self._draw_page_guides(painter, rect)
            self._draw_selection(painter)
            self._draw_swap_target(painter)
            self._draw_crop_overlay(painter)
            self._draw_text_selection(painter)
            self._draw_rubber(painter)
            self._draw_snap_guides(painter, rect)
            self._draw_page_labels(painter)
        finally:
            painter.restore()

    def _draw_canvas_border(self, painter: QPainter) -> None:
        m = self.metrics
        assert m is not None
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_cosmetic_pen(CANVAS_BORDER_COLOR, CANVAS_BORDER_WIDTH))
        painter.drawRect(QRectF(0.0, 0.0, float(m.width), float(m.height)))

    def _draw_page_labels(self, painter: QPainter) -> None:
        m = self.metrics
        assert m is not None
        scale = self._view_scale()
        page_screen_width = float(m.panel_width) * scale
        compact = page_screen_width < PAGE_LABEL_COMPACT_WIDTH_PX
        show_all = page_screen_width >= PAGE_LABEL_MIN_PAGE_WIDTH_PX
        current = self.current_page()
        font = QFont()
        font.setPixelSize(PAGE_LABEL_FONT_PX)
        font.setBold(True)
        painter.save()
        try:
            painter.resetTransform()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setFont(font)
            fm = painter.fontMetrics()
            vp_rect = self.viewport().rect()
            for k in range(m.pages):
                selected = k == current
                if not show_all and not selected:
                    continue
                x0, _x1 = page_bounds(m, k)
                top_view = self.mapFromScene(QPointF(x0, 0.0))
                text = f"{k + 1}" if compact else f"Page {k + 1}"
                width = fm.horizontalAdvance(text) + 2.0 * PAGE_LABEL_PAD_X
                left = float(top_view.x()) + 2.0
                bottom = float(top_view.y()) - PAGE_LABEL_GAP_PX
                box = QRectF(left, bottom - PAGE_LABEL_HEIGHT_PX, width, PAGE_LABEL_HEIGHT_PX)
                if box.right() < 0 or box.left() > vp_rect.width():
                    continue
                if box.bottom() < 0 or box.top() > vp_rect.height():
                    continue
                if selected:
                    bg = QColor(SELECTION_COLOR)
                    bg.setAlpha(235)
                    border = QColor("#C9E6FF")
                    fg = QColor("#FFFFFF")
                else:
                    bg = QColor(PAGE_LABEL_BG)
                    border = QColor(PAGE_LABEL_BORDER)
                    fg = QColor(PAGE_LABEL_TEXT)
                pen = QPen(border)
                pen.setWidthF(1.0)
                painter.setPen(pen)
                painter.setBrush(bg)
                painter.drawRoundedRect(box, 4.0, 4.0)
                painter.setPen(fg)
                painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
        finally:
            painter.restore()

    def _draw_empty_outlines(self, painter: QPainter, rect: QRectF) -> None:
        m = self.metrics
        assert m is not None and self.project is not None
        pen = _cosmetic_pen(EMPTY_OUTLINE_COLOR, 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        merged_cells: set[tuple[int, int]] = set()
        for merged in self.project.merged_regions:
            for r in range(merged.r0, merged.r1 + 1):
                for c in range(merged.c0, merged.c1 + 1):
                    merged_cells.add((r, c))
            if merged.media is None:
                bounds_rect = region_rect(
                    m, merged.r0, merged.c0, merged.r1, merged.c1
                )
                if bounds_rect.intersects_x(rect.left(), rect.right()):
                    painter.setPen(_cosmetic_pen(MERGED_EMPTY_OUTLINE_COLOR, 1.2, Qt.PenStyle.DashLine))
                    painter.drawRect(_rectf(bounds_rect))
        painter.setPen(pen)
        for r, c in self._visible_cells(rect):
            cell = self.project.cells.get((r, c))
            if (cell is not None and cell.media is not None) or (r, c) in merged_cells:
                continue
            painter.drawRect(_rectf(cell_rect(m, r, c)))

    def _draw_page_guides(self, painter: QPainter, rect: QRectF) -> None:
        m = self.metrics
        assert m is not None
        if m.pages <= 1:
            return
        pen = _cosmetic_pen(PAGE_GUIDE_COLOR, 1.2, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        bleed = PAGE_GUIDE_BLEED_PX / self._view_scale()
        y0 = -bleed
        y1 = float(m.height) + bleed
        k0 = max(1, int(math.floor(rect.left() / m.panel_width)))
        k1 = min(m.pages - 1, int(math.floor(rect.right() / m.panel_width)) + 1)
        for k in range(k0, k1 + 1):
            x = float(k) * m.panel_width
            painter.drawLine(QPointF(x, y0), QPointF(x, y1))

    def _selected_region_bounds(self) -> set[Box]:
        m = self.metrics
        if m is None or self.project is None:
            return set()
        touched: set[Box] = set()
        for r, c in self.selected_cells:
            if 0 <= r < m.rows and 0 <= c < m.columns:
                touched.add(self._region_bounds_for_cell(r, c))
        return touched

    def _draw_selection(self, painter: QPainter) -> None:
        m = self.metrics
        assert m is not None and self.project is not None
        if not self.selected_cells:
            return
        touched = self._selected_region_bounds()
        fill = QColor(SELECTION_COLOR)
        fill.setAlpha(60)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        for bounds in touched:
            painter.drawRect(_rectf(region_rect(m, *bounds)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_cosmetic_pen(SELECTION_COLOR, 2.0))
        for bounds in touched:
            painter.drawRect(_rectf(region_rect(m, *bounds)))
        # When the selection forms a full rectangle, outline its bounding box.
        box = models.normalize_selection(self.project, list(self.selected_cells))
        if box is not None and (len(touched) > 1 or box not in touched):
            painter.setPen(_cosmetic_pen(SELECTION_COLOR, 2.4))
            painter.drawRect(_rectf(region_rect(m, *box)))

    def _draw_swap_target(self, painter: QPainter) -> None:
        if self._mode != "swap" or self._swap_target is None:
            return
        m = self.metrics
        assert m is not None
        r = _rectf(region_rect(m, *self._swap_target))
        fill = QColor(SNAP_GUIDE_COLOR)
        fill.setAlpha(55)
        painter.setBrush(fill)
        painter.setPen(_cosmetic_pen(SNAP_GUIDE_COLOR, 2.0))
        painter.drawRect(r)

    def _draw_crop_overlay(self, painter: QPainter) -> None:
        if self.crop_key is None:
            return
        item = self._region_items.get(self.crop_key)
        if item is None:
            return
        m = self.metrics
        assert m is not None
        rect = region_rect(m, *self.crop_key)
        cell_rectf = _rectf(rect)
        image = item.image
        if image is not None and not image.isNull():
            ix, iy, iw, ih = render.media_draw_rect(
                rect,
                image.width(),
                image.height(),
                item.region.zoom,
                item.region.offset_x,
                item.region.offset_y,
            )
            image_rect = QRectF(ix, iy, iw, ih)
            # Show the full uncropped media bounds dimly outside the cell frame
            # (PowerPoint-style crop overlay).
            outside_cell = QRegion(image_rect.toAlignedRect()) - QRegion(
                cell_rectf.toAlignedRect()
            )
            if not outside_cell.isEmpty():
                painter.save()
                painter.setClipRegion(outside_cell)
                painter.setOpacity(CROP_DIM_OPACITY)
                painter.drawImage(image_rect, image)
                painter.restore()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                _cosmetic_pen(QColor(230, 230, 230, 170), 1.2, Qt.PenStyle.DashLine)
            )
            painter.drawRect(image_rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_cosmetic_pen(CROP_OUTLINE_COLOR, 2.6))
        painter.drawRect(cell_rectf)

    def _draw_text_selection(self, painter: QPainter) -> None:
        ids = set(self.selected_text_ids)
        if self._selected_text_id is not None:
            ids.add(self._selected_text_id)
        if not ids:
            return
        for text_id in ids:
            item = self._text_items.get(text_id)
            if item is None:
                continue
            r = item.boundingRect()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                _cosmetic_pen(SELECTION_COLOR, 1.4, Qt.PenStyle.DashLine)
            )
            painter.drawRect(r)
        single_text_id = self._single_selected_text_id()
        if single_text_id is not None:
            handle = self._text_handle_rect(single_text_id)
            if handle is not None:
                painter.setPen(_cosmetic_pen(QColor("#101010"), 1.0))
                painter.setBrush(SELECTION_COLOR)
                painter.drawRect(handle)

    def _draw_rubber(self, painter: QPainter) -> None:
        if self._mode != "rubber" or self._rubber_rect is None:
            return
        fill = QColor(SELECTION_COLOR)
        fill.setAlpha(45)
        painter.setBrush(fill)
        painter.setPen(_cosmetic_pen(SELECTION_COLOR, 1.4))
        painter.drawRect(self._rubber_rect)

    def _draw_snap_guides(self, painter: QPainter, rect: QRectF) -> None:
        if not self._text_guides:
            return
        painter.setPen(_cosmetic_pen(SNAP_GUIDE_COLOR, 2.0))
        for kind, value in self._text_guides:
            if kind == "v":
                painter.drawLine(
                    QPointF(value, rect.top()), QPointF(value, rect.bottom())
                )
            else:
                painter.drawLine(
                    QPointF(rect.left(), value), QPointF(rect.right(), value)
                )
