"""Seam-accurate rendering and 4K MP4 export tests (SPEC.md sections 8.2, 9)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

# Headless Qt for CI/sandbox runs on Linux without a display server.
if (
    sys.platform.startswith("linux")
    and not os.environ.get("DISPLAY")
    and not os.environ.get("WAYLAND_DISPLAY")
):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from collage_tool.core.grid_math import compute_grid  # noqa: E402
from collage_tool.core.models import (  # noqa: E402
    Cell,
    MediaAsset,
    MergedRegion,
    Project,
    TextBox,
)
from collage_tool.core.project_io import (  # noqa: E402
    ensure_project_dirs,
    load_project,
    save_project,
)
from collage_tool.media import ffmpeg  # noqa: E402
from collage_tool.media.importer import sha256_file  # noqa: E402
from collage_tool.rendering import exporter as export_mod  # noqa: E402
from collage_tool.rendering import painter as render  # noqa: E402

PANEL_W = 3840
PANEL_H = 4800
BACKGROUND = "#101418"


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _qimage_rgba(image: QImage) -> np.ndarray:
    """Return an (H, W, 4) uint8 RGBA copy of a QImage."""
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    width, height = rgba.width(), rgba.height()
    bytes_per_line = rgba.bytesPerLine()
    raw = rgba.constBits().tobytes()
    rows = np.frombuffer(raw, dtype=np.uint8, count=bytes_per_line * height)
    rows = rows.reshape(height, bytes_per_line)
    return rows[:, : width * 4].reshape(height, width, 4).copy()


def _rgba_rgb(image: QImage) -> np.ndarray:
    return _qimage_rgba(image)[:, :, :3]


def _make_art_png(path: Path, width: int = 1600, height: int = 1200) -> None:
    """Write a deterministic colorful test image with gradients and details."""
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    u = x / max(1, width - 1)
    v = y / max(1, height - 1)
    r = 60 + 170 * np.sin(u * 5.0 + v * 1.5) ** 2
    g = 40 + 180 * v
    b = 50 + 170 * np.cos(u * 3.0 - v * 4.0) ** 2
    pixels = np.stack([r, g, b], axis=-1).clip(0, 255).astype(np.uint8)
    # High-contrast checker blocks so scaling/color conversion errors stand out.
    block = 80
    xs = (x // block).astype(int)
    ys = (y // block).astype(int)
    checker = ((xs + ys) % 2 == 0) & (u > 0.45) & (u < 0.55)
    pixels[checker] = (255, 255, 255)
    dark = ((xs + ys) % 2 == 1) & (u > 0.45) & (u < 0.55)
    pixels[dark] = (10, 10, 10)
    Image.fromarray(pixels, mode="RGB").save(path)


def _ffprobe_json(path: Path) -> dict:
    ffprobe = ffmpeg.find_executable("ffprobe")
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            str(path),
        ],
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout.decode("utf-8"))


def _decode_frame_rgb(path: Path, index: int = 0) -> np.ndarray:
    """Decode a single video frame via FFmpeg and return (H, W, 3) uint8 RGB."""
    ffmpeg_exe = ffmpeg.find_executable("ffmpeg")
    vf = f"select=eq(n\\,{index})"
    result = subprocess.run(
        [
            ffmpeg_exe,
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    data = np.frombuffer(result.stdout, dtype=np.uint8)
    assert data.size == PANEL_W * PANEL_H * 3, data.size
    return data.reshape(PANEL_H, PANEL_W, 3)


def _build_seam_project(project_dir: Path) -> Path:
    """Project with a merged region and text box straddling the panel seam."""
    ensure_project_dirs(project_dir)
    art_rel = "assets/art.png"
    _make_art_png(project_dir / art_rel)
    project = Project(
        name="Seam",
        pages=2,
        rows=3,
        header_reserve=0.10,
        background_hex=BACKGROUND,
    )
    project.cells[(0, 0)] = Cell(
        r=0, c=0, media=art_rel, media_type="image"
    )
    project.merged_regions.append(
        MergedRegion(
            r0=1,
            c0=1,
            r1=2,
            c1=1,
            media=art_rel,
            media_type="image",
            zoom=1.2,
            offset_x=0.15,
            offset_y=-0.1,
        )
    )
    project.text_boxes.append(
        TextBox(
            text="SEAM\nACROSS",
            x=3500.0,
            y=800.0,
            width=700.0,
            height=360.0,
            font_size=140.0,
            bold=True,
            color="#FFFFFF",
            outline_enabled=True,
            outline_size=6.0,
            outline_color="#000000",
            gradient_enabled=True,
            gradient_color="#FFD166",
            gradient_angle=90.0,
            h_align="center",
            v_align="center",
        )
    )
    save_project(project, project_dir)
    return project_dir


# ---------------------------------------------------------------------------
# Rendering seam accuracy
# ---------------------------------------------------------------------------


def test_render_panels_match_wide_reference_at_seam(qapp, tmp_path):
    project_dir = _build_seam_project(tmp_path / "proj")
    project, root = load_project(project_dir)
    metrics = compute_grid(project.pages, project.rows, project.header_reserve)
    assert metrics.columns == 3 and metrics.pages == 2

    resolver = render.make_image_resolver(root)
    wide = render.render_range(
        project,
        0.0,
        metrics.pages * metrics.panel_width,
        metrics.panel_height,
        resolver=resolver,
        skip_video=True,
        metrics=metrics,
    )
    assert wide.width() == 2 * PANEL_W and wide.height() == PANEL_H

    panel0 = render.render_panel(
        project, 0, resolver=resolver, skip_video=True, metrics=metrics
    )
    panel1 = render.render_panel(
        project, 1, resolver=resolver, skip_video=True, metrics=metrics
    )

    ref = _qimage_rgba(wide)
    p0 = _qimage_rgba(panel0)
    p1 = _qimage_rgba(panel1)

    # The straddling merged region and text box must paint on both sides.
    bg = np.array([0x10, 0x14, 0x18], dtype=np.uint8)
    seam0 = ref[:, PANEL_W - 1, :3]
    seam1 = ref[:, PANEL_W, :3]
    assert np.any(np.any(seam0 != bg, axis=1)), "seam column 3839 is blank"
    assert np.any(np.any(seam1 != bg, axis=1)), "seam column 3840 is blank"

    # Per-panel rendering must reproduce the seam columns of the wide render.
    assert np.array_equal(p0[:, PANEL_W - 1], ref[:, PANEL_W - 1])
    assert np.array_equal(p1[:, 0], ref[:, PANEL_W])

    # And the panels must tile the wide reference. Smooth pixmap sampling may
    # differ by a couple of levels under the per-panel translation, but never
    # more than rounding noise, and never on the seam columns themselves.
    diff0 = np.abs(p0.astype(np.int16) - ref[:, :PANEL_W].astype(np.int16)).max()
    diff1 = np.abs(
        p1.astype(np.int16) - ref[:, PANEL_W:].astype(np.int16)
    ).max()
    assert diff0 == 0
    assert diff1 <= 4


def test_textbox_renders_gradient_outline_and_wrap(qapp):
    from PySide6.QtGui import QPainter

    box = TextBox(
        text="WRAPPED HEADLINE TEXT",
        x=20.0,
        y=20.0,
        width=380.0,
        height=320.0,
        font_size=60.0,
        bold=True,
        color="#00FF00",
        gradient_enabled=True,
        gradient_color="#0000FF",
        gradient_angle=90.0,
        outline_enabled=True,
        outline_size=4.0,
        outline_color="#FFFFFF",
        background_color="#202020",
        background_opacity=1.0,
        word_wrap=True,
        v_align="center",
    )
    image = QImage(800, 400, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0xFF000000)
    painter = QPainter(image)
    try:
        render.render_textbox(painter, box)
    finally:
        painter.end()
    pixels = _qimage_rgba(image)[:, :, :3].astype(np.int16)
    box_bg = np.array([0x20, 0x20, 0x20])
    # Pixels outside the box stay untouched, the box interior is filled.
    assert np.allclose(pixels[200, 790], (0, 0, 0), atol=2)
    assert np.allclose(pixels[200, 390], box_bg, atol=2)
    # Text produced interior pixels that are neither box fill nor untouched.
    interior = pixels[20:340, 20:400]
    mask = np.any(np.abs(interior - box_bg) > 24, axis=2)
    assert mask.sum() > 500
    # Gradient runs top→bottom: green dominates the top, blue the bottom.
    third = interior.shape[0] // 3
    top = interior[:third][mask[:third]]
    bottom = interior[-third:][mask[-third:]]
    assert top.size and bottom.size
    assert top[:, 1].mean() > top[:, 2].mean()
    assert bottom[:, 2].mean() >= top[:, 2].mean()


# ---------------------------------------------------------------------------
# Static panel export
# ---------------------------------------------------------------------------


def test_export_static_panels_seam_continuity(qapp, tmp_path):
    project_dir = _build_seam_project(tmp_path / "proj")
    project, root = load_project(project_dir)
    metrics = compute_grid(project.pages, project.rows, project.header_reserve)

    resolver = render.make_image_resolver(root)
    wide = render.render_range(
        project,
        0.0,
        metrics.pages * metrics.panel_width,
        metrics.panel_height,
        resolver=resolver,
        skip_video=True,
        metrics=metrics,
    )
    ref = _rgba_rgb(wide)

    out_dir = tmp_path / "out"
    options = export_mod.ExportOptions(
        output_dir=out_dir,
        preset="ultrafast",
        crf=18,
        width=PANEL_W,
        height=PANEL_H,
    )
    events: list[tuple[int, int]] = []
    with pytest.raises(export_mod.ExportCancelled):
        export_mod.export_project(
            project,
            root,
            options,
            progress_cb=lambda p, f: events.append((p, f)),
            cancel_event=_cancelled_event(),
        )
    assert events == []
    assert not (out_dir / "1.mp4").exists()

    written = export_mod.export_project(
        project, root, options, progress_cb=lambda p, f: events.append((p, f))
    )
    assert [path.name for path in written] == ["1.mp4", "2.mp4"]
    assert events == [(0, 150), (1, 150)]
    assert sorted(p.name for p in out_dir.iterdir()) == ["1.mp4", "2.mp4"]

    for name in ("1.mp4", "2.mp4"):
        info = _ffprobe_json(out_dir / name)
        streams = info["streams"]
        assert len(streams) == 1, "no audio stream expected"
        video = streams[0]
        assert video["codec_type"] == "video"
        assert video["codec_name"] == "h264"
        assert video["pix_fmt"] == "yuv420p"
        assert int(video["width"]) == PANEL_W
        assert int(video["height"]) == PANEL_H
        assert video["avg_frame_rate"] == "30/1"
        assert int(video["nb_frames"]) == 150
        assert abs(float(info["format"]["duration"]) - 5.0) < 0.05

    frame_p0 = _decode_frame_rgb(out_dir / "1.mp4")
    frame_p1 = _decode_frame_rgb(out_dir / "2.mp4")

    # Decoded seam columns should match the single wide 8K reference render.
    last_col = frame_p0[:, PANEL_W - 1, :].astype(np.int16)
    first_col = frame_p1[:, 0, :].astype(np.int16)
    ref_left = ref[:, PANEL_W - 1, :].astype(np.int16)
    ref_right = ref[:, PANEL_W, :].astype(np.int16)
    assert np.abs(last_col - ref_left).mean() < 12.0
    assert np.abs(first_col - ref_right).mean() < 12.0

    # Continuity across the seam: the change between column 3839 and 3840 in
    # the two separate videos must match the change in the wide reference.
    expected_step = ref_right - ref_left
    actual_step = (first_col - last_col) - expected_step
    assert np.abs(actual_step).mean() < 12.0

    # Panels must not be identical (different cell content on each side).
    assert np.abs(
        frame_p0[:, 100, :].astype(np.int16) - frame_p1[:, 100, :].astype(np.int16)
    ).mean() > 1.0


def _cancelled_event() -> threading.Event:
    event = threading.Event()
    event.set()
    return event


# ---------------------------------------------------------------------------
# Dynamic (video) panel export
# ---------------------------------------------------------------------------


def _make_video_project(project_dir: Path, start_frame: int = 0) -> Path:
    ensure_project_dirs(project_dir)
    clip_rel = "assets/sample.mp4"
    clip_path = project_dir / clip_rel
    ffmpeg_exe = ffmpeg.find_executable("ffmpeg")
    subprocess.run(
        [
            ffmpeg_exe,
            "-y",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(clip_path),
        ],
        check=True,
    )
    probe = ffmpeg.probe_media(clip_path)
    project = Project(
        name="Video",
        pages=1,
        rows=2,
        header_reserve=0.10,
        background_hex=BACKGROUND,
    )
    project.assets[clip_rel] = MediaAsset(
        path=clip_rel,
        media_type="video",
        width=160,
        height=90,
        duration=probe.duration,
        fps=probe.fps,
        rotation=0,
        is_hdr=probe.is_hdr,
        sha256=sha256_file(clip_path),
    )
    project.cells[(0, 0)] = Cell(
        r=0,
        c=0,
        media=clip_rel,
        media_type="video",
        video_start_frame=start_frame,
    )
    save_project(project, project_dir)
    return project_dir


def test_export_dynamic_video_panel(qapp, tmp_path):
    project_dir = _make_video_project(tmp_path / "vidproj", start_frame=0)
    project, root = load_project(project_dir)
    metrics = compute_grid(project.pages, project.rows, project.header_reserve)
    assert metrics.pages == 1 and metrics.columns == 1

    out_dir = tmp_path / "vidout"
    options = export_mod.ExportOptions(
        output_dir=out_dir,
        frame_count=6,
        preset="ultrafast",
        crf=28,
        width=PANEL_W,
        height=PANEL_H,
    )
    events: list[tuple[int, int]] = []
    written = export_mod.export_project(
        project, root, options, progress_cb=lambda p, f: events.append((p, f))
    )
    assert [path.name for path in written] == ["1.mp4"]
    assert events == [(0, n) for n in range(1, 7)]

    info = _ffprobe_json(out_dir / "1.mp4")
    video = info["streams"][0]
    assert int(video["width"]) == PANEL_W and int(video["height"]) == PANEL_H
    assert int(video["nb_frames"]) == 6
    assert video["codec_name"] == "h264"

    first = _decode_frame_rgb(out_dir / "1.mp4", 0).astype(np.int16)
    last = _decode_frame_rgb(out_dir / "1.mp4", 5).astype(np.int16)
    # testsrc2 animates, so early frames must differ inside the video cell.
    cell = _cell0_sample_region(metrics)
    diff = np.abs(last[cell] - first[cell]).mean()
    assert diff > 2.0, f"video cell did not animate (diff={diff})"
    # Background outside the grid stays the project background color.
    corner = first[10:40, 10:40]
    assert np.allclose(corner.mean(axis=(0, 1)), (0x10, 0x14, 0x18), atol=8)


def test_export_video_freeze_after_decoder_end(qapp, tmp_path):
    # The clip is 2 s @ 24 fps -> 60 frames at 30 fps; starting at frame 59
    # yields a single frame, so the rest of the panel must freeze on it.
    project_dir = _make_video_project(tmp_path / "freezeproj", start_frame=59)
    project, root = load_project(project_dir)
    out_dir = tmp_path / "freezeout"
    options = export_mod.ExportOptions(
        output_dir=out_dir,
        frame_count=6,
        preset="ultrafast",
        crf=28,
        width=PANEL_W,
        height=PANEL_H,
    )
    written = export_mod.export_project(project, root, options)
    assert [path.name for path in written] == ["1.mp4"]
    info = _ffprobe_json(out_dir / "1.mp4")
    assert int(info["streams"][0]["nb_frames"]) == 6
    frame0 = _decode_frame_rgb(out_dir / "1.mp4", 0).astype(np.int16)
    frame5 = _decode_frame_rgb(out_dir / "1.mp4", 5).astype(np.int16)
    assert np.abs(frame5 - frame0).mean() < 1.5


def test_export_lower_resolution_dynamic_panel(qapp, tmp_path):
    project_dir = _make_video_project(tmp_path / "scaleproj", start_frame=0)
    project, root = load_project(project_dir)
    out_dir = tmp_path / "scaleout"
    options = export_mod.ExportOptions(
        output_dir=out_dir,
        frame_count=2,
        preset="ultrafast",
        crf=30,
        width=480,
        height=600,
    )
    written = export_mod.export_project(project, root, options)
    assert [path.name for path in written] == ["1.mp4"]
    info = _ffprobe_json(out_dir / "1.mp4")
    video = info["streams"][0]
    assert int(video["width"]) == 480
    assert int(video["height"]) == 600
    assert int(video["nb_frames"]) == 2


def test_export_lower_resolution_static_panel(qapp, tmp_path):
    project_dir = _build_seam_project(tmp_path / "scalestatic")
    project, root = load_project(project_dir)
    out_dir = tmp_path / "scalestaticout"
    options = export_mod.ExportOptions(
        output_dir=out_dir,
        frame_count=1,
        preset="ultrafast",
        crf=30,
        width=720,
        height=900,
        pages=(0,),
    )
    written = export_mod.export_project(project, root, options)
    assert [path.name for path in written] == ["1.mp4"]
    info = _ffprobe_json(out_dir / "1.mp4")
    video = info["streams"][0]
    assert int(video["width"]) == 720
    assert int(video["height"]) == 900


def test_export_worker_cancel_emits_cancelled(qapp, tmp_path):
    project_dir = _make_video_project(tmp_path / "workerproj")
    project, root = load_project(project_dir)
    options = export_mod.ExportOptions(
        output_dir=tmp_path / "workerout", frame_count=6, preset="ultrafast"
    )
    worker = export_mod.ExportWorker(project, root, options)
    worker.cancel()
    seen: list[str] = []
    worker.cancelled.connect(lambda: seen.append("cancelled"))
    worker.completed.connect(lambda: seen.append("completed"))
    worker.failed.connect(lambda msg: seen.append(f"failed:{msg}"))
    worker.run()
    assert seen == ["cancelled"]
    assert not (tmp_path / "workerout" / "1.mp4").exists()


def _cell0_sample_region(metrics) -> tuple[slice, slice]:
    """Interior pixel slices of base cell (0, 0) computed from the grid math."""
    from collage_tool.core.grid_math import cell_rect

    rect = cell_rect(metrics, 0, 0)
    inset = 20
    x0 = int(rect.x) + inset
    x1 = int(rect.right) - inset
    y0 = int(rect.y) + inset
    y1 = int(rect.bottom) - inset
    assert 0 <= x0 < x1 <= PANEL_W and 0 <= y0 < y1 <= PANEL_H
    return slice(y0, y1), slice(x0, x1)


def test_export_selected_pages_preserves_page_number(qapp, tmp_path):
    project_dir = _build_seam_project(tmp_path / "subsetproj")
    project, root = load_project(project_dir)
    assert project.pages == 2

    out_dir = tmp_path / "subsetout"
    options = export_mod.ExportOptions(
        output_dir=out_dir,
        frame_count=2,
        preset="ultrafast",
        crf=30,
        pages=(1,),
    )
    events: list[tuple[int, int]] = []
    written = export_mod.export_project(
        project, root, options, progress_cb=lambda p, f: events.append((p, f))
    )
    assert [path.name for path in written] == ["2.mp4"]
    assert events == [(1, 2)]
    assert sorted(p.name for p in out_dir.iterdir()) == ["2.mp4"]

    resolved = export_mod.resolve_export_pages(
        project,
        export_mod.ExportOptions(
            output_dir=out_dir, pages=(1, 0, 1, 5, -1)
        ),
    )
    assert resolved == [0, 1]
    with pytest.raises(export_mod.ExportError):
        export_mod.export_project(
            project,
            root,
            export_mod.ExportOptions(output_dir=tmp_path / "emptyout", pages=()),
        )
    assert not (tmp_path / "emptyout").exists()
