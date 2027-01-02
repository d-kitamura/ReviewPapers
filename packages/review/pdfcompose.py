"""Measure comments once, then paginate the same blocks for both layouts."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Literal, TypedDict

from packages.review import pdfchecks, texrender, textstyle
from packages.review.cancellation import checkpoint
from packages.review.errors import UserError
from packages.review.markers import pin_radius_pt
from packages.review.pdftext import (
    CODE_FONT_SIZE, FONT_SIZE, character_width, check_glyphs, literal_width, styled_width, text_width,
)
from packages.review.record import CommentPin, ReviewRecord, sorted_pins, validate_comments
from packages.review.revisions import WorkRevision
from packages.review.texlines import source_lines

A4_W, A4_H = 595, 842
MARGIN = pdfchecks.MARGIN
LINE_HEIGHT = 18
# Text baseline measured down from the line center in PDF points.
BODY_BASELINE = FONT_SIZE / 2 - 1
CODE_LINE_HEIGHT = 13
SOURCE_LABEL_HEIGHT = 19
SOURCE_PADDING = 12
COMMENT_GAP = 20
DATE_SIZE = 8
DATE_HEIGHT = 13
DATE_GAP = 10
LIST_TOP = 102
NAV_GAP = 14
NAV_HEIGHT = 34
# Reserve space before pagination so even a full page can carry both controls.
LIST_BOTTOM = A4_H - 26 - NAV_GAP - NAV_HEIGHT
LIST_HEIGHT = LIST_BOTTOM - LIST_TOP
TEXT_INSET = 26
LIST_WIDTH = A4_W - 2 * MARGIN - TEXT_INSET


# Only these values cross the export worker boundary. In particular, a
# formula carries its cache path and measurements, never an open document.
class TextRun(TypedDict):
    kind: Literal["text", "literal"]
    face: textstyle.Face
    value: str
    width: float
    height: float


class FormulaRun(TypedDict):
    kind: Literal["formula"]
    value: texrender.FormulaArtifact
    offset: float
    width: float
    height: float


class FormulaError(TypedDict):
    kind: Literal["error"]
    detail: str


Run = TextRun | FormulaRun


class Line(TypedDict):
    kind: Literal["line"]
    runs: list[Run]
    height: float
    literal: bool


class Display(TypedDict):
    kind: Literal["display"]
    run: FormulaRun
    height: float


class SourceBox(TypedDict):
    kind: Literal["source_box"]
    lines: list[str]
    height: float


def source_box(lines: list[str]) -> SourceBox:
    return {"kind": "source_box", "lines": lines,
            "height": len(lines) * CODE_LINE_HEIGHT + SOURCE_PADDING}


class SourceLabel(TypedDict):
    kind: Literal["source_label"]
    height: float


Block = Line | Display | SourceBox | SourceLabel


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


def comment_state(record: ReviewRecord) -> tuple:
    """Freeze the inputs to numbering, layout and the literal-source decision.

    Comments and selection rectangles can be edited in place. Holding a
    reference to them would silently extend approval to the next revision.
    """
    return tuple(
        (p.id, p.page, p.pdf_x, p.pdf_y, p.text, p.color, p.formatted,
         p.created_at.isoformat() if p.created_at else None,
         (p.selection.text, tuple(tuple(box) for box in p.selection.rects)) if p.selection else None)
        for p in record.comments
    )


def verify_comments(record: ReviewRecord, state: tuple) -> None:
    if comment_state(record) != state:
        raise UserError("確認後にコメントが変更されたため、PDFの発行を中止しました。"
                        "最新の内容を確認して、もう一度発行してください。")


@dataclass
class PreparedComments:
    """One export only. Share the very same typesetting between check and output."""
    blocks: dict[str, list[Block]]
    issues: list[FormulaIssue]
    state: tuple
    # Baseline for a resumed export. This is never consent to erase ticks.
    destination: WorkRevision | None = None


def prepare_comments(record: ReviewRecord, progress: ProgressCallback | None = None) -> PreparedComments:
    validate_comments(record.comments)
    prepared = PreparedComments({}, [], comment_state(record))
    for number, pin in enumerate(sorted_pins(record.comments), 1):
        if progress:
            progress(ExportProgress("コメント・数式を確認中", number, len(record.comments), "コメント"))
        checkpoint()
        try:
            # Even a page-sized formula must leave room for its timestamp.
            limit = LIST_HEIGHT - DATE_HEIGHT if pin.created_at else LIST_HEIGHT
            blocks, errors = build_comment_blocks(pin.text or " ", LIST_WIDTH, max_height=limit,
                                                   formatted=pin.formatted)
        except UserError as exc:
            raise UserError(f"p. {pin.page + 1} コメント{number}　{exc}") from exc
        prepared.blocks[pin.id] = blocks
        if errors:
            prepared.issues.append(FormulaIssue(pin.id, pin.page, number, "\n\n".join(errors)))
    verify_comments(record, prepared.state)
    return prepared


def _append_text_run(runs: list[Run], character: str, width: float,
                     face: textstyle.Face = textstyle.BODY) -> None:
    if runs and runs[-1]["kind"] == "text" and runs[-1]["face"] == face:
        runs[-1]["value"] += character
        runs[-1]["width"] += width
    else:
        runs.append({"kind": "text", "face": face, "value": character, "width": width,
                     "height": LINE_HEIGHT})


def _formula_run(segment: texrender.CommentSegment, maximum_width: float,
                 max_height: float, counter: texrender.EquationCounter) -> FormulaRun | FormulaError:
    try:
        artifact = texrender.render_formula(segment.source, counter=counter)
        # Match the body only for inline math. Keep the established align
        # scale and apply the page limits before wrapping and pagination.
        inline = segment.kind == "inline_math"
        preferred = texrender.inline_scale(FONT_SIZE) if inline else FONT_SIZE / 9
        # Leave room for the baseline adjustment even on a full-page formula.
        margin = 2 * BODY_BASELINE if inline else 8
        scale = min(preferred, maximum_width / artifact.width, (max_height - margin) / artifact.height)
        return {
            "kind": "formula",
            "value": artifact,
            "offset": BODY_BASELINE - texrender.inline_baseline(scale) if inline else 0,
            "width": artifact.width * scale,
            "height": artifact.height * scale,
        }
    except texrender.TeXEnvironmentError:
        raise
    except (texrender.TeXSyntaxError, texrender.TeXRenderError) as exc:
        # Only input errors offer the option to print the literal source.
        # Filesystem failures and cancellation must stop this export.
        return {"kind": "error", "detail": str(exc) or type(exc).__name__}


def _plain_text_blocks(text: str, maximum_width: float) -> list[Block]:
    blocks: list[Block] = []
    runs: list[Run] = []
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
        width = literal_width(character)
        if runs and line_width + width > maximum_width:
            flush()
        _append_text_run(runs, character, width)
        line_width += width
    flush()
    return blocks


def build_comment_blocks(comment: str, maximum_width: float, *,
                         max_height: float = LIST_HEIGHT,
                         formatted: bool = True) -> tuple[list[Block], list[str]]:
    """Keep diagnostics separate from every block that may reach the student."""
    try:
        segments = textstyle.parse(comment, formatted)
    except texrender.TeXSyntaxError as exc:
        # With unmatched delimiters there is no reliable math/text boundary.
        return _plain_text_blocks(comment, maximum_width), [str(exc)]

    errors = []
    blocks: list[Block] = []
    current_runs: list[Run] = []
    current_width = 0.0

    def flush_line(force: bool = False) -> None:
        nonlocal current_runs, current_width
        if current_runs or force:
            # Reserve both sides before pagination. The text stays centered
            # and neither the next line nor its link can overlap the formula.
            height = LINE_HEIGHT
            for run in current_runs:
                if run["kind"] == "formula":
                    height = max(height, run["height"] + 2 * abs(run["offset"]))
            blocks.append({
                "kind": "line",
                "runs": current_runs, "literal": False,
                "height": height,
            })
        current_runs = []
        current_width = 0.0

    counter = texrender.EquationCounter()
    for segment in segments:
        checkpoint()
        if segment.kind == "text":
            plain = segment.source.replace(r"\$", "$").replace("\r\n", "\n").replace("\r", "\n")
            plain = plain.expandtabs(4)
            check_glyphs(plain.replace("\n", ""))
            for character in plain:
                if character == "\n":
                    flush_line(force=True)
                    continue
                width = (character_width(character) if segment.face == textstyle.BODY
                         else styled_width(character, segment.face))
                if current_runs and current_width + width > maximum_width:
                    flush_line()
                _append_text_run(current_runs, character, width, segment.face)
                current_width += width
            continue

        formula = _formula_run(segment, maximum_width, max_height, counter)
        if formula["kind"] == "error":
            errors.append(formula["detail"])
            if segment.kind == "inline_math" and "\n" not in segment.source:
                # Leave a short literal in the sentence just like a rendered
                # inline formula. Long or multiline sources still wrap below.
                width = sum(literal_width(char) for char in segment.source)
                if width <= maximum_width:
                    if current_runs and current_width + width > maximum_width:
                        flush_line()
                    current_runs.append({"kind": "literal", "face": textstyle.BODY, "value": segment.source,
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
        blocks.append(source_box(code_lines))
    return blocks, errors


def number_label(n: int) -> str:
    if n > 50:
        return str(n)
    if n <= 20:
        return chr(ord("①") + n - 1)
    if n <= 35:
        return chr(ord("㉑") + n - 21)
    return chr(ord("㊱") + n - 36)


def range_label(first: int, last: int) -> str:
    """Match the pins up to Unicode's ㊿. Never mix formats across that boundary."""
    label = str if last > 50 else number_label
    return label(first) if first == last else f"{label(first)}〜{label(last)}"


