"""Transient canvas controls for moving pins and resizing text annotations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import tkinter as tk

import fitz

from packages.review.record import CommentPin, TextSelection
from packages.review.selection import PageText, Position, selection_anchor

BLUE = "#006DB3"


@dataclass
class RangeHandles:
    """Only the hovered highlight owns handles. They are never saved."""
    pin: CommentPin
    text: PageText
    ends: tuple[Position, Position] | None
    radius: int
    centers: tuple[tuple[float, float], ...] = ()

    def draw(self, canvas: tk.Canvas, selection: TextSelection,
             layout: dict, zoom: float) -> None:
        canvas.delete("grip")
        r = self.radius
        points = []
        for side, rect in enumerate((selection.rects[0], selection.rects[-1])):
            x = layout["x0"] + rect[side * 2] * zoom
            top, base = (layout["y0"] + rect[i] * zoom for i in (1, 3))
            # Sit below the text, clear of its number at the top left.
            # Stagger outwards so both ends of one glyph remain reachable.
            cx, cy = x + (1 if side else -1) * r * 0.85, base + r * 0.55
            if cy + r > layout["y0"] + layout["height"]:
                cy = base - r
            if "width" in layout:
                cx = min(layout["x0"] + layout["width"] - r, max(layout["x0"] + r, cx))
            points.append((cx, cy))
            canvas.create_line(x, top, x, base, cx, cy, width=max(2, r // 3),
                               fill=BLUE, tags="grip")
            canvas.create_oval(cx - r, cy - r, cx + r, cy + r,
                               fill=BLUE, outline="white", tags="grip")
        self.centers = tuple(points)

    def nearby(self, x: float, y: float) -> bool:
        # Preserve the controls through the small gap on the way from
        # a highlighted glyph to its grip. Only hit() actually starts a drag.
        return any(abs(x - cx) <= self.radius * 2 and abs(y - cy) <= self.radius * 3
                   for cx, cy in self.centers)

    def hit(self, x: float, y: float) -> int | None:
        if self.centers:
            distance, index = min(((x - cx) ** 2 + (y - cy) ** 2, i)
                                  for i, (cx, cy) in enumerate(self.centers))
            if distance <= (self.radius + 2) ** 2:
                return index
        return None


@dataclass
class PinDrag:
    """One gesture, from press until release. Never mutate the live record here."""
    pin: CommentPin
    origin: tuple[float, float]
    handles: RangeHandles | None = None
    side: int | None = None
    candidate: CommentPin | None = None
    number: int = 0

    @classmethod
    def resize(cls, handles: RangeHandles, side: int) -> PinDrag:
        assert handles.ends is not None
        row, col = handles.ends[side]
        glyph = handles.text.lines[row].chars[col].box
        # The grip is below and beside its glyph. Track displacement from
        # the press so moving horizontally can never select the line below.
        center = (glyph.x0 + glyph.x1) / 2, (glyph.y0 + glyph.y1) / 2
        return cls(handles.pin, center, handles, side)

    def target(self, dx: float, dy: float, bounds: fitz.Rect) -> CommentPin:
        """Translate the displayed point or end glyph, in displayed PDF points."""
        x = min(bounds.width, max(0, self.origin[0] + dx))
        y = min(bounds.height, max(0, self.origin[1] + dy))
        if self.handles is None:
            if dx == dy == 0:
                return self.pin
            return replace(self.pin, pdf_x=x, pdf_y=y)

        text = self.handles.text
        assert self.handles.ends is not None
        first, last = self.handles.ends
        end = text.locate(x, y, nearest=True)
        if end is None:
            return self.pin
        # Keep a minimum of one glyph and never exchange the handles.
        if self.side == 0:
            first = min(end, last)
        else:
            last = max(end, first)
        selection = text.select(first, last)
        if selection == self.pin.selection:
            return self.pin
        x, y = selection_anchor(selection, self.number)
        return replace(self.pin, pdf_x=max(0, x), pdf_y=max(0, y), selection=selection)


@dataclass
class TextDrag:
    start: Position
    end: Position | None = None
    selection: TextSelection | None = None


class Pan:
    """A drag started off text and will keep scrolling until release."""


@dataclass
class PointerGesture:
    """A press becomes exactly one kind of drag after crossing the threshold."""
    start: tuple[int, int]
    target: PinDrag | TextDrag | Pan | None = None
    moved: bool = False

    def advance(self, x: int, y: int, threshold: float,
                locate: Callable[[int, int], Position | None]) -> bool:
        if not self.moved:
            sx, sy = self.start
            if abs(x - sx) + abs(y - sy) <= threshold:
                return False
            # A pin or a resize grip takes priority over the text below it.
            if self.target is None:
                start = locate(sx, sy)
                self.target = TextDrag(start) if start is not None else Pan()
            self.moved = True
        return True
