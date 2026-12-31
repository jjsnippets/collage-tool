"""Per-page 5-second MP4 export pipeline (SPEC.md section 9).

Each selected page is rendered independently at canonical 3840 x 4800
resolution (never a full-width framebuffer) and scaled to the requested export
quality (HD by default) when encoded to H.264 yuv420p in a .mp4.tmp file that
is atomically renamed to N.mp4 on success.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage, QPainter

from ..core.grid_math import GridMetrics, compute_grid, page_bounds, region_rect
from ..core.models import Cell, MergedRegion, Project
from ..media import ffmpeg
from ..media.cache import MediaCache
from . import painter as render


DEFAULT_EXPORT_WIDTH = 1080
DEFAULT_EXPORT_HEIGHT = 1350

#: Export quality choices: (label, width, height), all 4:5 like the canvas.
EXPORT_QUALITY_PRESETS: tuple[tuple[str, int, int], ...] = (
    ("4K (3840 × 4800)", 3840, 4800),
    ("HD / 1080p (1080 x 1350)", DEFAULT_EXPORT_WIDTH, DEFAULT_EXPORT_HEIGHT),
    ("720p (720 × 900)", 720, 900),
    ("480p (480 × 600)", 480, 600),
)


class ExportError(RuntimeError):
    """Raised when rendering or encoding a panel fails."""


class ExportCancelled(Exception):
    """Raised internally when the user cancels an export."""


@dataclass
class ExportOptions:
    """Export settings; defaults use the HD 1080p 4:5 preset."""

    output_dir: Path
    fps: int = 30
    frame_count: int = 150
    crf: int = 18
    preset: str = "medium"
    #: 0-based page indices to export; None (the default) exports all pages.
    pages: tuple[int, ...] | None = None
    #: Output dimensions; rendering stays at canonical resolution and scales.
    width: int = DEFAULT_EXPORT_WIDTH
    height: int = DEFAULT_EXPORT_HEIGHT


ProgressCallback = Callable[[int, int], None]


def resolve_export_pages(project: Project, options: ExportOptions) -> list[int]:
    """Return the sorted, validated 0-based page indices selected for export."""
    total = max(0, int(project.pages))
    if options.pages is None:
        return list(range(total))
    return sorted({int(p) for p in options.pages if 0 <= int(p) < total})


def _creation_flags() -> int:
    return ffmpeg._creation_flags()


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ExportCancelled()


def _qimage_to_rgb_bytes(image: QImage) -> bytes:
    """Return tightly packed RGB888 bytes (handles row padding if any)."""
    width, height = image.width(), image.height()
    bytes_per_line = image.bytesPerLine()
    raw = image.constBits().tobytes()
    if bytes_per_line == width * 3:
        return raw
    return b"".join(
        raw[y * bytes_per_line : y * bytes_per_line + width * 3]
        for y in range(height)
    )


def _encode_static_panel(
    ffmpeg_exe: str,
    frame_png: Path,
    tmp_out: Path,
    options: ExportOptions,
    width: int,
    height: int,
    cancel_event: threading.Event | None,
) -> None:
    """Encode a single rendered PNG into 150 identical frames (5 s @ 30 fps)."""
    cmd = [
        ffmpeg_exe,
        "-y",
        "-v",
        "error",
        "-nostdin",
        "-loop",
        "1",
        "-framerate",
        str(options.fps),
        "-i",
        str(frame_png),
        "-frames:v",
        str(options.frame_count),
        "-vf",
        f"scale={width}:{height}:out_color_matrix=bt709:out_range=tv:flags=lanczos",
        "-c:v",
        "libx264",
        "-preset",
        options.preset,
        "-crf",
        str(options.crf),
        "-pix_fmt",
        "yuv420p",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
        "-movflags",
        "+faststart",
        "-an",
        "-f",
        "mp4",
        str(tmp_out),
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_creation_flags(),
    )
    stderr = b""
    while True:
        try:
            _, stderr = proc.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                proc.wait()
                raise ExportCancelled() from None
    if proc.returncode != 0:
        message = stderr.decode("utf-8", "replace").strip()
        raise ExportError(f"FFmpeg failed encoding static panel: {message}")


def _export_dynamic_panel(
    project: Project,
    project_dir: Path,
    metrics: GridMetrics,
    panel_index: int,
    x0: float,
    base: QImage,
    video_regions: list[Cell | MergedRegion],
    options: ExportOptions,
    ffmpeg_exe: str,
    tmp_out: Path,
    final: Path,
    progress_cb: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> None:
    """Composite dynamic video cells over the static base layer, one panel."""
    canvas_width, canvas_height = metrics.panel_width, metrics.panel_height
    out_width, out_height = int(options.width), int(options.height)
    layers: list[dict] = []
    decoders: list[ffmpeg.VideoFrameReader] = []
    encoder: subprocess.Popen | None = None
    stderr_file = None
    try:
        for region in video_regions:
            _check_cancel(cancel_event)
            source = project_dir / (region.media or "")
            if not region.media or not source.is_file():
                continue  # missing media stays empty, matching the editor placeholder
            asset = project.assets.get(region.media)
            if asset is not None and asset.width > 0 and asset.height > 0:
                vw, vh, vhdr = asset.width, asset.height, asset.is_hdr
            else:
                probe = ffmpeg.probe_media(source)
                vw, vh, vhdr = probe.width, probe.height, probe.is_hdr
            if vw <= 0 or vh <= 0:
                continue
            decoder = ffmpeg.VideoFrameReader(
                source,
                width=vw,
                height=vh,
                start_frame=region.video_start_frame,
                frame_count=options.frame_count,
                fps=options.fps,
                is_hdr=vhdr,
            )
            decoders.append(decoder)
            layers.append(
                {
                    "region": region,
                    "rect": region_rect(
                        metrics, region.r0, region.c0, region.r1, region.c1
                    ),
                    "decoder": decoder,
                    "width": vw,
                    "height": vh,
                    "last": None,
                    "done": False,
                }
            )

        encoder_cmd = [
            ffmpeg_exe,
            "-y",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{canvas_width}x{canvas_height}",
            "-framerate",
            str(options.fps),
            "-i",
            "pipe:0",
            "-frames:v",
            str(options.frame_count),
            "-vf",
            f"scale={out_width}:{out_height}:out_color_matrix=bt709:"
            "out_range=tv:flags=lanczos",
            "-c:v",
            "libx264",
            "-preset",
            options.preset,
            "-crf",
            str(options.crf),
            "-pix_fmt",
            "yuv420p",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-colorspace",
            "bt709",
            "-movflags",
            "+faststart",
            "-an",
            "-f",
            "mp4",
            str(tmp_out),
        ]
        stderr_file = tempfile.TemporaryFile()
        encoder = subprocess.Popen(
            encoder_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            creationflags=_creation_flags(),
        )
        assert encoder.stdin is not None

        for frame_index in range(options.frame_count):
            _check_cancel(cancel_event)
            frame_image = base.copy()
            painter = QPainter(frame_image)
            try:
                painter.translate(-float(x0), 0.0)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                for layer in layers:
                    if not layer["done"]:
                        frame_bytes = layer["decoder"].read_frame()
                        if frame_bytes is None:
                            layer["done"] = True
                        else:
                            layer["last"] = frame_bytes
                    frame_bytes = layer["last"]
                    if frame_bytes is None:
                        continue
                    qimage = QImage(
                        frame_bytes,
                        layer["width"],
                        layer["height"],
                        layer["width"] * 3,
                        QImage.Format.Format_RGB888,
                    )
                    region = layer["region"]
                    render.draw_media(
                        painter,
                        layer["rect"],
                        qimage,
                        region.zoom,
                        region.offset_x,
                        region.offset_y,
                    )
            finally:
                painter.end()
            rgb = frame_image.convertToFormat(QImage.Format.Format_RGB888)
            try:
                encoder.stdin.write(_qimage_to_rgb_bytes(rgb))
            except (BrokenPipeError, OSError) as exc:
                raise ExportError(f"FFmpeg encoder pipe closed: {exc}") from exc
            if progress_cb is not None:
                progress_cb(panel_index, frame_index + 1)

        encoder.stdin.close()
        while True:
            try:
                returncode = encoder.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if cancel_event is not None and cancel_event.is_set():
                    encoder.kill()
                    encoder.wait()
                    raise ExportCancelled() from None
        if returncode != 0:
            stderr_file.seek(0)
            message = stderr_file.read().decode("utf-8", "replace").strip()
            raise ExportError(
                f"FFmpeg failed encoding panel {panel_index + 1}: {message}"
            )
        os.replace(tmp_out, final)
    finally:
        if encoder is not None and encoder.poll() is None:
            try:
                encoder.kill()
            except OSError:
                pass
            try:
                encoder.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        if stderr_file is not None:
            stderr_file.close()
        for decoder in decoders:
            decoder.close()
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except OSError:
            pass


def export_project(
    project: Project,
    project_dir: str | Path,
    options: ExportOptions,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Export N.mp4 for each selected page (all pages by default).

    Returns the written paths in page order. ``progress_cb(page_index, frame)``
    is called with the 0-based page index and a frame count in
    1..frame_count. Raises ExportCancelled on cancellation.
    """
    pages = resolve_export_pages(project, options)
    if not pages:
        raise ExportError("No pages selected for export")
    if int(options.width) <= 0 or int(options.height) <= 0:
        raise ExportError("Export width and height must be positive even numbers")
    if int(options.width) % 2 or int(options.height) % 2:
        raise ExportError("Export width and height must be positive even numbers")
    metrics = compute_grid(project.pages, project.rows, project.header_reserve)
    root = Path(project_dir)
    out_dir = Path(options.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = ffmpeg.find_executable("ffmpeg")
    cache = MediaCache(root)
    written: list[Path] = []
    temp_png: Path | None = None

    try:
        for panel_index in pages:
            _check_cancel(cancel_event)
            x0, x1 = page_bounds(metrics, panel_index)
            resolver = render.make_image_resolver(root, cache=cache)
            base = render.render_panel(
                project,
                panel_index,
                resolver=resolver,
                skip_video=True,
                metrics=metrics,
            )
            video_regions = [
                region
                for region in render.iter_media_regions(project)
                if region.media_type == "video"
                and region_rect(
                    metrics, region.r0, region.c0, region.r1, region.c1
                ).intersects_x(x0, x1)
            ]
            final = out_dir / f"{panel_index + 1}.mp4"
            tmp_out = out_dir / f"{panel_index + 1}.mp4.tmp"
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass

            if not video_regions:
                temp_png = out_dir / f".{panel_index + 1}.frame.png"
                if not base.save(str(temp_png), "PNG"):
                    raise ExportError("Could not write temporary panel frame")
                _encode_static_panel(
                    ffmpeg_exe,
                    temp_png,
                    tmp_out,
                    options,
                    int(options.width),
                    int(options.height),
                    cancel_event,
                )
                os.replace(tmp_out, final)
                try:
                    temp_png.unlink()
                except OSError:
                    pass
                temp_png = None
                if progress_cb is not None:
                    progress_cb(panel_index, options.frame_count)
            else:
                _export_dynamic_panel(
                    project,
                    root,
                    metrics,
                    panel_index,
                    x0,
                    base,
                    video_regions,
                    options,
                    ffmpeg_exe,
                    tmp_out,
                    final,
                    progress_cb,
                    cancel_event,
                )
            written.append(final)
    except Exception:
        if temp_png is not None:
            try:
                temp_png.unlink()
            except OSError:
                pass
        raise
    return written


class ExportWorker(QThread):
    """Background QThread wrapper around :func:`export_project`."""

    #: page_index, frame (1..frame_count), selected_page_count
    progress = Signal(int, int, int)
    #: page_index, output path
    panel_finished = Signal(int, str)
    completed = Signal()
    cancelled = Signal()
    failed = Signal(str)

    def __init__(
        self,
        project: Project,
        project_dir: str | Path,
        options: ExportOptions,
        parent: object | None = None,
    ) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        # Work on a snapshot so UI edits cannot race with the worker thread.
        self._project = Project.from_dict(project.to_dict())
        self._project_dir = Path(project_dir)
        self._options = options
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:  # noqa: D401 - QThread entry point
        pages = resolve_export_pages(self._project, self._options)
        page_count = len(pages)
        try:
            paths = export_project(
                self._project,
                self._project_dir,
                self._options,
                progress_cb=lambda page, frame: self.progress.emit(
                    page, frame, page_count
                ),
                cancel_event=self._cancel_event,
            )
        except ExportCancelled:
            self.cancelled.emit()
            return
        except Exception as exc:  # noqa: BLE001 - reported through the signal
            self.failed.emit(str(exc))
            return
        for page_index, path in zip(pages, paths):
            self.panel_finished.emit(page_index, str(path))
        self.completed.emit()
