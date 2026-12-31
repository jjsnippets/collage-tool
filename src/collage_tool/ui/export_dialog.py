"""Modal export page-selection and progress dialog (SPEC.md section 6.4)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from ..core.models import Project
from ..rendering.exporter import (
    DEFAULT_EXPORT_HEIGHT,
    DEFAULT_EXPORT_WIDTH,
    EXPORT_QUALITY_PRESETS,
    ExportOptions,
    ExportWorker,
    resolve_export_pages,
)
from .startup_dialog import SETTINGS_APP, SETTINGS_ORG

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DIALOG_TITLE = "Export Videos"
DIALOG_MIN_WIDTH = 520
PAGE_LIST_MAX_HEIGHT = 150
EXPORT_DIRS_KEY = "export_dirs"


def _read_export_dirs() -> dict[str, str]:
    settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
    raw = settings.value(EXPORT_DIRS_KEY, "")
    if isinstance(raw, dict):
        return {
            str(key): str(value)
            for key, value in raw.items()
            if str(value).strip()
        }
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in parsed.items()
        if str(value).strip()
    }


def _project_export_key(project_dir: str | Path) -> str:
    return str(Path(project_dir).expanduser().resolve())


def load_export_dir(project_dir: str | Path) -> Path | None:
    """Return the last export folder chosen for this project, if any."""
    value = _read_export_dirs().get(_project_export_key(project_dir))
    return Path(value) if value else None


def save_export_dir(project_dir: str | Path, output_dir: str | Path) -> None:
    """Remember the export folder selected for this project."""
    if not str(output_dir).strip():
        return
    mapping = _read_export_dirs()
    mapping[_project_export_key(project_dir)] = str(Path(output_dir))
    settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
    settings.setValue(EXPORT_DIRS_KEY, json.dumps(mapping, sort_keys=True))
    settings.sync()


def format_eta(seconds: float) -> str:
    total_seconds = max(0, int(round(float(seconds))))
    minutes, secs = divmod(total_seconds, 60)
    return f"{minutes} min {secs:02d} sec"


def format_progress_eta(percent: int, remaining_seconds: float) -> str:
    clamped = max(0, min(100, int(percent)))
    return f"{clamped}% ({format_eta(remaining_seconds)})"


class ExportDialog(QDialog):
    """Choose pages (all by default), then run :class:`ExportWorker`."""

    def __init__(
        self,
        project: Project,
        project_dir: str | Path,
        output_dir: str | Path,
        options: ExportOptions | None = None,
        parent=None,
        auto_start: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(DIALOG_TITLE)
        self.setModal(True)
        self.setMinimumWidth(DIALOG_MIN_WIDTH)

        self.project = project
        self.project_dir = Path(project_dir)
        self.output_dir = Path(output_dir)
        if options is None:
            options = ExportOptions(
                output_dir=self.output_dir,
                width=DEFAULT_EXPORT_WIDTH,
                height=DEFAULT_EXPORT_HEIGHT,
            )
        else:
            options = ExportOptions(
                output_dir=self.output_dir,
                fps=options.fps,
                frame_count=options.frame_count,
                crf=options.crf,
                preset=options.preset,
                pages=options.pages,
                width=options.width,
                height=options.height,
            )
        self.options = options
        self._frames = max(1, int(options.frame_count))
        self._finished = False
        self._closing = False
        self._exporting = False
        self._export_started_at: float | None = None
        self.written_files: list[Path] = []
        self.worker: ExportWorker | None = None

        initial_pages = resolve_export_pages(project, options)
        initial_set = set(initial_pages)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.destination_group = QGroupBox("Export Folder", self)
        destination_layout = QHBoxLayout(self.destination_group)
        self.output_dir_button = QPushButton(str(self.output_dir), self.destination_group)
        self.output_dir_button.setObjectName("exportFolderButton")
        self.output_dir_button.setToolTip("Click to choose a different export folder")
        self.output_dir_button.setAutoDefault(False)
        self.output_dir_button.clicked.connect(self._choose_output_dir)
        destination_layout.addWidget(self.output_dir_button, 1)
        layout.addWidget(self.destination_group)

        self.page_group = QGroupBox("Pages to export", self)
        page_layout = QVBoxLayout(self.page_group)
        page_layout.setSpacing(6)

        self.page_list = QListWidget(self.page_group)
        self.page_list.setMaximumHeight(PAGE_LIST_MAX_HEIGHT)
        for index in range(max(0, int(project.pages))):
            item = QListWidgetItem(f"Page {index + 1}", self.page_list)
            item.setFlags(
                item.flags()
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            item.setCheckState(
                Qt.CheckState.Checked
                if index in initial_set
                else Qt.CheckState.Unchecked
            )
            self.page_list.addItem(item)
        page_layout.addWidget(self.page_list)

        page_buttons = QHBoxLayout()
        self.select_all_btn = QPushButton("Select All", self.page_group)
        self.select_all_btn.setAutoDefault(False)
        self.select_all_btn.clicked.connect(self._select_all)
        page_buttons.addWidget(self.select_all_btn)
        self.select_none_btn = QPushButton("Select None", self.page_group)
        self.select_none_btn.setAutoDefault(False)
        self.select_none_btn.clicked.connect(self._select_none)
        page_buttons.addWidget(self.select_none_btn)
        page_buttons.addStretch(1)
        self.selection_label = QLabel("", self.page_group)
        page_buttons.addWidget(self.selection_label)
        page_layout.addLayout(page_buttons)
        layout.addWidget(self.page_group)

        self.quality_group = QGroupBox("Export quality", self)
        quality_layout = QHBoxLayout(self.quality_group)
        quality_label = QLabel("Quality:", self.quality_group)
        quality_layout.addWidget(quality_label)
        self.quality_combo = QComboBox(self.quality_group)
        self.quality_combo.setObjectName("exportQualityCombo")
        for label, width, height in EXPORT_QUALITY_PRESETS:
            self.quality_combo.addItem(label, (width, height))
        quality_layout.addWidget(self.quality_combo, 1)
        layout.addWidget(self.quality_group)


        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, max(1, len(initial_pages) * self._frames))
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat(format_progress_eta(0, 0))
        self.progress_bar.setTextVisible(True)
        layout.addWidget(self.progress_bar)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("Cancel", self)
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.clicked.connect(self._cancel_clicked)
        buttons.addWidget(self.cancel_btn)
        self.export_btn = QPushButton("Export", self)
        self.export_btn.setDefault(True)
        self.export_btn.clicked.connect(self.start_export)
        buttons.addWidget(self.export_btn)
        layout.addLayout(buttons)

        self.page_list.itemChanged.connect(self._on_page_item_changed)
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        self._select_quality(options.width, options.height)
        self._update_selection_summary()

        if auto_start:
            QTimer.singleShot(0, self.start_export)

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _page_count_text(count: int) -> str:
        return "1 page" if int(count) == 1 else f"{int(count)} pages"

    @staticmethod
    def _quality_size(data) -> tuple[int, int] | None:
        if data is None:
            return None
        try:
            return int(data[0]), int(data[1])
        except (TypeError, ValueError, IndexError):
            return None

    def _quality_index(self, width: int, height: int) -> int:
        wanted = (int(width), int(height))
        for index in range(self.quality_combo.count()):
            if self._quality_size(self.quality_combo.itemData(index)) == wanted:
                return index
        return -1

    def _select_quality(self, width: int, height: int) -> None:
        size = (int(width), int(height))
        index = self._quality_index(*size)
        if index < 0:
            self.quality_combo.addItem(f"Custom ({size[0]} × {size[1]})", size)
            index = self.quality_combo.count() - 1
        with QSignalBlocker(self.quality_combo):
            self.quality_combo.setCurrentIndex(index)
        self.options.width, self.options.height = size

    def selected_quality(self) -> tuple[int, int]:
        return int(self.options.width), int(self.options.height)

    def set_quality(self, width: int, height: int) -> None:
        index = self._quality_index(width, height)
        if index < 0:
            self._select_quality(width, height)
        else:
            self.quality_combo.setCurrentIndex(index)

    def _on_quality_changed(self, index: int) -> None:
        if self._exporting or index < 0:
            return
        size = self._quality_size(self.quality_combo.itemData(index))
        if size is None:
            return
        self.options.width, self.options.height = size

    def _choose_output_dir(self) -> None:
        if self._exporting or self._finished:
            return
        start = self.output_dir if self.output_dir.exists() else self.project_dir
        chosen = QFileDialog.getExistingDirectory(
            self, "Choose Export Folder", str(start)
        )
        if not chosen:
            return
        self.output_dir = Path(chosen)
        self.options.output_dir = self.output_dir
        self.output_dir_button.setText(str(self.output_dir))
        save_export_dir(self.project_dir, self.output_dir)
        self._update_selection_summary()

    def selected_pages(self) -> list[int]:
        pages: list[int] = []
        for index in range(self.page_list.count()):
            item = self.page_list.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                pages.append(index)
        return pages

    def select_pages(self, pages: list[int]) -> None:
        wanted = {int(p) for p in pages}
        with QSignalBlocker(self.page_list):
            for index in range(self.page_list.count()):
                item = self.page_list.item(index)
                item.setCheckState(
                    Qt.CheckState.Checked
                    if index in wanted
                    else Qt.CheckState.Unchecked
                )
        self._update_selection_summary()

    def _select_all(self) -> None:
        if self._exporting:
            return
        with QSignalBlocker(self.page_list):
            for index in range(self.page_list.count()):
                self.page_list.item(index).setCheckState(Qt.CheckState.Checked)
        self._update_selection_summary()

    def _select_none(self) -> None:
        if self._exporting:
            return
        with QSignalBlocker(self.page_list):
            for index in range(self.page_list.count()):
                self.page_list.item(index).setCheckState(Qt.CheckState.Unchecked)
        self._update_selection_summary()

    def _on_page_item_changed(self, _item: QListWidgetItem) -> None:
        if not self._exporting:
            self._update_selection_summary()

    def _update_selection_summary(self) -> None:
        pages = self.selected_pages()
        self._panel_count = len(pages)
        self._selected_pages = list(pages)
        if self._exporting:
            return
        self.selection_label.setText(
            f"{len(pages)} of {max(0, int(self.project.pages))} selected"
        )
        self.export_btn.setEnabled(bool(pages))
        self.select_all_btn.setEnabled(bool(pages != list(range(self.page_list.count()))))
        self.select_none_btn.setEnabled(bool(pages))
        if not pages:
            self.status_label.setText("Select at least one page to export.")
        elif len(pages) == self.page_list.count():
            self.status_label.setText(
                "All pages are selected by default. Choose pages, then click Export."
            )
        else:
            self.status_label.setText("Choose pages, then click Export.")

    # --------------------------------------------------------------- control

    def start_export(self) -> None:
        if self._exporting or self._finished:
            return
        pages = self.selected_pages()
        if not pages:
            self.status_label.setText("Select at least one page to export.")
            return
        self._selected_pages = list(pages)
        self._panel_count = len(pages)
        self._exporting = True
        self.options.pages = tuple(pages)
        self._export_started_at = time.monotonic()
        self.progress_bar.setRange(0, self._panel_count * self._frames)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat(format_progress_eta(0, 0))
        self.page_list.setEnabled(False)
        self.select_all_btn.setEnabled(False)
        self.select_none_btn.setEnabled(False)
        self.quality_combo.setEnabled(False)
        self.output_dir_button.setEnabled(False)
        self.export_btn.setEnabled(False)
        self.status_label.setText(
            f"Page {pages[0] + 1} of {self.project.pages} — "
            f"Frame 0 / {self._frames}"
        )
        self.worker = ExportWorker(
            self.project, self.project_dir, self.options, parent=self
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.panel_finished.connect(self._on_panel_finished)
        self.worker.completed.connect(self._on_completed)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _cancel_clicked(self) -> None:
        if self._finished:
            return
        self.cancel_btn.setEnabled(False)
        if self.worker is None:
            self._finished = True
            self.reject()
            return
        self.status_label.setText("Cancelling…")
        self.worker.cancel()
        if not self.worker.isRunning():
            self._finished = True
            self.reject()

    # --------------------------------------------------------------- signals

    def _on_progress(self, page_index: int, frame: int, page_count: int) -> None:
        if self._finished:
            return
        frame = max(1, min(self._frames, int(frame)))
        page_no = int(page_index) + 1
        total = max(1, int(page_count)) * self._frames
        try:
            ordinal = self._selected_pages.index(int(page_index))
        except ValueError:
            ordinal = 0
        self.status_label.setText(
            f"Page {page_no} of {self.project.pages} — "
            f"Frame {frame} / {self._frames}"
        )
        self.progress_bar.setRange(0, total)
        value = min(total, ordinal * self._frames + frame)
        self.progress_bar.setValue(value)
        self._update_progress_eta(value, total)

    def _update_progress_eta(self, value: int, total: int) -> None:
        total = max(1, int(total))
        value = max(0, min(total, int(value)))
        percent = int(value * 100 / total)
        remaining = 0.0
        if 0 < value < total and self._export_started_at is not None:
            elapsed = max(0.0, time.monotonic() - self._export_started_at)
            if elapsed > 0:
                remaining = elapsed * (total - value) / value
        self.progress_bar.setFormat(format_progress_eta(percent, remaining))

    def _on_panel_finished(self, page_index: int, path: str) -> None:
        self.written_files.append(Path(path))
        if not self._finished:
            self.status_label.setText(
                f"Finished page {int(page_index) + 1} — {path}"
            )

    def _on_completed(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._exporting = False
        self.progress_bar.setValue(self.progress_bar.maximum())
        self.progress_bar.setFormat(format_progress_eta(100, 0))
        count = len(self.written_files) or self._panel_count
        self.status_label.setText(
            f"Exported {self._page_count_text(count)} to {self.output_dir}"
        )
        self.accept()

    def _on_cancelled(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._exporting = False
        self.reject()

    def _on_failed(self, message: str) -> None:
        if self._finished:
            return
        self._finished = True
        self._exporting = False
        QMessageBox.critical(self, "Export Failed", message)
        self.reject()

    # -------------------------------------------------------------- teardown

    def reject(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            if self.worker is not None and self.worker.isRunning():
                self.worker.cancel()
                self.worker.wait()
            self._finished = True
            super().reject()
        finally:
            self._closing = False

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.reject()
        event.accept()
