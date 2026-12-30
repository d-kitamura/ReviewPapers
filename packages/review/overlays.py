"""Tk marks, their hit regions and temporary selection images for one document."""

from __future__ import annotations

import tkinter as tk

from PIL import Image, ImageTk

from packages.review import pdfview
from packages.review.manipulation import BLUE
from packages.review.markerimage import marker_image
from packages.review.markers import PIN_RADIUS_PT, pin_radius_pt
from packages.review.pagecanvas import PageCanvas
from packages.review.pinlayout import PinLayout
from packages.review.record import CommentPin, TextSelection
from packages.review.selection import pin_positions
from packages.review.viewport import Bounds, PageBox


class CommentOverlay:
    """Keep canvas IDs and photo lifetimes together, outside the saved record."""

    def __init__(self, canvas: tk.Canvas, document, scale: float):
        self.canvas = canvas
        self.doc = document
        self.scale = scale
        self.layout = PinLayout()
        self.hidden = False
        self.photos: dict[int, list[ImageTk.PhotoImage]] = {}
        self.items: dict[int, list[int]] = {}
        self.owners: dict[int, CommentPin] = {}
        self._selection_photos: list[ImageTk.PhotoImage] = []

    def update(self, comments: list[CommentPin], *, force: bool) -> set[int]:
        changed = self.layout.update(comments)
        return set(self.items) if force else changed

    def hide_pin(self, pin: CommentPin) -> None:
        for item, owner in self.owners.items():
            if owner is pin:
                self.canvas.itemconfigure(item, state="hidden")

    def clear_selection(self) -> None:
        self.canvas.delete("selection")
        self._selection_photos.clear()

    def draw_selection(self, box: PageBox, zoom: float, selection: TextSelection) -> None:
        self._draw_range(box, zoom, selection)

    def draw_drag_number(self, box: PageBox, zoom: float, pin: CommentPin, number: int) -> None:
        self._draw_number(pin, number, box["x0"] + pin.pdf_x * zoom,
                          box["y0"] + pin.pdf_y * zoom, zoom, preview=True)

    def ring(self, page: int, box: PageBox, zoom: float, pin_id: str,
             number: int, *, listed: bool) -> tuple[float, float] | None:
        """Both search and list rings are visual only. Never register a hit target."""
        self.place_page(page)
        center = self.layout.centers.get(pin_id)
        if center is None:
            return None
        x, y = box["x0"] + center[0] * zoom, box["y0"] + center[1] * zoom
        radius = self.radius(number, zoom) + round((5 if listed else 4) * self.scale)
        self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                outline=BLUE if listed else "#006DB3", width=max(2, round(2 * self.scale)),
                                tags="listed" if listed else ("search", "comment-ring"),
                                state=self._mark_state())
        return x, y

    def place_page(self, page: int) -> None:
        # Search and the comment list can jump to a page before it is drawn.
        rows = self.layout.rows.get(page)
        if rows and rows[0][1].id not in self.layout.centers:
            self.layout.centers.update(pin_positions(
                [pin for _, pin in rows], self.doc[page], first_number=rows[0][0]))

    def _mark_state(self) -> str:
        return "hidden" if self.hidden else "normal"

    def set_hidden(self, hidden: bool) -> None:
        # Reuse the current bitmaps and hit targets. Newly scrolled pages
        # inherit the same state when their canvas items are created.
        self.hidden = hidden
        for tag in ("pin", "highlight", "listed", "comment-ring"):
            self.canvas.itemconfigure(tag, state=self._mark_state())

    def sync(self, changed: set[int], pages: PageCanvas, layout: list[PageBox],
             zoom: float, draft: CommentPin | None) -> None:
        # Keep overlay lifetimes tied to the same viewport crops as the
        # manuscript. Scrolling evicts both Tk images and hit-test entries.
        for page in (self.items.keys() - pages.photos.keys()) | (changed & self.items.keys()):
            for item in self.items.pop(page):
                self.canvas.delete(item)
                # Draft highlights and numbers are visible but never clickable.
                self.owners.pop(item, None)
            self.photos.pop(page, None)

        added = (pages.photos.keys() & self.layout.rows.keys()) - self.items.keys()
        # A new selection can be the only mark on the page. Keep it in this
        # overlay pass so it survives relayout, scrolling and draft recovery.
        if draft and draft.page in pages.photos and draft.page not in self.items:
            added.add(draft.page)
        for page in sorted(added):
            self.place_page(page)
            box, clip = layout[page], pages.bounds.get(page)
            self.items[page] = []
            rows = self.layout.rows.get(page, ())
            for _, pin in rows:
                if pin.selection and not (draft and pin.id == draft.id):
                    self._draw_range(box, zoom, pin.selection, pin=pin, clip=clip)
            if draft and draft.page == page and draft.selection:
                self._draw_range(box, zoom, draft.selection, pin=draft, clip=clip, pending=True)
            for number, pin in rows:
                x, y = pdfview.pdf_point_to_canvas(*self.layout.centers[pin.id], zoom)
                pending = draft is not None and draft.id == pin.id
                self._draw_number(draft if pending else pin, number, box["x0"] + x,
                                  box["y0"] + y, zoom, pending=pending)
        if added:
            for tag in ("search", "listed", "selection", "grip"):
                self.canvas.tag_raise(tag)

    def _draw_number(self, pin: CommentPin, number: int, x: float, y: float, zoom: float,
                     *, preview: bool = False, pending: bool = False) -> None:
        radius = self.radius(number, zoom)
        tag = "selection" if preview else "pin"
        pixels = marker_image(number, pin.color, radius, BLUE if preview else None)
        photo = ImageTk.PhotoImage(pixels, master=self.canvas)
        item = self.canvas.create_image(x, y, image=photo, tags=tag, state=self._mark_state())
        if preview:
            self._selection_photos.append(photo)
        else:
            self.photos.setdefault(pin.page, []).append(photo)
            if not pending:
                self.owners[item] = pin
            self.items[pin.page].append(item)

    def radius(self, number: int, zoom: float) -> int:
        # Scale with the manuscript until the comfortable screen size (30/34
        # px at 125% DPI). Never exceed the space reserved for the PDF circle.
        radius = pin_radius_pt(number)
        return max(1, round(radius * min(zoom, 12 * self.scale / PIN_RADIUS_PT)))

    def _draw_range(self, box: PageBox, zoom: float, selection: TextSelection, *,
                    pin: CommentPin | None = None, clip: Bounds | None = None,
                    pending: bool = False) -> None:
        # Canvas rectangles have no alpha channel. Use small RGBA overlays so
        # dragging never requires rendering the PDF or copying a whole page.
        preview = pin is None
        photos = self._selection_photos if preview else self.photos.setdefault(pin.page, [])
        tag = "selection" if preview else "highlight"
        if pending:
            tag = "draft"
        color = (60, 145, 255, 85) if pin is None else (*pin.rgb, 90)
        for rect in selection.rects:
            x0, y0, x1, y1 = (round(value * zoom) for value in rect)
            # Preserve subpixel-width selections at low zoom, then clip.
            x1, y1 = max(x0 + 1, x1), max(y0 + 1, y1)
            if clip:
                x0, y0 = max(x0, clip[0]), max(y0, clip[1])
                x1, y1 = min(x1, clip[2]), min(y1, clip[3])
                if x1 <= x0 or y1 <= y0:
                    continue
            size = x1 - x0, y1 - y0
            photo = ImageTk.PhotoImage(Image.new("RGBA", size, color), master=self.canvas)
            photos.append(photo)
            item = self.canvas.create_image(box["x0"] + x0,
                                            box["y0"] + y0,
                                            anchor="nw", image=photo, tags=(tag,), state=self._mark_state())
            if pin is not None:
                if not pending:
                    self.owners[item] = pin
                self.items[pin.page].append(item)

    def comment_at(self, x: int, y: int) -> CommentPin | None:
        """Pick the topmost mark at a viewport point, using its drawn geometry."""
        if self.hidden or not self.owners:
            return None
        cx, cy = self.canvas.canvasx(x), self.canvas.canvasy(y)
        # Tk returns items from back to front. Circles sit above highlights,
        # and each highlighted line is separate so gaps stay clickable.
        for item in reversed(self.canvas.find_overlapping(cx, cy, cx, cy)):
            if item not in self.owners:
                continue
            if "pin" in self.canvas.gettags(item):
                # The transparent corners of the square image must not steal
                # clicks from text or a highlight immediately underneath.
                x0, y0, x1, y1 = self.canvas.bbox(item)
                if (cx - (x0 + x1) / 2) ** 2 + (cy - (y0 + y1) / 2) ** 2 > ((x1 - x0) / 2) ** 2:
                    continue
            return self.owners[item]
        return None
