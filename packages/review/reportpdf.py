"""Create linked review PDFs with rendered mathematics and copyable TeX source."""

from __future__ import annotations

from itertools import groupby
import os
from pathlib import Path
import sys
from typing import Optional

import fitz

from packages.review import pdfview, texrender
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


def _new_comment_page(doc: fitz.Document, title: str, comment_title: str,
                      original_number: int, continuation: bool) -> fitz.Page:
    page = doc.new_page(width=A4_W, height=A4_H)
    heading = f"原稿 {original_number}頁　{comment_title}" + ("（続き）" if continuation else "")
    _text(page, MARGIN, 42, heading, TITLE_FONT_SIZE)
    # The source name is secondary and may be a very long thesis filename.
    limit = int((A4_W - 2 * MARGIN) / SMALL_FONT_SIZE)
    short_title = title if len(title) <= limit else title[:limit - 1] + "…"
    _text(page, MARGIN, 60, short_title, SMALL_FONT_SIZE, _C_MUTED)
    page.draw_line((MARGIN, 69), (A4_W - MARGIN, 69), color=_C_RULE, width=0.6)
    return page


def _pin_color(pin: CommentPin) -> tuple[float, ...]:
    return tuple(channel / 255 for channel in pin.rgb)


def _draw_number(page: fitz.Page, point: tuple[float, float], number: int,
                 pin: CommentPin) -> fitz.Rect:
    """Draw identical vector circles on paper and list, including numbers above 20."""
    matrix = page.derotation_matrix
    center = fitz.Point(point) * matrix
    page.draw_circle(center, PIN_RADIUS, fill=_pin_color(pin), color=_C_BLACK,
                     width=0.9, fill_opacity=PIN_FILL_OPACITY)
    digits = str(number)
    # Size to the inner diameter. Center the actual digit width for all lengths.
    unit_width = fitz.get_text_length(digits, fontname="helv", fontsize=1)
    size = min(SMALL_FONT_SIZE + 1, (2 * PIN_RADIUS - 3) / unit_width)
    baseline = fitz.Point(point[0] - size * unit_width / 2, point[1] + 0.35 * size)
    page.insert_text(baseline * matrix, digits, fontname="helv", fontsize=size,
                     color=_C_BLACK, rotate=page.rotation)
    return fitz.Rect(center.x - PIN_RADIUS, center.y - PIN_RADIUS,
                     center.x + PIN_RADIUS, center.y + PIN_RADIUS)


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


def _append_comments(doc: fitz.Document, original: int, entries: list[tuple[int, CommentPin]],
                     positions: dict[str, tuple[float, float]], title: str,
                     comment_title: str) -> dict[str, tuple[int, float]]:
    """Append this manuscript page's list, recording the start of each comment."""
    page = None
    targets = {}
    width = A4_W - 2 * MARGIN - TEXT_INSET
    y = LIST_TOP
    source_matrix = doc[original].derotation_matrix
    for number, pin in entries:
        blocks, _ = _build_comment_blocks(pin.text or " ", width)
        for part_index, part in enumerate(_comment_parts(blocks)):
            height = max(2 * PIN_RADIUS, sum(block["height"] for block in part))
            if page is None or part_index or y + height > LIST_BOTTOM:
                page = _new_comment_page(doc, title, comment_title, original + 1, page is not None)
                y = LIST_TOP
            targets.setdefault(pin.id, (page.number, y - LINK_VIEW_PADDING))
            _draw_number(page, (MARGIN + PIN_RADIUS, y + PIN_RADIUS), number, pin)
            _draw_blocks(page, MARGIN + TEXT_INSET, y, width, part)

            # On source-only continuations only the circle is clickable.
            body_height = sum(block["height"] for block in part
                              if block["kind"] not in {"source_label", "source_box"})
            link_rect = fitz.Rect(MARGIN, y, A4_W - MARGIN if body_height else MARGIN + 2 * PIN_RADIUS,
                                  y + max(2 * PIN_RADIUS, body_height))
            cx, cy = positions[pin.id]
            top = cy - PIN_RADIUS
            if pin.selection:
                top = min(top, pin.selection.rects[0][1])
            page.insert_link({
                "kind": fitz.LINK_GOTO, "from": link_rect, "page": original,
                "to": fitz.Point(cx, max(0, top - LINK_VIEW_PADDING)) * source_matrix,
            })
            y += height + COMMENT_GAP
    return targets


def _mark_original(page: fitz.Page, entries: list[tuple[int, CommentPin]],
                   positions: dict[str, tuple[float, float]],
                   targets: dict[str, tuple[int, float]]) -> None:
    # Paint all translucent selections first so neighboring markers stay readable.
    matrix = page.derotation_matrix
    for _, pin in entries:
        if pin.selection:
            for rect in pin.selection.rects:
                page.draw_rect(fitz.Rect(rect) * matrix, color=None, fill=_pin_color(pin),
                               fill_opacity=HIGHLIGHT_FILL_OPACITY)
    for number, pin in entries:
        hitbox = _draw_number(page, positions[pin.id], number, pin)
        target_page, target_y = targets[pin.id]
        page.insert_link({
            "kind": fitz.LINK_GOTO, "from": hitbox, "page": target_page,
            "to": fitz.Point(MARGIN, target_y),
        })


def generate_comment_pdf(record: ReviewRecord, pdf_path: str | bytes, output_path: str,
                         title: str, comment_title: str = "コメント一覧") -> None:
    """Interleave each annotated original page and its own linked comments."""
    with fitz.open() as doc:
        # Copy all originals together. Copying one page at a time loses links
        # between manuscript pages. Reorder page objects only after linking.
        with pdfview.open_pdf(pdf_path) as source:
            doc.insert_pdf(source)
        order = [[i] for i in range(len(doc))]
        numbered = enumerate(sorted_pins(record.comments), 1)
        for original, group in groupby(numbered, key=lambda entry: entry[1].page):
            if not 0 <= original < len(order):
                raise ValueError("コメントに対応する原稿ページがありません。")
            entries = list(group)
            positions = pin_positions([pin for _, pin in entries], doc[original])
            start = len(doc)
            targets = _append_comments(doc, original, entries, positions, title, comment_title)
            order[original].extend(range(start, len(doc)))
            # Adding pages invalidates existing PyMuPDF Page handles.
            _mark_original(doc[original], entries, positions, targets)
        if record.comments:
            doc.select([index for section in order for index in section])
        output_dir = os.path.dirname(output_path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
        doc.save(output_path, garbage=4, deflate=True)
