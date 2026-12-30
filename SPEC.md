# Collage Tool (`collage-tool`) — Software Specification

**Target Platform:** Windows 11 (x64, local desktop application)  
**Repository / Package Name:** `collage-tool`  
**Display Name:** Collage Tool  
**Primary Tech Stack:** Python 3.11+ · PySide6 (Qt 6) · Pillow & `pillow-heif` · FFmpeg (bundled or PATH) · NumPy  

---

## 1. Overview & Purpose

**Collage Tool** is a standalone, local Windows 11 desktop application for building seamless, multi-page panoramic Instagram carousel collages composed of photos, 5-second video clips, and styled text overlays.

The application replaces Microsoft PowerPoint for high-density panoramic collages (500+ media cells across 20+ pages) by providing:
- A lag-free, hardware-friendly panoramic canvas (`QGraphicsView`) using cached proxy thumbnails and static video poster frames.
- Exact, deterministic grid math for 4:5 carousel panels populated with 3:2 landscape cells.
- Cell merging/unmerging, PowerPoint-style in-cell crop/zoom, and bottom-to-top / left-to-right batch media dropping.
- OBS Studio–style GDI+ text boxes with PowerPoint character spacing and edge snapping.
- Automated, seam-accurate 4K (`3840 × 4800`) 5-second `.mp4` video export per carousel panel (`1.mp4` through `N.mp4`).

---

## 2. Tech Stack & Project Structure

### 2.1 Dependencies
Pin exact compatible versions in `pyproject.toml` (and support one-command setup via `uv` or `venv`):
- **Python:** `>=3.11, <3.13`
- **GUI & 2D Scene Graph:** `PySide6 >= 6.7` (Qt Widgets, `QGraphicsView`, `QGraphicsScene`, `QPainter`, `QFontDatabase`, `QMediaPlayer` / `QVideoWidget` for inspector preview)
- **Image Decoding & EXIF/HEIC:** `Pillow >= 10.4`, `pillow-heif >= 0.18` (with `pillow_heif.register_heif_opener()` called at startup; also handles Windows HEIC/HEIF files reliably)
- **Numerical / Frame Buffers:** `numpy >= 1.26`
- **Video Decoding & Encoding:** `FFmpeg` + `FFprobe` (invoked via `subprocess` with `CREATE_NO_WINDOW` on Windows; check bundled `bin/ffmpeg.exe` first, then fall back to system `PATH`). Optionally `av` (PyAV) may be used for fast frame-accurate thumbnail/poster extraction, or FFmpeg CLI directly for zero-C-build simplicity.

### 2.2 Recommended Repository Layout
```text
collage-tool/
├── pyproject.toml
├── README.md
├── SPEC.md
├── scripts/
│   └── setup_win.ps1          # One-command venv/uv setup & FFmpeg verification
├── src/
│   └── collage_tool/
│       ├── __init__.py
│       ├── main.py            # Entry point, Qt app setup, dark theme
│       ├── core/
│       │   ├── grid_math.py   # Pure deterministic grid & panorama coordinate math
│       │   ├── models.py      # Dataclasses: Project, Cell, MergedRegion, TextBox, MediaAsset
│       │   ├── project_io.py  # JSON schema v1 load/save, atomic autosave, asset copy-in
│       │   ├── commands.py    # QUndoCommand subclasses for full undo/redo
│       │   └── traversal.py   # Merge fill priority & multi-drop traversal algorithms
│       ├── media/
│       │   ├── importer.py    # Copy-in with hash deduplication, EXIF/HEIC/sRGB handling
│       │   ├── cache.py       # Hidden .cache/ proxy thumbnails & video poster extraction
│       │   └── ffmpeg.py      # FFprobe metadata, VFR->CFR, HDR->SDR, rotation, frame piping
│       ├── rendering/
│       │   ├── painter.py     # Shared QPainter renderer for cells, crops, & text (editor + export)
│       │   └── exporter.py    # Per-panel 3840x4800 5s 30fps MP4 export worker + QThread
│       └── ui/
│           ├── startup_dialog.py  # Project creation & dynamic Page 1 preview
│           ├── main_window.py     # Main window, menus, toolbar, shortcuts, status bar
│           ├── canvas_view.py     # QGraphicsView pan/zoom, guides, drag-drop, crop mode, snapping
│           ├── inspector.py       # Right-hand inspector panel (Canvas, Cell/Video, Text tabs)
│           └── export_dialog.py   # Export progress bar, panel status, cancel button
└── tests/
    ├── test_grid_math.py      # Exact formula & edge-case tests
    ├── test_traversal.py      # Merge priority & multi-drop wrap tests
    ├── test_project_io.py     # Round-trip JSON, atomic save, duplicate filename handling
    └── test_export_seam.py    # Golden-image & page-boundary pixel-seam continuity tests
```

