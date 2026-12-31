"""Main application window (SPEC.md sections 6-9)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QSettings, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QPainter, QPalette, QUndoStack
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDockWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStatusBar,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from ..core import commands as cmd
from ..core import models, project_io, traversal
from ..core.grid_math import cell_at, compute_grid
from ..core.models import MergedRegion, Project, TextBox
from ..media import importer
from ..media.cache import MediaCache
from .canvas_view import CanvasView
from .export_dialog import ExportDialog, load_export_dir, save_export_dir
from .inspector import InspectorPanel
from .startup_dialog import (
    SETTINGS_APP,
    SETTINGS_ORG,
    StartupDialog,
    add_recent_project,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

AUTOSAVE_INTERVAL_MS = 30_000
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_CANVAS_BACKGROUND = "#0D0F14"
MEDIA_FILE_FILTER = (
    "Supported Media (*.jpg *.jpeg *.png *.heic *.heif *.webp *.bmp "
    "*.mp4 *.mov *.m4v);;Images (*.jpg *.jpeg *.png *.heic *.heif *.webp *.bmp);;"
    "Videos (*.mp4 *.mov *.m4v);;All Files (*)"
)
PROJECT_FILE_FILTER = (
    "Collage Project (*.collage.json);;JSON Files (*.json);;All Files (*)"
)
MIN_INSPECTOR_WIDTH = 330
DEFAULT_TEXT_CONTENT = "Your Text"
TEXT_POSITION_X_FRACTION = 0.5
TEXT_POSITION_Y_FRACTION = 0.18
ZOOM_OUT_KEYS = ("Ctrl+-", "Ctrl+_")
ZOOM_IN_KEYS = ("Ctrl+=", "Ctrl++")
TEXTBOX_CLIPBOARD_PREFIX = "CollageToolTextBox:"
TEXTBOX_PASTE_OFFSET = 24.0
TEXT_FORMAT_EXCLUDED_FIELDS = frozenset({"id", "text", "x", "y"})


class ToolbarSeparator(QWidget):
    """Visible vertical bar between logical toolbar action groups."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("toolbar_separator")
        self.setFixedWidth(13)
        self.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding
        )

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        try:
            color = self.palette().color(QPalette.ColorRole.WindowText)
            x = (self.width() - 2) // 2
            top = 4
            height = max(0, self.height() - 2 * top)
            painter.setOpacity(0.35)
            painter.fillRect(x, top, 2, height, color)
        finally:
            painter.end()


