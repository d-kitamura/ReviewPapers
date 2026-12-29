"""Assemble a linked PDF, keeping temporary page order separate from final destinations."""

from __future__ import annotations

from itertools import groupby
import os

import fitz

from packages.review import pdfchecks, pdfdraw, pdfhighlight, pdflayers, pdfview
from packages.review.cancellation import checkpoint
from packages.review.errors import UserError
from packages.review.geometry import drawing_space
from packages.review.pdfcompose import (
    A4_H, A4_W, MARGIN, ExportProgress, PreparedComments, ProgressCallback,
    paginate, prepare_comments, range_label,
)
from packages.review.record import ReviewRecord, sorted_pins
from packages.review.selection import pin_positions

# Keep the public imports used by existing exporters and their UI stable.
from packages.review.markers import PIN_RADIUS_PT as PIN_RADIUS
from packages.review.pdfcompose import FormulaIssue, LIST_HEIGHT, LIST_TOP, number_label
from packages.review.pdfdraw import HIGHLIGHT_FILL_OPACITY, LINK_VIEW_PADDING, PIN_FILL_OPACITY


def _add_bookmarks(toc: list, first_page: int, page_label: str,
                   count: int, ranges: list[str]) -> None:
    """Use final, 1-based listing pages. Repeated parts count as one comment."""
    if not count:
        return

    def add(level: int, label: str, page: int) -> None:
        toc.append([level, label, page,
                    {"kind": fitz.LINK_GOTO, "to": fitz.Point(0, 0), "zoom": 0}])

    add(1, f"{page_label}（{count}件）", first_page)
    if len(ranges) > 1:
        for i, numbers in enumerate(ranges):
            add(2, f"一覧 {i + 1} / {len(ranges)}　{numbers}", first_page + i)


def _fit_left(bounds: fitz.Rect) -> fitz.Matrix:
    """Map displayed manuscript points to the left half without distortion."""
    scale = min(A4_W / bounds.width, A4_H / bounds.height)
    return fitz.Matrix(scale, 0, 0, scale, (A4_W - bounds.width * scale) / 2,
                       (A4_H - bounds.height * scale) / 2)


def _copy_paper_links(source: fitz.Document, doc: fitz.Document,
                      sections: list[list[int]], placements: list[fitz.Matrix]) -> None:
    """Form XObjects do not carry links. Remap after every sheet is known."""
    for original, sheets in enumerate(sections):
        checkpoint()
        for link in source[original].get_links():
            if "from" not in link:
                continue
            rect = (link["from"] & source[original].rect) * placements[original]
            if rect.is_empty:
                continue
            if link["kind"] == fitz.LINK_URI:
                action = {"kind": fitz.LINK_URI, "uri": link["uri"]}
            elif (link["kind"] in (fitz.LINK_GOTO, fitz.LINK_NAMED)
                  and 0 <= link.get("page", -1) < len(sections)):
                dest = link["page"]
                point = link.get("to", fitz.Point()) * placements[dest]
                action = {"kind": fitz.LINK_GOTO, "page": sections[dest][0], "to": point,
                          "zoom": link.get("zoom", 0)}
            else:
                continue
            for index in sheets:
                doc[index].insert_link({"from": rect, **action})