---

## 3. Coordinate System & Grid Math

All layout calculations are performed in **canonical panorama pixel coordinates** derived from the 4K export resolution so that editor layout and export rendering share a single source of truth with zero rounding drift.

### 3.1 Canonical Canvas Dimensions
- **Panel Aspect Ratio:** `4:5` (vertical Instagram carousel panel)
- **Panel Resolution (4K Width):**
  - `panel_width = 3840` px
  - `panel_height = 4800` px
- **Full Panorama Dimensions:**
  - `P` = number of pages (integer `>= 1`, default `20`)
  - `H = panel_height = 4800` px
  - `W = P * panel_width = P * 3840` px (e.g., for `P = 20`, `W = 76800` px, `H = 4800` px)
  - Note: Because `panel_width / panel_height = 0.8`, `W = P * 0.8 * H`.

### 3.2 Grid Formula (3:2 Landscape Cells, Bottom-Center Aligned)
User inputs at project creation:
- `P` (`pages`): integer `>= 1`, default `20`
- `R` (`rows`): integer `>= 1`, default `7`
- `s` (`header_reserve`): float in `[0.0, 0.5]`, default `0.10` (10% of canvas height reserved at the top)

Derived constants (floating-point precision stored/computed in `grid_math.py`):
- **Cell Height:**
  $$h = \frac{H \cdot (1 - s)}{1.05 \cdot R}$$
- **Cell Width (3:2 landscape):**
  $$w = 1.5 \cdot h$$
- **Uniform Gap (5% of cell height, used for horizontal gap, vertical gap, and bottom margin):**
  $$g = 0.05 \cdot h$$
- **Maximum Column Count:**
  $$C = \left\lfloor \frac{W + g}{w + g} \right\rfloor$$
- **Total Grid Width & Horizontal Margins (Centered):**
  $$\text{grid\_width} = C \cdot w + (C - 1) \cdot g$$
  $$\text{margin\_left} = \text{margin\_right} = \frac{W - \text{grid\_width}}{2}$$
- **Total Grid Height & Vertical Alignment (Bottom-Aligned):**
  $$\text{margin\_bottom} = g$$
  $$\text{grid\_height} = R \cdot h + (R - 1) \cdot g$$
  $$\text{grid\_top} = H - \text{margin\_bottom} - \text{grid\_height} = H \cdot s$$

*(Verification example: For `P = 20`, `R = 7`, `s = 0.10`, `H = 4800`, `W = 76800`: `h ≈ 587.7551 px`, `w ≈ 881.6327 px`, `g ≈ 29.3878 px`, `C = 84` columns, `588` base cells, `grid_top = 480.0 px`.)*

### 3.3 Cell Indexing & Bounding Boxes
- Rows are indexed `r ∈ [0, R - 1]` from **top (`0`) to bottom (`R - 1`)**.
- Columns are indexed `c ∈ [0, C - 1]` from **left (`0`) to right (`C - 1`)**.
- Base cell `(r, c)` rectangle:
  - `x = margin_left + c * (w + g)`
  - `y = grid_top + r * (h + g)`
  - `width = w`
  - `height = h`
- Merged rectangular region spanning rows `[r0, r1]` and columns `[c0, c1]` (`r1 >= r0`, `c1 >= c0`):
  - `x = margin_left + c0 * (w + g)`
  - `y = grid_top + r0 * (h + g)`
  - `width = (c1 - c0 + 1) * w + (c1 - c0) * g`
  - `height = (r1 - r0 + 1) * h + (r1 - r0) * g`

Note that merged cells absorb the internal gaps between constituent cells, matching PowerPoint's behavior, and do **not** need to maintain a 3:2 aspect ratio (e.g., `1×2`, `2×2`, `1×3`, `2×3`, `3×1`, etc. are all valid).

