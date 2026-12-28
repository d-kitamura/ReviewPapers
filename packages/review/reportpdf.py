"""Create linked review PDFs with rendered mathematics and copyable TeX source."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
import os
from pathlib import Path
import sys
from typing import Optional

import fitz

from packages.review import pdfchecks, pdfhighlight, pdflayers, pdfview, texrender
from packages.review.errors import UserError
from packages.review.geometry import PaperTransform, drawing_space
from packages.review.cancellation import checkpoint
from packages.review.revisions import WorkRevision
from packages.review.texlines import source_lines
from packages.review.record import CommentPin, ReviewRecord, sorted_pins
from packages.review.selection import PIN_RADIUS_PT, pin_positions

A4_W, A4_H = 595, 842
MARGIN = pdfchecks.MARGIN
FONT_SIZE = 11
CODE_FONT_SIZE = 9
SMALL_FONT_SIZE = 9
TITLE_FONT_SIZE = 16
LINE_HEIGHT = 18
CODE_LINE_HEIGHT = 13
SOURCE_LABEL_HEIGHT = 19
SOURCE_PADDING = 12
COMMENT_GAP = 20
LIST_TOP = 102
NAV_GAP = 14
NAV_HEIGHT = 34
# Reserve space before pagination so even a full page can carry both controls.
LIST_BOTTOM = A4_H - 26 - NAV_GAP - NAV_HEIGHT
LIST_HEIGHT = LIST_BOTTOM - LIST_TOP
TEXT_INSET = 26
LIST_WIDTH = A4_W - 2 * MARGIN - TEXT_INSET
PIN_RADIUS = PIN_RADIUS_PT
PIN_FILL_OPACITY = 0.5
HIGHLIGHT_FILL_OPACITY = 0.35
LINK_VIEW_PADDING = 6

_C_BLACK = (0, 0, 0)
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


@lru_cache(maxsize=1)
def _helvetica() -> fitz.Font:
    # TextWriter and glyph_advance both use MuPDF's embedded fallback fonts.
    # Use a built-in base, so a missing symbol never embeds a second copy of
    # the entire Japanese font in a run of otherwise ordinary characters.
    return fitz.Font("helv")


@lru_cache(maxsize=4096)
def _needs_fallback(char: str, path: str | None) -> bool:
    code = ord(char)
    if code > 0xFFFF:
        return True
    if path:
        return not _font_metrics(path).has_glyph(code)
    return not char.isascii()


def _check_glyphs(text: str) -> None:
    for char in dict.fromkeys(text):
        code = ord(char)
        if (not char.isprintable() and not char.isspace()
                or _needs_fallback(char, _FONT_FILE)
                and not _helvetica().has_glyph(code, fallback=True)):
            label = f"「{char}」" if char.isprintable() else ""
            raise UserError(f"文字{label}（U+{code:04X}）を表示できません。"
                             "別の文字に置き換えるか、数式はTeXで入力してください。")


def _actual_text(page: fitz.Page, text: str) -> None:
    """Preserve the source even when a font maps several characters to one glyph."""
    doc = page.parent
    stream = page.get_contents()[-1]
    actual = text.encode("utf-16-be").hex().encode("ascii")
    doc.update_stream(stream, b"/Span << /ActualText <FEFF" + actual
                      + b"> >> BDC\n" + doc.xref_stream(stream) + b"\nEMC\n")


def _text(page: fitz.Page, x: float, y: float, text: str,
          fontsize: float = FONT_SIZE, color: tuple = _C_BLACK, *,
          bold: bool = False) -> None:
    _check_glyphs(text)
    options = {"fontsize": fontsize, "color": color}
    if _FONT_FILE:
        options.update(fontname=_FONT_NAME, fontfile=_FONT_FILE)
    else:
        options["fontname"] = "helv"
    if bold:
        options.update(render_mode=2, border_width=0.018, fill=color)
    for fallback, chars in groupby(text, lambda c: _needs_fallback(c, _FONT_FILE)):
        run = "".join(chars)
        if fallback:
            writer = fitz.TextWriter(page.rect)
            writer.append((x, y), run, font=_helvetica(), language="ja", fontsize=fontsize)
            writer.write_text(page, color=color)
            if any(ord(c) > 0xFFFF for c in run):
                _actual_text(page, run)
        else:
            page.insert_text((x, y), run, **options)
        x += _text_width(run, fontsize)


@lru_cache(maxsize=1)
def _mono_font() -> fitz.Font:
    return fitz.Font("cour")


def _literal_font(char: str) -> fitz.Font:
    # The built-in one-byte Courier encoding turns non-Latin text into dots.
    # Keep ASCII (including backslashes, spaces and _) in the monospace font.
    mono = _mono_font()
    if char.isascii() or mono.has_glyph(ord(char)):
        return mono
    if _FONT_FILE and _font_metrics(_FONT_FILE).has_glyph(ord(char)):
        return _font_metrics(_FONT_FILE)
    return mono  # TextWriter can select a fallback for other math symbols.


@lru_cache(maxsize=1024)
def _visible_char(char: str) -> str:
    if char.isascii() or _literal_font(char).has_glyph(ord(char), fallback=True):
        return char
    return f"[U+{ord(char):04X}]"


def _literal_width(char: str) -> float:
    return _literal_font(char).text_length(_visible_char(char), fontsize=FONT_SIZE)


def _literal_line(page: fitz.Page, x: float, y: float, text: str,
                  size: float, maximum_width: float) -> None:
    if not text:
        return
    if text.isascii():
        size = min(size, maximum_width / (0.60 * len(text)))
        page.insert_text((x, y), text, fontsize=size, fontname="cour", color=_C_BLACK)
        return

    # Write adjacent runs to one baseline, allowing full-width Japanese.
    # Size against real advances even if a single TeX token spans a line.
    # A rare unsupported symbol should be identifiable even in a reader that
    # ignores ActualText. Keep the original string for accessible extraction.
    visible = "".join(_visible_char(char) for char in text)
    runs = [(font, "".join(chars)) for font, chars in groupby(visible, _literal_font)]
    width = sum(font.text_length(run, fontsize=1) for font, run in runs)
    size = min(size, maximum_width / max(1, width))
    writer = fitz.TextWriter(page.rect)
    point = fitz.Point(x, y)
    for font, run in runs:
        _, point = writer.append(point, run, font=font, language="ja", fontsize=size)
    writer.write_text(page, color=_C_BLACK)
    _actual_text(page, text)


def _code_text(page: fitz.Page, x: float, y: float, text: str) -> None:
    _literal_line(page, x, y, text, CODE_FONT_SIZE, LIST_WIDTH - SOURCE_PADDING)


@lru_cache(maxsize=1)
def _font_metrics(path: str) -> fitz.Font:
    return fitz.Font(fontfile=path)


def _text_width(text: str, fontsize: float) -> float:
    return sum(_character_width(char, fontsize) for char in text)


def _character_width(character: str, fontsize: float = FONT_SIZE) -> float:
    font = (_font_metrics(_FONT_FILE) if _FONT_FILE and not _needs_fallback(character, _FONT_FILE)
            else _helvetica())
    return font.glyph_advance(ord(character)) * fontsize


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
        # Grow the vector equation with the body while keeping large align blocks on the sheet.
        scale = min(FONT_SIZE / 9, maximum_width / artifact.width, (LIST_HEIGHT - 8) / artifact.height)
        return {
            "kind": "formula",
            "value": artifact,
            "width": artifact.width * scale,
            "height": artifact.height * scale,
        }
    except texrender.TeXEnvironmentError:
        raise
    except (texrender.TeXSyntaxError, texrender.TeXRenderError) as exc:
        # Only input errors offer the option to print the literal source.
        # Filesystem failures and cancellation must stop this export.
        return {"kind": "error", "detail": str(exc) or type(exc).__name__}


def _plain_text_blocks(text: str, maximum_width: float) -> list[dict]:
    blocks: list[dict] = []
    runs: list[dict] = []
    line_width = 0.0

    def flush(force: bool = False) -> None:
        nonlocal runs, line_width
        if runs or force:
            blocks.append({"kind": "line", "runs": runs, "literal": True,
                           "height": max([LINE_HEIGHT] + [run["height"] for run in runs])})
        runs = []
        line_width = 0.0

    # This path is for literal fallback only, including escaped dollar signs.
    for character in text:
        if character == "\n":
            flush(force=True)
            continue
        width = _literal_width(character)
        if runs and line_width + width > maximum_width:
            flush()
        _append_text_run(runs, character, width)
        line_width += width
    flush()
    return blocks


@dataclass(frozen=True)
class ExportProgress:
    """Current item in one real work phase. Final I/O has no known item count."""
    label: str
    current: int = 0
    total: int = 0
    unit: str = ""


ProgressCallback = Callable[[ExportProgress], None]


@dataclass(frozen=True)
class FormulaIssue:
    pin_id: str
    page: int
    number: int
    detail: str


@dataclass
class PreparedComments:
    """One export only. Share the very same typesetting between check and output."""
    blocks: dict[str, list[dict]]
    issues: list[FormulaIssue]
    # Baseline for a resumed export. This is never consent to erase ticks.
    destination: WorkRevision | None = None


def prepare_comments(record: ReviewRecord, progress: ProgressCallback | None = None) -> PreparedComments:
    prepared = PreparedComments({}, [])
    for number, pin in enumerate(sorted_pins(record.comments), 1):
        if progress:
            progress(ExportProgress("コメント・数式を確認中", number, len(record.comments), "コメント"))
        checkpoint()
        try:
            blocks, errors = _build_comment_blocks(pin.text or " ", LIST_WIDTH)
        except UserError as exc:
            raise UserError(f"p. {pin.page + 1} コメント{number}　{exc}") from exc
        prepared.blocks[pin.id] = blocks
        if errors:
            prepared.issues.append(FormulaIssue(pin.id, pin.page, number, "\n\n".join(errors)))
    return prepared


def _build_comment_blocks(comment: str, maximum_width: float) -> tuple[list[dict], list[str]]:
    """Keep diagnostics separate from every block that may reach the student."""
    try:
        segments = texrender.parse_comment(comment)
    except texrender.TeXSyntaxError as exc:
        # With unmatched delimiters there is no reliable math/text boundary.
        return _plain_text_blocks(comment, maximum_width), [str(exc)]

    errors = []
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
        checkpoint()
        if segment.kind == "text":
            plain = segment.source.replace(r"\$", "$").replace("\r\n", "\n").replace("\r", "\n")
            plain = plain.expandtabs(4)
            _check_glyphs(plain.replace("\n", ""))
            for character in plain:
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
        if formula["kind"] == "error":
            errors.append(formula["detail"])
            if segment.kind == "inline_math" and "\n" not in segment.source:
                # Leave a short literal in the sentence just like a rendered
                # inline formula. Long or multiline sources still wrap below.
                width = sum(_literal_width(char) for char in segment.source)
                if width <= maximum_width:
                    if current_runs and current_width + width > maximum_width:
                        flush_line()
                    current_runs.append({"kind": "literal", "value": segment.source,
                                         "height": LINE_HEIGHT, "width": width})
                    current_width += width
                    continue
            flush_line()
            blocks.extend(_plain_text_blocks(segment.source, maximum_width))
            continue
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
            # Non-ASCII glyphs can need a full em. Keep long Japanese
            # examples readable instead of shrinking an entire source line.
            columns = chars_per_line if source.isascii() else int(
                (maximum_width - SOURCE_PADDING) / CODE_FONT_SIZE)
            code_lines.extend(source_lines(source, columns))
        blocks.append({
            "kind": "source_box",
            "lines": code_lines,
            "height": len(code_lines) * CODE_LINE_HEIGHT + SOURCE_PADDING,
        })
    return blocks, errors


def _draw_formula(page: fitz.Page, x: float, y: float, run: dict) -> None:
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
                if run["kind"] in ("text", "literal"):
                    baseline = y + (line_height + FONT_SIZE) / 2 - 1
                    if block.get("literal") or run["kind"] == "literal":
                        _literal_line(page, cursor_x, baseline, run["value"], FONT_SIZE, run["width"])
                    else:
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
            _text(page, x, y + FONT_SIZE + 1, "TeXソース（コピー用）", SMALL_FONT_SIZE, _C_MUTED)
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


def number_label(n: int) -> str:
    if n > 50:
        return str(n)
    if n <= 20:
        return chr(ord("①") + n - 1)
    if n <= 35:
        return chr(ord("㉑") + n - 21)
    return chr(ord("㊱") + n - 36)


def _range_label(first: int, last: int) -> str:
    """Match the pins up to Unicode's ㊿. Never mix formats across that boundary."""
    label = str if last > 50 else number_label
    return label(first) if first == last else f"{label(first)}〜{label(last)}"


