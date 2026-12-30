"""Geometry for centering manuscript pages and limiting bitmap allocations."""

from collections.abc import Sequence
from typing import TypedDict

from packages.review.viewstate import ZOOM_LEVELS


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


def step_zoom(current: int, steps: int) -> int:
    index = ZOOM_LEVELS.index(current) + steps
    return ZOOM_LEVELS[max(0, min(index, len(ZOOM_LEVELS) - 1))]


def reading_page(layout: Sequence[PageBox], y: float) -> int:
    """A reading position in a gap belongs to the following page."""
    return next((i for i, box in enumerate(layout)
                 if box["y0"] + box["height"] > y), len(layout) - 1)


def page_at(layout: Sequence[PageBox], y: float) -> int | None:
    """A click in that same gap must never create a comment."""
    for index, box in enumerate(layout):
        if box["y0"] <= y < box["y0"] + box["height"]:
            return index
    return None


def page_jump(layout: Sequence[PageBox], target: int, width: int, left: float) -> tuple[float, float]:
    """Keep horizontal context where possible, centering a narrower target."""
    extent = max(width, max(box["width"] for box in layout))
    height = layout[-1]["y0"] + layout[-1]["height"]
    box = layout[target]
    if box["width"] < width:
        left = box["x0"] - (width - box["width"]) / 2
    else:
        left = max(box["x0"], min(left, box["x0"] + box["width"] - width))
    return left / extent, box["y0"] / max(1, height)
