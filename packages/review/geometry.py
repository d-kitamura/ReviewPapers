"""Coordinate conversions shared by manuscript display, search and PDF export."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import math

import fitz

from packages.review.errors import UserError


def display_matrix(page: fitz.Page) -> fitz.Matrix:
    """Rotate MuPDF's extracted text boxes (already measured in physical pt).

    Page.rotation_matrix uses the *unscaled* CropBox for its translation.
    The rendered page dimensions include UserUnit. Never scale glyphs twice.
    """
    angle = page.rotation
    matrix = fitz.Matrix(angle)
    if angle in (90, 180):
        matrix.e = page.rect.width
    if angle in (180, 270):
        matrix.f = page.rect.height
    return matrix


def user_unit(page: fitz.Page) -> float:
    doc = page.parent
    kind, raw = doc.xref_get_key(page.xref, "UserUnit")
    if kind == "null":
        return 1.0
    if kind == "xref":
        raw = doc.xref_object(int(raw.split()[0]))
    try:
        unit = float(raw)
        if math.isfinite(unit) and 0 < unit <= 75000 and not page.rect.is_empty:
            return unit
    except ValueError:
        pass
    raise UserError(f"原稿のp. {page.number + 1}の座標単位が不正です。原稿を確認してください。")


@dataclass(frozen=True)
class PaperTransform:
    """Map displayed physical points to one target page's drawing space."""
    matrix: fitz.Matrix
    scale: float
    digit_rotation: int = 0


@contextmanager
def drawing_space(page: fitz.Page, placement: fitz.Matrix, *, two_up: bool):
    """Use a common frame for shapes, text, link rectangles and destinations.

    PyMuPDF uses different CropBox offsets for shape and text insertion on
    rotated pages and does not scale rectangle widths by UserUnit. Work on
    the output page only, in unrotated single-unit space, then restore both
    keys. Existing content, widgets and annotations keep their PDF coordinates.
    """
    if two_up:
        yield PaperTransform(placement, placement.a)
        return

    unit = user_unit(page)
    angle = page.rotation
    inverse = ~display_matrix(page) * fitz.Matrix(1 / unit, 1 / unit)
    doc = page.parent
    raw = doc.xref_get_key(page.xref, "UserUnit")[1]
    try:
        if angle:
            page.set_rotation(0)
        if unit != 1:
            doc.xref_set_key(page.xref, "UserUnit", "1")
        yield PaperTransform(inverse, 1 / unit, angle)
    finally:
        if unit != 1:
            doc.xref_set_key(page.xref, "UserUnit", raw)
        if angle:
            page.set_rotation(angle)