def _draw_heading(page: fitz.Page, offset: float, title: str, comment_title: str,
                  page_label: str, total: int, ranges: list[str], index: int,
                  has_remote: bool) -> None:
    left, right = offset + MARGIN, offset + A4_W - MARGIN
    # Leave the wide line to the document name, including long thesis filenames.
    short_title = title
    if _text_width(title, SMALL_FONT_SIZE) > right - left:
        available = right - left - _text_width("…", SMALL_FONT_SIZE)
        for i, char in enumerate(title):
            available -= _character_width(char, SMALL_FONT_SIZE)
            if available < 0:
                short_title = title[:i] + "…"
                break
    _text(page, left, 29, short_title, SMALL_FONT_SIZE, _C_MUTED)
    if not total:
        _text(page, left, 56, page_label, TITLE_FONT_SIZE, _C_INK, bold=True)
        page.draw_line((left, 72), (right, 72), color=_C_ACCENT, width=1.1)
        return

    heading = f"{page_label}　{comment_title} {ranges[index]}"
    count = f"全{total}件"
    if len(ranges) > 1:
        count += f"　一覧 {index + 1} / {len(ranges)}"
    count_x = right - _text_width(count, FONT_SIZE)
    heading_size = min(TITLE_FONT_SIZE, (count_x - left - 15) / _text_width(heading, 1))
    _text(page, left, 56, heading, heading_size, _C_INK, bold=True)
    _text(page, count_x, 55, count, FONT_SIZE, _C_ACCENT, bold=True)
    if has_remote:
        hint = "色付きの番号はこの一覧の指摘です。グレーの番号をクリックすると、対応する一覧に移動します。"
    elif offset:
        hint = "Adobe Readerでは、丸数字かコメントをクリックすると左右の番号が赤い輪で囲まれます。"
    else:
        hint = "丸数字かコメントをクリックすると、原稿の指摘箇所に移動します。"
    _text(page, left, 78, hint, 10, _C_MUTED)
    _text(page, right + pdfchecks.CENTER - 12, 78, "修正済", 8, _C_ACCENT, bold=True)
    # Below the lowest possible navigation strip, including a full source box.
    _text(page, left, A4_H - 12,
          "修正を終えたら、各コメントの先頭行の右端にチェックを入れ、PDFを別名で保存してください。",
          SMALL_FONT_SIZE, _C_MUTED)
    page.draw_line((left, 88), (right, 88), color=_C_ACCENT, width=1.1)


