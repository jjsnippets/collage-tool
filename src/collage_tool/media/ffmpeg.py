"""FFmpeg/FFprobe integration: probing, tone-mapping, and frame piping.

Implements SPEC.md section 9.3 media normalization:
- auto-rotation, VFR -> CFR (30 fps), HDR (HLG/PQ/10-bit) -> SDR tone-mapping
- accurate start_frame trimming and raw rgb24 frame piping.
"""

from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


TARGET_FPS = 30
HDR_COLOR_TRANSFERS = {"smpte2084", "arib-std-b67"}  # PQ, HLG


class FFmpegNotFoundError(RuntimeError):
    """Raised when ffmpeg or ffprobe cannot be located."""


class FFmpegError(RuntimeError):
    """Raised when an FFmpeg/FFprobe command fails."""


@dataclass
class MediaProbe:
    """Result of FFprobe on a video file (display-oriented dimensions)."""

    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    rotation: int = 0
    is_hdr: bool = False
    has_audio: bool = False
    video_codec: str = ""


def _creation_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


def _bundled_bin_dirs() -> list[Path]:
    dirs: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(Path(meipass) / "bin")
    here = Path(__file__).resolve()
    # src/collage_tool/media/ffmpeg.py -> parents[3] is the repository root.
    if len(here.parents) > 3:
        dirs.append(here.parents[3] / "bin")
    dirs.append(here.parent / "bin")
    return dirs


@functools.lru_cache(maxsize=None)
def find_executable(name: str) -> str:
    """Locate a bundled ffmpeg/ffprobe in bin/ first, then on system PATH."""
    exe_name = name + (".exe" if os.name == "nt" else "")
    for directory in _bundled_bin_dirs():
        candidate = directory / exe_name
        if candidate.is_file():
            return str(candidate)
    found = shutil_which(name)
    if found:
        return found
    raise FFmpegNotFoundError(
        f"{name} was not found. Place {exe_name} in the bundled bin/ folder "
        "or install FFmpeg and add it to PATH."
    )


def shutil_which(name: str) -> str | None:
    import shutil

    return shutil.which(name)


def clear_executable_cache() -> None:
    find_executable.cache_clear()
    has_zscale.cache_clear()


@functools.lru_cache(maxsize=None)
def has_zscale() -> bool:
    """Return True when the ffmpeg build includes the zscale filter."""
    try:
        ffmpeg = find_executable("ffmpeg")
    except FFmpegNotFoundError:
        return False
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-filters"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            creationflags=_creation_flags(),
        )
    except OSError:
        return False
    return re.search(r"^\s*\S+\s+zscale\s", result.stdout, re.MULTILINE) is not None


def _fraction_to_float(text: str | None) -> float:
    if not text:
        return 0.0
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else 0.0
        return float(text)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _is_10bit_pix_fmt(pix_fmt: str) -> bool:
    return bool(re.search(r"(9|10|12|14|16)(le|be)?$", pix_fmt or ""))


