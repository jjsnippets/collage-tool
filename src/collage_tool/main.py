"""Application entry point, Qt app setup, and dark theme (SPEC.md section 11)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from .core import project_io
from .media import importer
from .ui.main_window import MainWindow
from .ui.startup_dialog import (
    SETTINGS_APP,
    SETTINGS_ORG,
    StartupDialog,
    add_recent_project,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

APP_DISPLAY_NAME = "Collage Tool"
APP_NAME = "Collage Tool"
ORGANIZATION_NAME = SETTINGS_ORG
SETTINGS_APPLICATION = SETTINGS_APP
APP_ICON_PATH = Path(__file__).resolve().parent / "resources" / "icon.png"

DARK_WINDOW = "#1E1E1E"
DARK_WINDOW_TEXT = "#E6E6E6"
DARK_BASE = "#252526"
DARK_ALTERNATE_BASE = "#2D2D30"
DARK_TEXT = "#E6E6E6"
DARK_BUTTON = "#2D2D30"
DARK_BUTTON_TEXT = "#E6E6E6"
DARK_BRIGHT_TEXT = "#FFFFFF"
DARK_HIGHLIGHT = "#2D7FF9"
DARK_HIGHLIGHTED_TEXT = "#FFFFFF"
DARK_TOOLTIP_BASE = "#252526"
DARK_TOOLTIP_TEXT = "#E6E6E6"
DARK_DISABLED_TEXT = "#7A7A7A"
DARK_PLACEHOLDER_TEXT = "#8C8C8C"
DARK_LINK = "#3DA5FF"


def apply_dark_theme(app: QApplication) -> None:
    """Apply Fusion style with a dark palette (works on Windows 11 and Linux)."""
    app.setStyle("Fusion")
    palette = QPalette()
    role = QPalette.ColorRole
    group = QPalette.ColorGroup

    palette.setColor(role.Window, QColor(DARK_WINDOW))
    palette.setColor(role.WindowText, QColor(DARK_WINDOW_TEXT))
    palette.setColor(role.Base, QColor(DARK_BASE))
    palette.setColor(role.AlternateBase, QColor(DARK_ALTERNATE_BASE))
    palette.setColor(role.Text, QColor(DARK_TEXT))
    palette.setColor(role.Button, QColor(DARK_BUTTON))
    palette.setColor(role.ButtonText, QColor(DARK_BUTTON_TEXT))
    palette.setColor(role.BrightText, QColor(DARK_BRIGHT_TEXT))
    palette.setColor(role.Highlight, QColor(DARK_HIGHLIGHT))
    palette.setColor(role.HighlightedText, QColor(DARK_HIGHLIGHTED_TEXT))
    palette.setColor(role.ToolTipBase, QColor(DARK_TOOLTIP_BASE))
    palette.setColor(role.ToolTipText, QColor(DARK_TOOLTIP_TEXT))
    palette.setColor(role.PlaceholderText, QColor(DARK_PLACEHOLDER_TEXT))
    palette.setColor(role.Link, QColor(DARK_LINK))
    palette.setColor(group.Disabled, role.Text, QColor(DARK_DISABLED_TEXT))
    palette.setColor(group.Disabled, role.ButtonText, QColor(DARK_DISABLED_TEXT))
    palette.setColor(group.Disabled, role.WindowText, QColor(DARK_DISABLED_TEXT))
    app.setPalette(palette)


def create_app(argv: list[str] | None = None) -> QApplication:
    """Create (or return the existing) QApplication configured for Collage Tool."""
    importer.register_heif()
    existing = QApplication.instance()
    if existing is None:
        app = QApplication(list(argv) if argv is not None else sys.argv)
    else:
        app = cast(QApplication, existing)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORGANIZATION_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    if APP_ICON_PATH.is_file():
        app.setWindowIcon(QIcon(str(APP_ICON_PATH)))
    apply_dark_theme(app)
    return app


def main(argv: list[str] | None = None) -> int:
    """Launch Collage Tool: startup dialog, then the main editor window."""
    app = create_app(argv)
    dialog = StartupDialog()
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return 0

    project = None
    project_dir = None
    if dialog.open_project_file is not None:
        try:
            project, project_dir = project_io.load_project(dialog.open_project_file)
        except project_io.ProjectIOError as exc:
            QMessageBox.critical(None, "Open Failed", str(exc))
            return 1
        try:
            add_recent_project(dialog.open_project_file)
        except Exception:  # noqa: BLE001 - recents are best-effort
            pass
    elif dialog.created_project is not None and dialog.created_project_dir is not None:
        project = dialog.created_project
        project_dir = dialog.created_project_dir
    else:
        return 0

    window = MainWindow(project, project_dir)
    window.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
