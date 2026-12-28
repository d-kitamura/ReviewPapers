"""PyMuPDF(fitz) を使ったPDFページ描画とクリック座標⇔PDF座標の変換。

表示向きのPDF座標とTk Canvasはどちらも左上原点・y下向き。zoom は1ptあたりのピクセル数。
クリック位置は canvasx / canvasy でスクロールを反映し、対象ページの左上を引いてから
canvas_to_pdf_point に渡す。コメントやハイライトは原稿画像のキャッシュに含めない。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

import fitz
from PIL import Image

from packages.review.viewport import Bounds, PageBox

# Count packed RGB bytes, not Pillow objects (which may use four bytes per
# pixel). Leave about 20 MB of the target for ONE native display list.
MAX_PAGES = 20
MAX_RGB_BYTES = 80_000_000
MAX_PAGE_PIXELS = 6_000_000
MAX_FULL_ZOOM = 150


def open_pdf(path: str | bytes) -> fitz.Document:
    if isinstance(path, bytes):
        return fitz.open(stream=path, filetype="pdf")
    return fitz.open(path)


@dataclass(frozen=True)
class Bitmap:
    """Only the manuscript is cached. Tk owns the visible copy and overlays."""
    bounds: Bounds
    x: int
    y: int
    size: tuple[int, int]
    rgb: bytes

    def image(self) -> Image.Image:
        return Image.frombytes("RGB", self.size, self.rgb)


def _rasterize(display: fitz.DisplayList, zoom: float, pixels: Bounds) -> Bitmap:
    matrix = fitz.Matrix(zoom, zoom)
    pix = display.get_pixmap(matrix=matrix, clip=fitz.Rect(pixels) / matrix,
                             colorspace=fitz.csRGB, alpha=False)
    # The requested bounds drive clipping. MuPDF rounds outwards, so the
    # actual pixel origin (not the requested corner) positions the image.
    return Bitmap(pixels, pix.x, pix.y, (pix.width, pix.height), pix.samples)


def render_region(doc: fitz.Document, page_number: int, zoom: float,
                  pixels: Bounds) -> tuple[int, int, Image.Image]:
    """Render a single region without retaining any state."""
    bitmap = _rasterize(doc[page_number].get_displaylist(), zoom, pixels)
    return bitmap.x, bitmap.y, bitmap.image()


class PageCache:
    """Tk-thread cache for the immutable PDF in a single review session."""

    def __init__(self, doc: fitz.Document):
        self._doc = doc
        self._zoom: float | None = None
        self._images: OrderedDict[int, Bitmap] = OrderedDict()
        self._bytes = 0
        self._commands: tuple[int, fitz.DisplayList] | None = None

    def clear(self) -> None:
        self._commands = None
        self._images.clear()
        self._bytes = 0

    def retain_visible(self, visible: set[int]) -> None:
        # PyMuPDF exposes no byte count for a DisplayList. Drop it as soon
        # as its partial page leaves the viewport, even on a cache hit.
        if self._commands is not None and self._commands[0] not in visible:
            self._commands = None

    def _remember(self, page: int, bitmap: Bitmap) -> None:
        cost = len(bitmap.rgb)
        if cost > MAX_RGB_BYTES:
            return
        # Only misses reach this point. Keep the most recently viewed pages.
        while len(self._images) >= MAX_PAGES or self._bytes + cost > MAX_RGB_BYTES:
            _, oldest = self._images.popitem(last=False)
            self._bytes -= len(oldest.rgb)
        self._images[page] = bitmap
        self._bytes += cost

    def render(self, page: int, box: PageBox, clip: Bounds, zoom: float,
               zoom_percent: int) -> Bitmap:
        if self._zoom != zoom:
            # A width change alters the actual pixel scale even at 100%.
            # The page's vector commands are independent of that scale.
            self._images.clear()
            self._bytes = 0
            self._zoom = zoom

        if page in self._images:
            self._images.move_to_end(page)
            return self._images[page]

        width, height = box["width"], box["height"]
        full = (0, 0, width, height)
        reuse = self._commands is not None and self._commands[0] == page
        if not reuse:
            # Release the previous native allocation before parsing another.
            self._commands = None
            self._commands = (page, self._doc[page].get_displaylist())

        # The first sliver of an approaching page should be cheap. On the
        # next miss, or when jumping straight into most of a page, finish
        # it once. Large sheets and high zoom keep the viewport crop.
        area = width * height
        eligible = zoom_percent <= MAX_FULL_ZOOM and area <= MAX_PAGE_PIXELS
        requested = (clip[2] - clip[0]) * (clip[3] - clip[1])
        if eligible and (reuse or requested * 2 >= area):
            clip = full
        bitmap = _rasterize(self._commands[1], zoom, clip)
        if clip == full:
            self._commands = None
            if eligible:
                self._remember(page, bitmap)
        return bitmap


def page_size_pt(doc: fitz.Document, page_number: int) -> tuple[float, float]:
    page = doc[page_number]
    return page.rect.width, page.rect.height


def canvas_to_pdf_point(canvas_x: float, canvas_y: float, zoom: float) -> tuple[float, float]:
    return canvas_x / zoom, canvas_y / zoom


def pdf_point_to_canvas(pdf_x: float, pdf_y: float, zoom: float) -> tuple[float, float]:
    return pdf_x * zoom, pdf_y * zoom
