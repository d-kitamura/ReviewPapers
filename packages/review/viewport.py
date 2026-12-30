"""Geometry for centering manuscript pages and limiting bitmap allocations."""

from collections.abc import Sequence
from typing import TypedDict


class PageBox(TypedDict):
    x0: int
    y0: int
    width: int
    height: int


Bounds = tuple[int, int, int, int]  # left, top, right, bottom in page pixels


def arrange(sizes: Sequence[tuple[float, float]], width: int, zoom_percent: int,
            gap: int) -> tuple[list[PageBox], float, int, int]:
    """Use the widest page as the basis for zoom, preserving mixed paper sizes."""
    pages: list[PageBox] = []
    scaled_width = round((width - 2) * zoom_percent / 100)
    extent = max(width, scaled_width)
    zoom = scaled_width / max(w for w, h in sizes)
    top = 0
    for w, h in sizes:
        page_width, height = round(w * zoom), round(h * zoom)
        pages.append({"x0": (extent - page_width) // 2, "y0": top,
                      "width": page_width, "height": height})
        top += height + gap
    total_height = top - gap
    return pages, zoom, extent, total_height


def crop(box: PageBox, viewport: tuple[int, int, int, int], cached: Bounds | None) -> Bounds | None:
    """Render a half-screen margin, skipping cached or fully off-screen areas."""
    left, top, width, height = viewport
    x, y = left - box["x0"], top - box["y0"]
    if cached is not None:
        x0, y0, x1, y1 = cached
        if (x0 <= max(0, x) and y0 <= max(0, y)
                and x1 >= min(box["width"], x + width)
                and y1 >= min(box["height"], y + height)):
            return None
    clip = (max(0, x - width // 2), max(0, y - height // 2),
            min(box["width"], x + width + width // 2),
            min(box["height"], y + height + height // 2))
    return clip if clip[2] > clip[0] and clip[3] > clip[1] else None