class MainWindow(QMainWindow):
    def __init__(self, project: Project, project_dir: str | Path, parent=None) -> None:
        super().__init__(parent)
        self.settings = QSettings(SETTINGS_ORG, SETTINGS_APP)

        self.project: Project = project
        self.project_dir: Path = Path(project_dir)
        self.cache: MediaCache = MediaCache(self.project_dir)
        self._dirty = False
        self._shown_once = False
        self._missing_box: QMessageBox | None = None
        self._syncing_page = False

        # Crop edit transaction state.
        self._crop_tx_before = None
        self._crop_tx_bounds: tuple[int, int, int, int] | None = None
        self._in_after_command = False
        self._format_painter_fields: dict | None = None
        self._format_painter_source_id: str | None = None

        self.undo_stack = QUndoStack(self)

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(AUTOSAVE_INTERVAL_MS)
        self._autosave_timer.timeout.connect(self._autosave)

        self._build_central_widget()
        self._build_inspector()
        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_status_bar()
        self._clipboard = QApplication.clipboard()
        if self._clipboard is not None:
            self._clipboard.dataChanged.connect(self._update_actions)

        self.resize(1400, 900)
        self.set_project(project, project_dir)

    # ------------------------------------------------------------------ build

    def _build_central_widget(self) -> None:
        container = QWidget(self)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        page_bar = QWidget(container)
        page_layout = QHBoxLayout(page_bar)
        page_layout.setContentsMargins(6, 4, 6, 4)
        page_layout.setSpacing(6)
        page_layout.addWidget(QLabel("Jump to page:", page_bar))
        self.prev_page_btn = QPushButton("◀ Prev", page_bar)
        self.prev_page_btn.setAutoDefault(False)
        self.prev_page_btn.clicked.connect(self._goto_previous_page)
        page_layout.addWidget(self.prev_page_btn)
        self.page_combo = QComboBox(page_bar)
        self.page_combo.setMinimumWidth(110)
        self.page_combo.activated.connect(self._on_page_combo_activated)
        page_layout.addWidget(self.page_combo)
        self.next_page_btn = QPushButton("Next ▶", page_bar)
        self.next_page_btn.setAutoDefault(False)
        self.next_page_btn.clicked.connect(self._goto_next_page)
        page_layout.addWidget(self.next_page_btn)
        page_layout.addStretch(1)
        layout.addWidget(page_bar)

        self.canvas = CanvasView(container)
        layout.addWidget(self.canvas, 1)
        self.setCentralWidget(container)

        self.canvas.on_status = self._set_status
        self.canvas.on_selection_changed = self._on_selection_changed
        self.canvas.on_command_applied = self._after_command
        self.canvas.on_live_changed = self._on_live_changed
        self.canvas.on_drop_files = self.handle_files_dropped
        self.canvas.on_begin_crop = self._on_begin_crop
        self.canvas.on_crop_preview = self._on_crop_preview
        self.canvas.on_commit_crop = self.commit_crop_edit
        self.canvas.on_view_changed = self._on_canvas_view_changed
        self.canvas.on_text_format_target = self.apply_format_painter_to
        self.canvas.on_format_painter_cancel = self.cancel_format_painter

        self.canvas.viewport().setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.canvas.viewport().customContextMenuRequested.connect(
            self._show_canvas_context_menu
        )

    def _build_inspector(self) -> None:
        self.inspector = InspectorPanel(self, self)
        self.inspector_dock = QDockWidget("Inspector", self)
        self.inspector_dock.setObjectName("inspector_dock")
        self.inspector_dock.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea
            | Qt.DockWidgetArea.RightDockWidgetArea
        )
        self.inspector_dock.setWidget(self.inspector)
        self.inspector.setMinimumWidth(MIN_INSPECTOR_WIDTH)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.inspector_dock)

    def _build_actions(self) -> None:
        self.new_action = QAction("&New Project…", self)
        self.new_action.setShortcut(QKeySequence.StandardKey.New)
        self.new_action.triggered.connect(self.open_startup_dialog)

        self.open_action = QAction("&Open Project…", self)
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(self.open_project)

        self.save_action = QAction("&Save", self)
        self.save_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_action.triggered.connect(lambda: self.save_now(silent=False))

        self.export_action = QAction("&Export Videos…", self)
        self.export_action.setShortcut(QKeySequence("Ctrl+E"))
        self.export_action.triggered.connect(self.export_videos)

        self.exit_action = QAction("E&xit", self)
        self.exit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self.exit_action.triggered.connect(self.close)

        self.undo_action = self.undo_stack.createUndoAction(self, "Undo")
        self.undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self.redo_action = self.undo_stack.createRedoAction(self, "Redo")
        self.redo_action.setShortcuts(
            [
                QKeySequence.StandardKey.Redo,
                QKeySequence("Ctrl+Y"),
                QKeySequence("Ctrl+Shift+Z"),
            ]
        )

        self.delete_action = QAction("&Delete", self)
        self.delete_action.setShortcuts(
            [QKeySequence.StandardKey.Delete, QKeySequence("Backspace")]
        )
        self.delete_action.triggered.connect(self.delete_selection)

        self.merge_action = QAction("&Merge Cells", self)
        self.merge_action.setShortcut(QKeySequence("Ctrl+M"))
        self.merge_action.triggered.connect(self.merge_selection)

        self.unmerge_action = QAction("&Unmerge Cells", self)
        self.unmerge_action.setShortcut(QKeySequence("Ctrl+Shift+M"))
        self.unmerge_action.triggered.connect(self.unmerge_selected)

        self.add_text_action = QAction("Add &Text Box", self)
        self.add_text_action.setShortcut(QKeySequence("Ctrl+T"))
        self.add_text_action.triggered.connect(self.add_text_box)

        self.copy_text_action = QAction("Copy Text &Box", self)
        self.copy_text_action.setShortcut(QKeySequence.StandardKey.Copy)
        self.copy_text_action.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.copy_text_action.triggered.connect(self.copy_selected_textbox)
        self.canvas.addAction(self.copy_text_action)

        self.paste_text_action = QAction("&Paste Text Box", self)
        self.paste_text_action.setShortcut(QKeySequence.StandardKey.Paste)
        self.paste_text_action.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.paste_text_action.triggered.connect(self.paste_textbox)
        self.canvas.addAction(self.paste_text_action)

        self.format_painter_action = QAction("Format Painter", self)
        self.format_painter_action.setCheckable(True)
        self.format_painter_action.setToolTip(
            "Copy the selected text box's formatting, then click another text box"
        )
        self.format_painter_action.toggled.connect(
            self._on_format_painter_toggled
        )

        self.zoom_in_action = QAction("Zoom &In", self)
        self.zoom_in_action.setShortcuts([QKeySequence(k) for k in ZOOM_IN_KEYS])
        self.zoom_in_action.triggered.connect(self._zoom_in)

        self.zoom_out_action = QAction("Zoom &Out", self)
        self.zoom_out_action.setShortcuts([QKeySequence(k) for k in ZOOM_OUT_KEYS])
        self.zoom_out_action.triggered.connect(self._zoom_out)

        self.fit_page_action = QAction("Fit &Page", self)
        self.fit_page_action.setShortcut(QKeySequence("Ctrl+1"))
        self.fit_page_action.triggered.connect(self._fit_current_page)

        self.fit_all_action = QAction("Fit &All Pages", self)
        self.fit_all_action.setShortcut(QKeySequence("Ctrl+0"))
        self.fit_all_action.triggered.connect(self._fit_all)

        self.guides_action = QAction("Page Boundary Guides", self)
        self.guides_action.setCheckable(True)
        self.guides_action.setChecked(True)
        self.guides_action.toggled.connect(self.set_show_page_guides)

        self.outlines_action = QAction("Empty Cell Outlines", self)
        self.outlines_action.setCheckable(True)
        self.outlines_action.setChecked(True)
        self.outlines_action.toggled.connect(self.set_show_empty_outlines)

        self.snap_action = QAction("Snap Text Boxes", self)
        self.snap_action.setCheckable(True)
        self.snap_action.setChecked(True)
        self.snap_action.toggled.connect(self.set_snap_enabled)

        self.about_action = QAction("&About Collage Tool", self)
        self.about_action.triggered.connect(self._show_about)

    def _build_menus(self) -> None:
        menu_bar = self.menuBar()

        file_menu = menu_bar.addMenu("&File")
        file_menu.addAction(self.new_action)
        file_menu.addAction(self.open_action)
        file_menu.addAction(self.save_action)
        file_menu.addSeparator()
        file_menu.addAction(self.export_action)
        file_menu.addSeparator()
        file_menu.addAction(self.exit_action)

        edit_menu = menu_bar.addMenu("&Edit")
        edit_menu.addAction(self.undo_action)
        edit_menu.addAction(self.redo_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.delete_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.merge_action)
        edit_menu.addAction(self.unmerge_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.add_text_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.copy_text_action)
        edit_menu.addAction(self.paste_text_action)
        edit_menu.addAction(self.format_painter_action)

        view_menu = menu_bar.addMenu("&View")
        view_menu.addAction(self.zoom_in_action)
        view_menu.addAction(self.zoom_out_action)
        view_menu.addAction(self.fit_page_action)
        view_menu.addAction(self.fit_all_action)
        view_menu.addSeparator()
        view_menu.addAction(self.guides_action)
        view_menu.addAction(self.outlines_action)
        view_menu.addAction(self.snap_action)

        help_menu = menu_bar.addMenu("&Help")
        help_menu.addAction(self.about_action)

    def _add_toolbar_separator(self, toolbar: QToolBar) -> None:
        toolbar.addWidget(ToolbarSeparator(toolbar))

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main Toolbar", self)
        toolbar.setObjectName("main_toolbar")
        toolbar.setMovable(False)
        toolbar.addAction(self.open_action)
        toolbar.addAction(self.save_action)
        self._add_toolbar_separator(toolbar)
        toolbar.addAction(self.undo_action)
        toolbar.addAction(self.redo_action)
        self._add_toolbar_separator(toolbar)
        toolbar.addAction(self.add_text_action)
        toolbar.addAction(self.format_painter_action)
        self._add_toolbar_separator(toolbar)
        toolbar.addAction(self.merge_action)
        toolbar.addAction(self.unmerge_action)
        self._add_toolbar_separator(toolbar)
        toolbar.addAction(self.snap_action)
        toolbar.addAction(self.outlines_action)
        toolbar.addAction(self.guides_action)
        self._add_toolbar_separator(toolbar)
        toolbar.addAction(self.fit_page_action)
        self._add_toolbar_separator(toolbar)
        toolbar.addAction(self.export_action)
        self.addToolBar(toolbar)

    def _build_status_bar(self) -> None:
        bar = QStatusBar(self)
        self.setStatusBar(bar)
        self.status_label = QLabel("Ready", bar)
        bar.addWidget(self.status_label, 1)
        self.info_label = QLabel("", bar)
        bar.addPermanentWidget(self.info_label)

    # --------------------------------------------------------------- project

    def set_project(self, project: Project, project_dir: str | Path) -> None:
        self._crop_tx_before = None
        self._crop_tx_bounds = None
        self.project = project
        self.project_dir = Path(project_dir)
        self.cache = MediaCache(self.project_dir)
        self.undo_stack.clear()
        self._dirty = False
        self._autosave_timer.stop()

        self.cancel_format_painter(message=None)
        self.canvas.set_context(project, self.project_dir, self.undo_stack, self.cache)

        with QSignalBlocker(self.page_combo):
            self.page_combo.clear()
            for index in range(project.pages):
                self.page_combo.addItem(f"Page {index + 1}", index)
            self.page_combo.setCurrentIndex(0)
        self._syncing_page = False

        self.inspector.set_context(project, self.canvas)
        self._update_title()
        self._update_actions()
        self._update_info_label()
        self._sync_page_combo()
        self._set_status(f"Project folder: {self.project_dir}")

        try:
            add_recent_project(project_io.project_file_path(self.project_dir))
        except Exception:  # noqa: BLE001 - recents are best-effort
            pass

        missing = project_io.missing_assets(project, self.project_dir)
        if missing:
            box = QMessageBox(self)
            box.setWindowTitle("Missing Media")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText(
                f"{len(missing)} media file(s) referenced by this project are "
                "missing from the assets folder."
            )
            box.setInformativeText(
                "Affected cells show a Missing Media placeholder."
            )
            box.setDetailedText("\n".join(missing))
            box.setModal(False)
            box.show()
            self._missing_box = box
            self._set_status(
                f"Warning: {len(missing)} missing media file(s) — see dialog"
            )

    def open_startup_dialog(self) -> None:
        dialog = StartupDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.open_project_file is not None:
            self.open_project_file(dialog.open_project_file)
        elif dialog.created_project is not None and dialog.created_project_dir is not None:
            self.set_project(dialog.created_project, dialog.created_project_dir)
            self._set_status(f"Created project '{dialog.created_project.name}'")

    def open_project(self) -> None:
        start_dir = str(self.project_dir.parent) if self.project_dir else str(Path.home())
        chosen, _filter = QFileDialog.getOpenFileName(
            self, "Open Collage Project", start_dir, PROJECT_FILE_FILTER
        )
        if chosen:
            self.open_project_file(chosen)

    def open_project_file(self, path: str | Path) -> bool:
        try:
            project, project_dir = project_io.load_project(path)
        except project_io.ProjectIOError as exc:
            QMessageBox.critical(self, "Open Failed", str(exc))
            return False
        self.set_project(project, project_dir)
        self._set_status(f"Opened project '{project.name}'")
        return True

    # ------------------------------------------------------------- saving

    def _update_title(self) -> None:
        name = self.project.name or "Untitled"
        marker = " *" if self._dirty else ""
        self.setWindowTitle(f"Collage Tool — {name}{marker}")

    def _mark_dirty(self) -> None:
        if not self._dirty:
            self._dirty = True
            self._update_title()
        self._schedule_autosave()

    def _schedule_autosave(self) -> None:
        self._autosave_timer.start(AUTOSAVE_INTERVAL_MS)

    def _autosave(self) -> None:
        if not self._dirty:
            return
        if self.save_now(silent=True):
            self._set_status(f"Auto-saved {time.strftime('%H:%M:%S')}")

    def _undo_protected_assets(self) -> set[str]:
        """Media paths still reachable through active undo/redo history."""
        keep: set[str] = set()
        for index in range(self.undo_stack.count()):
            command = self.undo_stack.command(index)
            for state in (
                getattr(command, "before", None),
                getattr(command, "after", None),
            ):
                keep |= project_io.referenced_assets_from_state(state)
        return keep

    def save_now(self, silent: bool = False) -> bool:
        if self._crop_tx_before is not None:
            self.commit_crop_edit()
        assets_before = dict(self.project.assets)
        keep = self._undo_protected_assets()
        removed: list[str] = []
        try:
            _changed, keep_set = project_io.prune_unused_asset_metadata(
                self.project, keep
            )
            project_io.save_project(self.project, self.project_dir)
        except (project_io.ProjectIOError, OSError) as exc:
            self.project.assets = assets_before
            self._set_status(f"Save failed: {exc}")
            if not silent:
                QMessageBox.critical(self, "Save Failed", str(exc))
            return False
        # Delete files only after the project JSON was atomically replaced, so
        # a failed save never leaves the old project referencing missing media.
        removed = project_io.delete_unused_asset_files(self.project_dir, keep_set)
        self._dirty = False
        self._autosave_timer.stop()
        self._update_title()
        if not silent:
            message = f"Saved {time.strftime('%H:%M:%S')}"
            if removed:
                noun = "asset" if len(removed) == 1 else "assets"
                message += f" — cleaned {len(removed)} unused {noun}"
            self._set_status(message)
        return True

    # ------------------------------------------------------------ callbacks

    def _set_status(self, message: str) -> None:
        self.status_label.setText(message)

    def _on_selection_changed(self) -> None:
        self.inspector.refresh()
        self._update_actions()
        self._update_info_label()

    def _on_live_changed(self) -> None:
        self.inspector.refresh()
        self._update_info_label()

    def _after_command(self) -> None:
        if self._in_after_command:
            return
        self._in_after_command = True
        try:
            self.canvas.sync_from_project()
            self.inspector.refresh()
            self._update_actions()
            self._update_info_label()
            self._mark_dirty()
        finally:
            self._in_after_command = False

    def _update_actions(self) -> None:
        merge_ok = False
        unmerge_ok = False
        if self.project is not None and self.canvas.selected_cells:
            box = models.normalize_selection(
                self.project, list(self.canvas.selected_cells)
            )
            if box is not None:
                merge_ok = models.selection_is_mergeable(self.project, *box)
            unmerge_ok = self._selected_merged_region() is not None
        self.merge_action.setEnabled(merge_ok)
        self.unmerge_action.setEnabled(unmerge_ok)
        has_selection = bool(self.canvas.selected_cells) or (
            self.canvas.selected_text_id is not None
        )
        self.delete_action.setEnabled(has_selection)
        selected_text = self.canvas.selected_textbox() is not None
        self.copy_text_action.setEnabled(selected_text)
        self.paste_text_action.setEnabled(self._clipboard_textbox_data() is not None)
        self.format_painter_action.setEnabled(
            selected_text or self._format_painter_fields is not None
        )

    def _cell_media_counts(self, metrics) -> tuple[int, int]:
        """Return (cells with media, empty cells) across the whole grid."""
        filled = sum(1 for cell in self.project.cells.values() if cell.media) + sum(
            merged.cell_count
            for merged in self.project.merged_regions
            if merged.media
        )
        filled = min(filled, metrics.total_cells)
        return filled, max(0, metrics.total_cells - filled)

    def _selection_location_text(self) -> str:
        if self.project is None or not self.canvas.selected_cells:
            return "No cell selected"
        cells = list(self.canvas.selected_cells)
        box = models.normalize_selection(self.project, cells)
        if box is None:
            return f"{len(cells)} cells selected"
        r0, c0, r1, c1 = box
        if r0 == r1 and c0 == c1:
            return f"Row {r0 + 1}, Col {c0 + 1}"
        if r0 == r1:
            return f"Row {r0 + 1}, Cols {c0 + 1}–{c1 + 1}"
        if c0 == c1:
            return f"Rows {r0 + 1}–{r1 + 1}, Col {c0 + 1}"
        return f"Rows {r0 + 1}–{r1 + 1}, Cols {c0 + 1}–{c1 + 1}"

    def _update_info_label(self) -> None:
        if self.project is None:
            self.info_label.setText("")
            return
        metrics = self.canvas.metrics or compute_grid(
            self.project.pages, self.project.rows, self.project.header_reserve
        )
        page = self.canvas.current_page() if self.canvas.project is not None else 0
        filled, empty = self._cell_media_counts(metrics)
        self.info_label.setText(
            f"{self._selection_location_text()} · "
            f"{metrics.total_cells} cells ({filled} with media, {empty} empty) · "
            f"Page {page + 1}/{metrics.pages} · "
            f"Zoom {self.canvas.zoom_percent() if self.canvas.project else 100}%"
        )

    # ------------------------------------------------------ page navigation

    def _on_page_combo_activated(self, index: int) -> None:
        if self.project is None or index < 0:
            return
        if self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)
        self.canvas.jump_to_page(index)
        self._sync_page_combo()

    def _goto_previous_page(self) -> None:
        page = max(0, self.canvas.current_page() - 1)
        self.canvas.jump_to_page(page)
        self._sync_page_combo()

    def _goto_next_page(self) -> None:
        page = min(self.project.pages - 1, self.canvas.current_page() + 1)
        self.canvas.jump_to_page(page)
        self._sync_page_combo()

    def _on_canvas_scrolled(self, _value: int) -> None:
        self._sync_page_combo()

    def _on_canvas_view_changed(self) -> None:
        self._sync_page_combo()

    def _sync_page_combo(self) -> None:
        if self._syncing_page or self.project is None:
            return
        self._syncing_page = True
        try:
            page = self.canvas.current_page() if self.canvas.project else 0
            if 0 <= page < self.page_combo.count() and self.page_combo.currentIndex() != page:
                with QSignalBlocker(self.page_combo):
                    self.page_combo.setCurrentIndex(page)
            self.prev_page_btn.setEnabled(page > 0)
            self.next_page_btn.setEnabled(page < self.page_combo.count() - 1)
            self._update_info_label()
        finally:
            self._syncing_page = False

    def _zoom_in(self) -> None:
        self.canvas.zoom_in()
        self._update_info_label()

    def _zoom_out(self) -> None:
        self.canvas.zoom_out()
        self._update_info_label()

    def _fit_current_page(self) -> None:
        self.canvas.fit_page(self.canvas.current_page())
        self._update_info_label()

    def _fit_all(self) -> None:
        self.canvas.fit_all()
        self._update_info_label()

    # --------------------------------------------------------- view toggles

    def set_show_page_guides(self, enabled: bool) -> None:
        self._set_toggle("guides_action", enabled)
        self.canvas.show_page_guides = bool(enabled)
        self.canvas.viewport().update()
        self.inspector.refresh()

    def set_show_empty_outlines(self, enabled: bool) -> None:
        self._set_toggle("outlines_action", enabled)
        self.canvas.show_empty_outlines = bool(enabled)
        self.canvas.viewport().update()
        self.inspector.refresh()

    def set_snap_enabled(self, enabled: bool) -> None:
        self._set_toggle("snap_action", enabled)
        self.canvas.snap_enabled = bool(enabled)
        self.canvas.viewport().update()
        self.inspector.refresh()

    def _set_toggle(self, action_name: str, enabled: bool) -> None:
        action: QAction = getattr(self, action_name)
        if action.isChecked() != bool(enabled):
            with QSignalBlocker(action):
                action.setChecked(bool(enabled))

    def set_canvas_background(self, hex_color: str) -> None:
        text = (hex_color or "").strip()
        if not HEX_COLOR_RE.match(text):
            self._set_status("Background must be a #RRGGBB hex color")
            self.inspector.refresh()
            return
        norm = text.upper()
        if norm == self.project.background_hex.upper():
            return
        pushed = cmd.do_set_background(
            self.undo_stack,
            self.project,
            norm,
            on_applied=self._after_command,
        )
        if pushed:
            self._set_status(f"Canvas background set to {norm}")
        self.inspector.refresh()

    # ------------------------------------------------------------ crop edits

    def _region_bounds_at_selection(self) -> tuple[int, int, int, int] | None:
        bounds = self.canvas.selected_region_bounds()
        if bounds is None:
            return None
        region = self.canvas._region_for_bounds(bounds)
        if region is None or region.media is None:
            return None
        return bounds

    def _on_begin_crop(self, bounds) -> None:
        self.begin_crop_edit(bounds)

    def _on_crop_preview(self, zoom: float, offset_x: float, offset_y: float) -> None:
        self.preview_crop(zoom, offset_x, offset_y)

    def begin_crop_edit(self, bounds=None) -> None:
        if bounds is None:
            bounds = self.canvas.crop_key or self._region_bounds_at_selection()
        if bounds is None:
            return
        if self._crop_tx_before is not None and self._crop_tx_bounds == bounds:
            return
        if self._crop_tx_before is not None:
            self.commit_crop_edit()
        self._crop_tx_before = cmd.snapshot(self.project)
        self._crop_tx_bounds = bounds

    def preview_crop(self, zoom: float, offset_x: float, offset_y: float) -> None:
        bounds = (
            self._crop_tx_bounds
            or self.canvas.crop_key
            or self._region_bounds_at_selection()
        )
        if bounds is None:
            return
        if self._crop_tx_before is None:
            self.begin_crop_edit(bounds)
        r0, c0 = bounds[0], bounds[1]
        changed = models.set_region_crop(
            self.project, r0, c0, float(zoom), float(offset_x), float(offset_y)
        )
        if changed:
            self.canvas.refresh_live()
            self.inspector.refresh()

    def preview_selected_crop(
        self, zoom: float | None = None, offset_x: float | None = None, offset_y: float | None = None
    ) -> None:
        bounds = self._region_bounds_at_selection()
        if bounds is None:
            return
        region = self.canvas._region_for_bounds(bounds)
        if region is None:
            return
        self.preview_crop(
            float(region.zoom if zoom is None else zoom),
            float(region.offset_x if offset_x is None else offset_x),
            float(region.offset_y if offset_y is None else offset_y),
        )

    def commit_crop_edit(self) -> bool:
        before = self._crop_tx_before
        bounds = self._crop_tx_bounds
        self._crop_tx_before = None
        self._crop_tx_bounds = None
        if before is None or bounds is None:
            return False
        pushed = cmd.push_applied_snapshot(
            self.undo_stack,
            self.project,
            cmd.SetCropCommand,
            before,
            on_applied=self._after_command,
        )
        if pushed:
            self._set_status("Crop updated")
        else:
            self.canvas.sync_from_project()
            self.inspector.refresh()
        return pushed

    def reset_selected_crop(self) -> None:
        bounds = self._region_bounds_at_selection()
        if bounds is None:
            return
        if self.canvas.crop_mode_active:
            self.preview_crop(1.0, 0.0, 0.0)
            return
        pushed = cmd.do_set_crop(
            self.undo_stack,
            self.project,
            bounds[0],
            bounds[1],
            1.0,
            0.0,
            0.0,
            on_applied=self._after_command,
        )
        if pushed:
            self._set_status("Crop reset to centered fill")

    # ------------------------------------------------------------ cell actions

    def delete_selection(self) -> None:
        if self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)
            return
        self.canvas.delete_selection()

    def clear_selected_cells(self) -> None:
        if self.canvas.selected_text_id is not None:
            return
        if not self.canvas.selected_cells:
            self._set_status("Select a cell to clear")
            return
        pushed = cmd.do_clear_regions(
            self.undo_stack,
            self.project,
            sorted(self.canvas.selected_cells),
            on_applied=self._after_command,
        )
        if pushed:
            self._set_status("Cleared media")

    def replace_selected_media(self) -> None:
        bounds = self._region_bounds_at_selection()
        if bounds is None:
            self._set_status("Select a populated cell to replace its media")
            return
        start_dir = str(self.project_dir)
        chosen, _filter = QFileDialog.getOpenFileNames(
            self, "Replace Media", start_dir, MEDIA_FILE_FILTER
        )
        if not chosen:
            return
        source = Path(chosen[0])
        try:
            rel = importer.import_file(source, self.project_dir)
        except (importer.UnsupportedMediaError, OSError) as exc:
            self._set_status(f"Could not import {source.name}: {exc}")
            return
        media_type = importer.imported_media_type(rel)

        def mutate() -> None:
            self.project.assets[rel] = importer.describe_asset(
                self.project_dir, rel
            )
            models.set_media_on_target(self.project, bounds, rel, media_type)

        pushed, _ = cmd.push_snapshot(
            self.undo_stack,
            self.project,
            cmd.SetCellMediaCommand,
            mutate,
            text="Replace Media",
            on_applied=self._after_command,
        )
        if pushed:
            self._set_status(f"Replaced media in cell with {Path(rel).name}")
        else:
            self.inspector.refresh()

    def _selected_merged_region(self) -> MergedRegion | None:
        if self.project is None or not self.canvas.selected_cells:
            return None
        first = sorted(self.canvas.selected_cells)[0]
        merged = models.owning_merged(self.project, *first)
        if merged is None:
            return None
        if all(merged.contains_cell(r, c) for r, c in self.canvas.selected_cells):
            return merged
        return None

    def merge_selection(self) -> None:
        if self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)
        if not self.canvas.selected_cells:
            self._set_status("Select two or more adjacent cells to merge")
            return
        box = models.normalize_selection(
            self.project, list(self.canvas.selected_cells)
        )
        if box is None or not models.selection_is_mergeable(self.project, *box):
            self._set_status("Selection is not a mergeable rectangle")
            return
        r0, c0, r1, c1 = box
        pushed = cmd.do_merge_cells(
            self.undo_stack,
            self.project,
            r0,
            c0,
            r1,
            c1,
            on_applied=self._after_command,
        )
        if pushed:
            self.canvas.selected_cells = {
                (r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)
            }
            self._on_selection_changed()
            self._set_status(
                f"Merged cells rows {r0 + 1}–{r1 + 1}, "
                f"columns {c0 + 1}–{c1 + 1}"
            )

    def unmerge_selected(self) -> None:
        merged = self._selected_merged_region()
        if merged is None:
            self._set_status("Select a merged cell to unmerge")
            return
        bounds = models.region_bounds(merged)
        pushed = cmd.do_unmerge_cells(
            self.undo_stack,
            self.project,
            bounds,
            on_applied=self._after_command,
        )
        if pushed:
            self.canvas.selected_cells = {(bounds[0], bounds[1])}
            self._on_selection_changed()
            self._set_status("Unmerged cells")

    def set_video_start_frame(self, frame: int) -> None:
        bounds = self._region_bounds_at_selection()
        if bounds is None:
            return
        pushed = cmd.do_set_start_frame(
            self.undo_stack,
            self.project,
            bounds[0],
            bounds[1],
            int(frame),
            on_applied=self._after_command,
        )
        if pushed:
            self._set_status(f"Video start frame set to {int(frame)}")

    # ---------------------------------------------------------- text actions

    def edit_selected_textbox(
        self, changes: dict, merge_key: str | None = None
    ) -> None:
        boxes = self.canvas.selected_textboxes()
        if not boxes:
            return
        if len(boxes) == 1:
            text_id = boxes[0].id
            key = f"{text_id}:{merge_key}" if merge_key else None
            cmd.do_edit_textbox(
                self.undo_stack,
                self.project,
                text_id,
                changes,
                merge_key=key,
                on_applied=self._after_command,
            )
            return
        text_ids = [box.id for box in boxes]
        key = (
            f"multi:{','.join(sorted(text_ids))}:{merge_key}"
            if merge_key
            else None
        )
        cmd.do_edit_textboxes(
            self.undo_stack,
            self.project,
            text_ids,
            changes,
            label="Edit Text Boxes",
            merge_key=key,
            on_applied=self._after_command,
        )

    def add_text_box(self) -> None:
        if self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)
        metrics = self.canvas.metrics
        if metrics is None:
            return
        box = TextBox(text=DEFAULT_TEXT_CONTENT)
        view_rect = self.canvas.mapToScene(
            self.canvas.viewport().rect()
        ).boundingRect()
        center_x = view_rect.center().x()
        target_x = center_x - box.width * TEXT_POSITION_X_FRACTION
        target_y = view_rect.top() + view_rect.height() * TEXT_POSITION_Y_FRACTION
        max_x = max(0.0, metrics.width - box.width)
        max_y = max(0.0, metrics.height - box.height)
        box.x = max(0.0, min(max_x, target_x))
        box.y = max(0.0, min(max_y, target_y))
        pushed = cmd.do_add_textbox(
            self.undo_stack,
            self.project,
            box,
            on_applied=self._after_command,
        )
        if pushed:
            self.canvas.select_text(box.id)
            self.inspector.show_tab("text")
            self._set_status("Added text box")

    @staticmethod
    def _textbox_clipboard_entry_valid(data) -> bool:
        return isinstance(data, dict) and any(
            name in data for name in ("text", "font_family", "font_size")
        )

    def _clipboard_textboxes_data(self) -> list[dict] | None:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return None
        payload = clipboard.text() or ""
        if not payload.startswith(TEXTBOX_CLIPBOARD_PREFIX):
            return None
        try:
            data = json.loads(payload[len(TEXTBOX_CLIPBOARD_PREFIX):])
        except (TypeError, ValueError):
            return None
        if isinstance(data, dict) and "text_boxes" in data:
            entries = data.get("text_boxes")
            if (
                not isinstance(entries, list)
                or not entries
                or not all(
                    self._textbox_clipboard_entry_valid(entry)
                    for entry in entries
                )
            ):
                return None
            return list(entries)
        if self._textbox_clipboard_entry_valid(data):
            return [data]
        return None

    def _clipboard_textbox_data(self) -> dict | None:
        entries = self._clipboard_textboxes_data()
        return entries[0] if entries else None

    def copy_selected_textbox(self) -> bool:
        boxes = self.canvas.selected_textboxes()
        if not boxes:
            self._set_status("Select a text box to copy")
            return False
        if len(boxes) == 1:
            payload_data = boxes[0].to_dict()
        else:
            payload_data = {"text_boxes": [box.to_dict() for box in boxes]}
        payload = TEXTBOX_CLIPBOARD_PREFIX + json.dumps(payload_data)
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return False
        clipboard.setText(payload)
        self._update_actions()
        self._set_status(
            "Copied text box"
            if len(boxes) == 1
            else f"Copied {len(boxes)} text boxes"
        )
        return True

    def paste_textbox(self) -> bool:
        entries = self._clipboard_textboxes_data()
        if entries is None:
            self._set_status("Clipboard does not contain a text box")
            return False
        if self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)
        metrics = self.canvas.metrics
        if metrics is None:
            return False
        pasted_boxes: list[TextBox] = []
        for data in entries:
            clean = {
                name: value
                for name, value in data.items()
                if name in models.TextBoxFields and name != "id"
            }
            try:
                box = TextBox.from_dict({**clean, "id": ""})
            except (TypeError, ValueError):
                self._set_status("Could not paste text box from clipboard")
                return False
            max_x = max(0.0, metrics.width - box.width)
            max_y = max(0.0, metrics.height - box.height)
            box.x = max(0.0, min(max_x, float(box.x) + TEXTBOX_PASTE_OFFSET))
            box.y = max(0.0, min(max_y, float(box.y) + TEXTBOX_PASTE_OFFSET))
            pasted_boxes.append(box)
        if len(pasted_boxes) == 1:
            pushed = cmd.do_add_textbox(
                self.undo_stack,
                self.project,
                pasted_boxes[0],
                on_applied=self._after_command,
            )
        else:
            pushed = cmd.do_add_textboxes(
                self.undo_stack,
                self.project,
                pasted_boxes,
                on_applied=self._after_command,
            )
        if pushed:
            if len(pasted_boxes) == 1:
                self.canvas.select_text(pasted_boxes[0].id)
            else:
                self.canvas.select_texts([box.id for box in pasted_boxes])
            self.inspector.show_tab("text")
            self._set_status(
                "Pasted text box"
                if len(pasted_boxes) == 1
                else f"Pasted {len(pasted_boxes)} text boxes"
            )
        return bool(pushed)

    def _textbox_format_fields(self, box: TextBox) -> dict:
        return {
            name: getattr(box, name)
            for name in models.TextBoxFields
            if name not in TEXT_FORMAT_EXCLUDED_FIELDS
        }

    def _on_format_painter_toggled(self, checked: bool) -> None:
        if not checked:
            self.cancel_format_painter()
            return
        source = self.canvas.selected_textbox()
        if self.project is None or source is None:
            with QSignalBlocker(self.format_painter_action):
                self.format_painter_action.setChecked(False)
            self._set_status("Select a text box to copy formatting from")
            self._update_actions()
            return
        self._format_painter_fields = self._textbox_format_fields(source)
        self._format_painter_source_id = source.id
        self.canvas.format_painter_active = True
        self._set_status(
            "Format Painter: click a text box to apply formatting (Esc cancels)"
        )
        self._update_actions()

    def cancel_format_painter(self, message: str | None = "Format Painter cancelled") -> None:
        was_active = bool(
            self._format_painter_fields is not None
            or self.format_painter_action.isChecked()
            or self.canvas.format_painter_active
        )
        if self.format_painter_action.isChecked():
            with QSignalBlocker(self.format_painter_action):
                self.format_painter_action.setChecked(False)
        self._format_painter_fields = None
        self._format_painter_source_id = None
        self.canvas.format_painter_active = False
        if self.canvas.viewport().cursor().shape() == Qt.CursorShape.CrossCursor:
            self.canvas.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        self._update_actions()
        if was_active and message:
            self._set_status(message)

    def apply_format_painter_to(self, text_id: str) -> bool:
        if not self.canvas.format_painter_active or self._format_painter_fields is None:
            return False
        if self.project is None:
            return False
        target = self.project.find_textbox(text_id)
        if target is None:
            return False
        if target.id == self._format_painter_source_id:
            self._set_status(
                "Pick a different text box to apply formatting; Esc cancels"
            )
            return True
        pushed = cmd.do_edit_textbox(
            self.undo_stack,
            self.project,
            target.id,
            dict(self._format_painter_fields),
            label="Format Painter",
            on_applied=self._after_command,
        )
        if pushed:
            self.canvas.select_text(target.id)
            self.inspector.show_tab("text")
            self.cancel_format_painter("Applied formatting to text box")
        else:
            self.cancel_format_painter(
                "Text box already matches the copied formatting"
            )
        return True

    # ------------------------------------------------------- drag and drop

    def handle_files_dropped(self, files: list[Path], r_start: int, c_start: int) -> None:
        imported: list[tuple[str, str]] = []
        skipped = 0
        for path in files:
            try:
                rel = importer.import_file(Path(path), self.project_dir)
            except (importer.UnsupportedMediaError, OSError):
                skipped += 1
                continue
            imported.append((rel, importer.imported_media_type(rel)))
        if not imported:
            self._set_status("No supported media files could be imported")
            return

        metrics = self.canvas.metrics
        if metrics is None:
            return

        def mutate() -> int:
            for rel, _mtype in imported:
                self.project.assets[rel] = importer.describe_asset(
                    self.project_dir, rel
                )
            return traversal.drop_files_into_project(
                self.project, metrics, r_start, c_start, imported
            )

        pushed, overflow = cmd.push_snapshot(
            self.undo_stack,
            self.project,
            cmd.SetCellMediaCommand,
            mutate,
            text="Drop Media",
            on_applied=self._after_command,
        )
        if not pushed:
            self.inspector.refresh()
            return
        message = (
            f"Placed {len(imported)} file(s) starting at row {r_start + 1}, "
            f"column {c_start + 1}"
        )
        overflow = int(overflow or 0)
        if overflow > 0:
            message += f" — {overflow} file(s) could not fit"
        if skipped:
            message += f" ({skipped} unsupported file(s) skipped)"
        self._set_status(message)

    # --------------------------------------------------------- context menu

    def _show_canvas_context_menu(self, pos) -> None:
        if self.project is None or self.canvas.metrics is None:
            return
        scene = self.canvas._to_scene(QPointF(pos))
        text_id = self.canvas._text_at(scene)
        if text_id is not None:
            if text_id not in self.canvas.selected_text_ids:
                self.canvas.select_text(text_id)
        else:
            cell = cell_at(self.canvas.metrics, scene.x(), scene.y())
            if cell is not None:
                if (
                    self.canvas.selected_text_ids
                    or self.canvas.selected_text_id is not None
                    or self.canvas.selected_cells != {cell}
                ):
                    self.canvas.selected_text_id = None
                    self.canvas.selected_cells = {cell}
                    self.canvas._notify_selection_changed()

        bounds = self._region_bounds_at_selection()
        has_region = bounds is not None
        menu = QMenu(self)
        edit_crop_act = menu.addAction("Edit Crop")
        edit_crop_act.setEnabled(has_region)
        crop_active_here = bool(
            self.canvas.crop_mode_active and self.canvas.crop_key == bounds
        )
        edit_crop_act.triggered.connect(
            lambda _checked=False: (
                self.canvas.end_crop_mode(commit=True)
                if self.canvas.crop_mode_active
                else self.canvas.enter_crop_mode(bounds)
            )
            if bounds is not None
            else None
        )
        reset_crop_act = menu.addAction("Reset Crop")
        reset_crop_act.setEnabled(has_region)
        reset_crop_act.triggered.connect(self.reset_selected_crop)
        menu.addSeparator()
        replace_act = menu.addAction("Replace Media…")
        replace_act.setEnabled(has_region)
        replace_act.triggered.connect(self.replace_selected_media)
        clear_act = menu.addAction("Clear Media")
        clear_act.setEnabled(has_region and not crop_active_here)
        clear_act.triggered.connect(self.clear_selected_cells)
        menu.addSeparator()
        merge_act = menu.addAction("Merge Cells")
        merge_act.setEnabled(self.merge_action.isEnabled())
        merge_act.triggered.connect(self.merge_selection)
        unmerge_act = menu.addAction("Unmerge Cells")
        unmerge_act.setEnabled(self.unmerge_action.isEnabled())
        unmerge_act.triggered.connect(self.unmerge_selected)
        menu.addSeparator()
        add_text_act = menu.addAction("Add Text Box")
        add_text_act.triggered.connect(self.add_text_box)
        menu.addAction(self.copy_text_action)
        menu.addAction(self.paste_text_action)
        menu.addAction(self.format_painter_action)
        if self.canvas.selected_text_id is not None:
            selected_count = len(self.canvas.selected_textboxes())
            delete_label = (
                "Delete Text Boxes"
                if selected_count > 1
                else "Delete Text Box"
            )
            delete_text_act = menu.addAction(delete_label)
            delete_text_act.triggered.connect(self.delete_selection)
        menu.exec(self.canvas.viewport().mapToGlobal(pos))

    # --------------------------------------------------------------- export

    def export_videos(self) -> None:
        if self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)
        elif self._crop_tx_before is not None:
            self.commit_crop_edit()
        output_dir = load_export_dir(self.project_dir) or self.project_dir
        dialog = ExportDialog(
            self.project,
            self.project_dir,
            output_dir,
            parent=self,
            auto_start=False,
        )
        dialog.exec()
        if dialog.result() == QDialog.DialogCode.Accepted:
            count = len(dialog.written_files) or self.project.pages
            noun = "page" if count == 1 else "pages"
            out_dir = dialog.output_dir
            save_export_dir(self.project_dir, out_dir)
            self._set_status(f"Exported {count} {noun} to {out_dir}")

    # --------------------------------------------------------------- misc

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "About Collage Tool",
            "<b>Collage Tool</b><br>"
            "Panoramic collage editor and 4K per-page MP4 exporter.<br>"
            "Drag media onto the grid, double-click a cell to crop, "
            "merge cells, add styled text boxes, then export selected pages "
            "(P × 5 s by default).",
        )

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if not self._shown_once:
            self._shown_once = True
            QTimer.singleShot(0, self._initial_fit)

    def _initial_fit(self) -> None:
        if self.canvas.project is None:
            return
        # The pre-show fit runs at a placeholder viewport size; once the real
        # layout settles, always anchor the first view at Page 1.
        self.canvas.fit_page(0)
        self._sync_page_combo()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._autosave_timer.stop()
        if self.canvas.crop_mode_active:
            self.canvas.end_crop_mode(commit=True)
        elif self._crop_tx_before is not None:
            self.commit_crop_edit()
        if self._dirty:
            self.save_now(silent=True)
        # The undo stack is discarded with the window, so assets that were
        # only kept for undo/redo can now be cleaned from the project folder.
        try:
            changed, keep_set = project_io.prune_unused_asset_metadata(
                self.project, keep=()
            )
            if changed:
                project_io.save_project(self.project, self.project_dir)
            project_io.delete_unused_asset_files(self.project_dir, keep_set)
        except (project_io.ProjectIOError, OSError):
            pass
        event.accept()