---

## 4. Project Creation & Initialization Screen

When launching Collage Tool (or selecting **File → New Project**), display a startup dialog with:
- **Open Existing Project:** Browse for an existing `project.collage.json` file (plus a recent projects list).
- **New Project Form:**
  - **Project Name** (string, required)
  - **Project / Asset Directory** (folder picker, required): Serves as the sole root directory for the project file (`project.collage.json`), copied media assets (`assets/`), and proxy cache (`.cache/`).
  - **Number of Pages (`P`)**: Integer spinbox (`1` to `50`, default `20`).
  - **Number of Rows (`R`)**: Integer spinbox (`1` to `30`, default `7`).
  - **Header Reserve (`s`)**: Percentage spinbox (`0%` to `50%`, step `1%`, default `10%`).
  - **Canvas Background Color**: Hex color input + color picker (default `#FFFFFF` or `#000000`).
- **Dynamic Page 1 Preview:**
  - Live-rendered preview widget showing **Page 1** (`x ∈ [0, 3840]`, `y ∈ [0, 4800]`) scaled to fit the dialog.
  - Clearly draws the canvas boundary, the Page 1 right-edge boundary line, the reserved top header space, and the exact placement of the first columns of cells relative to the left, bottom, and right edges of Page 1.
  - Displays a live readout of computed metrics: **Columns (`C`)**, **Total Base Cells (`R × C`)**, **Cell Size (px)**, **Gap (px)**, and **Left/Right Margin (px)**.

---

## 5. Project Structure, Persistence & Undo/Redo

### 5.1 Directory Layout on Disk
```text
<Project Directory>/
├── project.collage.json       # Human-readable project file (schema_version: 1)
├── assets/                    # All imported/copied media files (relative paths only)
└── .cache/                    # Hidden folder: proxy thumbnails & video poster frames
    ├── thumbs/
    └── posters/
```

### 5.2 Copy-In Media Asset Workflow
- Dragging or importing files from anywhere on disk copies them into `<Project Directory>/assets/` (NLE-style self-contained project).
- **Duplicate Handling:** If a file with the same filename already exists in `assets/`:
  - Compare SHA-256 content hashes. If identical, reuse the existing `assets/<filename>` reference without duplicating disk space.
  - If different content, rename the incoming file with a short hash suffix (e.g., `IMG_1234_a1b2c3.heic`) rather than overwriting.
- **Supported Formats:** `.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`, `.webp`, `.bmp`, `.mp4`, `.mov`, `.m4v` (case-insensitive).
- **Missing File Handling:** On project load, verify all referenced relative paths in `assets/`. If any are missing, show a non-blocking warning dialog listing missing files and render a distinct "Missing Media" placeholder in those cells.

### 5.3 Crash-Safe Saving & Undo/Redo
- **Atomic Save:** Write JSON to `project.collage.json.tmp`, flush/fsync, then atomically replace `project.collage.json` via `os.replace()`.
- **Auto-Save:** Debounced auto-save every 30 seconds after edits (configurable/status-indicated).
- **Undo/Redo Stack (`QUndoStack`):** Full `Ctrl+Z` / `Ctrl+Y` (`Ctrl+Shift+Z`) support for:
  - Media drop, replace, clear, and cell-to-cell swap.
  - Cell crop pan/zoom/reset.
  - Video start-frame changes.
  - Cell merge and unmerge.
  - Text box creation, deletion, movement, resize, and property edits.
  - Canvas background color changes.

---

## 6. Canvas Editor & Interaction Design

### 6.1 Workspace Layout
- **Main Area (Left/Center):** `QGraphicsView` panoramic canvas with smooth mouse-wheel zoom (centered on cursor), middle-click or `Space + Drag` panning, horizontal scrollbar, and a quick "Jump to Page 1..N" bar or minimap.
- **Right Inspector Panel:** Context-sensitive docked panel with sections for:
  1. **Canvas Settings:** Background hex color picker, toggle for **Page Boundary Guides**, toggle for **Empty Cell Outlines**, toggle for **Text Box Snapping**.
  2. **Cell / Media Inspector** (shown when a cell is selected): Media filename & dimensions, Crop Mode toggle, Zoom slider, X/Y offset reset ("Reset to Center/Fill"), Clear Media, Replace Media, Merge / Unmerge buttons.
  3. **Video Trim & Preview** (shown when a video cell is selected): Embedded 5-second preview player (`QMediaPlayer` + `QVideoWidget` or frame scrubber), Start Frame / Start Timecode input + scrubber slider, Play/Pause 5s loop button, and indicator if the remaining clip is `< 5.0s` (noting last-frame freeze).
  4. **Text Box Inspector** (shown when a text box is selected): Full OBS Text (GDI+) + PowerPoint Character Spacing controls (see Section 8).