@dataclass(frozen=True)
class _ListingNav:
    """One nonempty list in final PDF order. No need to retain rendered blocks."""
    sheet: int
    original: int
    numbers: str
    bottom: float


def _draw_navigation(doc: fitz.Document, listings: list[_ListingNav], offset: float) -> None:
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
                    _text(page, left + 12, top + 21, hint, 10, _C_INK)
                else:
                    hint = "すべての指摘はここまでです。"
                    _text(page, right - 12 - _text_width(hint, 10), top + 21, hint, 10, _C_INK)
                continue

            dest = listings[adjacent]
            # Inside one manuscript page, preserve the familiar range labels.
            # At a boundary, returning goes back to the sheet just left.
            if dest.original == current.original:
                label = f"一覧　{dest.numbers}"
            else:
                label = f"指摘ページ　p. {dest.original + 1}"
            label = f"←　前の{label}" if back else f"次の{label}　→"
            x = left + 12 if back else right - 12 - _text_width(label, FONT_SIZE)
            _text(page, x, top + 21, label, FONT_SIZE, _C_ACCENT, bold=True)
            area = fitz.Rect(left if back else mid, top, mid if back else right, top + NAV_HEIGHT)
            page.insert_link({"kind": fitz.LINK_GOTO, "from": area,
                              "page": dest.sheet, "to": fitz.Point(0, 0)})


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


