# Collage Tool

Local Windows 11 desktop application for building seamless, multi-page panoramic Instagram carousel collages from photos, 5-second video clips, and styled text overlays. Each carousel page exports as a 4K (`3840 × 4800`), 5-second, 30 fps MP4 video (`1.mp4` through `N.mp4`, numbered by page).

The editor and the exporter share a single QPainter renderer, so media crops, merged cells, and text typography appear on the canvas and in exported frames identically.

## Requirements

- Windows 11 x64 (development and tests also run on Linux)
- Python 3.11 or 3.12 (`>=3.11,<3.13`)
- FFmpeg and FFprobe, either bundled in `bin/ffmpeg.exe` and `bin/ffprobe.exe` (preferred) or available on `PATH`
- `uv` (optional; used for faster dependency installs)

## Quick Start (Windows)

From the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_win.ps1
```

The script:

1. Finds Python 3.11 or 3.12 via the `py` launcher or `python`.
2. Installs dependencies with `uv sync --extra dev` when `uv` is available; otherwise it creates `.venv` and runs `.venv\Scripts\python.exe -m pip install -e ".[dev]"`.
3. Checks for FFmpeg and FFprobe in `bin/` first and then on `PATH`. If both are already available, it skips the download; otherwise it downloads a static Windows FFmpeg build into `bin/` and verifies both tools. `bin/` is git-ignored.
4. Prints the app and test commands.

## Manual Setup

With `uv`:

```powershell
uv sync --extra dev
```

Or with a standard virtual environment:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

FFmpeg lookup order is `<repo>/bin/ffmpeg.exe` and `<repo>/bin/ffprobe.exe` first, then system `PATH`. Place both executables in `bin/` to keep the project self-contained.

## Running the App

```powershell
.\.venv\Scripts\collage-tool.exe
# or
.\.venv\Scripts\python.exe -m collage_tool
```

With the virtual environment activated, `collage-tool` or `python -m collage_tool` works as well.

## Using Collage Tool

- **Start dialog:** Choose a project name, project folder, pages (1–50), rows (1–30), header reserve (0–50%), and background color (defaults to `#0D0F14`). The preview shows page 1 with live grid metrics (columns, cells, cell size, gap, margins). Recent projects and existing `project.collage.json` files can be opened from the same dialog.
- **Dropping media:** Drop images (`.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`, `.webp`, `.bmp`) or videos (`.mp4`, `.mov`, `.m4v`) onto a cell. Files are copied into `<project>/assets/` with SHA-256 deduplication. Multiple files fill the grid column by column, bottom-to-top and left-to-right, skipping occupied cells and merged regions; overflow is reported in the status bar.
- **Cells:** Click, Shift-click, or rubber-band drag to select cells. Drag a populated cell onto another to swap them; dragging onto an empty cell moves the media and leaves the source cell empty and outlined again. Selecting any cell of a merged region highlights the entire merged cell. Double-click a populated cell or click Edit Crop to pan with drag and zoom with the wheel or inspector slider (`Enter`, `Esc`, or clicking outside commits one undo step). Replace or clear media from the inspector or context menu, and merge or unmerge rectangular selections with `Ctrl+M` / `Ctrl+Shift+M`.
- **Video cells:** The inspector provides an embedded 5-second loop preview cropped to the selected cell's current crop window and scaled to fill the inspector width while preserving the cell's aspect ratio, plus start-frame controls (spin box, timecode field, slider). When a clip has less than 5 seconds remaining from the start frame, the last decoded frame is held to fill the 5 seconds.
- **Text boxes:** Add one with `Ctrl+T` or the context menu. Drag to move and drag the corner handle to resize. Edges snap to grid cells and other text boxes while Snap Text Boxes is on (hold `Alt` to bypass snapping; threshold is 6 screen pixels). Shift-click or Ctrl-click text boxes to add or remove them from a multi-selection: dragging any selected box moves the whole group together, inspector edits apply to every selected box in one undo step, and Delete or `Ctrl+C` / `Ctrl+V` acts on the full selection (paste keeps relative positions and offsets the group). The Text inspector edits content, font, size, bold/italic/underline/strikeout, color and opacity, gradient, outline, background, alignment, custom extents, word wrap, and expanded/condensed character spacing. Single-box copy/paste duplicates content and formatting with a new ID, offset slightly on the page. The Format Painter (Edit menu, toolbar, or context menu) copies the selected text box's formatting and applies it to the next text box you click while keeping that box's text and position; `Esc` cancels it.
- **Canvas settings:** Background color (painted on the canvas with a thin border over a lighter pasteboard), page boundary guides, empty cell outlines, and text box snapping live in the Canvas inspector tab and the View menu/toolbar; the tab also shows total photos and videos used in the project. Page boundary guides extend slightly past the canvas edges, and each page has a page-number label above its top-left corner with the current page highlighted.
- **Undo/redo and saving:** Full undo/redo with `Ctrl+Z` and `Ctrl+Y` (or `Ctrl+Shift+Z`). `Ctrl+S` saves atomically, and edits auto-save 30 seconds after the last change. An asterisk in the window title marks unsaved changes. On save, unused files in `assets/` are removed and their metadata is pruned; files still reachable through active undo/redo history are kept until that history is discarded (including when the window closes), so undo never restores a missing file.
- **Navigation:** The mouse wheel zooms around the cursor, middle-drag or `Space`+drag pans, and the view can pan/zoom freely beyond the left/right/top/bottom canvas edges instead of snapping to the page bounds. `Ctrl+1` fits the current page, `Ctrl+0` fits the whole panorama, and the page bar jumps between pages; the page selector and status indicator stay in sync even on the last page. The bottom status strip shows the selected cell’s row and column, filled/empty cell counts, current page, and zoom level.

## Project Folder Layout

```text
<project>/
├── project.collage.json   # Human-readable schema v1 project file (atomic save)
├── assets/                # Copied media, referenced by relative path
└── .cache/                # Proxy thumbnails and video poster frames
```

All media references are relative to the project folder, so the folder stays portable. Missing assets are listed in a non-modal warning on load, and affected cells render a Missing Media placeholder until the media is replaced.

## Video Export

Open File → Export Videos (`Ctrl+E`) to open the export dialog first. The destination folder appears at the top (defaulting to the project folder, clickable to change, and remembered per project once chosen), followed by every page with checkboxes (all pages selected by default, with Select All / Select None) and a quality dropdown defaulting to `HD / 1080p (1080 x 1350)` with 4K, 720p, and 480p choices. Each selected page is rendered on a background thread and written using its actual page number (`Page 3` → `3.mp4`, even when exporting only that page):

- 4:5 output at the chosen quality, 30 fps, exactly 150 frames (5.0 seconds); pages without video still export a 5-second clip.
- H.264 (`libx264`), `yuv420p`, CRF 18, `-movflags +faststart`, no audio.
- Editor-only overlays (guides, selection highlights, empty cell outlines, page labels) are never rendered; empty cells show the canvas background.
- Each page is written to `N.mp4.tmp` and renamed to `N.mp4` only after FFmpeg exits successfully, so cancelling leaves earlier exports intact. The progress dialog shows the current page and frame, a percentage with a remaining-time estimate (`xx% (x min xx sec)`), and can cancel active FFmpeg work.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

With the virtual environment activated, run `pytest`. The suite covers grid math, models and traversal, project I/O, media import and caching, FFmpeg helpers, undo/redo commands, shared painter/exporter seam accuracy (`tests/test_export_seam.py`), and offscreen Qt UI smoke tests (`tests/test_ui_smoke.py`). On headless Linux, run pytest with `QT_QPA_PLATFORM=offscreen`.
