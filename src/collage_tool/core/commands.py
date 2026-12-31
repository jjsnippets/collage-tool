"""QUndoCommand subclasses for full project undo/redo (SPEC.md section 5.3).

Every command stores a before/after snapshot of the project dict. Applying a
command restores the snapshot *in place* into the live Project object so the
identity of the project instance is preserved across undo/redo.
"""

from __future__ import annotations

import zlib
from typing import Any, Callable, TypeVar

from PySide6.QtGui import QUndoCommand, QUndoStack

from . import models
from .grid_math import GridMetrics
from .models import Project, TextBox

T = TypeVar("T")
CommandCallback = Callable[[], None]
ProjectState = dict[str, Any]


def snapshot(project: Project) -> ProjectState:
    """Return a JSON-safe snapshot of the project state."""
    return project.to_dict()


class SnapshotCommand(QUndoCommand):
    """Base command that swaps the whole project between two snapshots."""

    LABEL = "Edit Project"

    def __init__(
        self,
        project: Project,
        before: ProjectState,
        after: ProjectState,
        text: str | None = None,
        on_applied: CommandCallback | None = None,
    ) -> None:
        super().__init__(text or self.LABEL)
        self._project = project
        self._before = before
        self._after = after
        self._on_applied = on_applied

    @property
    def before(self) -> ProjectState:
        return self._before

    @property
    def after(self) -> ProjectState:
        return self._after

    def _restore(self, state: ProjectState) -> None:
        restored = Project.from_dict(state)
        self._project.__dict__.clear()
        self._project.__dict__.update(restored.__dict__)
        if self._on_applied is not None:
            self._on_applied()

    def redo(self) -> None:
        self._restore(self._after)

    def undo(self) -> None:
        self._restore(self._before)


class SetCellMediaCommand(SnapshotCommand):
    """Place or replace media in a cell / merged region (also multi-drop)."""

    LABEL = "Place Media"


class ClearCellCommand(SnapshotCommand):
    """Clear the media of one or more cells (or a merged region)."""

    LABEL = "Clear Cell"


class SwapCellsCommand(SnapshotCommand):
    """Swap the media/content of two regions (drag-to-swap)."""

    LABEL = "Swap Cells"


class SetCropCommand(SnapshotCommand):
    """Change a region's crop pan/zoom (one command per crop session)."""

    LABEL = "Crop Cell"


class SetVideoStartFrameCommand(SnapshotCommand):
    """Change a video region's start frame."""

    LABEL = "Change Video Start Frame"


class MergeCellsCommand(SnapshotCommand):
    """Merge a rectangular block of base cells into one region."""

    LABEL = "Merge Cells"


class UnmergeCellsCommand(SnapshotCommand):
    """Split a merged region back into base cells."""

    LABEL = "Unmerge Cells"


class AddTextBoxCommand(SnapshotCommand):
    """Create a text box."""

    LABEL = "Add Text Box"


class RemoveTextBoxCommand(SnapshotCommand):
    """Delete a text box."""

    LABEL = "Delete Text Box"


class MoveTextBoxCommand(SnapshotCommand):
    """Move a text box on the canvas."""

    LABEL = "Move Text Box"


class ResizeTextBoxCommand(SnapshotCommand):
    """Resize a text box on the canvas."""

    LABEL = "Resize Text Box"


class EditTextBoxCommand(SnapshotCommand):
    """Edit text box properties; consecutive edits of the same field merge."""

    LABEL = "Edit Text Box"

    def __init__(
        self,
        project: Project,
        before: ProjectState,
        after: ProjectState,
        text: str | None = None,
        on_applied: CommandCallback | None = None,
        merge_key: str | None = None,
    ) -> None:
        super().__init__(project, before, after, text=text, on_applied=on_applied)
        self._merge_key = merge_key

    @property
    def merge_key(self) -> str | None:
        return self._merge_key

    def id(self) -> int:
        if not self._merge_key:
            return -1
        return zlib.crc32(self._merge_key.encode("utf-8")) & 0x7FFFFFFF

    def mergeWith(self, other: QUndoCommand) -> bool:  # noqa: N802 - Qt API
        if (
            isinstance(other, EditTextBoxCommand)
            and self._merge_key is not None
            and self._merge_key == other._merge_key
        ):
            self._after = other._after
            return True
        return False


class SetBackgroundCommand(SnapshotCommand):
    """Change the canvas background color."""

    LABEL = "Change Background"


# ---------------------------------------------------------------------------
# Push helpers
# ---------------------------------------------------------------------------


def _push_states(
    stack: QUndoStack,
    project: Project,
    command_cls: type[SnapshotCommand],
    before: ProjectState,
    after: ProjectState,
    text: str | None,
    on_applied: CommandCallback | None,
) -> bool:
    if before == after:
        return False
    command = command_cls(project, before, after, text=text, on_applied=on_applied)
    stack.push(command)
    return True


