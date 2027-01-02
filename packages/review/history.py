"""Session-only, bounded history. The manuscript and rendered pages are never copied."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from packages.review.record import CommentPin


@dataclass(frozen=True)
class _Change:
    index: int
    before: CommentPin | None
    after: CommentPin | None


class CommentHistory:
    LIMIT = 100

    def __init__(self, *, unsaved: bool = False):
        self._changes: list[_Change] = []
        self._cursor = 0
        # None means there is no reachable saved state (recovery, repair,
        # branching after undo, or eviction of the saved revision).
        self._saved = None if unsaved else 0

    @property
    def dirty(self) -> bool:
        return self._cursor != self._saved

    def mark_saved(self) -> None:
        self._saved = self._cursor

    def available(self, redo: bool) -> bool:
        return self._cursor < len(self._changes) if redo else self._cursor > 0

    def change(self, pins: list[CommentPin], old: CommentPin | None,
               new: CommentPin | None) -> bool:
        if old == new:
            return False
        # Isolate mutable rectangle lists on both entry and replay. The
        # live pin keeps its identity for open editor and search references.
        step = _Change(len(pins) if old is None else pins.index(old),
                       deepcopy(old), deepcopy(new))
        if self._saved is not None and self._saved > self._cursor:
            self._saved = None
        del self._changes[self._cursor:]
        self._changes.append(step)
        self.move(pins, redo=True)
        if len(self._changes) > self.LIMIT:
            self._changes.pop(0)
            self._cursor -= 1
            self._saved = self._saved - 1 if self._saved else None
        return True

    def move(self, pins: list[CommentPin], *, redo: bool) -> bool:
        if not self.available(redo):
            return False
        step = self._changes[self._cursor if redo else self._cursor - 1]
        old, new = (step.before, step.after) if redo else (step.after, step.before)
        if new is None:
            del pins[step.index]
        elif old is None:
            pins.insert(step.index, deepcopy(new))
        else:
            pin = pins[step.index]
            pin.text, pin.color = new.text, new.color
            pin.formatted = new.formatted
            pin.page, pin.pdf_x, pin.pdf_y = new.page, new.pdf_x, new.pdf_y
            pin.selection = deepcopy(new.selection)
        self._cursor += 1 if redo else -1
        return True