def _parse_rotation(stream: dict) -> int:
    for side_data in stream.get("side_data_list", []) or []:
        if "rotation" in side_data:
            try:
                return int(round(float(side_data["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    tags = stream.get("tags") or {}
    try:
        return int(round(float(tags.get("rotate", 0)))) % 360
    except (TypeError, ValueError):
        return 0


def probe_media(path: str | Path) -> MediaProbe:
    """Extract duration, frame rate, display dimensions, rotation, and HDR."""
    ffprobe = find_executable("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=_creation_flags(),
        )
    except OSError as exc:
        raise FFmpegError(f"Failed to run ffprobe: {exc}") from exc
    if result.returncode != 0:
        raise FFmpegError(f"ffprobe failed for {path}: {result.stderr.strip()}")

    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise FFmpegError(f"Invalid ffprobe output for {path}") from exc

    streams = data.get("streams", []) or []
    fmt = data.get("format", {}) or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    if video is None:
        return MediaProbe(duration=float(fmt.get("duration", 0.0) or 0.0), has_audio=has_audio)

    width = int(video.get("width", 0) or 0)
    height = int(video.get("height", 0) or 0)
    rotation = _parse_rotation(video)
    if rotation in (90, 270):
        width, height = height, width

    fps = _fraction_to_float(video.get("avg_frame_rate"))
    if fps <= 0:
        fps = _fraction_to_float(video.get("r_frame_rate"))

    duration = 0.0
    for candidate in (fmt.get("duration"), video.get("duration")):
        try:
            duration = float(candidate)
            if duration > 0:
                break
        except (TypeError, ValueError):
            continue

    color_transfer = str(video.get("color_transfer", "") or "").lower()
    pix_fmt = str(video.get("pix_fmt", "") or "").lower()
    bits_raw = str(video.get("bits_per_raw_sample", "") or "")
    is_10bit = _is_10bit_pix_fmt(pix_fmt)
    if bits_raw.isdigit() and int(bits_raw) >= 9:
        is_10bit = True
    is_hdr = color_transfer in HDR_COLOR_TRANSFERS or is_10bit

    return MediaProbe(
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        rotation=rotation,
        is_hdr=is_hdr,
        has_audio=has_audio,
        video_codec=str(video.get("codec_name", "") or ""),
    )


def hdr_tonemap_chain() -> list[str]:
    """Filter chain converting HDR (HLG/PQ) to SDR rgb24 (SPEC.md section 9.3)."""
    if has_zscale():
        return [
            "zscale=t=linear:npl=100",
            "format=gbrpf32le",
            "zscale=p=bt709",
            "tonemap=hable:desat=0",
            "zscale=t=bt709:m=bt709:r=tv",
            "format=rgb24",
        ]
    # Fallback for FFmpeg builds without libzimg: still force 8-bit rgb24.
    return ["format=rgb24"]


def build_video_filter(
    start_frame: int = 0,
    fps: int = TARGET_FPS,
    is_hdr: bool = False,
) -> str:
    """Compose the -vf graph: [tonemap], CFR fps, start_frame trim, reset PTS."""
    parts: list[str] = []
    if is_hdr:
        parts.extend(hdr_tonemap_chain())
    parts.append(f"fps={int(fps)}")
    if start_frame > 0:
        parts.append(f"trim=start_frame={int(start_frame)}")
    parts.append("setpts=PTS-STARTPTS")
    return ",".join(parts)


def build_decode_cmd(
    path: str | Path,
    start_frame: int = 0,
    frame_count: int = 150,
    fps: int = TARGET_FPS,
    is_hdr: bool = False,
) -> list[str]:
    """FFmpeg command that pipes raw rgb24 frames (auto-rotated) to stdout."""
    ffmpeg = find_executable("ffmpeg")
    vf = build_video_filter(start_frame=start_frame, fps=fps, is_hdr=is_hdr)
    return [
        ffmpeg,
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-vf",
        vf,
        "-frames:v",
        str(int(frame_count)),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]


class VideoFrameReader:
    """Reads raw rgb24 frames (auto-rotated, 30 fps CFR) from an FFmpeg pipe."""

    def __init__(
        self,
        path: str | Path,
        width: int,
        height: int,
        start_frame: int = 0,
        frame_count: int = 150,
        fps: int = TARGET_FPS,
        is_hdr: bool = False,
    ) -> None:
        self.path = str(path)
        self.width = int(width)
        self.height = int(height)
        self.frame_bytes = self.width * self.height * 3
        self._closed = False
        self._last_error = ""
        cmd = build_decode_cmd(
            path,
            start_frame=start_frame,
            frame_count=frame_count,
            fps=fps,
            is_hdr=is_hdr,
        )
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_creation_flags(),
        )
        self._stdout = self.proc.stdout

    def read_frame(self) -> bytes | None:
        """Read exactly one frame; return None at EOF or on a partial frame."""
        if self._stdout is None:
            return None
        chunks: list[bytes] = []
        remaining = self.frame_bytes
        while remaining > 0:
            data = self._stdout.read(remaining)
            if not data:
                return None
            chunks.append(data)
            remaining -= len(data)
        return b"".join(chunks) if len(chunks) != 1 else chunks[0]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._stdout is not None:
                try:
                    self._stdout.close()
                except OSError:
                    pass
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        finally:
            pass

    def __enter__(self) -> "VideoFrameReader":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def extract_poster(
    path: str | Path,
    out_path: str | Path,
    width: int,
    height: int,
    start_frame: int = 0,
    fps: int = TARGET_FPS,
    is_hdr: bool = False,
) -> bool:
    """Decode the frame at start_frame and save it as a PNG. Returns success."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with VideoFrameReader(
        path,
        width=width,
        height=height,
        start_frame=start_frame,
        frame_count=1,
        fps=fps,
        is_hdr=is_hdr,
    ) as reader:
        frame = reader.read_frame()
    if frame is None:
        return False
    from PIL import Image

    image = Image.frombytes("RGB", (width, height), frame)
    tmp = out_path.with_name(out_path.name + ".tmp.png")
    try:
        image.save(tmp, format="PNG")
        tmp.replace(out_path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    return True