def _needs_date_row(pin: CommentPin, blocks: list[Block]) -> bool:
    """Use free space on line one without rewrapping text or shrinking math."""
    if not pin.created_at:
        return False
    if not blocks or blocks[0]["kind"] != "line":
        return True
    width = sum(run["width"] for run in blocks[0]["runs"])
    return width + DATE_GAP + text_width(pin.creation_label(), DATE_SIZE) > LIST_WIDTH


def comment_parts(blocks: list[Block], *, first_reserve: float = 0) -> Iterator[list[Block]]:
    """Keep ordinary entries together. Split oversized entries at line boundaries.

    Each slice fits on an empty page. Keep the copy label and its box together,
    repeating the label if the TeX source itself spans several pages.
    """
    part: list[Block] = []
    # Only the first part has a checkbox and creation date. Later parts
    # can use the full page height, including source-only continuations.
    height = first_reserve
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
                part.append(source_box(chunk))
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
class Entry:
    """One comment (or part of a long comment) placed on one list page."""
    number: int
    pin: CommentPin
    y: float
    blocks: list[Block]
    first_part: bool
    date_below: bool = False

    @property
    def height(self) -> float:
        body = max(2 * pin_radius_pt(self.number), sum(block["height"] for block in self.blocks))
        return body + (DATE_HEIGHT if self.date_below else 0)

    @property
    def bottom(self) -> float:
        return self.y + self.height


def paginate(entries: list[tuple[int, CommentPin]],
              prepared: PreparedComments) -> Iterator[list[Entry]]:
    """Share the exact line breaks and page breaks between the two formats."""
    listing = []
    y = LIST_TOP
    for number, pin in entries:
        blocks = prepared.blocks[pin.id]
        below = _needs_date_row(pin, blocks)
        parts = comment_parts(blocks, first_reserve=DATE_HEIGHT if below else 0)
        for part_index, part in enumerate(parts):
            first = part_index == 0
            entry = Entry(number, pin, y, part, first_part=first, date_below=first and below)
            if listing and (not first or entry.bottom > LIST_BOTTOM):
                yield listing
                listing = []
                entry.y = LIST_TOP
            listing.append(entry)
            y = entry.bottom + COMMENT_GAP
    if listing:
        yield listing
