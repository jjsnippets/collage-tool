"""Modal export progress dialog (SPEC.md section 6.4)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from ..core.models import Project
from ..rendering.exporter import ExportOptions, ExportWorker

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DIALOG_TITLE = "Export Videos"
DIALOG_MIN_WIDTH = 480


class ExportDialog(QDialog):
    """Runs :class:`ExportWorker` while showing per-panel/frame progress."""

    def __init__(
        self,
        project: Project,
        project_dir: str | Path,
        output_dir: str | Path,
        options: ExportOptions | None = None,
        parent=None,
        auto_start: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(DIALOG_TITLE)
        self.setModal(True)
        self.setMinimumWidth(DIALOG_MIN_WIDTH)

        self.project = project
        self.project_dir = Path(project_dir)
        self.output_dir = Path(output_dir)
        if options is None:
            options = ExportOptions(output_dir=self.output_dir)
        else:
            options = ExportOptions(
                output_dir=Path(options.output_dir),
                fps=options.fps,
                frame_count=options.frame_count,
                crf=options.crf,
                preset=options.preset,
            )
        self.options = options
        self._frames = max(1, int(options.frame_count))
        self._panel_count = max(1, int(project.pages))
        self._finished = False
        self._closing = False
        self.written_files: list[Path] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.heading_label = QLabel(
            f"Exporting {project.pages} panel(s) to {self.output_dir}", self
        )
        self.heading_label.setWordWrap(True)
        layout.addWidget(self.heading_label)

        self.status_label = QLabel("Preparing export…", self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, self._panel_count * self._frames)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        layout.addWidget(self.progress_bar)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("Cancel", self)
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.clicked.connect(self._cancel_clicked)
        buttons.addWidget(self.cancel_btn)
        layout.addLayout(buttons)

        self.worker = ExportWorker(project, self.project_dir, self.options, parent=self)
        self.worker.progress.connect(self._on_progress)
        self.worker.panel_finished.connect(self._on_panel_finished)
        self.worker.completed.connect(self._on_completed)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.failed.connect(self._on_failed)

        if auto_start:
            QTimer.singleShot(0, self.start_export)

    # --------------------------------------------------------------- control

    def start_export(self) -> None:
        if self.worker.isRunning() or self._finished:
            return
        self.status_label.setText(
            f"Panel 1 of {self._panel_count} — Frame 0 / {self._frames}"
        )
        self.worker.start()

    def _cancel_clicked(self) -> None:
        if self._finished:
            return
        self.cancel_btn.setEnabled(False)
        self.status_label.setText("Cancelling…")
        self.worker.cancel()
        if not self.worker.isRunning():
            self._finished = True
            self.reject()

    # --------------------------------------------------------------- signals

    def _on_progress(self, panel_index: int, frame: int, panel_count: int) -> None:
        if self._finished:
            return
        frame = max(1, min(self._frames, int(frame)))
        panel_no = int(panel_index) + 1
        total = max(1, int(panel_count)) * self._frames
        self.status_label.setText(
            f"Panel {panel_no} of {panel_count} — Frame {frame} / {self._frames}"
        )
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(min(total, int(panel_index) * self._frames + frame))

    def _on_panel_finished(self, panel_index: int, path: str) -> None:
        self.written_files.append(Path(path))
        if not self._finished:
            self.status_label.setText(
                f"Finished panel {int(panel_index) + 1} of {self._panel_count} — {path}"
            )

    def _on_completed(self) -> None:
        if self._finished:
            return
        self._finished = True
        self.progress_bar.setValue(self.progress_bar.maximum())
        self.status_label.setText(
            f"Exported {self._panel_count} panel(s) to {self.output_dir}"
        )
        self.accept()

    def _on_cancelled(self) -> None:
        if self._finished:
            return
        self._finished = True
        self.reject()

    def _on_failed(self, message: str) -> None:
        if self._finished:
            return
        self._finished = True
        QMessageBox.critical(self, "Export Failed", message)
        self.reject()

    # -------------------------------------------------------------- teardown

    def reject(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            if self.worker.isRunning():
                self.worker.cancel()
                self.worker.wait()
            elif not self.worker.isFinished() and not self.worker.isRunning():
                # Never started: nothing to join.
                pass
            self._finished = True
            super().reject()
        finally:
            self._closing = False

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.reject()
        event.accept()
