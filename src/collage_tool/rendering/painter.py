"""Shared QPainter renderer for cells, crops, and text (editor + export).

Implements SPEC.md section 8.2 (single `render_textbox` used by the canvas item
and the 4K exporter), section 7.1 (crop model), and section 9.2 (seam-accurate
panel rendering with identical floating-point panorama coordinates).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable, Iterable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

from ..core.grid_math import GridMetrics, Rect, compute_grid, region_rect as region_rect_for
from ..core.models import Cell, MergedRegion, Project, TextBox
from ..media.importer import register_heif

register_heif()


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def parse_color(hex_color: str | None, opacity: float = 1.0) -> QColor:
    """Parse a #RRGGBB hex string into a QColor with the given alpha."""
    color = QColor(hex_color or "#FFFFFF")
    if not color.isValid():
        color = QColor("#FFFFFF")
    color.setAlphaF(clamp01(opacity))
    return color


# ---------------------------------------------------------------------------
# Source image loading (editor-independent: Pillow + pillow-heif)
# ---------------------------------------------------------------------------


def load_qimage(path: str | Path, apply_exif: bool = True) -> QImage | None:
    """Load a still image as an sRGB RGBA QImage using Pillow + pillow-heif.

    Applies EXIF orientation and converts embedded ICC profiles to sRGB when
    possible. Returns None when the file cannot be decoded.
    """
    register_heif()
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as img:
            img.load()
            try:
                icc = img.info.get("icc_profile")
                if icc:
                    from io import BytesIO

                    from PIL import ImageCms

                    src_profile = ImageCms.ImageCmsProfile(BytesIO(icc))
                    dst_profile = ImageCms.createProfile("sRGB")
                    has_alpha = img.mode in ("RGBA", "LA") or "transparency" in img.info
                    mode = "RGBA" if has_alpha else "RGB"
                    img = ImageCms.profileToProfile(
                        img.convert(mode), src_profile, dst_profile, outputMode=mode
                    )
            except Exception:  # noqa: BLE001 - colour management is best effort
                pass
            if apply_exif:
                img = ImageOps.exif_transpose(img)
            rgba = img.convert("RGBA")
            width, height = rgba.width, rgba.height
            data = rgba.tobytes("raw", "RGBA")
    except Exception:  # noqa: BLE001 - missing/corrupt files render as empty
        return None

    qimage = QImage(data, width, height, width * 4, QImage.Format.Format_RGBA8888)
    return qimage.copy()


# ---------------------------------------------------------------------------
# Media drawing with PowerPoint-style crop (SPEC.md section 7.1)
# ---------------------------------------------------------------------------


def media_draw_rect(
    target: Rect,
    image_width: int,
    image_height: int,
    zoom: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> tuple[float, float, float, float]:
    """Compute the draw rectangle (x, y, w, h) for cover-fit + crop.

    ``offset_x`` / ``offset_y`` live in [-0.5, 0.5] as fractions of the cell
    overflow: 0 is centred, +0.5 aligns the image's left/top edge with the
    cell's left/top edge, -0.5 aligns the right/bottom edge.
    """
    zoom = max(1.0, float(zoom))
    if (
        image_width <= 0
        or image_height <= 0
        or target.width <= 0
        or target.height <= 0
    ):
        return (target.x, target.y, 0.0, 0.0)
    scale = max(target.width / image_width, target.height / image_height) * zoom
    scaled_w = image_width * scale
    scaled_h = image_height * scale
    overflow_x = max(0.0, scaled_w - target.width)
    overflow_y = max(0.0, scaled_h - target.height)
    ox = max(-0.5, min(0.5, float(offset_x)))
    oy = max(-0.5, min(0.5, float(offset_y)))
    draw_x = target.x - overflow_x * (0.5 - ox)
    draw_y = target.y - overflow_y * (0.5 - oy)
    return (draw_x, draw_y, scaled_w, scaled_h)


def draw_media(
    painter: QPainter,
    target: Rect,
    image: QImage | None,
    zoom: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> None:
    """Draw an image cover-fitted into target rect, clipped to the rect."""
    if image is None or image.isNull():
        return
    dx, dy, sw, sh = media_draw_rect(
        target, image.width(), image.height(), zoom, offset_x, offset_y
    )
    if sw <= 0 or sh <= 0:
        return
    painter.save()
    painter.setClipRect(QRectF(target.x, target.y, target.width, target.height))
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(QRectF(dx, dy, sw, sh), image)
    painter.restore()


# ---------------------------------------------------------------------------
# Text boxes (SPEC.md section 8)
# ---------------------------------------------------------------------------


def build_text_font(textbox: TextBox) -> QFont:
    """Build the QFont for a TextBox including PowerPoint character spacing."""
    font = QFont(textbox.font_family or "Segoe UI")
    font.setPixelSize(max(1, int(round(float(textbox.font_size)))))
    font.setBold(bool(textbox.bold))
    font.setItalic(bool(textbox.italic))
    font.setUnderline(bool(textbox.underline))
    font.setStrikeOut(bool(textbox.strikeout))
    mode = textbox.letter_spacing_mode
    value = float(textbox.letter_spacing_pt or 0.0)
    if mode in ("expanded", "condensed") and value != 0.0:
        # Points -> pixels at 96 DPI (1 pt = 4/3 px), consistent with font_size.
        px = abs(value) * 96.0 / 72.0
        if mode == "condensed":
            px = -px
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, px)
    else:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.0)
    return font