### 6.2 Visual Guides (Editor-Only)
- **Page Boundary Lines:** Faint vertical dashed lines at `x = k * 3840` for `k = 1 .. P - 1`. Never rendered on export.
- **Empty Cell Outlines:** Faint 1px outlines for unpopulated cells so the user can see drop targets. On export, empty cells are completely invisible (canvas background shows through).

### 6.3 Rendering Layers (Z-Order)
1. **Layer 0 (Bottom):** Solid canvas background (`background_hex`).
2. **Layer 1:** Media cells (populated base cells and merged cells; images and video poster frames).
3. **Layer 2 (Top):** Text boxes (always render above all media cells).
4. **Editor-Only Overlay:** Empty cell outlines, selection highlights, crop handles, snap guides, and page boundary lines.

---

## 7. Cell Operations, Merging & Media Handling

### 7.1 Cell Media Fitting & PowerPoint-Style Crop Mode
- **Default Fill:** When media is dropped into a cell, it scales uniformly to **cover** (`aspect-fill`) the cell completely and is centered (`offset_x = 0.0`, `offset_y = 0.0`, `zoom = 1.0`).
- **Crop Model:** Store normalized crop parameters per cell so they remain resolution-independent between editor and 4K export:
  - `zoom >= 1.0` (`1.0` = minimum cover scale; `> 1.0` = zoomed in)
  - `offset_x, offset_y` in normalized cell-overflow units (clamped so the image never pulls away from the cell edges and exposes background gaps).
