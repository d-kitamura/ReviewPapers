"""Tk image ownership for the visible part of one manuscript."""

from __future__ import annotations

from collections.abc import Sequence
import tkinter as tk

from PIL import ImageTk

from packages.review.pdfview import PageCache
from packages.review.viewport import Bounds, PageBox, crop


class PageCanvas:
    def __init__(self, canvas: tk.Canvas, document):
        self.canvas = canvas
        self._cache = PageCache(document)
        self.photos: dict[int, ImageTk.PhotoImage] = {}
        self.bounds: dict[int, Bounds] = {}

    def reset(self) -> None:
        """Forget the deleted canvas items but retain the PDF and RGB cache."""
        self.photos.clear()
        self.bounds.clear()

    def close(self) -> None:
        self.reset()
        self._cache.clear()

    def render(self, layout: Sequence[PageBox], zoom: float, zoom_percent: int) -> set[int]:
        """Return pages needing new overlays. Evicted pages no longer have a photo."""
        updated = set()
        # Bound the bitmap size in BOTH directions, including on a large
        # monitor at 400%. The margin lets small scrolls reuse the last crop.
        left, top = int(self.canvas.canvasx(0)), int(self.canvas.canvasy(0))
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        visible = {i for i, box in enumerate(layout)
                   if box["y0"] + box["height"] >= top - height / 2
                   and box["y0"] <= top + height * 1.5}
        self._cache.retain_visible(visible)
        for i in self.photos.keys() - visible:
            self.canvas.delete(f"page-{i}")
            del self.photos[i], self.bounds[i]
        for i in sorted(visible):
            box = layout[i]
            clip = crop(box, (left, top, width, height), self.bounds.get(i))
            if clip is None:
                continue
            bitmap = self._cache.render(i, box, clip, zoom, zoom_percent)
            self.canvas.delete(f"page-{i}")
            self.photos[i] = ImageTk.PhotoImage(bitmap.image(), master=self.canvas)
            self.bounds[i] = bitmap.bounds
            updated.add(i)
            item = self.canvas.create_image(box["x0"] + bitmap.x, box["y0"] + bitmap.y,
                                            anchor="nw", image=self.photos[i], tags=(f"page-{i}",))
            self.canvas.tag_lower(item)
        return updated
