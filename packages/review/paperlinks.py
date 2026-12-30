"""Rebuild internal manuscript links in PDF coordinates after pagination."""

from __future__ import annotations

from dataclasses import dataclass
import math

import fitz

from packages.review.cancellation import checkpoint
from packages.review.errors import UserError

m = fitz.mupdf
_COUNTS = {"XYZ": 3, "Fit": 0, "FitH": 1, "FitV": 1, "FitR": 4,
           "FitB": 0, "FitBH": 1, "FitBV": 1}
_SWAP = {"FitH": "FitV", "FitV": "FitH", "FitBH": "FitBV", "FitBV": "FitBH"}


@dataclass(frozen=True)
class Destination:
    page: int
    mode: str
    args: tuple[float | None, ...]

    def mapped(self, matrix: fitz.Matrix) -> Destination:
        """Map raw PDF coordinates, preserving null (keep current position)."""
        mode, args = self.mode, self.args
        if mode == "FitR":
            return Destination(self.page, mode, tuple(fitz.Rect(args) * matrix))
        if not args:
            return self

        # PDF page rotations are multiples of 90 degrees. A quarter turn
        # swaps both the constrained axis and the FitH / FitV display mode.
        swap = matrix.a == 0

        def x(value):
            if value is None:
                return None
            return value * matrix.b + matrix.f if swap else value * matrix.a + matrix.e

        def y(value):
            if value is None:
                return None
            return value * matrix.c + matrix.e if swap else value * matrix.d + matrix.f

        if mode == "XYZ":
            left, top, zoom = args
            coords = (y(top), x(left)) if swap else (x(left), y(top))
            return Destination(self.page, mode, (*coords, zoom))
        value = y(args[0]) if mode.endswith("H") else x(args[0])
        return Destination(self.page, _SWAP[mode] if swap else mode, (value,))


@dataclass(frozen=True)
class PaperLink:
    rect: fitz.Rect
    target: Destination | str
    flags: int


def _destination(pdf, dest, pages: dict[int, int]) -> Destination:
    # Lookup keeps the distinction between PDF names (/Dests) and strings
    # (/Names/Dests). Some producers put both dictionaries in one document.
    if m.pdf_is_string(dest):
        named = m.pdf_lookup_name(pdf, m.pdf_new_name("Dests"), dest)
        dest = m.pdf_lookup_dest(pdf, dest) if m.pdf_is_null(named) else named
    elif m.pdf_is_name(dest):
        named = m.pdf_lookup_dest(pdf, dest)
        if m.pdf_is_null(named):
            key = m.pdf_new_text_string(m.pdf_to_name(dest))
            named = m.pdf_lookup_name(pdf, m.pdf_new_name("Dests"), key)
        dest = named
    if m.pdf_is_dict(dest):
        dest = m.pdf_dict_gets(dest, "D")
    if not m.pdf_is_array(dest) or m.pdf_array_len(dest) < 2:
        raise ValueError("unresolved destination")
    ref = m.pdf_array_get(dest, 0)
    page = pages.get(m.pdf_to_num(ref))
    mode = m.pdf_to_name(m.pdf_array_get(dest, 1))
    if page is None or mode not in _COUNTS or m.pdf_array_len(dest) != 2 + _COUNTS[mode]:
        raise ValueError("invalid page, mode or operand count")
    args = []
    for index in range(_COUNTS[mode]):
        value = m.pdf_array_get(dest, index + 2)
        if m.pdf_is_null(value) and mode != "FitR":
            args.append(None)
        elif m.pdf_is_number(value) and math.isfinite(number := m.pdf_to_real(value)):
            args.append(number)
        else:
            raise ValueError("invalid coordinate")
    if mode == "FitR" and fitz.Rect(args).is_empty:
        raise ValueError("empty destination")
    return Destination(page, mode, tuple(args))