- **Interactive Crop UX:** Double-clicking a populated cell (or clicking **Edit Crop** in the inspector) enters Crop Mode:
  - The full uncropped media bounds are shown dimly outside the cell frame (mimicking PowerPoint's crop overlay).
  - Dragging pans the media inside the cell; mouse wheel or the inspector zoom slider zooms in/out.
  - Clicking **Reset Crop** restores `zoom = 1.0, offset_x = 0, offset_y = 0`.
  - Pressing `Enter`, `Esc`, or clicking outside exits Crop Mode and pushes a single `QUndoCommand`.

### 7.2 Merging & Unmerging Cells
- **Selection:** Users can Shift-click or rubber-band drag across cells to select a rectangular block `[r0..r1, c0..c1]`.
- **Merge Action:** Enabled whenever the selection forms a valid contiguous rectangle of `>= 2` base cells (including already-merged cells whose combined bounding box is a complete rectangle).
- **Merge Fill Priority Algorithm:** When merging cells that contain media, exactly one media item is retained to fill the merged cell, chosen by the first populated cell in this deterministic order:
  1. Top-left cell `(r0, c0)` first.
  2. Down-diagonal order: cells `(r0 + d, c0 + d)` for `d = 1, 2, ...` while within bounds.
  3. Remaining cells in row-major order (`r` from `r0` to `r1`, `c` from `c0` to `c1`).
  - The retained media resets its crop to centered cover (`zoom = 1.0, offset_x = 0, offset_y = 0`) for the new aspect ratio.
- **Unmerge Action:** Splits a merged cell back into its constituent `3:2` base cells. If the merged cell had media, that media is placed in the top-left base cell `(r0, c0)` with crop reset to centered cover; all other newly restored base cells become empty.

### 7.3 Cell Actions & Multi-File Drop Traversal
- **Drag-to-Swap:** Dragging a populated cell onto another cell (populated or empty) swaps their media and resets crops if their aspect ratios differ.
- **Replace / Clear:** Right-click context menu or inspector buttons to replace media (file dialog) or clear a cell (`Delete` key).
- **Multi-File Drop Algorithm (Bottom-to-Top, Left-to-Right):**
  When the user drops `K` files onto a target cell `(r_start, c_start)`:
  1. Traverse column `c` from `c_start` to `C - 1`.
  2. Within each column `c`, traverse row `r` from `r_start` (for `c == c_start`) or `R - 1` (for `c > c_start`) **upward** to `0`.
  3. Each cell `(r, c)` maps to its owning region (either a base cell or a merged region).
  4. A merged region is visited **only** when the traversal hits its **bottom-left** constituent cell `(r1, c0)` (or if the user dropped directly on the merged region as the starting target). All other constituent cells of that merged region are skipped.
  5. Skip any region that is already occupied (unless the user explicitly dropped a single file onto an occupied cell, which replaces it).
  6. Place files sequentially until all `K` files are placed or the grid ends. If files remain unplaced, show a status/toast notification reporting how many files could not fit.

### 7.4 Video Cell Behavior
- On import, FFprobe extracts duration, native frame rate, dimensions, rotation metadata, and color transfer/HDR tags.
- A poster frame at `start_frame` (default `0`) is extracted to `.cache/posters/` and displayed as a static image on the main canvas (with a subtle video badge icon in the editor only).
- In the right inspector panel, the user can scrub or type a `start_frame` (or `start_time_sec`) and preview the exact 5.0-second playback window.
- If `remaining_duration < 5.0s`, the final decoded frame is frozen/duplicated to pad out the remainder of the 5.0 seconds.

---

## 8. Text Boxes & Snapping

### 8.1 Text Box Properties
Modelled after **OBS Studio "Text (GDI+)"** plus **PowerPoint Character Spacing**:
- **Content:** Multiline plain text editor.
- **Font:** System font selector populated via `QFontDatabase.families()`, plus **Font Size** (in canonical canvas points/pixels), **Bold**, **Italic**, **Underline**, **Strikeout**.
- **Color & Gradient:** Primary text color (hex) + opacity (`0–100%`); optional 2-color linear gradient toggle (second color, gradient opacity, gradient direction angle).
- **Outline:** Toggle, outline size (px), outline color (hex), outline opacity (`0–100%`).
- **Background:** Background color (hex) + background opacity (`0–100%`, default `0%` transparent).
- **Alignment & Extents:** Horizontal alignment (`Left`, `Center`, `Right`), Vertical alignment (`Top`, `Center`, `Bottom`), optional **Custom Text Extents** (width/height box) + **Word Wrap** toggle.
- **Character Spacing (PowerPoint-style):** Mode (`Normal`, `Expanded`, `Condensed`) + value in points (mapped to `QFont.setLetterSpacing(QFont.AbsoluteSpacing, delta_px)` scaled consistently with canvas/export coordinates).

### 8.2 Shared Rendering Guarantee
A single `render_textbox(painter: QPainter, textbox: TextBox)` function in `rendering/painter.py` is used by both the `QGraphicsItem` on the canvas and the 4K export renderer, ensuring 1:1 typography, kerning, outline, and wrapping parity.

### 8.3 Snapping Behavior
- Controlled by a toolbar/inspector toggle (**Snap Text Boxes**, default ON).
- Holding `Alt` while dragging temporarily bypasses snapping.
- **Snap Targets:** Left edge (`x`) and bottom edge (`y + height`) of the dragged text box snap to the **left edges** and **bottom edges** of:
  - All grid cells (base and merged).
  - All other text boxes.
- **Threshold:** `6` screen pixels (converted to canvas coordinates using the current view zoom factor).
- When snapped, draw a temporary thin cyan alignment guide line in the editor overlay.

---

## 9. 4K Video Export Pipeline

### 9.1 Output Specifications
- **Output Files:** `<output_dir>/1.mp4`, `2.mp4`, ..., `<P>.mp4` (one file per 4:5 panel).
- **Resolution:** Configurable 4:5 export quality preset; the export dialog defaults to HD (`1080p · 1080 × 1350`) and also offers 4K (`3840 × 4800`), 720p (`720 × 900`), and 480p (`480 × 600`). Rendering stays at canonical 4K resolution and is scaled by FFmpeg.
- **Duration:** Exactly `5.0` seconds (`150` frames at `30 fps`).
- **Video Encoding:** H.264 (`libx264`), pixel format `yuv420p`, `CRF 18` (or configurable quality preset), `-movflags +faststart`, **no audio** (`-an`).
- **Static Panels:** Panels containing no video cells still export as uniform 5-second `150`-frame `.mp4` files (optimized by rendering the static panel once and encoding 150 identical frames / FFmpeg `-loop 1 -t 5`).

### 9.2 Seam-Accurate Panel Rendering
- Never allocate a full-width `W × 4800` framebuffer in RAM (which would exceed 1 GB per frame for 20 pages).
- Instead, render **one panel at a time** (`panel_index = 0 .. P - 1`) into a `3840 × 4800` RGBA `QImage` using `painter.translate(-panel_index * 3840, 0)`.
- Query only the cells and text boxes whose bounding boxes intersect `[panel_index * 3840, (panel_index + 1) * 3840]`.
- Because every element uses identical floating-point panorama coordinates and clipping is strictly at the panel viewport, any cell or text box straddling a page boundary will match pixel-for-pixel across the seam.

### 9.3 Media Normalization During Export
- **Images (JPG/PNG/HEIC):** Load full-resolution source via Pillow + `pillow-heif`, apply EXIF orientation (`ImageOps.exif_transpose`), convert to sRGB `RGBA`, and cache per panel.
- **Videos (MP4/MOV):** Decode each video intersecting the current panel **once** via an FFmpeg pipe:
  - Apply auto-rotation metadata.
  - Convert variable frame rate (VFR) phone clips to constant `30 fps` (`fps=30`).
  - Detect HDR (HLG / PQ / 10-bit) via FFprobe and apply SDR tone-mapping (`zscale` + `tonemap=hable` + `format=rgb24`) so iPhone HDR clips do not appear washed out.
  - Seek to `start_frame` (or `start_time`), read up to `150` frames, and if EOF is reached early, hold the last decoded frame for all remaining frames up to `150`.
- **FFmpeg Encoding Pipe:** Composite each frame (`0 .. 149`) onto the `3840 × 4800` buffer (background → static cells baked into a base layer → dynamic video cells → text overlay layer) and pipe raw `rgb24` frames into FFmpeg stdin.

### 9.4 Export UX & Safety
- Opening Export first shows the page-selection, quality, and destination options. The destination defaults to the project folder and can be clicked to choose another folder.
- Run export in a background `QThread` with a modal progress dialog showing:
  - Overall progress (`Panel X of P`) and per-panel frame progress (`Frame F / 150`).
  - **Cancel** button that cleanly terminates active FFmpeg subprocesses.
- **Atomic Output:** Write each panel to `1.mp4.tmp` and rename to `1.mp4` only upon successful FFmpeg exit (`returncode == 0`), leaving any previous exports intact if cancelled or failed.

---

## 10. Verification & Testing Requirements

The repository must include an automated `pytest` suite covering:
1. **`test_grid_math.py`:** Verify `h`, `w`, `g`, `C`, `margin_left == margin_right`, `margin_bottom == g`, and `grid_top == H * s` across multiple `(P, R, s)` combinations (including `P=20, R=7, s=0.10` → `C=84`).
2. **`test_traversal.py`:** Verify merge fill priority (top-left → down-diagonal → row-major), unmerge restoration, and multi-file drop bottom-to-top / left-to-right wrapping around merged cells and occupied cells.
3. **`test_project_io.py`:** Verify JSON schema round-trip, atomic save, and SHA-256 duplicate filename handling on copy-in.
4. **`test_export_seam.py`:** Render a 2-panel test project with a merged cell and a text box straddling `x = 3840`; verify that the rightmost column of `1.mp4` and the leftmost column of `2.mp4` are continuous with a single un-sliced reference render.

---

## 11. Build & Run Instructions (Windows 11)

Provide `scripts/setup_win.ps1` and document in `README.md`:
1. Ensure Python 3.11+ and FFmpeg (`ffmpeg` & `ffprobe`) are installed (or auto-download a static Windows FFmpeg build into `bin/`).
2. Create virtual environment and install dependencies (`uv sync` or `pip install -e .[dev]`).
3. Run the application: `collage-tool` (console/GUI entry point in `pyproject.toml`) or `python -m collage_tool`.
4. Run tests: `pytest`.
