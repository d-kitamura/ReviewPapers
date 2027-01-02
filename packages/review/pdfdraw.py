"""Paint prepared comments and manuscript markers without repaginating."""

from __future__ import annotations

from dataclasses import dataclass

import fitz

from packages.review import pdfchecks, pdfhighlight, pdftext, textstyle
from packages.review.cancellation import checkpoint
from packages.review.errors import UserError
from packages.review.geometry import PaperTransform
from packages.review.markers import INK, digit_scale, pin_radius_pt
from packages.review.pdfcompose import (
    A4_H, A4_W, BODY_BASELINE, CODE_LINE_HEIGHT, COMMENT_GAP, DATE_SIZE, LIST_TOP, LIST_WIDTH, MARGIN,
    NAV_GAP, NAV_HEIGHT, SOURCE_PADDING, TEXT_INSET, Block, Entry, FormulaRun,
)
from packages.review.pdftext import (
    CODE_FONT_SIZE, FONT_SIZE, character_width, draw_text, literal_line, text_width,
)
from packages.review.record import CommentPin

SMALL_FONT_SIZE = 9
TITLE_FONT_SIZE = 16
PIN_FILL_OPACITY = 0.5
HIGHLIGHT_FILL_OPACITY = 0.35
LINK_VIEW_PADDING = 6

_C_BLACK = (0, 0, 0)
_C_DIGITS = tuple(channel / 255 for channel in INK)
_C_INK = (0.07, 0.16, 0.215)
_C_ACCENT = (0.01, 0.35, 0.38)
_C_NAV = (0.91, 0.96, 0.955)
_C_MUTED = (0.28, 0.36, 0.40)
_C_REMOTE = (0.91, 0.92, 0.93)
_C_REMOTE_RANGE = (0.68, 0.72, 0.76)
_C_REMOTE_OUTLINE = (0.43, 0.49, 0.53)
_C_RULE = (0.81, 0.86, 0.89)
_C_CODE_BG = (0.95, 0.95, 0.95)
_C_CODE_BORDER = (0.78, 0.78, 0.78)


def _code_text(page: fitz.Page, x: float, y: float, text: str) -> None:
    literal_line(page, x, y, text, CODE_FONT_SIZE, LIST_WIDTH - SOURCE_PADDING)


def _draw_formula(page: fitz.Page, x: float, y: float, run: FormulaRun) -> None:
    artifact = run["value"]
    rect = fitz.Rect(x, y, x + run["width"], y + run["height"])
    with fitz.open(artifact.pdf_path) as formula_document:
        page.show_pdf_page(rect, formula_document, 0, keep_proportion=True, overlay=True)


def _draw_blocks(page: fitz.Page, x: float, y: float,
                 maximum_width: float, blocks: list[Block], fonts: pdftext.CommentFonts) -> None:
    for block in blocks:
        if block["kind"] == "line":
            line_height = block["height"]
            cursor_x = x
            baseline = y + line_height / 2 + BODY_BASELINE
            for run in block["runs"]:
                if run["kind"] in ("text", "literal"):
                    if block["literal"] or run["kind"] == "literal":
                        literal_line(page, cursor_x, baseline, run["value"], FONT_SIZE, run["width"])
                    else:
                        fonts.draw(page, cursor_x, baseline, run["value"],
                                   run.get("face", textstyle.BODY))
                else:
                    formula_y = y + (line_height - run["height"]) / 2 + run["offset"]
                    _draw_formula(page, cursor_x, formula_y, run)
                cursor_x += run["width"]
            y += line_height
        elif block["kind"] == "display":
            run = block["run"]
            formula_x = x + max(0, (maximum_width - run["width"]) / 2)
            _draw_formula(page, formula_x, y + 4, run)
            y += block["height"]
        elif block["kind"] == "source_label":
            draw_text(page, x, y + FONT_SIZE + 1, "TeXソース（コピー用）", SMALL_FONT_SIZE, _C_MUTED)
            y += block["height"]
        elif block["kind"] == "source_box":
            box = fitz.Rect(x, y, x + maximum_width, y + block["height"])
            page.draw_rect(box, fill=_C_CODE_BG, color=_C_CODE_BORDER, width=0.6)
            baseline = y + CODE_FONT_SIZE + 6
            for line in block["lines"]:
                _code_text(page, x + 6, baseline, line)
                baseline += CODE_LINE_HEIGHT
            y += block["height"]