def push_snapshot(
    stack: QUndoStack,
    project: Project,
    command_cls: type[SnapshotCommand],
    mutate: Callable[[], T],
    *,
    text: str | None = None,
    on_applied: CommandCallback | None = None,
) -> tuple[bool, T]:
    """Run ``mutate(project)`` and push one undoable command if it changed state.

    Returns ``(pushed, result_of_mutate)``. The project is left mutated either
    way; when unchanged no command is pushed.
    """
    before = snapshot(project)
    result = mutate()
    after = snapshot(project)
    pushed = _push_states(
        stack, project, command_cls, before, after, text, on_applied
    )
    return pushed, result


def push_applied_snapshot(
    stack: QUndoStack,
    project: Project,
    command_cls: type[SnapshotCommand],
    before: ProjectState,
    *,
    text: str | None = None,
    on_applied: CommandCallback | None = None,
) -> bool:
    """Push a command for changes already applied live (drag, crop session).

    ``before`` must have been captured with :func:`snapshot` before the live
    mutations began. Returns True when a command was pushed.
    """
    after = snapshot(project)
    return _push_states(stack, project, command_cls, before, after, text, on_applied)


# ---------------------------------------------------------------------------
# Convenience operations used by the UI
# ---------------------------------------------------------------------------


def do_set_media(
    stack: QUndoStack,
    project: Project,
    target: tuple[int, int, int, int],
    media: str | None,
    media_type: str | None,
    *,
    on_applied: CommandCallback | None = None,
    text: str | None = None,
) -> bool:
    """Place media (or clear if media is None) into region ``target``."""
    if media is None:
        r0, c0, _, _ = target
        return do_clear_region(stack, project, r0, c0, on_applied=on_applied)
    pushed, _ = push_snapshot(
        stack,
        project,
        SetCellMediaCommand,
        lambda: models.set_media_on_target(project, target, media, media_type or "image"),
        text=text,
        on_applied=on_applied,
    )
    return pushed


