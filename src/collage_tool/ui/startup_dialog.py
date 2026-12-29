"""Startup dialog: open an existing project or create a new one (SPEC.md 6.2)."""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QColorDialog,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core import project_io
from ..core.grid_math import (
    PANEL_HEIGHT,
    PANEL_WIDTH,
    cell_rect,
    compute_grid,
)
from ..core.models import Project

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SETTINGS_ORG = "CollageTool"
SETTINGS_APP = "collage-tool"
RECENT_KEY = "recent_projects"
MAX_RECENTS = 10
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_BACKGROUND = "#0D0F14"
DEFAULT_PAGES = 20
DEFAULT_ROWS = 7
DEFAULT_HEADER_PERCENT = 10
PAGES_RANGE = (1, 50)
ROWS_RANGE = (1, 30)
HEADER_RANGE = (0, 50)
PREVIEW_PADDING = 10
PREVIEW_MIN_SIZE = (260, 300)
PREVIEW_BG = QColor("#151515")
PREVIEW_PAGE_BORDER = QColor("#E6E6E6")
PREVIEW_HEADER_FILL = QColor(61, 165, 255, 42)
PREVIEW_HEADER_LINE = QColor(61, 165, 255, 220)
PREVIEW_CELL_FILL_A = QColor(255, 255, 255, 16)
PREVIEW_CELL_FILL_B = QColor(255, 255, 255, 6)
PREVIEW_CELL_OUTLINE = QColor(61, 165, 255, 190)
PREVIEW_CONTINUATION = QColor("#FFC857")


def _normalize_hex(value: str, fallback: str = DEFAULT_BACKGROUND) -> str:
    text = (value or "").strip()
    if HEX_COLOR_RE.match(text):
        return text.upper()
    return fallback


def load_recent_projects() -> list[str]:
    settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
    raw = settings.value(RECENT_KEY, [])
    if isinstance(raw, str):
        raw = [raw]
    if not raw:
        return []
    return [str(p) for p in raw if str(p).strip()]


def save_recent_projects(paths: list[str]) -> None:
    settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
    settings.setValue(RECENT_KEY, list(paths[:MAX_RECENTS]))


def add_recent_project(path: str | Path) -> None:
    entry = str(Path(path).expanduser().resolve())
    recents = load_recent_projects()
    recents = [p for p in recents if p != entry]
    recents.insert(0, entry)
    save_recent_projects(recents[:MAX_RECENTS])