def draw_heading(page: fitz.Page, offset: float, title: str, comment_title: str,
                  page_label: str, total: int, ranges: list[str], index: int,
                  has_remote: bool) -> None:
    left, right = offset + MARGIN, offset + A4_W - MARGIN
    # Leave the wide line to the document name, including long thesis filenames.
    short_title = title
    if text_width(title, SMALL_FONT_SIZE) > right - left:
        available = right - left - text_width("…", SMALL_FONT_SIZE)
        for i, char in enumerate(title):
            available -= character_width(char, SMALL_FONT_SIZE)
            if available < 0:
                short_title = title[:i] + "…"
                break
    # A legacy title can contain invisible marks unsupported by the
    # bundled font. Check only what remains after truncation, before drawing
    # anything. Validation of the actual comments remains strict.
    try:
        pdftext.check_glyphs(short_title)
    except UserError:
        short_title = "添削コメント"
    draw_text(page, left, 29, short_title, SMALL_FONT_SIZE, _C_MUTED)
    if not total:
        draw_text(page, left, 56, page_label, TITLE_FONT_SIZE, _C_INK, bold=True)
        page.draw_line((left, 72), (right, 72), color=_C_ACCENT, width=1.1)
        return

    heading = f"{page_label}　{comment_title} {ranges[index]}"
    count = f"全{total}件"
    if len(ranges) > 1:
        count += f"　一覧 {index + 1} / {len(ranges)}"
    count_x = right - text_width(count, FONT_SIZE)
    heading_size = min(TITLE_FONT_SIZE, (count_x - left - 15) / text_width(heading, 1))
    draw_text(page, left, 56, heading, heading_size, _C_INK, bold=True)
    draw_text(page, count_x, 55, count, FONT_SIZE, _C_ACCENT, bold=True)
    if has_remote:
        hint = "色付きの番号はこの一覧の指摘です。グレーの番号をクリックすると、対応する一覧に移動します。"
    elif offset:
        hint = "Adobe Readerでは、丸数字かコメントをクリックすると左右の番号が赤い輪で囲まれます。"
    else:
        hint = "丸数字かコメントをクリックすると、原稿の指摘箇所に移動します。"
    draw_text(page, left, 78, hint, 10, _C_MUTED)
    draw_text(page, right + pdfchecks.CENTER - 12, 78, "修正済", 8, _C_ACCENT, bold=True)
    # Below the lowest possible navigation strip, including a full source box.
    draw_text(page, left, A4_H - 12,
          "修正を終えたら、各コメントの先頭行の右端にチェックを入れ、PDFを別名で保存してください。",
          SMALL_FONT_SIZE, _C_MUTED)
    page.draw_line((left, 88), (right, 88), color=_C_ACCENT, width=1.1)


@dataclass(frozen=True)
class ListingNav:
    """One nonempty list in final PDF order. No need to retain rendered blocks."""
    sheet: int
    original: int
    numbers: str
    bottom: float


def draw_navigation(doc: fitz.Document, listings: list[ListingNav], offset: float) -> None:
    """Connect consecutive lists, skipping every unannotated manuscript page."""
    if len(listings) < 2:
        return

    left, right = offset + MARGIN, offset + A4_W - MARGIN
    mid = (left + right) / 2
    for i, current in enumerate(listings):
        checkpoint()
        page = doc[current.sheet]
        top = current.bottom + NAV_GAP
        page.draw_rect((left, top, right, top + NAV_HEIGHT), fill=_C_NAV, color=None)
        for step in (-1, 1):
            back = step < 0
            adjacent = i + step
            if not 0 <= adjacent < len(listings):
                # Plain text at the ends, without an inactive or wrapping link.
                if back:
                    hint = (f"p. {current.original + 1} のコメントは次のページに続きます。"
                            if listings[1].original == current.original else "最初の指摘ページです。")
                    draw_text(page, left + 12, top + 21, hint, 10, _C_INK)
                else:
                    hint = "すべての指摘はここまでです。"
                    draw_text(page, right - 12 - text_width(hint, 10), top + 21, hint, 10, _C_INK)
                continue

            dest = listings[adjacent]
            # Inside one manuscript page, preserve the familiar range labels.
            # At a boundary, returning goes back to the sheet just left.
            if dest.original == current.original:
                label = f"一覧　{dest.numbers}"
            else:
                label = f"指摘ページ　p. {dest.original + 1}"
            label = f"←　前の{label}" if back else f"次の{label}　→"
            x = left + 12 if back else right - 12 - text_width(label, FONT_SIZE)
            draw_text(page, x, top + 21, label, FONT_SIZE, _C_ACCENT, bold=True)
            area = fitz.Rect(left if back else mid, top, mid if back else right, top + NAV_HEIGHT)
            page.insert_link({"kind": fitz.LINK_GOTO, "from": area,
                              "page": dest.sheet, "to": fitz.Point(0, 0)})


