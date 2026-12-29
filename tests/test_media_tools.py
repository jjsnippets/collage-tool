"""Tests for FFmpeg helpers and the proxy/poster media cache (Phase 2)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from collage_tool.media import cache as media_cache
from collage_tool.media import ffmpeg


def _ffmpeg_available() -> bool:
    try:
        ffmpeg.find_executable("ffmpeg")
        ffmpeg.find_executable("ffprobe")
        return True
    except ffmpeg.FFmpegNotFoundError:
        return False


requires_ffmpeg = pytest.mark.skipif(
    not _ffmpeg_available(), reason="ffmpeg/ffprobe not available"
)


@pytest.fixture(scope="module")
def sample_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not _ffmpeg_available():
        pytest.skip("ffmpeg/ffprobe not available")
    out_dir = tmp_path_factory.mktemp("clips")
    clip = out_dir / "clip.mp4"
    cmd = [
        ffmpeg.find_executable("ffmpeg"),
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x90:rate=24:duration=2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(clip),
    ]
    subprocess.run(cmd, check=True, timeout=60)
    return clip


# ---------------------------------------------------------------------------
# Filter graph construction (no binaries needed)
# ---------------------------------------------------------------------------


def test_build_video_filter_sdr() -> None:
    assert ffmpeg.build_video_filter(0) == "fps=30,setpts=PTS-STARTPTS"
    assert (
        ffmpeg.build_video_filter(12)
        == "fps=30,trim=start_frame=12,setpts=PTS-STARTPTS"
    )
    assert (
        ffmpeg.build_video_filter(12, fps=30, is_hdr=False)
        == "fps=30,trim=start_frame=12,setpts=PTS-STARTPTS"
    )


def test_build_video_filter_hdr_contains_tonemap() -> None:
    vf = ffmpeg.build_video_filter(0, is_hdr=True)
    assert vf.endswith("fps=30,setpts=PTS-STARTPTS")
    assert "format=rgb24" in vf
    if ffmpeg.has_zscale():
        assert "zscale=t=linear:npl=100" in vf
        assert "tonemap=hable:desat=0" in vf


def test_parse_fraction_and_rotation_helpers() -> None:
    assert ffmpeg._fraction_to_float("30000/1001") == pytest.approx(29.970, abs=1e-3)
    assert ffmpeg._fraction_to_float("24/1") == 24.0
    assert ffmpeg._fraction_to_float("bad") == 0.0
    assert ffmpeg._fraction_to_float(None) == 0.0

    assert ffmpeg._parse_rotation({"side_data_list": [{"rotation": -90}]}) == 270
    assert ffmpeg._parse_rotation({"tags": {"rotate": "90"}}) == 90
    assert ffmpeg._parse_rotation({}) == 0
    assert ffmpeg._is_10bit_pix_fmt("yuv420p10le") is True
    assert ffmpeg._is_10bit_pix_fmt("yuv420p") is False


# ---------------------------------------------------------------------------
# FFprobe / frame piping / poster extraction
# ---------------------------------------------------------------------------


@requires_ffmpeg
def test_probe_media_on_synthetic_clip(sample_clip: Path) -> None:
    probe = ffmpeg.probe_media(sample_clip)
    assert probe.width == 160 and probe.height == 90
    assert probe.fps == pytest.approx(24.0, abs=0.5)
    assert probe.duration == pytest.approx(2.0, abs=0.3)
    assert probe.rotation == 0
    assert probe.is_hdr is False
    assert probe.has_audio is False
    assert probe.video_codec == "h264"


@requires_ffmpeg
def test_frame_reader_pipes_exact_frames(sample_clip: Path) -> None:
    frames: list[bytes] = []
    with ffmpeg.VideoFrameReader(
        sample_clip, width=160, height=90, start_frame=10, frame_count=5
    ) as reader:
        while True:
            frame = reader.read_frame()
            if frame is None:
                break
            frames.append(frame)
    assert len(frames) == 5
    assert all(len(f) == 160 * 90 * 3 for f in frames)
    # testsrc2 changes over time, so consecutive frames should differ.
    assert frames[0] != frames[1]


@requires_ffmpeg
def test_frame_reader_none_past_end(sample_clip: Path) -> None:
    with ffmpeg.VideoFrameReader(
        sample_clip, width=160, height=90, start_frame=0, frame_count=2
    ) as reader:
        assert reader.read_frame() is not None
        assert reader.read_frame() is not None
        assert reader.read_frame() is None


@requires_ffmpeg
def test_extract_poster_writes_png(sample_clip: Path, tmp_path: Path) -> None:
    from PIL import Image

    poster = tmp_path / "posters" / "p.png"
    ok = ffmpeg.extract_poster(sample_clip, poster, width=160, height=90, start_frame=4)
    assert ok is True
    assert poster.is_file()
    with Image.open(poster) as img:
        assert img.size == (160, 90)
        assert img.mode == "RGB"
    assert not poster.with_name(poster.name + ".tmp.png").exists()


# ---------------------------------------------------------------------------
# MediaCache
# ---------------------------------------------------------------------------


def _write_image(path: Path, size: tuple[int, int]) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (120, 60, 200)).save(path)


def test_cache_image_thumbnails(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    _write_image(project_dir / "assets" / "big.png", (1200, 600))
    _write_image(project_dir / "assets" / "small.png", (200, 100))
    cache = media_cache.MediaCache(project_dir)
    assert cache.project_dir == project_dir
    assert cache.thumbs_dir == project_dir / ".cache" / "thumbs"
    assert cache.posters_dir == project_dir / ".cache" / "posters"

    thumb = cache.get_thumbnail_path("assets/big.png", "image")
    assert thumb is not None and thumb.is_file()
    assert thumb.parent == cache.thumbs_dir
    from PIL import Image

    with Image.open(thumb) as img:
        assert img.size == (512, 256)

    thumb_small = cache.get_thumbnail_path("assets/small.png", "image")
    assert thumb_small is not None
    with Image.open(thumb_small) as img:
        assert img.size == (200, 100)

    # Second call returns the same cached path without re-rendering.
    assert cache.get_thumbnail_path("assets/big.png", "image") == thumb

    # Source path is returned directly as the "poster" for images.
    assert cache.get_poster_path("assets/big.png", "image") == project_dir / "assets" / "big.png"
    # Missing media yields None.
    assert cache.get_thumbnail_path("assets/none.png", "image") is None
    assert cache.get_poster_path("assets/none.png", "image") is None


def test_cache_invalidates_when_source_changes(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    src = project_dir / "assets" / "pic.png"
    _write_image(src, (100, 100))
    cache = media_cache.MediaCache(project_dir)
    first = cache.get_thumbnail_path("assets/pic.png", "image")
    assert first is not None and first.is_file()

    _write_image(src, (150, 100))  # different content/size -> new signature
    second = cache.get_thumbnail_path("assets/pic.png", "image")
    assert second is not None and second.is_file()
    assert second != first


@requires_ffmpeg
def test_cache_video_posters_and_thumbs(sample_clip: Path, tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    assets = project_dir / "assets"
    assets.mkdir(parents=True)
    clip = assets / "clip.mp4"
    clip.write_bytes(sample_clip.read_bytes())

    cache = media_cache.MediaCache(project_dir)
    poster = cache.get_poster_path("assets/clip.mp4", "video", start_frame=3)
    assert poster is not None and poster.is_file()
    assert poster.parent == cache.posters_dir
    from PIL import Image

    with Image.open(poster) as img:
        assert img.size == (160, 90)

    thumb = cache.get_thumbnail_path("assets/clip.mp4", "video", start_frame=3)
    assert thumb is not None and thumb.is_file()
    assert thumb.parent == cache.thumbs_dir

    # A different start frame produces a distinct poster.
    poster2 = cache.get_poster_path("assets/clip.mp4", "video", start_frame=20)
    assert poster2 is not None and poster2.is_file()
    assert poster2 != poster

    cache.clear()
    assert list(cache.thumbs_dir.iterdir()) == []
    assert list(cache.posters_dir.iterdir()) == []