def _break_long_word(word: str, fm: QFontMetricsF, max_width: float) -> list[str]:
    pieces: list[str] = []
    current = ""
    for ch in word:
        if current and fm.horizontalAdvance(current + ch) > max_width:
            pieces.append(current)
            current = ch
        else:
            current += ch
    if current:
        pieces.append(current)
    return pieces or [""]


def wrap_text_lines(
    text: str, font: QFont, max_width: float | None
) -> list[str]:
    """Split text into rendered lines, wrapping greedily at spaces if needed."""
    fm = QFontMetricsF(font)
    paragraphs = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if max_width is None or max_width <= 0:
        return paragraphs
    lines: list[str] = []
    for para in paragraphs:
        if not para:
            lines.append("")
            continue
        current = ""
        for word in para.split(" "):
            candidate = f"{current} {word}" if current else word
            if fm.horizontalAdvance(candidate) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            if fm.horizontalAdvance(word) <= max_width:
                current = word
            else:
                pieces = _break_long_word(word, fm, max_width)
                lines.extend(pieces[:-1])
                current = pieces[-1]
        lines.append(current)
    return lines


def build_text_gradient(textbox: TextBox, box: QRectF) -> QLinearGradient:
    """Linear gradient across the text box at ``gradient_angle`` degrees."""
    angle = math.radians(float(textbox.gradient_angle))
    dx, dy = math.cos(angle), math.sin(angle)
    cx, cy = box.center().x(), box.center().y()
    extent = abs(dx) * box.width() / 2.0 + abs(dy) * box.height() / 2.0
    start = QPointF(cx - dx * extent, cy - dy * extent)
    end = QPointF(cx + dx * extent, cy + dy * extent)
    gradient = QLinearGradient(start, end)
    gradient.setColorAt(0.0, parse_color(textbox.color, textbox.opacity))
    gradient.setColorAt(
        1.0, parse_color(textbox.gradient_color, textbox.gradient_opacity)
    )
    return gradient


def render_textbox(painter: QPainter, textbox: TextBox) -> None:
    """Render a TextBox into painter (panorama coordinates).

    Shared verbatim by the canvas QGraphicsItem and the 4K exporter.
    """
    box = QRectF(float(textbox.x), float(textbox.y), float(textbox.width), float(textbox.height))
    if box.width() <= 0 or box.height() <= 0:
        return
    painter.save()
    try:
        if float(textbox.background_opacity) > 0:
            painter.fillRect(
                box,
                parse_color(textbox.background_color, textbox.background_opacity),
            )
        text = textbox.text or ""
        if not text.strip():
            return

        font = build_text_font(textbox)
        fm = QFontMetricsF(font)
        max_width = box.width() if textbox.word_wrap else None
        lines = wrap_text_lines(text, font, max_width)
        line_height = fm.lineSpacing() or fm.height()
        total_height = line_height * len(lines)

        if textbox.v_align == "center":
            y0 = box.center().y() - total_height / 2.0
        elif textbox.v_align == "bottom":
            y0 = box.bottom() - total_height
        else:
            y0 = box.top()

        ascent = fm.ascent()
        path = QPainterPath()
        for index, line in enumerate(lines):
            if not line:
                continue
            line_width = fm.horizontalAdvance(line)
            if textbox.h_align == "center":
                x = box.center().x() - line_width / 2.0
            elif textbox.h_align == "right":
                x = box.right() - line_width
            else:
                x = box.left()
            baseline = y0 + index * line_height + ascent
            path.addText(QPointF(x, baseline), font, line)
        if path.isEmpty():
            return

        if (
            textbox.outline_enabled
            and float(textbox.outline_size) > 0
            and float(textbox.outline_opacity) > 0
        ):
            pen = QPen(parse_color(textbox.outline_color, textbox.outline_opacity))
            pen.setWidthF(float(textbox.outline_size))
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        if textbox.gradient_enabled:
            painter.fillPath(path, QBrush(build_text_gradient(textbox, box)))
        else:
            painter.fillPath(path, parse_color(textbox.color, textbox.opacity))
    finally:
        painter.restore()