def do_clear_region(
    stack: QUndoStack,
    project: Project,
    r: int,
    c: int,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    pushed, _ = push_snapshot(
        stack,
        project,
        ClearCellCommand,
        lambda: models.clear_region(project, r, c),
        on_applied=on_applied,
    )
    return pushed


def do_clear_regions(
    stack: QUndoStack,
    project: Project,
    cells: list[tuple[int, int]],
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    """Clear every region touched by ``cells`` in a single command."""

    def mutate() -> bool:
        changed = False
        seen: set[tuple[int, int, int, int]] = set()
        for r, c in cells:
            region = models.owning_region(project, r, c)
            if region is None or region.media is None:
                continue
            bounds = models.region_bounds(region)
            if bounds in seen:
                continue
            seen.add(bounds)
            changed = models.clear_region(project, region.r0, region.c0) or changed
        return changed

    pushed, _ = push_snapshot(
        stack, project, ClearCellCommand, mutate, on_applied=on_applied
    )
    return pushed


def do_swap_regions(
    stack: QUndoStack,
    project: Project,
    metrics: GridMetrics,
    r_src: int,
    c_src: int,
    r_dst: int,
    c_dst: int,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    pushed, _ = push_snapshot(
        stack,
        project,
        SwapCellsCommand,
        lambda: models.swap_region_content(
            project, metrics, r_src, c_src, r_dst, c_dst
        ),
        on_applied=on_applied,
    )
    return pushed


def do_set_crop(
    stack: QUndoStack,
    project: Project,
    r: int,
    c: int,
    zoom: float,
    offset_x: float,
    offset_y: float,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    pushed, _ = push_snapshot(
        stack,
        project,
        SetCropCommand,
        lambda: models.set_region_crop(project, r, c, zoom, offset_x, offset_y),
        on_applied=on_applied,
    )
    return pushed


def do_set_start_frame(
    stack: QUndoStack,
    project: Project,
    r: int,
    c: int,
    frame: int,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    pushed, _ = push_snapshot(
        stack,
        project,
        SetVideoStartFrameCommand,
        lambda: models.set_region_start_frame(project, r, c, frame),
        on_applied=on_applied,
    )
    return pushed


def do_merge_cells(
    stack: QUndoStack,
    project: Project,
    r0: int,
    c0: int,
    r1: int,
    c1: int,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    pushed, merged = push_snapshot(
        stack,
        project,
        MergeCellsCommand,
        lambda: models.merge_cells(project, r0, c0, r1, c1),
        on_applied=on_applied,
    )
    return bool(pushed and merged is not None)


def do_unmerge_cells(
    stack: QUndoStack,
    project: Project,
    bounds: tuple[int, int, int, int],
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    """Unmerge the merged region with the given (r0, c0, r1, c1) bounds."""

    def mutate() -> bool:
        target = None
        for merged in project.merged_regions:
            if (merged.r0, merged.c0, merged.r1, merged.c1) == tuple(bounds):
                target = merged
                break
        if target is None:
            return False
        models.unmerge_region(project, target)
        return True

    pushed, _ = push_snapshot(
        stack, project, UnmergeCellsCommand, mutate, on_applied=on_applied
    )
    return pushed


def do_add_textbox(
    stack: QUndoStack,
    project: Project,
    textbox: TextBox,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    pushed, _ = push_snapshot(
        stack,
        project,
        AddTextBoxCommand,
        lambda: project.text_boxes.append(textbox),
        on_applied=on_applied,
    )
    return pushed


def do_add_textboxes(
    stack: QUndoStack,
    project: Project,
    textboxes: list[TextBox] | tuple[TextBox, ...],
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    """Append several text boxes in one undoable command."""
    boxes = list(textboxes)
    if not boxes:
        return False
    label = "Add Text Box" if len(boxes) == 1 else "Add Text Boxes"
    pushed, _ = push_snapshot(
        stack,
        project,
        AddTextBoxCommand,
        lambda: project.text_boxes.extend(boxes),
        text=label,
        on_applied=on_applied,
    )
    return pushed


def do_remove_textbox(
    stack: QUndoStack,
    project: Project,
    text_id: str,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    def mutate() -> bool:
        box = project.find_textbox(text_id)
        if box is None:
            return False
        project.text_boxes.remove(box)
        return True

    pushed, _ = push_snapshot(
        stack, project, RemoveTextBoxCommand, mutate, on_applied=on_applied
    )
    return pushed


def do_remove_textboxes(
    stack: QUndoStack,
    project: Project,
    text_ids: list[str] | tuple[str, ...] | set[str],
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    """Remove several text boxes in one undoable command."""
    ids = list(dict.fromkeys(str(tid) for tid in text_ids))
    if not ids:
        return False

    def mutate() -> bool:
        changed = False
        for tid in ids:
            box = project.find_textbox(tid)
            if box is not None:
                project.text_boxes.remove(box)
                changed = True
        return changed

    label = "Delete Text Box" if len(ids) == 1 else "Delete Text Boxes"
    pushed, _ = push_snapshot(
        stack,
        project,
        RemoveTextBoxCommand,
        mutate,
        text=label,
        on_applied=on_applied,
    )
    return pushed


def do_set_background(
    stack: QUndoStack,
    project: Project,
    hex_color: str,
    *,
    on_applied: CommandCallback | None = None,
) -> bool:
    pushed, _ = push_snapshot(
        stack,
        project,
        SetBackgroundCommand,
        lambda: setattr(project, "background_hex", hex_color),
        on_applied=on_applied,
    )
    return pushed


def do_edit_textbox(
    stack: QUndoStack,
    project: Project,
    text_id: str,
    changes: dict[str, Any],
    *,
    label: str | None = None,
    merge_key: str | None = None,
    on_applied: CommandCallback | None = None,
) -> bool:
    """Apply ``changes`` (supported TextBox fields) and push one command."""
    before = snapshot(project)
    box = project.find_textbox(text_id)
    if box is None:
        return False
    for name, value in changes.items():
        if name in models.TextBoxFields and name != "id":
            setattr(box, name, value)
    after = snapshot(project)
    if before == after:
        return False
    command = EditTextBoxCommand(
        project,
        before,
        after,
        text=label,
        on_applied=on_applied,
        merge_key=merge_key,
    )
    stack.push(command)
    return True


def do_edit_textboxes(
    stack: QUndoStack,
    project: Project,
    text_ids: list[str] | tuple[str, ...] | set[str],
    changes: dict[str, Any],
    *,
    label: str | None = None,
    merge_key: str | None = None,
    on_applied: CommandCallback | None = None,
) -> bool:
    """Apply the same ``changes`` to several text boxes in one undoable command."""
    ids = list(dict.fromkeys(str(tid) for tid in text_ids))
    if not ids:
        return False
    before = snapshot(project)
    changed = False
    for tid in ids:
        box = project.find_textbox(tid)
        if box is None:
            continue
        for name, value in changes.items():
            if name in models.TextBoxFields and name != "id":
                setattr(box, name, value)
        changed = True
    if not changed:
        return False
    after = snapshot(project)
    if before == after:
        return False
    command = EditTextBoxCommand(
        project,
        before,
        after,
        text=label or "Edit Text Boxes",
        on_applied=on_applied,
        merge_key=merge_key,
    )
    stack.push(command)
    return True