def _pin_color(pin: CommentPin) -> tuple[float, ...]:
    return tuple(channel / 255 for channel in pin.rgb)


def _draw_number(page: fitz.Page, point: tuple[float, float], number: int,
                 pin: CommentPin, *, scale: float = 1, rotation: int = 0,
                 remote: bool = False) -> fitz.Rect:
    """Keep the translucent face, rim, shading and bold digits vector-based."""
    center = fitz.Point(point)
    radius = scale * pin_radius_pt(number)
    upright = fitz.Matrix(-rotation)
    shape = page.new_shape()
    shape.draw_circle(center, radius)
    shape.finish(fill=_C_REMOTE if remote else _pin_color(pin),
                 color=_C_REMOTE_OUTLINE if remote else _C_DIGITS,
                 width=0.065 * radius, stroke_opacity=0.72, fill_opacity=PIN_FILL_OPACITY)
    # A thin white inset and two translucent caps keep the underlying paper
    # readable. Turn the light with the page on rotated interleaved originals.
    white = (1, 1, 1)
    shape.draw_circle(center, 0.91 * radius)
    shape.finish(color=white, width=0.12 * radius, stroke_opacity=0.86)

    def at(x: float, y: float) -> fitz.Point:
        return center + fitz.Point(x * radius, y * radius) * upright

    for sign, tint, opacity in ((-1, white, 0.32), (1, _C_DIGITS, 0.11)):
        left, right = at(-0.76, sign * 0.34), at(0.76, sign * 0.34)
        shape.draw_bezier(left, at(-0.52, sign * 1.02), at(0.52, sign * 1.02), right)
        inner = 0.04 if sign < 0 else 0.83
        shape.draw_bezier(right, at(0.43, inner), at(-0.43, inner), left)
        shape.finish(color=None, fill=tint, fill_opacity=opacity)

    digits = str(number)
    unit_width = fitz.get_text_length(digits, fontname="hebo", fontsize=1)
    size = 2 * radius * min(digit_scale(number), 0.70 / unit_width)
    # Helvetica Bold capitals/digits rise about 0.70 em above the baseline.
    offset = fitz.Point(-size * unit_width / 2, size * 0.35) * upright
    shape.insert_text(center + offset, digits, fontname="hebo", fontsize=size,
                      color=_C_MUTED if remote else _C_DIGITS, rotate=rotation)
    shape.commit()
    return fitz.Rect(center.x - radius, center.y - radius,
                     center.x + radius, center.y + radius)


@dataclass
class LocalComment:
    """Click area and precise circle bounds of a comment visible on this sheet."""
    area: fitz.Rect
    circle: fitz.Rect
    layer: int