def generate_comment_pdf(record: ReviewRecord, pdf_path: str | bytes, output_path: str,
                         title: str, comment_title: str = "コメント一覧", *,
                         two_up: bool = True, prepared: PreparedComments | None = None,
                         progress: ProgressCallback | None = None) -> None:
    """Publish side by side by default, or insert separate legacy list pages."""
    if prepared is None:
        prepared = prepare_comments(record, progress)
    if progress:
        progress(ExportProgress("原稿を読み込み中…"))
    checkpoint()
    with pdfview.open_pdf(pdf_path) as source, fitz.open() as doc:
        layered = pdflayers.check_source(source, two_up=two_up)
        groups = {}
        numbered = enumerate(sorted_pins(record.comments), 1)
        for original, group in groupby(numbered, key=lambda entry: entry[1].page):
            if not 0 <= original < len(source):
                raise UserError("コメントに対応する原稿ページがありません。")
            groups[original] = list(group)

        if two_up:
            # Preserve visible annotation and form appearances in the review
            # copy. This document lives in memory and is never saved in place.
            if source.has_annots() or source.is_form_pdf:
                source.bake()
        else:
            # Copy together to keep original manuscript links and annotations.
            doc.insert_pdf(source, final=0 if layered else 1)

        layers = pdfhighlight.create_layers(doc, len(record.comments)) if two_up else {}
        sections = []
        placements = []
        toc = []
        output_pages = 0
        # Page numbers here refer to the final file, not the temporary append order.
        check_rows: dict[int, list[tuple[int, float]]] = {}
        navigation: list[pdfdraw.ListingNav] = []
        offset = A4_W if two_up else 0
        for original, paper in enumerate(source):
            if progress:
                # Count original pages, including unmarked ones, not continuation sheets.
                progress(ExportProgress("原稿ページを作成中", original + 1, len(source), "原稿"))
            checkpoint()
            entries = groups.get(original, [])
            positions = (pin_positions([pin for _, pin in entries], paper, first_number=entries[0][0])
                         if entries else {})
            targets = {}
            local_by_sheet = {}
            sheets = []
            placement = _fit_left(paper.rect) if two_up else fitz.Identity
            placements.append(placement)
            # A page without comments still occupies exactly one sheet.
            lists = list(paginate(entries, prepared)) if entries else ([[]] if two_up else [])
            page_label = f"p. {original + 1}"
            ranges = [range_label(items[0].number, items[-1].number) for items in lists if items]
            # In the legacy layout each original precedes its own first listing.
            first_list = output_pages + (0 if two_up else 1)
            _add_bookmarks(toc, first_list + 1, page_label, len(entries), ranges)
            for index, listing in enumerate(lists):
                checkpoint()
                page = doc.new_page(width=offset + A4_W, height=A4_H)
                if two_up:
                    pdfdraw.place_paper(page, paper, placement, listing)
                pdfdraw.draw_heading(page, offset, title, comment_title, page_label, len(entries),
                              ranges, index, two_up and len(listing) < len(entries))
                # Link insertion reads the destination page's current transform.
                # Use the same drawing space for both directions of the jump.
                with drawing_space(page if two_up else doc[original], placement, two_up=two_up) as target:
                    local_by_sheet[page.number] = pdfdraw.draw_listing(
                        page, listing, offset, original, target.matrix, positions, targets, layers)
                # A long comment has a single completion state on its first sheet.
                rows = [(entry.number, entry.y) for entry in listing if entry.first_part]
                if rows:
                    check_rows[first_list + index] = rows
                if listing:
                    navigation.append(pdfdraw.ListingNav(first_list + index, original, ranges[index],
                                                  listing[-1].bottom))
                sheets.append(page.number)

            # A local continuation takes priority over jumping to part one.
            # Remote comments always navigate to their first sheet.
            for index in sheets if two_up else [original]:
                checkpoint()
                target_page = doc[index]
                with drawing_space(target_page, placement, two_up=two_up) as transform:
                    pdfdraw.mark_original(target_page, entries, positions, targets, transform,
                                   local_by_sheet.get(index, {}))
            sections.append(sheets if two_up else [original, *sheets])
            output_pages += len(sections[-1])

        if progress:
            progress(ExportProgress("リンクとチェック欄を作成中…"))
        checkpoint()
        if two_up:
            _copy_paper_links(source, doc, sections, placements)
        elif record.comments:
            pdfchecks.interleave(doc, [index for section in sections for index in section])
        if layered:
            pdflayers.transfer(source, doc)
        # Both layout modes now use final page numbers for links and form fields.
        pdfdraw.draw_navigation(doc, navigation, offset)
        pdfchecks.add_boxes(doc, check_rows, MARGIN)
        # set_toc expects the final page order, after legacy pages were interleaved.
        if toc:
            doc.set_toc(toc)
        output_dir = os.path.dirname(output_path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
        if progress:
            progress(ExportProgress("PDFを保存中…"))
        checkpoint()
        # Equal OCG dictionaries can represent independent controls. Never
        # merge them when importing a layered manuscript for another review.
        doc.save(output_path, garbage=2 if layered else 4, deflate=True)
