"""Copy-in media import with SHA-256 dedup and EXIF/HEIC helpers (SPEC 5.2)."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from ..core.models import SUPPORTED_EXTENSIONS, MediaAsset, media_type_for_path
from ..core.project_io import ASSETS_DIRNAME

HASH_SUFFIX_LENGTH = 6
_CHUNK_SIZE = 1024 * 1024


class UnsupportedMediaError(ValueError):
    """Raised when a file extension is not a supported media format."""


def register_heif() -> None:
    """Register the pillow-heif opener so HEIC/HEIF files open via Pillow."""
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except Exception:  # pragma: no cover - pillow_heif is a hard dependency
        pass


def is_supported(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def sha256_file(path: str | Path) -> str:
    """Return the hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _asset_relpath(name: str) -> str:
    return f"{ASSETS_DIRNAME}/{name}"


def _copy_into_assets(src: Path, dst: Path) -> None:
    """Copy src to dst via a temporary file so partial copies never remain."""
    tmp = dst.with_name(dst.name + ".part")
    try:
        shutil.copy2(src, tmp)
        tmp.replace(dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def import_file(src: str | Path, project_dir: str | Path) -> str:
    """Copy a media file into <project_dir>/assets/ and return its relative path.

    - Identical content already present under the same filename is reused.
    - A filename collision with different content gets a short hash suffix
      (e.g. ``IMG_1234_a1b2c3.heic``) instead of overwriting.
    """
    source = Path(src)
    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")
    suffix = source.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise UnsupportedMediaError(
            f"Unsupported media format {source.suffix!r}: {source.name}"
        )

    project_root = Path(project_dir)
    assets_dir = project_root / ASSETS_DIRNAME
    assets_dir.mkdir(parents=True, exist_ok=True)

    digest = sha256_file(source)
    target = assets_dir / source.name

    if not target.exists():
        _copy_into_assets(source, target)
        return _asset_relpath(source.name)

    if sha256_file(target) == digest:
        return _asset_relpath(source.name)

    # Different content under an existing name: add a deterministic hash suffix.
    stem = source.stem
    length = HASH_SUFFIX_LENGTH
    while length <= len(digest):
        name = f"{stem}_{digest[:length]}{source.suffix}"
        candidate = assets_dir / name
        if not candidate.exists():
            _copy_into_assets(source, candidate)
            return _asset_relpath(name)
        if sha256_file(candidate) == digest:
            return _asset_relpath(name)
        length += 2

    counter = 1
    while True:
        name = f"{stem}_{digest[:8]}_{counter}{source.suffix}"
        candidate = assets_dir / name
        if not candidate.exists():
            _copy_into_assets(source, candidate)
            return _asset_relpath(name)
        if sha256_file(candidate) == digest:
            return _asset_relpath(name)
        counter += 1


def asset_path(project_dir: str | Path, rel_path: str) -> Path:
    """Absolute path for a project-relative media path."""
    return Path(project_dir) / rel_path


def image_dimensions(path: str | Path) -> tuple[int, int]:
    """Return EXIF-oriented (width, height) for an image file using Pillow."""
    register_heif()
    from PIL import Image, ImageOps

    with Image.open(path) as img:
        transposed = ImageOps.exif_transpose(img)
        return int(transposed.width), int(transposed.height)


def imported_media_type(rel_path: str) -> str:
    return media_type_for_path(rel_path)


def describe_asset(project_dir: str | Path, rel_path: str) -> MediaAsset:
    """Build a MediaAsset metadata record for an already-imported file.

    Images are measured with Pillow (EXIF-oriented); videos are probed with
    FFprobe. Failures fall back to zero metadata so the cell can still be
    placed and the problem surfaces later as a missing/unreadable media cell.
    """
    register_heif()
    abs_path = asset_path(project_dir, rel_path)
    media_type = media_type_for_path(rel_path)
    try:
        digest = sha256_file(abs_path)
    except OSError:
        digest = ""
    if media_type == "video":
        from . import ffmpeg

        try:
            probe = ffmpeg.probe_media(abs_path)
        except Exception:  # noqa: BLE001 - ffmpeg missing or unreadable clip
            return MediaAsset(path=rel_path, media_type="video", sha256=digest)
        return MediaAsset(
            path=rel_path,
            media_type="video",
            width=probe.width,
            height=probe.height,
            duration=probe.duration,
            fps=probe.fps,
            rotation=probe.rotation,
            is_hdr=probe.is_hdr,
            sha256=digest,
        )
    try:
        width, height = image_dimensions(abs_path)
    except Exception:  # noqa: BLE001 - unreadable image
        width, height = 0, 0
    return MediaAsset(
        path=rel_path,
        media_type="image",
        width=width,
        height=height,
        sha256=digest,
    )