class PagePreviewWidget(QWidget):
    """Renders page 1 of the grid for the current new-project parameters."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pages = DEFAULT_PAGES
        self._rows = DEFAULT_ROWS
        self._header_reserve = DEFAULT_HEADER_PERCENT / 100.0
        self._background = DEFAULT_BACKGROUND
        self.setMinimumSize(*PREVIEW_MIN_SIZE)

    def set_params(
        self, pages: int, rows: int, header_reserve: float, background_hex: str
    ) -> None:
        self._pages = max(1, int(pages))
        self._rows = max(1, int(rows))
        self._header_reserve = max(0.0, min(0.9, float(header_reserve)))
        self._background = _normalize_hex(background_hex)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.fillRect(self.rect(), PREVIEW_BG)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        available_w = max(1.0, self.width() - 2 * PREVIEW_PADDING)
        available_h = max(1.0, self.height() - 2 * PREVIEW_PADDING)
        scale = min(available_w / PANEL_WIDTH, available_h / PANEL_HEIGHT)
        draw_w = PANEL_WIDTH * scale
        draw_h = PANEL_HEIGHT * scale
        offset_x = (self.width() - draw_w) / 2.0
        offset_y = (self.height() - draw_h) / 2.0

        painter.save()
        painter.translate(QPointF(offset_x, offset_y))
        painter.scale(scale, scale)

        page_rect = QRectF(0.0, 0.0, float(PANEL_WIDTH), float(PANEL_HEIGHT))
        bg = QColor(self._background)
        if not bg.isValid():
            bg = QColor(DEFAULT_BACKGROUND)
        painter.fillRect(page_rect, bg)

        metrics = compute_grid(
            pages=self._pages,
            rows=self._rows,
            header_reserve=self._header_reserve,
            panel_width=PANEL_WIDTH,
            panel_height=PANEL_HEIGHT,
        )

        # Header reserve band and its boundary line.
        header_h = metrics.grid_top
        if metrics.header_reserve > 0:
            painter.fillRect(QRectF(0.0, 0.0, float(PANEL_WIDTH), header_h), PREVIEW_HEADER_FILL)
            pen = QPen(PREVIEW_HEADER_LINE)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setWidthF(0.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(0.0, header_h), QPointF(float(PANEL_WIDTH), header_h))

        # Cells (including any column straddling the right page boundary).
        painter.save()
        painter.setClipRect(page_rect)
        cell_pen = QPen(PREVIEW_CELL_OUTLINE)
        cell_pen.setWidthF(0.0)
        for r in range(metrics.rows):
            for c in range(metrics.columns):
                rect = cell_rect(metrics, r, c)
                cell_q = QRectF(rect.x, rect.y, rect.width, rect.height)
                if cell_q.left() >= PANEL_WIDTH:
                    break
                fill = PREVIEW_CELL_FILL_A if (r + c) % 2 == 0 else PREVIEW_CELL_FILL_B
                painter.fillRect(cell_q, fill)
                painter.setPen(cell_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(cell_q)

        # Highlight the right page edge where content continues onto page 2.
        bar_w = PANEL_WIDTH * 0.012
        painter.fillRect(
            QRectF(PANEL_WIDTH - bar_w, 0.0, bar_w, float(PANEL_HEIGHT)),
            PREVIEW_CONTINUATION,
        )
        painter.restore()

        # Page border.
        border_pen = QPen(PREVIEW_PAGE_BORDER)
        border_pen.setWidthF(0.0)
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(page_rect)
        painter.restore()
        painter.end()


class StartupDialog(QDialog):
    """Left: open an existing project. Right: new-project form with preview."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Collage Tool")
        self.setModal(True)

        # Results populated on accept().
        self.created_project: Project | None = None
        self.created_project_dir: Path | None = None
        self.open_project_file: Path | None = None

        self._background_hex = DEFAULT_BACKGROUND

        root = QVBoxLayout(self)
        columns = QHBoxLayout()
        root.addLayout(columns, 1)

        # ------------------------------------------------------ left column
        open_group = QGroupBox("Open Existing Project", self)
        open_layout = QVBoxLayout(open_group)
        open_layout.addWidget(QLabel("Recent projects"))
        self.recent_list = QListWidget(open_group)
        self.recent_list.itemDoubleClicked.connect(
            lambda _item: self._open_selected()
        )
        open_layout.addWidget(self.recent_list, 1)
        open_buttons = QHBoxLayout()
        self.browse_btn = QPushButton("Browse…", open_group)
        self.browse_btn.clicked.connect(self._browse_open)
        self.open_btn = QPushButton("Open Selected", open_group)
        self.open_btn.clicked.connect(self._open_selected)
        open_buttons.addWidget(self.browse_btn)
        open_buttons.addWidget(self.open_btn)
        open_layout.addLayout(open_buttons)
        columns.addWidget(open_group, 1)
        self._populate_recents()

        # ----------------------------------------------------- right column
        new_group = QGroupBox("New Project", self)
        new_layout = QVBoxLayout(new_group)
        form = QFormLayout()

        self.name_edit = QLineEdit(new_group)
        self.name_edit.setPlaceholderText("e.g. Birthday Collage")
        form.addRow("Project name", self.name_edit)

        dir_row = QWidget(new_group)
        dir_layout = QHBoxLayout(dir_row)
        dir_layout.setContentsMargins(0, 0, 0, 0)
        self.dir_edit = QLineEdit(dir_row)
        self.dir_edit.setPlaceholderText("Folder where project.collage.json is stored")
        self.dir_browse_btn = QPushButton("Browse…", dir_row)
        self.dir_browse_btn.clicked.connect(self._browse_dir)
        dir_layout.addWidget(self.dir_edit, 1)
        dir_layout.addWidget(self.dir_browse_btn)
        form.addRow("Project folder", dir_row)

        self.pages_spin = QSpinBox(new_group)
        self.pages_spin.setRange(*PAGES_RANGE)
        self.pages_spin.setValue(DEFAULT_PAGES)
        form.addRow("Pages (P)", self.pages_spin)

        self.rows_spin = QSpinBox(new_group)
        self.rows_spin.setRange(*ROWS_RANGE)
        self.rows_spin.setValue(DEFAULT_ROWS)
        form.addRow("Rows (R)", self.rows_spin)

        self.header_spin = QSpinBox(new_group)
        self.header_spin.setRange(*HEADER_RANGE)
        self.header_spin.setValue(DEFAULT_HEADER_PERCENT)
        self.header_spin.setSuffix(" %")
        form.addRow("Header reserve", self.header_spin)

        bg_row = QWidget(new_group)
        bg_layout = QHBoxLayout(bg_row)
        bg_layout.setContentsMargins(0, 0, 0, 0)
        self.bg_edit = QLineEdit(DEFAULT_BACKGROUND, bg_row)
        self.bg_edit.setMaxLength(7)
        self.bg_edit.setFixedWidth(90)
        self.bg_button = QPushButton("", bg_row)
        self.bg_button.setFixedSize(28, 22)
        self.bg_button.setToolTip("Pick background color…")
        self.bg_button.clicked.connect(self._pick_background)
        bg_layout.addWidget(self.bg_edit)
        bg_layout.addWidget(self.bg_button)
        bg_layout.addStretch(1)
        self.bg_edit.textChanged.connect(self._on_bg_text_changed)
        self.bg_edit.editingFinished.connect(self._on_bg_edited)
        form.addRow("Background", bg_row)

        new_layout.addLayout(form)

        self.preview = PagePreviewWidget(new_group)
        new_layout.addWidget(self.preview, 1)

        readout = QFormLayout()
        self.metric_labels: dict[str, QLabel] = {}
        for key, title in (
            ("columns", "Columns (C)"),
            ("cells", "Total base cells"),
            ("cell_size", "Cell size (px)"),
            ("gap", "Gap (px)"),
            ("margins", "Left / right margin (px)"),
        ):
            label = QLabel("-", new_group)
            self.metric_labels[key] = label
            readout.addRow(title, label)
        new_layout.addLayout(readout)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        self.create_btn = QPushButton("Create Project", new_group)
        self.create_btn.setDefault(True)
        self.create_btn.clicked.connect(self._create_project)
        self.cancel_btn = QPushButton("Cancel", new_group)
        self.cancel_btn.clicked.connect(self.reject)
        button_row.addWidget(self.create_btn)
        button_row.addWidget(self.cancel_btn)
        new_layout.addLayout(button_row)

        columns.addWidget(new_group, 1)

        # Live updates.
        self.pages_spin.valueChanged.connect(self._update_preview)
        self.rows_spin.valueChanged.connect(self._update_preview)
        self.header_spin.valueChanged.connect(self._update_preview)
        self._update_preview()
        self.name_edit.setFocus()

    # ------------------------------------------------------------- recents

    def _populate_recents(self) -> None:
        self.recent_list.clear()
        for path in load_recent_projects():
            item = QListWidgetItem(path)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            self.recent_list.addItem(item)

    def _browse_open(self) -> None:
        start_dir = str(Path.home())
        chosen, _filter = QFileDialog.getOpenFileName(
            self,
            "Open Collage Project",
            start_dir,
            "Collage Project (*.collage.json);;JSON Files (*.json);;All Files (*)",
        )
        if not chosen:
            return
        self.open_project_file = Path(chosen)
        self.created_project = None
        self.created_project_dir = None
        self.accept()

    def _open_selected(self) -> None:
        item = self.recent_list.currentItem()
        if item is None:
            QMessageBox.information(
                self, "Open Project", "Select a recent project first."
            )
            return
        raw = item.data(Qt.ItemDataRole.UserRole) or item.text()
        path = Path(str(raw))
        if not path.exists():
            QMessageBox.warning(
                self, "Open Project", f"Project file no longer exists:\n{path}"
            )
            return
        self.open_project_file = path
        self.created_project = None
        self.created_project_dir = None
        self.accept()

    # ------------------------------------------------------------ new form

    def _browse_dir(self) -> None:
        start_dir = self.dir_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            self, "Choose Project Folder", start_dir
        )
        if chosen:
            self.dir_edit.setText(chosen)

    def _on_bg_text_changed(self, _text: str) -> None:
        self._update_preview()

    def _on_bg_edited(self) -> None:
        raw = self.bg_edit.text().strip()
        if HEX_COLOR_RE.match(raw):
            self.bg_edit.setText(raw.upper())
        else:
            self.bg_edit.setText(self._background_hex)

    def _pick_background(self) -> None:
        chosen = QColorDialog.getColor(
            QColor(self._background_hex), self, "Background Color"
        )
        if chosen.isValid():
            self.bg_edit.setText(chosen.name().upper())

    def _update_preview(self, *_args) -> None:
        raw = self.bg_edit.text().strip()
        if HEX_COLOR_RE.match(raw):
            self._background_hex = raw.upper()
        self.bg_button.setStyleSheet(
            f"background-color: {self._background_hex}; border: 1px solid #888;"
        )
        rows = self.rows_spin.value()
        header_reserve = self.header_spin.value() / 100.0
        pages = self.pages_spin.value()
        self.preview.set_params(pages, rows, header_reserve, self._background_hex)
        metrics = compute_grid(pages=pages, rows=rows, header_reserve=header_reserve)
        self.metric_labels["columns"].setText(str(metrics.columns))
        self.metric_labels["cells"].setText(str(metrics.total_cells))
        self.metric_labels["cell_size"].setText(
            f"{metrics.cell_width:.1f} × {metrics.cell_height:.1f}"
        )
        self.metric_labels["gap"].setText(f"{metrics.gap:.1f}")
        self.metric_labels["margins"].setText(
            f"{metrics.margin_left:.1f} / {metrics.margin_right:.1f}"
        )

    def _create_project(self) -> None:
        name = self.name_edit.text().strip()
        dir_text = self.dir_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "New Project", "Enter a project name.")
            self.name_edit.setFocus()
            return
        if not dir_text:
            QMessageBox.warning(self, "New Project", "Choose a project folder.")
            self.dir_edit.setFocus()
            return
        project_dir = Path(dir_text).expanduser()
        project_file = project_io.project_file_path(project_dir)
        if project_file.exists():
            answer = QMessageBox.question(
                self,
                "Overwrite Project?",
                f"{project_file}\nalready exists.\n\nOverwrite it with a new empty project?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            project_io.ensure_project_dirs(project_dir)
        except OSError as exc:
            QMessageBox.critical(
                self, "New Project", f"Could not create project folder:\n{exc}"
            )
            return
        project = Project(
            name=name,
            pages=self.pages_spin.value(),
            rows=self.rows_spin.value(),
            header_reserve=self.header_spin.value() / 100.0,
            background_hex=self._background_hex,
        )
        try:
            saved_path = project_io.save_project(project, project_dir)
        except project_io.ProjectIOError as exc:
            QMessageBox.critical(self, "New Project", f"Could not save project:\n{exc}")
            return
        add_recent_project(saved_path)
        self.created_project = project
        self.created_project_dir = project_dir
        self.open_project_file = None
        self.accept()
