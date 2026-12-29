"""Dataclasses and mutation helpers for the Collage Tool project model.

Covers Project, Cell, MergedRegion, TextBox, and MediaAsset (SPEC.md section 5).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from . import grid_math
from .grid_math import GridMetrics

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v"}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS


def media_type_for_path(path: str) -> str:
    """Return "video" or "image" based on the file extension."""
    suffix = Path(path).suffix.lower()
    return "video" if suffix in VIDEO_EXTENSIONS else "image"


def clamp_crop(
    zoom: float, offset_x: float, offset_y: float
) -> tuple[float, float, float]:
    """Clamp crop parameters to their valid ranges (SPEC.md section 7.1)."""
    zoom = max(1.0, float(zoom))
    offset_x = max(-0.5, min(0.5, float(offset_x)))
    offset_y = max(-0.5, min(0.5, float(offset_y)))
    return zoom, offset_x, offset_y


def _known_fields(cls: type, data: dict[str, Any]) -> dict[str, Any]:
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


@dataclass
class MediaAsset:
    """Metadata for one imported media file (path relative to project dir)."""

    path: str
    media_type: str = "image"
    width: int = 0
    height: int = 0
    duration: float = 0.0
    fps: float = 0.0
    rotation: int = 0
    is_hdr: bool = False
    sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "media_type": self.media_type,
            "width": self.width,
            "height": self.height,
            "duration": self.duration,
            "fps": self.fps,
            "rotation": self.rotation,
            "is_hdr": self.is_hdr,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MediaAsset":
        return cls(**_known_fields(cls, dict(data)))


@dataclass
class Cell:
    """One base (unmerged) grid cell, keyed by its (r, c) position."""

    r: int
    c: int
    media: str | None = None
    media_type: str | None = None
    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    video_start_frame: int = 0

    # Region-compatible read-only bounds (a base cell is a 1x1 region).
    @property
    def r0(self) -> int:
        return self.r

    @property
    def c0(self) -> int:
        return self.c

    @property
    def r1(self) -> int:
        return self.r

    @property
    def c1(self) -> int:
        return self.c

    def to_dict(self) -> dict[str, Any]:
        return {
            "r": self.r,
            "c": self.c,
            "media": self.media,
            "media_type": self.media_type,
            "zoom": self.zoom,
            "offset_x": self.offset_x,
            "offset_y": self.offset_y,
            "video_start_frame": self.video_start_frame,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Cell":
        d = _known_fields(cls, dict(data))
        return cls(r=int(d["r"]), c=int(d["c"]), **{k: v for k, v in d.items() if k not in ("r", "c")})


@dataclass
class MergedRegion:
    """A rectangular merged cell spanning rows [r0, r1], columns [c0, c1]."""

    r0: int
    c0: int
    r1: int
    c1: int
    media: str | None = None
    media_type: str | None = None
    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    video_start_frame: int = 0

    @property
    def cell_count(self) -> int:
        return (self.r1 - self.r0 + 1) * (self.c1 - self.c0 + 1)

    def contains_cell(self, r: int, c: int) -> bool:
        return self.r0 <= r <= self.r1 and self.c0 <= c <= self.c1

    def to_dict(self) -> dict[str, Any]:
        return {
            "r0": self.r0,
            "c0": self.c0,
            "r1": self.r1,
            "c1": self.c1,
            "media": self.media,
            "media_type": self.media_type,
            "zoom": self.zoom,
            "offset_x": self.offset_x,
            "offset_y": self.offset_y,
            "video_start_frame": self.video_start_frame,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MergedRegion":
        return cls(**_known_fields(cls, dict(data)))


TextBoxFields = (
    "id",
    "text",
    "x",
    "y",
    "width",
    "height",
    "font_family",
    "font_size",
    "bold",
    "italic",
    "underline",
    "strikeout",
    "color",
    "opacity",
    "gradient_enabled",
    "gradient_color",
    "gradient_opacity",
    "gradient_angle",
    "outline_enabled",
    "outline_size",
    "outline_color",
    "outline_opacity",
    "background_color",
    "background_opacity",
    "h_align",
    "v_align",
    "custom_extents",
    "word_wrap",
    "letter_spacing_mode",
    "letter_spacing_pt",
)


@dataclass
class TextBox:
    """OBS-style text overlay with PowerPoint character spacing (section 8)."""

    id: str = ""
    text: str = "Text"
    x: float = 0.0
    y: float = 0.0
    width: float = 800.0
    height: float = 200.0
    font_family: str = "Segoe UI"
    font_size: float = 64.0
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strikeout: bool = False
    color: str = "#FFFFFF"
    opacity: float = 1.0
    gradient_enabled: bool = False
    gradient_color: str = "#000000"
    gradient_opacity: float = 1.0
    gradient_angle: float = 90.0
    outline_enabled: bool = False
    outline_size: float = 4.0
    outline_color: str = "#000000"
    outline_opacity: float = 1.0
    background_color: str = "#000000"
    background_opacity: float = 0.0
    h_align: str = "left"
    v_align: str = "top"
    custom_extents: bool = False
    word_wrap: bool = True
    letter_spacing_mode: str = "normal"
    letter_spacing_pt: float = 0.0

    def __post_init__(self) -> None:
        if not self.id:
            self.id = uuid.uuid4().hex[:12]

    def rect(self) -> grid_math.Rect:
        return grid_math.Rect(float(self.x), float(self.y), float(self.width), float(self.height))

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in TextBoxFields}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TextBox":
        return cls(**_known_fields(cls, dict(data)))


@dataclass
class Project:
    """In-memory representation of project.collage.json (schema version 1)."""

    name: str = "Untitled"
    pages: int = 20
    rows: int = 7
    header_reserve: float = 0.10
    background_hex: str = "#0D0F14"
    cells: dict[tuple[int, int], Cell] = None  # type: ignore[assignment]
    merged_regions: list[MergedRegion] = None  # type: ignore[assignment]
    text_boxes: list[TextBox] = None  # type: ignore[assignment]
    assets: dict[str, MediaAsset] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.cells is None:
            self.cells = {}
        if self.merged_regions is None:
            self.merged_regions = []
        if self.text_boxes is None:
            self.text_boxes = []
        if self.assets is None:
            self.assets = {}

    def metrics(self) -> GridMetrics:
        return grid_math.compute_grid(self.pages, self.rows, self.header_reserve)

    def find_textbox(self, text_id: str) -> TextBox | None:
        for tb in self.text_boxes:
            if tb.id == text_id:
                return tb
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "pages": int(self.pages),
            "rows": int(self.rows),
            "header_reserve": float(self.header_reserve),
            "background_hex": self.background_hex,
            "cells": [
                self.cells[key].to_dict() for key in sorted(self.cells.keys())
            ],
            "merged_regions": [m.to_dict() for m in self.merged_regions],
            "text_boxes": [t.to_dict() for t in self.text_boxes],
            "assets": {k: self.assets[k].to_dict() for k in sorted(self.assets.keys())},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Project":
        data = dict(data)
        cells: dict[tuple[int, int], Cell] = {}
        for raw in data.get("cells", []) or []:
            cell = Cell.from_dict(raw)
            cells[(int(cell.r), int(cell.c))] = cell
        merged = [MergedRegion.from_dict(m) for m in data.get("merged_regions", []) or []]
        boxes = [TextBox.from_dict(t) for t in data.get("text_boxes", []) or []]
        assets = {
            str(k): MediaAsset.from_dict(v)
            for k, v in (data.get("assets", {}) or {}).items()
        }
        return cls(
            name=str(data.get("name", "Untitled")),
            pages=int(data.get("pages", 20)),
            rows=int(data.get("rows", 7)),
            header_reserve=float(data.get("header_reserve", 0.10)),
            background_hex=str(data.get("background_hex", "#0D0F14")),
            cells=cells,
            merged_regions=merged,
            text_boxes=boxes,
            assets=assets,
        )


# ---------------------------------------------------------------------------
# Region lookup and mutation helpers
# ---------------------------------------------------------------------------


def owning_merged(project: Project, r: int, c: int) -> MergedRegion | None:
    """Return the merged region containing (r, c), if any."""
    for m in project.merged_regions:
        if m.contains_cell(r, c):
            return m
    return None


def owning_region(project: Project, r: int, c: int) -> Cell | MergedRegion | None:
    """Return the populated cell or merged region owning (r, c), or None."""
    merged = owning_merged(project, r, c)
    if merged is not None:
        return merged
    return project.cells.get((r, c))


def is_cell_occupied(project: Project, r: int, c: int) -> bool:
    region = owning_region(project, r, c)
    return region is not None and region.media is not None


def _is_merged(region: Cell | MergedRegion) -> bool:
    return isinstance(region, MergedRegion)


def region_bounds(region: Cell | MergedRegion) -> tuple[int, int, int, int]:
    return int(region.r0), int(region.c0), int(region.r1), int(region.c1)


def region_rect(metrics: GridMetrics, region: Cell | MergedRegion) -> grid_math.Rect:
    r0, c0, r1, c1 = region_bounds(region)
    return grid_math.region_rect(metrics, r0, c0, r1, c1)


def _set_region_content(
    region: Cell | MergedRegion,
    media: str | None,
    media_type: str | None,
    reset_crop: bool = True,
    start_frame: int = 0,
) -> None:
    region.media = media
    region.media_type = media_type
    region.video_start_frame = int(start_frame) if media is not None else 0
    if reset_crop or media is None:
        region.zoom = 1.0
        region.offset_x = 0.0
        region.offset_y = 0.0


def set_media_on_target(
    project: Project,
    target: tuple[int, int, int, int],
    media: str,
    media_type: str,
) -> Cell | MergedRegion:
    """Place media into a region described by (r0, c0, r1, c1).

    A 1x1 target maps to a base cell; larger targets update the merged region
    with those bounds (creating it if missing).
    """
    r0, c0, r1, c1 = target
    if (r0, c0) == (r1, c1):
        merged = owning_merged(project, r0, c0)
        if merged is not None:
            _set_region_content(merged, media, media_type)
            return merged
        cell = project.cells.get((r0, c0))
        if cell is None:
            cell = Cell(r=r0, c=c0)
            project.cells[(r0, c0)] = cell
        _set_region_content(cell, media, media_type)
        return cell
    for m in project.merged_regions:
        if (m.r0, m.c0, m.r1, m.c1) == (r0, c0, r1, c1):
            _set_region_content(m, media, media_type)
            return m
    merged = MergedRegion(r0=r0, c0=c0, r1=r1, c1=c1)
    _set_region_content(merged, media, media_type)
    project.merged_regions.append(merged)
    return merged


def clear_region(project: Project, r: int, c: int) -> bool:
    """Clear the media of the region owning (r, c). Returns True if changed."""
    merged = owning_merged(project, r, c)
    if merged is not None:
        if merged.media is None:
            return False
        _set_region_content(merged, None, None)
        return True
    cell = project.cells.get((r, c))
    if cell is None:
        return False
    del project.cells[(r, c)]
    return True


def set_region_crop(
    project: Project, r: int, c: int, zoom: float, offset_x: float, offset_y: float
) -> bool:
    """Update crop parameters on the region owning (r, c)."""
    region = owning_region(project, r, c)
    if region is None or region.media is None:
        return False
    zoom, offset_x, offset_y = clamp_crop(zoom, offset_x, offset_y)
    region.zoom = zoom
    region.offset_x = offset_x
    region.offset_y = offset_y
    return True


def set_region_start_frame(project: Project, r: int, c: int, frame: int) -> bool:
    """Set video_start_frame on the region owning (r, c)."""
    region = owning_region(project, r, c)
    if region is None or region.media_type != "video":
        return False
    region.video_start_frame = max(0, int(frame))
    return True


def swap_region_content(
    project: Project, metrics: GridMetrics, r_src: int, c_src: int, r_dst: int, c_dst: int
) -> bool:
    """Swap media between the regions owning two cells (SPEC.md section 7.3).

    Empty target cells receive the source media. Crops are reset when the two
    regions' aspect ratios differ.
    """
    src = owning_region(project, r_src, c_src)
    if src is None or src.media is None:
        return False
    dst = owning_region(project, r_dst, c_dst)
    if src is dst:
        return False
    if dst is None:
        dst = Cell(r=r_dst, c=c_dst)
        project.cells[(r_dst, c_dst)] = dst

    attrs = ("media", "media_type", "zoom", "offset_x", "offset_y", "video_start_frame")
    src_values = {a: getattr(src, a) for a in attrs}
    dst_values = {a: getattr(dst, a) for a in attrs}
    for a, v in dst_values.items():
        setattr(src, a, v)
    for a, v in src_values.items():
        setattr(dst, a, v)

    rect_src = region_rect(metrics, src)
    rect_dst = region_rect(metrics, dst)
    aspect_src = rect_src.width / rect_src.height
    aspect_dst = rect_dst.width / rect_dst.height
    if abs(aspect_src - aspect_dst) > 1e-6:
        for region in (src, dst):
            region.zoom, region.offset_x, region.offset_y = clamp_crop(1.0, 0.0, 0.0)
    # A base cell that received the empty source content is no longer a real
    # cell; drop it so empty-cell outlines still cover that grid position.
    if isinstance(src, Cell) and src.media is None:
        key = (src.r, src.c)
        if project.cells.get(key) is src:
            del project.cells[key]
    return True


# ---------------------------------------------------------------------------
# Merge / unmerge helpers (SPEC.md section 7.2)
# ---------------------------------------------------------------------------


def selection_is_mergeable(project: Project, r0: int, c0: int, r1: int, c1: int) -> bool:
    """A selection is mergeable when it is a rectangle of >= 2 cells and every
    intersected merged region is fully contained in the selection."""
    if r1 < r0 or c1 < c0:
        return False
    if (r1 - r0 + 1) * (c1 - c0 + 1) < 2:
        return False
    for m in project.merged_regions:
        overlaps = not (m.r1 < r0 or m.r0 > r1 or m.c1 < c0 or m.c0 > c1)
        if overlaps and not (m.r0 >= r0 and m.r1 <= r1 and m.c0 >= c0 and m.c1 <= c1):
            return False
        if (m.r0, m.c0, m.r1, m.c1) == (r0, c0, r1, c1):
            return False  # already a single merged region
    return True


def merge_cells(project: Project, r0: int, c0: int, r1: int, c1: int) -> MergedRegion | None:
    """Merge a rectangular block using the priority fill order.

    Priority: top-left (r0, c0), down-diagonal (r0+d, c0+d), then row-major
    over the remaining cells. The retained media resets to centered cover.
    """
    if not selection_is_mergeable(project, r0, c0, r1, c1):
        return None

    order: list[tuple[int, int]] = [(r0, c0)]
    d = 1
    while r0 + d <= r1 and c0 + d <= c1:
        order.append((r0 + d, c0 + d))
        d += 1
    for r in range(r0, r1 + 1):
        for c in range(c0, c1 + 1):
            if (r, c) not in order:
                order.append((r, c))

    media = None
    media_type = None
    source_region: Cell | MergedRegion | None = None
    for r, c in order:
        region = owning_region(project, r, c)
        if region is not None and region.media is not None:
            media = region.media
            media_type = region.media_type
            source_region = region
            break

    # Drop base cells and merged regions fully inside the target block.
    for r in range(r0, r1 + 1):
        for c in range(c0, c1 + 1):
            project.cells.pop((r, c), None)
    project.merged_regions = [
        m
        for m in project.merged_regions
        if not (m.r0 >= r0 and m.r1 <= r1 and m.c0 >= c0 and m.c1 <= c1)
    ]

    merged = MergedRegion(
        r0=r0,
        c0=c0,
        r1=r1,
        c1=c1,
        media=media,
        media_type=media_type,
        zoom=1.0,
        offset_x=0.0,
        offset_y=0.0,
        video_start_frame=source_region.video_start_frame if source_region else 0,
    )
    project.merged_regions.append(merged)
    return merged


def unmerge_region(project: Project, region: MergedRegion) -> None:
    """Split a merged region back into base cells; media goes to top-left."""
    if region not in project.merged_regions:
        return
    project.merged_regions.remove(region)
    if region.media is not None:
        project.cells[(region.r0, region.c0)] = Cell(
            r=region.r0,
            c=region.c0,
            media=region.media,
            media_type=region.media_type,
            zoom=1.0,
            offset_x=0.0,
            offset_y=0.0,
            video_start_frame=0,
        )


def normalize_selection(
    project: Project, cells: list[tuple[int, int]]
) -> tuple[int, int, int, int] | None:
    """Expand a set of cells to include any fully-covered merged regions and
    return the rectangular bounding box, or None if it is not a rectangle."""
    if not cells:
        return None
    selected = set(cells)
    # If a merged region is touched at all, include all of its constituent cells.
    for m in project.merged_regions:
        if any(m.contains_cell(r, c) for r, c in selected):
            for r in range(m.r0, m.r1 + 1):
                for c in range(m.c0, m.c1 + 1):
                    selected.add((r, c))
    rs = [r for r, _ in selected]
    cs = [c for _, c in selected]
    r0, r1 = min(rs), max(rs)
    c0, c1 = min(cs), max(cs)
    expected = (r1 - r0 + 1) * (c1 - c0 + 1)
    if len(selected) != expected:
        return None
    return r0, c0, r1, c1