def _pin_color(pin: CommentPin) -> tuple[float, ...]:
    return tuple(channel / 255 for channel in pin.rgb)


def _draw_number(page: fitz.Page, point: tuple[float, float], number: int,
                 pin: CommentPin, *, scale: float = 1, rotation: int = 0,
                 remote: bool = False) -> fitz.Rect:
    """Draw identical vector circles on paper and list, including numbers above 20."""
    center = fitz.Point(point)
    radius = scale * PIN_RADIUS
    page.draw_circle(center, radius, fill=_C_REMOTE if remote else _pin_color(pin),
                     color=_C_REMOTE_OUTLINE if remote else _C_BLACK,
                     width=0.9 * scale, fill_opacity=PIN_FILL_OPACITY)
    digits = str(number)
    # Size to the inner diameter. Center the actual digit width for all lengths.
    unit_width = fitz.get_text_length(digits, fontname="helv", fontsize=1)
    size = scale * min(SMALL_FONT_SIZE + 1, (2 * PIN_RADIUS - 3) / unit_width)
    digits_font = _helvetica()
    baseline = size * (digits_font.ascender + digits_font.descender) / 2
    offset = fitz.Point(-size * unit_width / 2, baseline) * fitz.Matrix(-rotation)
    page.insert_text(center + offset, digits, fontname="helv", fontsize=size,
                     color=_C_MUTED if remote else _C_BLACK, rotate=rotation)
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
    first_part: bool

    @property
    def bottom(self) -> float:
        return self.y + max(2 * PIN_RADIUS, sum(block["height"] for block in self.blocks))


