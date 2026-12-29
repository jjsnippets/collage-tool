"""Proxy thumbnails and video poster frames under the hidden .cache/ folder."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from ..core.project_io import CACHE_DIRNAME
from . import ffmpeg
from .importer import register_heif

THUMB_MAX_SIZE = 512


class MediaCache:
    """Manages .cache/thumbs/ and .cache/posters/ for one project directory."""

    def __init__(self, project_dir: str | Path) -> None:
        self.project_dir = Path(project_dir)
        self.cache_dir = self.project_dir / CACHE_DIRNAME
        self.thumbs_dir = self.cache_dir / "thumbs"
        self.posters_dir = self.cache_dir / "posters"
        register_heif()

    # -- helpers ---------------------------------------------------------

    def _ensure_dirs(self) -> None:
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.posters_dir.mkdir(parents=True, exist_ok=True)

    def absolute_path(self, rel_path: str) -> Path:
        return self.project_dir / rel_path

    def _signature(self, rel_path: str) -> str | None:
        path = self.absolute_path(rel_path)
        try:
            stat = path.stat()
        except OSError:
            return None
        return f"{rel_path}|{stat.st_size}|{stat.st_mtime_ns}"

    def _key(self, rel_path: str, tag: str) -> str | None:
        signature = self._signature(rel_path)
        if signature is None:
            return None
        return hashlib.sha1(f"{signature}|{tag}|v1".encode("utf-8")).hexdigest()

    # -- posters ---------------------------------------------------------

    def poster_path(self, rel_path: str, start_frame: int = 0) -> Path | None:
        key = self._key(rel_path, f"poster|{int(start_frame)}")
        if key is None:
            return None
        return self.posters_dir / f"{key}.png"

    def thumb_path(self, rel_path: str) -> Path | None:
        key = self._key(rel_path, "thumb")
        if key is None:
            return None
        return self.thumbs_dir / f"{key}.png"

    def get_poster_path(
        self, rel_path: str, media_type: str, start_frame: int = 0
    ) -> Path | None:
        """Return a full-resolution still for an asset.

        Images return their own source path; videos get a decoded PNG poster
        at ``start_frame`` in .cache/posters/.
        """
        source = self.absolute_path(rel_path)
        if not source.is_file():
            return None
        if media_type != "video":
            return source

        poster = self.poster_path(rel_path, start_frame)
        if poster is None:
            return None
        if poster.is_file():
            return poster
        self._ensure_dirs()
        try:
            probe = ffmpeg.probe_media(source)
        except (ffmpeg.FFmpegError, ffmpeg.FFmpegNotFoundError):
            return None
        if probe.width <= 0 or probe.height <= 0:
            return None
        ok = ffmpeg.extract_poster(
            source,
            poster,
            width=probe.width,
            height=probe.height,
            start_frame=start_frame,
            fps=ffmpeg.TARGET_FPS,
            is_hdr=probe.is_hdr,
        )
        return poster if ok and poster.is_file() else None

    # -- thumbnails ------------------------------------------------------

    def get_thumbnail_path(
        self,
        rel_path: str,
        media_type: str,
        start_frame: int = 0,
        max_size: int = THUMB_MAX_SIZE,
    ) -> Path | None:
        """Return a cached proxy thumbnail path (rendered on first request)."""
        thumb = self.thumb_path(rel_path)
        if thumb is None:
            return None
        if thumb.is_file():
            return thumb

        if media_type == "video":
            source: Path | None = self.get_poster_path(rel_path, media_type, start_frame)
            if source is None or not source.is_file():
                return None
        else:
            source = self.absolute_path(rel_path)
            if not source.is_file():
                return None

        self._ensure_dirs()
        try:
            from PIL import Image, ImageOps

            with Image.open(source) as img:
                transposed = ImageOps.exif_transpose(img)
                if transposed.mode in ("RGBA", "LA") or (
                    transposed.mode == "P" and "transparency" in transposed.info
                ):
                    converted = transposed.convert("RGBA")
                else:
                    converted = transposed.convert("RGB")
                converted.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
                tmp = thumb.with_name(thumb.name + ".tmp.png")
                try:
                    converted.save(tmp, format="PNG")
                    tmp.replace(thumb)
                finally:
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
        except Exception:  # noqa: BLE001 - unreadable media yields no thumbnail
            return None
        return thumb if thumb.is_file() else None

    # -- maintenance -----------------------------------------------------

    def clear(self) -> None:
        """Remove all cached thumbnails and posters for the project."""
        for directory in (self.thumbs_dir, self.posters_dir):
            if directory.is_dir():
                shutil.rmtree(directory, ignore_errors=True)
        self._ensure_dirs()
