"""Separate manuscript-wide numbering from page-local collision detection."""

from __future__ import annotations

from packages.review.markers import pin_radius_pt
from packages.review.record import CommentPin, sorted_pins


class PinLayout:
    """Retain only numeric coordinates for pages that have been visited."""

    def __init__(self):
        self.rows: dict[int, list[tuple[int, CommentPin]]] = {}
        self.centers: dict[str, tuple[float, float]] = {}
        self._geometry: dict[int, tuple] = {}
        self._appearance: dict[int, tuple] = {}

    def number_for(self, pin: CommentPin) -> int:
        """Use the displayed manuscript-wide number until the drag is committed."""
        for number, current in self.rows[pin.page]:
            if current is pin:
                return number
        raise ValueError("Pin is not in the current layout")

    def update(self, comments: list[CommentPin]) -> set[int]:
        # The history mutates live pins. Snapshot values, not references to
        # the old pin, and ignore text: it never affects the canvas geometry.
        rows = {}
        for number, pin in enumerate(sorted_pins(comments), 1):
            rows.setdefault(pin.page, []).append((number, pin))
        geometry = {}
        appearance = {}
        for page, entries in rows.items():
            geometry[page] = tuple(
                (p.id, p.pdf_x, p.pdf_y, pin_radius_pt(number),
                 tuple(p.selection.rects) if p.selection else None)
                for number, p in entries)
            # A restored pin can have the same persistent ID but be a new
            # Python object. The canvas must point at the live object.
            appearance[page] = tuple((number, id(p), p.color) for number, p in entries)

        changed = set()
        for page in self.rows.keys() | rows.keys():
            if self._geometry.get(page) != geometry.get(page):
                for _, pin in self.rows.get(page, ()):
                    self.centers.pop(pin.id, None)
                changed.add(page)
            elif self._appearance.get(page) != appearance.get(page):
                changed.add(page)

        self.rows, self._geometry, self._appearance = rows, geometry, appearance
        return changed