def draw_listing(page: fitz.Page, listing: list[Entry], offset: float,
                  paper_number: int, paper_matrix: fitz.Matrix,
                  positions: dict[str, tuple[float, float]],
                  targets: dict[str, tuple[int, fitz.Point]],
                  layers: dict[int, int], fonts: pdftext.CommentFonts) -> dict[int, LocalComment]:
    """Save the first destination and the exact bounds of each visible part."""
    local = {}
    left, right = offset + MARGIN, offset + A4_W - MARGIN
    if not listing:
        draw_text(page, left, LIST_TOP + FONT_SIZE, "このページにコメントはありません。", color=_C_MUTED)
    for index, entry in enumerate(listing):
        pin, y = entry.pin, entry.y
        if index:
            # The gap follows the entire previous entry, including its TeX box.
            rule_y = y - COMMENT_GAP / 2
            page.draw_line((left, rule_y), (right, rule_y), color=_C_BLACK, width=0.45)
        targets.setdefault(pin.id, (page.number, fitz.Point(left, y - LINK_VIEW_PADDING)))
        radius = pin_radius_pt(entry.number)
        circle = _draw_number(page, (left + radius, y + radius), entry.number, pin)
        _draw_blocks(page, left + TEXT_INSET, y, LIST_WIDTH, entry.blocks, fonts)
        if not entry.first_part:
            draw_text(page, right + pdfchecks.CENTER - 8, y + 11, "続き", 8, _C_MUTED)
        elif pin.created_at:
            stamp = pin.creation_label()
            baseline = entry.bottom - 2 if entry.date_below else y + 12
            draw_text(page, right - text_width(stamp, DATE_SIZE), baseline,
                      stamp, DATE_SIZE, _C_MUTED)

        # Only the circle remains interactive on source-only continuations.
        body = sum(block["height"] for block in entry.blocks
                   if block["kind"] not in {"source_label", "source_box"})
        rect = fitz.Rect(left, y, right if body else left + 2 * radius,
                         y + max(2 * radius, body))
        if entry.number in layers:
            local[entry.number] = LocalComment(rect, circle, layers[entry.number])
            continue

        cx, cy = positions[pin.id]
        top = cy - radius
        if pin.selection:
            top = min(top, pin.selection.rects[0][1])
        page.insert_link({
            "kind": fitz.LINK_GOTO, "from": rect, "page": paper_number,
            "to": fitz.Point(cx, max(0, top - LINK_VIEW_PADDING)) * paper_matrix,
        })
    return local


def mark_original(page: fitz.Page, entries: list[tuple[int, CommentPin]],
                   positions: dict[str, tuple[float, float]],
                   targets: dict[str, tuple[int, fitz.Point]],
                   transform: PaperTransform, local: dict[int, LocalComment]) -> None:
    matrix = transform.matrix
    # Only repeated two-up sheets have a nonempty subset of local comments.
    # Paint remote ranges first so they cannot mute an overlapping local range.
    for number, pin in sorted(entries, key=lambda entry: entry[0] in local):
        if pin.selection:
            fill = _C_REMOTE_RANGE if local and number not in local else _pin_color(pin)
            for rect in pin.selection.rects:
                page.draw_rect(fitz.Rect(rect) * matrix, color=None, fill=fill,
                               fill_opacity=HIGHLIGHT_FILL_OPACITY)
    pairs = []
    for number, pin in entries:
        center = fitz.Point(positions[pin.id]) * matrix
        hitbox = _draw_number(page, center, number, pin, scale=transform.scale,
                              rotation=transform.digit_rotation,
                              remote=bool(local) and number not in local)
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


def place_paper(page: fitz.Page, original: fitz.Page, placement: fitz.Matrix,
                listing: list[Entry]) -> None:
    # PyMuPDF detects font names inside imported forms too.
    # Install our own resources before importing manuscript font aliases.
    if listing:
        page.insert_font(fontname="hebo")
    if not pdftext.FONT_FILE:
        page.insert_font(fontname="helv")
    if any(block["kind"] == "source_box" for item in listing for block in item.blocks):
        page.insert_font(fontname="cour")
    if pdftext.FONT_FILE:
        page.insert_font(fontname=pdftext.FONT_NAME, fontfile=pdftext.FONT_FILE)
    for entry in listing:
        for block in entry.blocks:
            if block["kind"] == "line":
                for run in block["runs"]:
                    face = run.get("face", textstyle.BODY)
                    if face != textstyle.BODY:
                        pdftext.install_style(page, face, run["value"])
    frame = original.rect * placement
    rotation = original.rotation
    # show_pdf_page imports the unrotated content stream. Apply /Rotate
    # explicitly so cropped and rotated originals match the editor's viewport.
    if rotation:
        original.set_rotation(0)
    try:
        if original.get_contents():
            page.show_pdf_page(frame, original.parent, original.number, rotate=-rotation)
    finally:
        if rotation:
            original.set_rotation(rotation)
    page.draw_line((A4_W, 0), (A4_W, A4_H), color=_C_RULE, width=0.7)
