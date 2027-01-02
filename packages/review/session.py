"""GUI-independent state of one review and its uncommitted comment."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from packages.review.textstyle import has_markup
from packages.review.history import CommentHistory
from packages.review.viewstate import ViewHistory
from packages.review.project import Project
from packages.review.record import DEFAULT_COLOR, CommentPin, TextSelection, new_comment_pin


@dataclass(frozen=True)
class PendingEdit:
    base: CommentPin
    existing: CommentPin | None

    def updated(self, text: str, color: str, formatted: bool | None) -> CommentPin:
        enabled = self.base.formatted if formatted is None else formatted
        return replace(self.base, text=text, color=color, formatted=enabled or not has_markup(text))

    @property
    def new_point(self) -> bool:
        return self.existing is None and self.base.selection is None


class EditSession:
    def __init__(self, project: Project, *, unsaved: bool = False):
        self.project = project
        self.navigation = ViewHistory()
        self.history = CommentHistory(unsaved=unsaved or project.repaired)
        comments = project.record.comments
        self.color = comments[-1].color if comments else DEFAULT_COLOR
        self.pending: PendingEdit | None = None

    def begin(self, page: int, x: float, y: float, existing: CommentPin | None,
              selection: TextSelection | None) -> PendingEdit:
        base = existing or new_comment_pin(page, x, y, "", selection, self.color)
        self.pending = PendingEdit(base, existing)
        return self.pending

    def draft(self, read_input: Callable[[], tuple[str, str]] | None, *,
              formatted: bool | None = None) -> CommentPin | None:
        # An edited note may be temporarily empty. An untouched new note
        # (even after changing its colour) is not a recoverable draft.
        edit = self.pending
        if not edit or not read_input:
            return None
        text, color = read_input()
        candidate = edit.updated(text, color, formatted)
        if candidate != edit.base and (edit.existing is not None or text):
            return candidate
        return None

    def commit(self, edit: PendingEdit, text: str, color: str, *,
               formatted: bool | None = None) -> bool:
        updated = edit.updated(text, color, formatted)
        # The first confirmation is the only event that reads the clock.
        # Undo/redo reuses the saved pin, including its original timestamp.
        if edit.existing is None:
            updated.created_at = datetime.now().astimezone().replace(microsecond=0)
        return self.change(edit.existing, updated)

    def change(self, old: CommentPin | None, new: CommentPin | None) -> bool:
        if not self.history.change(self.project.record.comments, old, new):
            return False
        if old is None and new is not None:
            self.color = new.color
        return True

    def replay(self, *, redo: bool) -> bool:
        return self.history.move(self.project.record.comments, redo=redo)
