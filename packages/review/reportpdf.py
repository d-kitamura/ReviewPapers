"""Create linked review PDFs with rendered mathematics and copyable TeX source."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import groupby
import os
from pathlib import Path
import sys
from typing import Optional

import fitz

from packages.review import pdfhighlight, pdfview, texrender
from packages.review.record import CommentPin, ReviewRecord, sorted_pins
from packages.review.selection import PIN_RADIUS_PT, pin_positions

A4_W, A4_H = 595, 842
MARGIN = 36
FONT_SIZE = 9
CODE_FONT_SIZE = 7.5
SMALL_FONT_SIZE = 8
TITLE_FONT_SIZE = 13
LINE_HEIGHT = 15
CODE_LINE_HEIGHT = 11
SOURCE_LABEL_HEIGHT = 17
SOURCE_PADDING = 12
COMMENT_GAP = 14
LIST_TOP = 83
LIST_BOTTOM = A4_H - MARGIN
LIST_HEIGHT = LIST_BOTTOM - LIST_TOP
TEXT_INSET = 24
LIST_WIDTH = A4_W - 2 * MARGIN - TEXT_INSET
PIN_RADIUS = PIN_RADIUS_PT
PIN_FILL_OPACITY = 0.5
HIGHLIGHT_FILL_OPACITY = 0.35
LINK_VIEW_PADDING = 6

_C_BLACK = (0, 0, 0)
_C_MUTED = (0.3, 0.38, 0.45)
_C_RULE = (0.81, 0.86, 0.89)
_C_CODE_BG = (0.95, 0.95, 0.95)
_C_CODE_BORDER = (0.78, 0.78, 0.78)
_C_ERROR = (0.7, 0.05, 0.08)
_FONT_NAME = "JaFont"


def _find_japanese_font() -> Optional[str]:
    # Keep PDF text independent of optional Windows language packs.
    if getattr(sys, "frozen", False):
        bundled = Path(sys._MEIPASS) / "HaranoAjiGothic-Regular.otf"
        if bundled.is_file():
            return str(bundled)
    candidates = [
        r"C:\Windows\Fonts\meiryo.ttc",
        r"C:\Windows\Fonts\YuGothR.ttc",
        r"C:\Windows\Fonts\YuGothM.ttc",
        r"C:\Windows\Fonts\msgothic.ttc",
    ]
    return next((path for path in candidates if os.path.exists(path)), None)


_FONT_FILE = _find_japanese_font()


def _text(page: fitz.Page, x: float, y: float, text: str,
          fontsize: float = FONT_SIZE, color: tuple = _C_BLACK, *, rotate: int = 0) -> None:
    options: dict = {"fontsize": fontsize, "color": color, "rotate": rotate}
    if _FONT_FILE:
        options.update({"fontname": _FONT_NAME, "fontfile": _FONT_FILE})
    else:
        options["fontname"] = "helv"
    page.insert_text(fitz.Point(x, y), text, **options)


def _code_text(page: fitz.Page, x: float, y: float, text: str) -> None:
    page.insert_text(
        fitz.Point(x, y), text, fontsize=CODE_FONT_SIZE,
        fontname="cour", color=_C_BLACK)


def _character_width(character: str, fontsize: float = FONT_SIZE) -> float:
    if character == "\t":
        return fontsize * 2
    if character.isspace():
        return fontsize * 0.42
    return fontsize * (0.56 if ord(character) < 128 else 1.0)


def _append_text_run(runs: list[dict], character: str, width: float) -> None:
    if runs and runs[-1]["kind"] == "text":
        runs[-1]["value"] += character
        runs[-1]["width"] += width
    else:
        runs.append({"kind": "text", "value": character, "width": width,
                     "height": LINE_HEIGHT})


def _formula_run(source: str, maximum_width: float) -> dict:
    try:
        artifact = texrender.render_formula(source)
        scale = min(1.0, maximum_width / artifact.width, (LIST_HEIGHT - 8) / artifact.height)
        return {
            "kind": "formula",
            "value": artifact,
            "width": artifact.width * scale,
            "height": artifact.height * scale,
        }
    except Exception as exc:  # one malformed formula must not abort PDF publication
        message = f"[TeXエラー: {exc}] {source}"
        return {"kind": "error", "value": message, "width": maximum_width,
                "height": LINE_HEIGHT}


def _plain_text_blocks(text: str, maximum_width: float) -> list[dict]:
    blocks: list[dict] = []
    runs: list[dict] = []
    line_width = 0.0

    def flush(force: bool = False) -> None:
        nonlocal runs, line_width
        if runs or force:
            blocks.append({"kind": "line", "runs": runs,
                           "height": max([LINE_HEIGHT] + [run["height"] for run in runs])})
        runs = []
        line_width = 0.0

    for character in text.replace(r"\$", "$"):
        if character == "\n":
            flush(force=True)
            continue
        width = _character_width(character)
        if runs and line_width + width > maximum_width:
            flush()
        _append_text_run(runs, character, width)
        line_width += width
    flush()
    return blocks


def _build_comment_blocks(comment: str, maximum_width: float) -> tuple[list[dict], list[str]]:
    """Build drawable blocks; return raw formula sources separately for tests/export."""
    try:
        segments = texrender.parse_comment(comment)
    except Exception as exc:
        blocks = _plain_text_blocks(comment, maximum_width)
        error_blocks = _plain_text_blocks(f"TeXエラー: {exc}", maximum_width)
        for block in error_blocks:
            block["color"] = _C_ERROR
        return blocks + error_blocks, []

    blocks: list[dict] = []
    current_runs: list[dict] = []
    current_width = 0.0

    def flush_line(force: bool = False) -> None:
        nonlocal current_runs, current_width
        if current_runs or force:
            blocks.append({
                "kind": "line",
                "runs": current_runs,
                "height": max([LINE_HEIGHT] + [run["height"] for run in current_runs]),
            })
        current_runs = []
        current_width = 0.0

    for segment in segments:
        if segment.kind == "text":
            for character in segment.source.replace(r"\$", "$"):
                if character == "\n":
                    flush_line(force=True)
                    continue
                width = _character_width(character)
                if current_runs and current_width + width > maximum_width:
                    flush_line()
                _append_text_run(current_runs, character, width)
                current_width += width
            continue

        formula = _formula_run(segment.source, maximum_width)
        if segment.kind == "display_math":
            flush_line()
            blocks.append({"kind": "display", "run": formula,
                           "height": max(LINE_HEIGHT, formula["height"]) + 8})
            continue
        if current_runs and current_width + formula["width"] > maximum_width:
            flush_line()
        current_runs.append(formula)
        current_width += formula["width"]
    flush_line()

    sources = [segment.source for segment in segments if segment.kind != "text"]
    if sources:
        chars_per_line = max(20, int((maximum_width - SOURCE_PADDING) / (CODE_FONT_SIZE * 0.60)))
        code_lines: list[str] = []
        for source_index, source in enumerate(sources):
            if source_index:
                code_lines.append("")
            for original_line in source.splitlines() or [""]:
                if not original_line:
                    code_lines.append("")
                else:
                    code_lines.extend(
                        original_line[index:index + chars_per_line]
                        for index in range(0, len(original_line), chars_per_line))
        blocks.append({
            "kind": "source_box",
            "lines": code_lines,
            "height": len(code_lines) * CODE_LINE_HEIGHT + SOURCE_PADDING,
        })
    return blocks, sources


def _draw_formula(page: fitz.Page, x: float, y: float, run: dict) -> None:
    if run["kind"] == "error":
        _text(page, x, y + FONT_SIZE + 1, run["value"], color=_C_ERROR)
        return
    artifact = run["value"]
    rect = fitz.Rect(x, y, x + run["width"], y + run["height"])
    with fitz.open(artifact.pdf_path) as formula_document:
        page.show_pdf_page(rect, formula_document, 0, keep_proportion=True, overlay=True)


def _draw_blocks(page: fitz.Page, x: float, y: float,
                 maximum_width: float, blocks: list[dict]) -> float:
    for block in blocks:
        kind = block["kind"]
        if kind == "line":
            line_height = block["height"]
            cursor_x = x
            for run in block["runs"]:
                if run["kind"] == "text":
                    baseline = y + (line_height + FONT_SIZE) / 2 - 1
                    _text(page, cursor_x, baseline, run["value"],
                          color=block.get("color", _C_BLACK))
                else:
                    formula_y = y + (line_height - run["height"]) / 2
                    _draw_formula(page, cursor_x, formula_y, run)
                cursor_x += run["width"]
            y += line_height
        elif kind == "display":
            run = block["run"]
            formula_x = x + max(0, (maximum_width - run["width"]) / 2)
            _draw_formula(page, formula_x, y + 4, run)
            y += block["height"]
        elif kind == "source_label":
            _text(page, x, y + FONT_SIZE + 1, "TeXソース（コピー用）:",
                  fontsize=SMALL_FONT_SIZE)
            y += block["height"]
        elif kind == "source_box":
            box = fitz.Rect(x, y, x + maximum_width, y + block["height"])
            page.draw_rect(box, fill=_C_CODE_BG, color=_C_CODE_BORDER, width=0.6)
            baseline = y + CODE_FONT_SIZE + 6
            for line in block["lines"]:
                _code_text(page, x + 6, baseline, line)
                baseline += CODE_LINE_HEIGHT
            y += block["height"]
    return y


def _draw_heading(page: fitz.Page, title: str, comment_title: str,
                  original_number: int, continuation: bool, offset: float) -> None:
    left = offset + MARGIN
    heading = f"原稿 {original_number}頁　{comment_title}" + ("（続き）" if continuation else "")
    _text(page, left, 42, heading, TITLE_FONT_SIZE)
    # The source name is secondary and may be a very long thesis filename.
    limit = int((A4_W - 2 * MARGIN) / SMALL_FONT_SIZE)
    short_title = title if len(title) <= limit else title[:limit - 1] + "…"
    _text(page, left, 60, short_title, SMALL_FONT_SIZE, _C_MUTED)
    page.draw_line((left, 69), (offset + A4_W - MARGIN, 69), color=_C_RULE, width=0.6)


def _pin_color(pin: CommentPin) -> tuple[float, ...]:
    return tuple(channel / 255 for channel in pin.rgb)


def _draw_number(page: fitz.Page, point: tuple[float, float], number: int,
                 pin: CommentPin, *, scale: float = 1) -> fitz.Rect:
    """Draw identical vector circles on paper and list, including numbers above 20."""
    matrix = page.derotation_matrix
    center = fitz.Point(point) * matrix
    radius = scale * PIN_RADIUS
    page.draw_circle(center, radius, fill=_pin_color(pin), color=_C_BLACK,
                     width=0.9 * scale, fill_opacity=PIN_FILL_OPACITY)
    digits = str(number)
    # Size to the inner diameter. Center the actual digit width for all lengths.
    unit_width = fitz.get_text_length(digits, fontname="helv", fontsize=1)
    size = scale * min(SMALL_FONT_SIZE + 1, (2 * PIN_RADIUS - 3) / unit_width)
    baseline = fitz.Point(point[0] - size * unit_width / 2, point[1] + 0.35 * size)
    page.insert_text(baseline * matrix, digits, fontname="helv", fontsize=size,
                     color=_C_BLACK, rotate=page.rotation)
    return fitz.Rect(center.x - radius, center.y - radius,
                     center.x + radius, center.y + radius)


def _comment_parts(blocks: list[dict]):
    """Keep ordinary entries together. Split oversized entries at line boundaries.

    Each slice fits on an empty page. Keep the copy label and its box together,
    repeating the label if the TeX source itself spans several pages.
    """
    part = []
    height = 0
    for block in blocks:
        if block["kind"] == "source_box":
            lines = block["lines"]
            overhead = SOURCE_LABEL_HEIGHT + SOURCE_PADDING
            while lines:
                count = int((LIST_HEIGHT - height - overhead) // CODE_LINE_HEIGHT)
                if count < 1:
                    yield part
                    part, height = [], 0
                    continue
                chunk, lines = lines[:count], lines[count:]
                part.append({"kind": "source_label", "height": SOURCE_LABEL_HEIGHT})
                part.append({"kind": "source_box", "lines": chunk,
                             "height": len(chunk) * CODE_LINE_HEIGHT + SOURCE_PADDING})
                height += overhead + len(chunk) * CODE_LINE_HEIGHT
            continue
        if part and height + block["height"] > LIST_HEIGHT:
            yield part
            part, height = [], 0
        part.append(block)
        height += block["height"]
    if part:
        yield part


@dataclass
class _Entry:
    """One comment (or part of a long comment) placed on one list page."""
    number: int
    pin: CommentPin
    y: float
    blocks: list[dict]


def _paginate(entries: list[tuple[int, CommentPin]]) -> Iterator[list[_Entry]]:
    """Share the exact line breaks and page breaks between the two formats."""
    listing = []
    y = LIST_TOP
    for number, pin in entries:
        blocks, _ = _build_comment_blocks(pin.text or " ", LIST_WIDTH)
        for part_index, part in enumerate(_comment_parts(blocks)):
            height = max(2 * PIN_RADIUS, sum(block["height"] for block in part))
            if listing and (part_index or y + height > LIST_BOTTOM):
                yield listing
                listing = []
                y = LIST_TOP
            listing.append(_Entry(number, pin, y, part))
            y += height + COMMENT_GAP
    if listing:
        yield listing


@dataclass
class _LocalComment:
    """Click area and precise circle bounds of a comment visible on this sheet."""
    area: fitz.Rect
    circle: fitz.Rect
    layer: int


def _draw_listing(page: fitz.Page, listing: list[_Entry], offset: float,
                  paper_number: int, paper_matrix: fitz.Matrix,
                  positions: dict[str, tuple[float, float]],
                  targets: dict[str, tuple[int, fitz.Point]],
                  layers: dict[int, int]) -> dict[int, _LocalComment]:
    """Save the first destination and the exact bounds of each visible part."""
    local = {}
    left, right = offset + MARGIN, offset + A4_W - MARGIN
    if not listing:
        _text(page, left, LIST_TOP + FONT_SIZE, "このページにコメントはありません。", color=_C_MUTED)
    for index, entry in enumerate(listing):
        pin, y = entry.pin, entry.y
        if index:
            # The gap follows the entire previous entry, including its TeX box.
            rule_y = y - COMMENT_GAP / 2
            page.draw_line((left, rule_y), (right, rule_y), color=_C_BLACK, width=0.45)
        targets.setdefault(pin.id, (page.number, fitz.Point(left, y - LINK_VIEW_PADDING)))
        circle = _draw_number(page, (left + PIN_RADIUS, y + PIN_RADIUS), entry.number, pin)
        _draw_blocks(page, left + TEXT_INSET, y, LIST_WIDTH, entry.blocks)

        # Only the circle remains interactive on source-only continuations.
        body = sum(block["height"] for block in entry.blocks
                   if block["kind"] not in {"source_label", "source_box"})
        rect = fitz.Rect(left, y, right if body else left + 2 * PIN_RADIUS,
                         y + max(2 * PIN_RADIUS, body))
        if entry.number in layers:
            local[entry.number] = _LocalComment(rect, circle, layers[entry.number])
            continue

        cx, cy = positions[pin.id]
        top = cy - PIN_RADIUS
        if pin.selection:
            top = min(top, pin.selection.rects[0][1])
        page.insert_link({
            "kind": fitz.LINK_GOTO, "from": rect, "page": paper_number,
            "to": fitz.Point(cx, max(0, top - LINK_VIEW_PADDING)) * paper_matrix,
        })
    return local


def _mark_original(page: fitz.Page, entries: list[tuple[int, CommentPin]],
                   positions: dict[str, tuple[float, float]],
                   targets: dict[str, tuple[int, fitz.Point]],
                   placement: fitz.Matrix, local: dict[int, _LocalComment]) -> None:
    # Place in displayed coordinates, then account for a rotated legacy page.
    matrix = placement * page.derotation_matrix
    for _, pin in entries:
        if pin.selection:
            for rect in pin.selection.rects:
                page.draw_rect(fitz.Rect(rect) * matrix, color=None, fill=_pin_color(pin),
                               fill_opacity=HIGHLIGHT_FILL_OPACITY)
    pairs = []
    for number, pin in entries:
        center = fitz.Point(positions[pin.id]) * placement
        hitbox = _draw_number(page, center, number, pin, scale=placement.a)
        if number in local:
            pairs.append((hitbox, local[number]))
            continue
        target_page, point = targets[pin.id]
        page.insert_link({
            "kind": fitz.LINK_GOTO, "from": hitbox, "page": target_page, "to": point,
        })

    # Paint above every ordinary pin, including its neighbours in dense text.
    for hitbox, comment in pairs:
        pdfhighlight.highlight_pair(page, hitbox, comment.area, comment.circle, comment.layer)


def _fit_left(bounds: fitz.Rect) -> fitz.Matrix:
    """Map displayed manuscript points to the left half without distortion."""
    scale = min(A4_W / bounds.width, A4_H / bounds.height)
    return fitz.Matrix(scale, 0, 0, scale, (A4_W - bounds.width * scale) / 2,
                       (A4_H - bounds.height * scale) / 2)


def _place_paper(sheet: fitz.Page, original: fitz.Page, placement: fitz.Matrix) -> None:
    frame = original.rect * placement
    rotation = original.rotation
    # show_pdf_page imports the unrotated content stream. Apply /Rotate
    # explicitly so cropped and rotated originals match the editor's viewport.
    if rotation:
        original.set_rotation(0)
    try:
        if original.get_contents():
            sheet.show_pdf_page(frame, original.parent, original.number, rotate=-rotation)
    finally:
        if rotation:
            original.set_rotation(rotation)
    sheet.draw_line((A4_W, 0), (A4_W, A4_H), color=_C_RULE, width=0.7)


def _copy_paper_links(source: fitz.Document, doc: fitz.Document,
                      sections: list[list[int]], placements: list[fitz.Matrix]) -> None:
    """Form XObjects do not carry links. Remap after every sheet is known."""
    for original, sheets in enumerate(sections):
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
                         two_up: bool = True) -> None:
    """Publish side by side by default, or insert separate legacy list pages."""
    with pdfview.open_pdf(pdf_path) as source, fitz.open() as doc:
        groups = {}
        numbered = enumerate(sorted_pins(record.comments), 1)
        for original, group in groupby(numbered, key=lambda entry: entry[1].page):
            if not 0 <= original < len(source):
                raise ValueError("コメントに対応する原稿ページがありません。")
            groups[original] = list(group)

        if two_up:
            # Preserve visible annotation and form appearances in the review
            # copy. This document lives in memory and is never saved in place.
            if source.has_annots() or source.is_form_pdf:
                source.bake()
        else:
            # Copy together to keep original manuscript links and annotations.
            doc.insert_pdf(source)

        layers = pdfhighlight.create_layers(doc, len(record.comments)) if two_up else {}
        sections = []
        placements = []
        for original, paper in enumerate(source):
            entries = groups.get(original, [])
            positions = pin_positions([pin for _, pin in entries], paper)
            targets = {}
            local_by_sheet = {}
            sheets = []
            placement = _fit_left(paper.rect) if two_up else fitz.Identity
            placements.append(placement)
            offset = A4_W if two_up else 0
            # A page without comments still occupies exactly one sheet.
            lists = _paginate(entries) if entries else ([[]] if two_up else [])
            for listing in lists:
                page = doc.new_page(width=offset + A4_W, height=A4_H)
                if two_up:
                    # PyMuPDF detects font names inside imported forms too.
                    # Install our own resources first or a manuscript's /helv
                    # may leave the sheet without a font for its numbers.
                    if listing or not _FONT_FILE:
                        page.insert_font(fontname="helv")
                    if any(block["kind"] == "source_box" for item in listing for block in item.blocks):
                        page.insert_font(fontname="cour")
                    if _FONT_FILE:
                        page.insert_font(fontname=_FONT_NAME, fontfile=_FONT_FILE)
                    _place_paper(page, paper, placement)
                _draw_heading(page, title, comment_title, original + 1, bool(sheets), offset)
                local_by_sheet[page.number] = _draw_listing(
                    page, listing, offset, original, paper.derotation_matrix, positions, targets, layers)
                sheets.append(page.number)

            # A local continuation takes priority over jumping to part one.
            # Remote comments always navigate to their first sheet.
            for index in sheets if two_up else [original]:
                _mark_original(doc[index], entries, positions, targets, placement,
                               local_by_sheet.get(index, {}))
            sections.append(sheets if two_up else [original, *sheets])

        if two_up:
            _copy_paper_links(source, doc, sections, placements)
        elif record.comments:
            doc.select([index for section in sections for index in section])
        output_dir = os.path.dirname(output_path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
        doc.save(output_path, garbage=4, deflate=True)
