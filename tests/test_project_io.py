"""Tests for project JSON round-trip, atomic save, and copy-in dedup."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from collage_tool.core import models, project_io
from collage_tool.core.models import Cell, MediaAsset, MergedRegion, Project, TextBox
from collage_tool.core.project_io import (
    SCHEMA_VERSION,
    ProjectIOError,
    load_project,
    missing_assets,
    project_file_path,
    save_project,
)
from collage_tool.media import importer


def sample_project() -> Project:
    project = Project(
        name="Sample",
        pages=2,
        rows=3,
        header_reserve=0.10,
        background_hex="#112233",
    )
    project.cells[(0, 0)] = Cell(
        r=0, c=0, media="assets/photo.jpg", media_type="image", zoom=1.5, offset_x=0.1, offset_y=-0.2
    )
    project.cells[(1, 2)] = Cell(
        r=1, c=2, media="assets/clip.mp4", media_type="video", video_start_frame=42
    )
    project.merged_regions.append(
        MergedRegion(
            r0=2, c0=0, r1=2, c1=1, media="assets/wide.png", media_type="image", zoom=1.2
        )
    )
    project.text_boxes.append(
        TextBox(
            id="tb1",
            text="Hello\nWorld",
            x=120.5,
            y=240.0,
            width=900.0,
            height=300.0,
            font_family="Arial",
            font_size=72.0,
            bold=True,
            color="#FFAA00",
            opacity=0.8,
            gradient_enabled=True,
            gradient_color="#00AAFF",
            gradient_angle=45.0,
            outline_enabled=True,
            outline_size=6.0,
            background_color="#000000",
            background_opacity=0.25,
            h_align="center",
            v_align="center",
            custom_extents=True,
            word_wrap=False,
            letter_spacing_mode="expanded",
            letter_spacing_pt=3.0,
        )
    )
    project.assets["assets/photo.jpg"] = MediaAsset(
        path="assets/photo.jpg", media_type="image", width=4000, height=3000, sha256="abc"
    )
    project.assets["assets/clip.mp4"] = MediaAsset(
        path="assets/clip.mp4",
        media_type="video",
        width=1920,
        height=1080,
        duration=12.5,
        fps=29.97,
        rotation=90,
        is_hdr=True,
        sha256="def",
    )
    return project


def test_round_trip_save_and_load(tmp_path: Path) -> None:
    project = sample_project()
    saved_path = save_project(project, tmp_path)
    assert saved_path == project_file_path(tmp_path)
    assert saved_path.exists()
    assert not saved_path.with_name(saved_path.name + ".tmp").exists()

    raw = json.loads(saved_path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == SCHEMA_VERSION == 1
    assert raw["name"] == "Sample"
    assert raw["pages"] == 2 and raw["rows"] == 3
    assert len(raw["cells"]) == 2
    assert len(raw["merged_regions"]) == 1
    assert len(raw["text_boxes"]) == 1

    # Load from the project directory and from the explicit file path.
    loaded_dir, root_dir = load_project(tmp_path)
    assert root_dir == tmp_path
    assert loaded_dir.to_dict() == project.to_dict()

    loaded_file, root_file = load_project(saved_path)
    assert root_file == tmp_path
    assert loaded_file.to_dict() == project.to_dict()

    # Typed values survive the round-trip.
    tb = loaded_file.text_boxes[0]
    assert tb.id == "tb1"
    assert tb.letter_spacing_mode == "expanded"
    assert tb.gradient_enabled is True and tb.gradient_angle == 45.0
    assert loaded_file.cells[(1, 2)].video_start_frame == 42
    assert loaded_file.merged_regions[0].zoom == 1.2
    assert loaded_file.assets["assets/clip.mp4"].is_hdr is True


def test_atomic_save_keeps_previous_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = sample_project()
    save_project(project, tmp_path)
    target = project_file_path(tmp_path)
    original_bytes = target.read_bytes()

    changed = sample_project()
    changed.name = "Changed"

    def boom(src, dst):  # noqa: ANN001
        raise OSError("simulated replace failure")

    monkeypatch.setattr(project_io.os, "replace", boom)
    with pytest.raises(OSError):
        save_project(changed, tmp_path)

    assert target.read_bytes() == original_bytes
    assert not target.with_name(target.name + ".tmp").exists()


def test_load_errors(tmp_path: Path) -> None:
    with pytest.raises(ProjectIOError):
        load_project(tmp_path / "missing.collage.json")

    bad_json = tmp_path / "bad.collage.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(ProjectIOError):
        load_project(bad_json)

    wrong_version = tmp_path / "v2.collage.json"
    wrong_version.write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
    with pytest.raises(ProjectIOError):
        load_project(wrong_version)

    wrong_root = tmp_path / "list.collage.json"
    wrong_root.write_text("[]", encoding="utf-8")
    with pytest.raises(ProjectIOError):
        load_project(wrong_root)

    bad_values = tmp_path / "bad-values.collage.json"
    data = {"schema_version": 1, "name": "x", "pages": 0, "rows": 3, "header_reserve": 0.1}
    bad_values.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ProjectIOError):
        load_project(bad_values)


def test_missing_assets(tmp_path: Path) -> None:
    project = sample_project()
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "photo.jpg").write_bytes(b"x")
    missing = missing_assets(project, tmp_path)
    assert missing == ["assets/clip.mp4", "assets/wide.png"]


# ---------------------------------------------------------------------------
# Importer: copy-in, SHA-256 dedup, rename on collision
# ---------------------------------------------------------------------------


def test_import_copies_file_into_assets(tmp_path: Path) -> None:
    src = tmp_path / "src" / "photo.jpg"
    src.parent.mkdir()
    src.write_bytes(b"image-bytes-1")
    project_dir = tmp_path / "project"

    rel = importer.import_file(src, project_dir)
    assert rel == "assets/photo.jpg"
    assert (project_dir / rel).read_bytes() == b"image-bytes-1"
    assert src.exists()  # original untouched


def test_import_identical_duplicate_reuses_existing_file(tmp_path: Path) -> None:
    src = tmp_path / "src" / "photo.jpg"
    src.parent.mkdir()
    src.write_bytes(b"same-content")
    project_dir = tmp_path / "project"

    first = importer.import_file(src, project_dir)
    second = importer.import_file(src, project_dir)
    assert first == second == "assets/photo.jpg"
    assert sorted(p.name for p in (project_dir / "assets").iterdir()) == ["photo.jpg"]


def test_import_same_name_different_content_adds_hash_suffix(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    file_a = dir_a / "IMG_1234.jpg"
    file_b = dir_b / "IMG_1234.jpg"
    file_a.write_bytes(b"content-A")
    file_b.write_bytes(b"content-B")

    rel_a = importer.import_file(file_a, project_dir)
    rel_b = importer.import_file(file_b, project_dir)

    assert rel_a == "assets/IMG_1234.jpg"
    assert rel_b != rel_a
    assert re.fullmatch(r"assets/IMG_1234_[0-9a-f]{6}\.jpg", rel_b)
    assert (project_dir / rel_a).read_bytes() == b"content-A"
    assert (project_dir / rel_b).read_bytes() == b"content-B"

    # Importing the same second file again reuses the suffixed copy.
    rel_b_again = importer.import_file(file_b, project_dir)
    assert rel_b_again == rel_b
    assert len(list((project_dir / "assets").iterdir())) == 2

    # A third distinct file with the same name gets a longer unique suffix.
    dir_c = tmp_path / "c"
    dir_c.mkdir()
    file_c = dir_c / "IMG_1234.jpg"
    file_c.write_bytes(b"content-C")
    rel_c = importer.import_file(file_c, project_dir)
    assert rel_c not in (rel_a, rel_b)
    assert rel_c.startswith("assets/IMG_1234_")
    assert (project_dir / rel_c).read_bytes() == b"content-C"
    assert len(list((project_dir / "assets").iterdir())) == 3


def test_import_rejects_unsupported_and_missing(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    bad = tmp_path / "notes.txt"
    bad.write_text("hi", encoding="utf-8")
    with pytest.raises(importer.UnsupportedMediaError):
        importer.import_file(bad, project_dir)

    with pytest.raises(FileNotFoundError):
        importer.import_file(tmp_path / "nope.jpg", project_dir)


def test_import_is_extension_case_insensitive(tmp_path: Path) -> None:
    src = tmp_path / "PHOTO.JPG"
    src.write_bytes(b"upper")
    project_dir = tmp_path / "project"
    rel = importer.import_file(src, project_dir)
    assert rel == "assets/PHOTO.JPG"
    assert (project_dir / rel).exists()


def test_sha256_file_and_image_dimensions(tmp_path: Path) -> None:
    payload = tmp_path / "abc.bin"
    payload.write_bytes(b"abc")
    assert importer.sha256_file(payload) == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )

    from PIL import Image

    img_path = tmp_path / "img.png"
    Image.new("RGB", (40, 20), (10, 20, 30)).save(img_path)
    assert importer.image_dimensions(img_path) == (40, 20)


def test_media_type_helpers() -> None:
    assert models.media_type_for_path("assets/a.mp4") == "video"
    assert models.media_type_for_path("assets/a.MOV") == "video"
    assert models.media_type_for_path("assets/a.jpeg") == "image"


# ---------------------------------------------------------------------------
# Asset cleanup
# ---------------------------------------------------------------------------


def test_referenced_assets_and_state_scanner() -> None:
    project = sample_project()
    expected = {"assets/photo.jpg", "assets/clip.mp4", "assets/wide.png"}
    assert project_io.referenced_assets(project) == expected
    assert project_io.referenced_assets_from_state(project.to_dict()) == expected
    assert project_io.referenced_assets_from_state(None) == set()


def test_cleanup_unused_assets_removes_orphans_and_protects_keep(tmp_path: Path) -> None:
    project = sample_project()
    assets = tmp_path / "assets"
    (assets / "sub").mkdir(parents=True)
    for rel in (
        "assets/photo.jpg",
        "assets/clip.mp4",
        "assets/wide.png",
        "assets/orphan.png",
        "assets/stray.tmp",
        "assets/protected.png",
        "assets/sub/extra.png",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"data")
    project.assets["assets/orphan.png"] = MediaAsset(
        path="assets/orphan.png", media_type="image", width=10, height=10
    )
    project.assets["assets/protected.png"] = MediaAsset(
        path="assets/protected.png", media_type="image", width=10, height=10
    )

    removed = project_io.cleanup_unused_assets(
        project, tmp_path, keep=("assets/protected.png",)
    )
    assert removed == [
        "assets/orphan.png",
        "assets/stray.tmp",
        "assets/sub/extra.png",
    ]
    for rel in ("assets/photo.jpg", "assets/clip.mp4", "assets/wide.png"):
        assert (tmp_path / rel).is_file()
    # Files kept for undo remain on disk with their metadata intact.
    assert (tmp_path / "assets/protected.png").is_file()
    assert "assets/protected.png" in project.assets
    # Removed asset metadata is pruned from the live project.
    assert "assets/orphan.png" not in project.assets
    assert not (tmp_path / "assets/orphan.png").exists()
    assert not (tmp_path / "assets/stray.tmp").exists()
    assert not (tmp_path / "assets/sub/extra.png").exists()

    # A second cleanup with no keep set removes the once-protected file.
    removed_again = project_io.cleanup_unused_assets(project, tmp_path)
    assert removed_again == ["assets/protected.png"]
    assert "assets/protected.png" not in project.assets
    assert not (tmp_path / "assets/protected.png").exists()