def collect(source: fitz.Document, *, two_up: bool) -> dict[int, list[PaperLink]]:
    """Read before bake / insert_pdf, which can discard Fit and named links."""
    pdf = m.pdf_document_from_fz_document(source.this)
    # Resolve page references once, independent of string page numbers in
    # get_links() for Fit views. A manuscript may have thousands of pages.
    pages = {}
    for i in range(len(source)):
        checkpoint()
        pages[source.page_xref(i)] = i
    links = {}
    for i in range(len(source)):
        checkpoint()
        page = m.pdf_lookup_page_obj(pdf, i)
        annots = m.pdf_dict_gets(page, "Annots")
        omit = []
        for j in range(m.pdf_array_len(annots)):
            checkpoint()
            annot = m.pdf_array_get(annots, j)
            if m.pdf_to_name(m.pdf_dict_gets(annot, "Subtype")) != "Link":
                continue
            action = m.pdf_dict_gets(annot, "A")
            kind = m.pdf_to_name(m.pdf_dict_gets(action, "S"))
            dest = m.pdf_dict_gets(annot, "Dest")
            try:
                if kind == "GoTo" or not m.pdf_is_null(dest):
                    if m.pdf_is_null(dest):
                        dest = m.pdf_dict_gets(action, "D")
                    target = _destination(pdf, dest, pages)
                elif two_up and kind == "URI":
                    target = m.pdf_to_text_string(m.pdf_dict_gets(action, "URI"))
                else:
                    continue
                rect = fitz.Rect(m.pdf_to_rect(m.pdf_dict_gets(annot, "Rect"))).normalize()
                if rect.is_empty or rect.is_infinite:
                    raise ValueError("invalid link rectangle")
            except (ValueError, TypeError, RuntimeError) as exc:
                raise UserError(
                    f"原稿の {i + 1} ページに移動先を読み取れないリンクがあります。"
                    "原稿のコピーでリンク先を修正するか、リンクを削除してから発行してください。") from exc
            flags = m.pdf_to_int(m.pdf_dict_gets(annot, "F"))
            links.setdefault(i, []).append(PaperLink(rect, target, flags))
            omit.append(j)
        if omit and not two_up:
            # Only edit the private source copy. Keep insert_pdf's handling
            # of other links, widgets and annotations in the legacy layout.
            remaining = m.pdf_copy_array(annots)
            for j in reversed(omit):
                m.pdf_array_delete(remaining, j)
            m.pdf_dict_puts(page, "Annots", remaining)
    return links


def _action(pdf, link, target: Destination | str, first: list[int]) -> None:
    action = m.pdf_dict_puts_dict(link, "A", 2)
    if isinstance(target, str):
        m.pdf_dict_puts(action, "S", m.pdf_new_name("URI"))
        m.pdf_dict_puts(action, "URI", m.pdf_new_text_string(target))
        return
    m.pdf_dict_puts(action, "S", m.pdf_new_name("GoTo"))
    dest = m.pdf_new_array(pdf, 2 + len(target.args))
    m.pdf_array_push(dest, m.pdf_lookup_page_obj(pdf, first[target.page]))
    m.pdf_array_push_name(dest, target.mode)
    for value in target.args:
        if value is None:
            m.pdf_array_push(dest, m.PdfObj())
        else:
            m.pdf_array_push_real(dest, value)
    m.pdf_dict_puts(action, "D", dest)


def restore(links: dict[int, list[PaperLink]], source: fitz.Document, output: fitz.Document,
            sections: list[list[int]], placements: list[fitz.Matrix], *, two_up: bool) -> None:
    """Target the first sheet of each original, never an inserted comment page."""
    if not links:
        return
    pdf = m.pdf_document_from_fz_document(output.this)
    first = []
    matrices = []
    frames = []
    index = 0
    for original, section in enumerate(sections):
        checkpoint()
        first.append(index)
        index += len(section)
        if two_up:
            # Include /Rotate, CropBox origin and UserUnit on the *target*
            # manuscript. Destination arrays and annotation rectangles both
            # use bottom-left PDF space, not get_links()'s mixed coordinates.
            ctm = m.FzMatrix()
            paper = source[original]
            m.pdf_page_transform(m.pdf_page_from_fz_page(paper.this), m.FzRect(0), ctm)
            placement = placements[original] * ~output[first[-1]].transformation_matrix
            matrices.append(fitz.Matrix(ctm) * placement)
            frames.append(paper.rect * placement)

    for original, entries in links.items():
        sheets = sections[original] if two_up else [first[original]]
        for sheet in sheets:
            checkpoint()
            page = m.pdf_lookup_page_obj(pdf, sheet)
            current = m.pdf_dict_gets(page, "Annots")
            annotations = m.pdf_new_array(pdf, len(entries) + m.pdf_array_len(current))
            for item in entries:
                checkpoint()
                rect, dest = item.rect, item.target
                if two_up:
                    rect = (rect * matrices[original]) & frames[original]
                    if rect.is_empty:
                        continue
                    if isinstance(dest, Destination):
                        dest = dest.mapped(matrices[dest.page])
                link = m.pdf_new_dict(pdf, 6)
                m.pdf_dict_puts(link, "Type", m.pdf_new_name("Annot"))
                m.pdf_dict_puts(link, "Subtype", m.pdf_new_name("Link"))
                m.pdf_dict_puts(link, "Rect", m.pdf_new_rect(pdf, m.FzRect(*rect)))
                m.pdf_dict_puts(link, "F", m.pdf_new_int(item.flags))
                border = m.pdf_new_array(pdf, 3)
                for _ in range(3):
                    m.pdf_array_push_int(border, 0)
                m.pdf_dict_puts(link, "Border", border)
                _action(pdf, link, dest, first)
                m.pdf_array_push(annotations, m.pdf_add_object(pdf, link))
            for j in range(m.pdf_array_len(current)):
                m.pdf_array_push(annotations, m.pdf_array_get(current, j))
            m.pdf_dict_puts(page, "Annots", annotations)