# ---------------------------------------------------------------------------
# Layered project rendering
# ---------------------------------------------------------------------------

ImageResolver = Callable[[Cell | MergedRegion], "QImage | None"]


def iter_media_regions(project: Project) -> Iterable[Cell | MergedRegion]:
    """Yield every region that has media, base cells first then merged."""
    for cell in project.cells.values():
        if cell.media:
            yield cell
    for merged in project.merged_regions:
        if merged.media:
            yield merged


def paint_project(
    painter: QPainter,
    project: Project,
    resolver: ImageResolver | None = None,
    skip_video: bool = False,
    metrics: GridMetrics | None = None,
    x_range: tuple[float, float] | None = None,
) -> None:
    """Paint background-free layers 1 (media) and 2 (text) in panorama space.

    The caller provides the background fill; ``x_range`` optionally limits
    work to elements intersecting a panel's horizontal extent.
    """
    metrics = metrics or compute_grid(project.pages, project.rows, project.header_reserve)
    if resolver is None:
        resolver = lambda region: None  # noqa: E731

    for region in iter_media_regions(project):
        if skip_video and region.media_type == "video":
            continue
        rect = region_rect_for(metrics, region.r0, region.c0, region.r1, region.c1)
        if x_range is not None and not rect.intersects_x(x_range[0], x_range[1]):
            continue
        image = resolver(region)
        if image is None or image.isNull():
            continue
        draw_media(painter, rect, image, region.zoom, region.offset_x, region.offset_y)

    for textbox in project.text_boxes:
        box = textbox.rect()
        if x_range is not None and not box.intersects_x(x_range[0], x_range[1]):
            continue
        render_textbox(painter, textbox)


def render_range(
    project: Project,
    x_offset: float,
    width: int,
    height: int,
    resolver: ImageResolver | None = None,
    skip_video: bool = False,
    metrics: GridMetrics | None = None,
) -> QImage:
    """Render an arbitrary horizontal slice [x_offset, x_offset + width).

    Uses a fresh RGBA buffer, the solid background, shared clip, and a single
    integer translate so adjacent slices rasterise identically at the seam.
    """
    metrics = metrics or compute_grid(project.pages, project.rows, project.header_reserve)
    width = int(width)
    height = int(height)
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(parse_color(project.background_hex, 1.0))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setClipRect(QRectF(0, 0, width, height))
        painter.translate(-float(x_offset), 0.0)
        paint_project(
            painter,
            project,
            resolver=resolver,
            skip_video=skip_video,
            metrics=metrics,
            x_range=(float(x_offset), float(x_offset) + width),
        )
    finally:
        painter.end()
    return image


def render_panel(
    project: Project,
    panel_index: int,
    resolver: ImageResolver | None = None,
    skip_video: bool = False,
    metrics: GridMetrics | None = None,
) -> QImage:
    """Render one 4:5 export panel (3840 x 4800) using panorama coordinates."""
    metrics = metrics or compute_grid(project.pages, project.rows, project.header_reserve)
    x_offset = panel_index * metrics.panel_width
    return render_range(
        project,
        x_offset=float(x_offset),
        width=metrics.panel_width,
        height=metrics.panel_height,
        resolver=resolver,
        skip_video=skip_video,
        metrics=metrics,
    )


def make_image_resolver(
    project_dir: str | Path, cache: object | None = None
) -> ImageResolver:
    """Resolver that loads full-resolution stills (and video posters) by path.

    Results are memoised for the lifetime of the resolver (one panel export).
    """
    root = Path(project_dir)
    memo: dict[tuple[str, int], QImage | None] = {}

    def resolve(region: Cell | MergedRegion) -> QImage | None:
        media = region.media
        if not media:
            return None
        key = (media, int(region.video_start_frame) if region.media_type == "video" else 0)
        if key in memo:
            return memo[key]
        source: Path | None
        if region.media_type == "video":
            if cache is None:
                cache = _default_cache(root)
            source = cache.get_poster_path(media, "video", region.video_start_frame)
        else:
            candidate = root / media
            source = candidate if candidate.is_file() else None
        image = load_qimage(source) if source is not None else None
        memo[key] = image
        return image

    return resolve


_CACHE_REGISTRY: dict[Path, object] = {}


def _default_cache(project_dir: Path) -> object:
    cache = _CACHE_REGISTRY.get(project_dir)
    if cache is None:
        from ..media.cache import MediaCache

        cache = MediaCache(project_dir)
        _CACHE_REGISTRY[project_dir] = cache
    return cache