def _paginate(entries: list[tuple[int, CommentPin]],
              prepared: PreparedComments) -> Iterator[list[_Entry]]:
    """Share the exact line breaks and page breaks between the two formats."""
    listing = []
    y = LIST_TOP
    for number, pin in entries:
        for part_index, part in enumerate(_comment_parts(prepared.blocks[pin.id])):
            height = max(2 * PIN_RADIUS, sum(block["height"] for block in part))
            if listing and (part_index or y + height > LIST_BOTTOM):
                yield listing
                listing = []
                y = LIST_TOP
            listing.append(_Entry(number, pin, y, part, first_part=part_index == 0))
            y = listing[-1].bottom + COMMENT_GAP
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
        if not entry.first_part:
            _text(page, right + pdfchecks.CENTER - 8, y + 11, "続き", 8, _C_MUTED)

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
                   transform: PaperTransform, local: dict[int, _LocalComment]) -> None:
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
        navigation: list[_ListingNav] = []
        offset = A4_W if two_up else 0
        for original, paper in enumerate(source):
            if progress:
                # Count original pages, including unmarked ones, not continuation sheets.
                progress(ExportProgress("原稿ページを作成中", original + 1, len(source), "原稿"))
            checkpoint()
            entries = groups.get(original, [])
            positions = pin_positions([pin for _, pin in entries], paper)
            targets = {}
            local_by_sheet = {}
            sheets = []
            placement = _fit_left(paper.rect) if two_up else fitz.Identity
            placements.append(placement)
            # A page without comments still occupies exactly one sheet.
            lists = list(_paginate(entries, prepared)) if entries else ([[]] if two_up else [])
            page_label = f"p. {original + 1}"
            ranges = [_range_label(items[0].number, items[-1].number) for items in lists if items]
            # In the legacy layout each original precedes its own first listing.
            first_list = output_pages + (0 if two_up else 1)
            _add_bookmarks(toc, first_list + 1, page_label, len(entries), ranges)
            for index, listing in enumerate(lists):
                checkpoint()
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
                _draw_heading(page, offset, title, comment_title, page_label, len(entries),
                              ranges, index, two_up and len(listing) < len(entries))
                # Link insertion reads the destination page's current transform.
                # Use the same drawing space for both directions of the jump.
                with drawing_space(page if two_up else doc[original], placement, two_up=two_up) as target:
                    local_by_sheet[page.number] = _draw_listing(
                        page, listing, offset, original, target.matrix, positions, targets, layers)
                # A long comment has a single completion state on its first sheet.
                rows = [(entry.number, entry.y) for entry in listing if entry.first_part]
                if rows:
                    check_rows[first_list + index] = rows
                if listing:
                    navigation.append(_ListingNav(first_list + index, original, ranges[index],
                                                  listing[-1].bottom))
                sheets.append(page.number)

            # A local continuation takes priority over jumping to part one.
            # Remote comments always navigate to their first sheet.
            for index in sheets if two_up else [original]:
                checkpoint()
                target_page = doc[index]
                with drawing_space(target_page, placement, two_up=two_up) as transform:
                    _mark_original(target_page, entries, positions, targets, transform,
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
        _draw_navigation(doc, navigation, offset)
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
