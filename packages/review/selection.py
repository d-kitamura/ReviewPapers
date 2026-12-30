"""Character-level text selection on one PDF page, in displayed page points."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import re

import fitz

from packages.review.errors import UserError
from packages.review.geometry import display_matrix
from packages.review.markers import pin_radius_pt
from packages.review.record import CommentPin, TextSelection


def join_original(text: str) -> str:
    """Join PDF lines for insertion and copying. The stored line/rectangle pairs must stay intact."""
    # A line end can hide a word space ("proposed\nmethod", "Fig.\n2").
    # Keep existing spaces and hyphens, and never add spaces around Japanese.
    def separator(match: re.Match[str]) -> str:
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end():match.end() + 1]
        if not before or not after or not (before + after).isascii():
            return ""
        if (before.isalnum() or before in ".,:;!?%)]") and (after.isalnum() or after in "(["):
            return " "
        return ""

    return re.sub(r"[\r\n]+", separator, text)


@dataclass
class Character:
    text: str
    box: fitz.Rect


@dataclass
class Line:
    box: fitz.Rect
    chars: list[Character]
    # Compare columns in reading coordinates, even on a rotated display.
    span: tuple[float, float]


Position = tuple[int, int]


def _distance(box: fitz.Rect, x: float, y: float) -> float:
    dx = max(box.x0 - x, 0, x - box.x1)
    dy = max(box.y0 - y, 0, y - box.y1)
    return dx * dx + dy * dy


class PageText:
    def __init__(self, page: fitz.Page, *, legacy_units: bool = False):
        self.bounds = page.rect
        self.lines: list[Line] = []
        # Don't copy image streams into the text cache on photo-heavy pages.
        raw = page.get_text("rawdict", flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)
        rotation = page.rotation_matrix if legacy_units else display_matrix(page)
        for block in raw["blocks"]:
            for line in block.get("lines", []):
                chars = []
                for span in line["spans"]:
                    for item in span["chars"]:
                        box = fitz.Rect(item["bbox"]) * rotation
                        if not box.is_empty and not box.is_infinite and box.intersects(self.bounds):
                            chars.append(Character(item["c"], box))
                if any(char.text.strip() for char in chars):
                    raw_box = fitz.Rect(line["bbox"])
                    dx, dy = line.get("dir", (1, 0))
                    span = (raw_box.x0, raw_box.x1) if abs(dx) >= abs(dy) else (raw_box.y0, raw_box.y1)
                    self.lines.append(Line(raw_box * rotation, chars, span))

    def locate(self, x: float, y: float, *, nearest: bool = False) -> Position | None:
        """Start on a glyph only. Allow the other end to reach the line margin."""
        if not self.lines:
            return None
        if not nearest:
            # Most hover events miss the text. Do not compute distances to
            # every line and glyph unless dragging out to the line margins.
            hits = [(abs(y - (line.box.y0 + line.box.y1) / 2),
                     abs(x - (char.box.x0 + char.box.x1) / 2), i, j)
                    for i, line in enumerate(self.lines)
                    if line.box.y0 <= y < line.box.y1 and line.box.x0 <= x < line.box.x1
                    for j, char in enumerate(line.chars)
                    if char.box.x0 <= x < char.box.x1 and char.box.y0 <= y < char.box.y1
                    and char.text.strip()]
            return min(hits)[2:] if hits else None
        line_index = min(range(len(self.lines)), key=lambda i: (
            _distance(self.lines[i].box, x, y),
            abs(y - (self.lines[i].box.y0 + self.lines[i].box.y1) / 2)))
        line = self.lines[line_index]
        char_index = min(range(len(line.chars)), key=lambda i: (
            _distance(line.chars[i].box, x, y),
            abs(x - (line.chars[i].box.x0 + line.chars[i].box.x1) / 2)))
        return line_index, char_index

    def step(self, end: Position, direction: int) -> Position:
        """Move the active end by one visible glyph. Keep it on this page."""
        if direction not in (-1, 1):
            raise ValueError("Expected one step left or right")
        row, index = end
        left, right = self.lines[row].span
        index += direction
        while 0 <= row < len(self.lines):
            line = self.lines[row]
            # Like select(), avoid stepping into an interleaved second column.
            if row == end[0] or (line.span[0] < right and line.span[1] > left):
                while 0 <= index < len(line.chars):
                    # select() trims spaces at its edges, so skip invisible steps.
                    if line.chars[index].text.strip():
                        return row, index
                    index += direction
            row += direction
            if 0 <= row < len(self.lines):
                index = 0 if direction > 0 else len(self.lines[row].chars) - 1
        return end

    def endpoints(self, selection: TextSelection, *,
                  original_boxes: bool = False) -> tuple[Position, Position] | None:
        """Recover glyphs from v1 work files, without persisting extraction indices.

        A repeated phrase, a different extraction order or a second text layer
        can make a text-only match unsafe. Require the entire original geometry
        and text to round-trip before making either end draggable.
        """
        # Earlier v1 files may have a slightly outlying, but valid, glyph
        # box. Match those against the same raw glyphs for handle editing.
        if not original_boxes and any(not self.bounds.contains(fitz.Rect(rect))
                                      for rect in selection.rects):
            original_boxes = True

        def matches(a, b):
            return all(abs(x - y) <= 0.1 for x, y in zip(a, b))

        def span(text, rect):
            found = None
            bounds = fitz.Rect(rect)
            for i, line in enumerate(self.lines):
                if not line.box.intersects(bounds):
                    continue
                for j, char in enumerate(line.chars):
                    if not char.text or not text.startswith(char.text):
                        continue
                    if not bounds.intersects(char.box):
                        continue
                    length = 0
                    for k in range(j, len(line.chars)):
                        part = line.chars[k].text
                        if not text.startswith(part, length):
                            break
                        length += len(part)
                        if length == len(text):
                            candidate = self._select((i, j), (i, k), clip=not original_boxes)
                            if candidate.rects and matches(candidate.rects[0], rect):
                                if found is not None:
                                    return None
                                found = (i, j), (i, k)
                            break
            return found

        parts = selection.text.split("\n")
        if len(parts) != len(selection.rects):
            return None
        first = span(parts[0], selection.rects[0])
        last = first if len(parts) == 1 else span(parts[-1], selection.rects[-1])
        if not first or not last or first[0] > last[1]:
            return None
        rebuilt = self._select(first[0], last[1], clip=not original_boxes)
        if (rebuilt.text == selection.text and len(rebuilt.rects) == len(parts)
                and all(map(matches, rebuilt.rects, selection.rects))):
            return first[0], last[1]
        return None

    def corrected_units(self, page: fitz.Page, selection: TextSelection,
                        *, oversized: bool) -> TextSelection:
        """Map old unscaled translations only when both geometries round-trip."""
        matched = self.endpoints(selection)
        old = PageText(page, legacy_units=True)
        ends = old.endpoints(selection, original_boxes=oversized)
        if matched is not None:
            if ends is not None and page.rotation_matrix != display_matrix(page):
                raise UserError("新旧の座標で同じ文字列が別の位置にあります。元のファイルを保管してください。")
            return selection
        if ends is not None:
            # Clipping may remove entire glyphs. Match geometry, not indices.
            original = old._select(*ends, clip=False)
            matrix = ~page.rotation_matrix * display_matrix(page)
            moved = TextSelection(original.text, [tuple(fitz.Rect(box) * matrix)
                                                  for box in original.rects])
            found = self.endpoints(moved, original_boxes=True)
            if found is not None:
                return self.select(*found)
        raise UserError("特殊な座標単位の原稿で選択範囲を特定できません。元のファイルを保管してください。")

    def select(self, start: Position, end: Position) -> TextSelection:
        """Include both end characters, even on a short or reversed drag."""
        return self._select(start, end, clip=True)

    def _select(self, start: Position, end: Position, *, clip: bool) -> TextSelection:
        # Raw boxes are needed only to verify old edge selections before
        # recovering them. Geometry for new annotations stays on the page.
        (first, left), (last, right) = sorted((start, end))
        # Some PDFs interleave left and right lines. If both ends are in
        # the same column, ignore lines outside their shared horizontal span.
        a, b = self.lines[first].span, self.lines[last].span
        col_left, col_right = max(a[0], b[0]), min(a[1], b[1])
        texts = []
        rects = []
        for i in range(first, last + 1):
            line = self.lines[i]
            if first < i < last and col_left < col_right:
                if line.span[1] <= col_left or line.span[0] >= col_right:
                    continue
            lo = left if i == first else 0
            hi = right + 1 if i == last else len(line.chars)
            while hi > lo and not line.chars[hi - 1].text.strip():
                hi -= 1
            while lo < hi and not line.chars[lo].text.strip():
                lo += 1
            if lo == hi:
                continue
            chars = line.chars[lo:hi]
            rect = fitz.Rect(chars[0].box)
            for char in chars[1:]:
                rect |= char.box
            if clip:
                rect &= self.bounds
                if rect.is_empty:
                    continue
            texts.append("".join(char.text for char in chars))
            rects.append(tuple(rect))
        return TextSelection("\n".join(texts), rects)


class PageTextCache:
    """Reuse displayed coordinates for one immutable manuscript, at any zoom."""

    MAX_PAGES = 3
    MAX_CHARS = 15_000

    def __init__(self, doc: fitz.Document):
        self._doc = doc
        self._pages: OrderedDict[int, tuple[PageText, int]] = OrderedDict()
        self._chars = 0

    def get(self, page: int) -> PageText:
        if page in self._pages:
            self._pages.move_to_end(page)
            return self._pages[page][0]

        text = PageText(self._doc[page])
        count = sum(len(line.chars) for line in text.lines)
        # The active page must remain usable even for a very dense PDF.
        # In that case keep it alone and evict it on the next page change.
        while self._pages and (len(self._pages) >= self.MAX_PAGES
                               or self._chars + count > self.MAX_CHARS):
            _, (_, removed) = self._pages.popitem(last=False)
            self._chars -= removed
        self._pages[page] = (text, count)
        self._chars += count
        return text

    def clear(self) -> None:
        self._pages.clear()
        self._chars = 0


def selection_anchor(selection: TextSelection, number: int = 1) -> tuple[float, float]:
    """Keep the circle just outside the first character's upper-left corner."""
    x, y, _, _ = selection.rects[0]
    radius = pin_radius_pt(number)
    return x - radius - 0.5, y - radius / 2


def _nearby_positions(x: float, y: float, step: float, rings: int):
    """Search successive squares around the requested location, nearest first."""
    yield x, y
    for ring in range(1, rings + 1):
        for offset in range(ring + 1):
            for side in (-ring, ring):
                for along in ((0,) if not offset else (-offset, offset)):
                    yield x + along * step, y + side * step
                    if offset != ring:
                        yield x + side * step, y + along * step


def pin_positions(pins: list[CommentPin], page: fitz.Page, *,
                  first_number: int = 1) -> dict[str, tuple[float, float]]:
    """Resolve one page without changing the saved points or the reading order.

    Recompute range markers from their highlights, including older work files
    whose saved marker could be at the far end of the line. A point comment
    has no highlight, so give its original click priority.
    """
    positions: dict[str, tuple[float, float]] = {}
    bounds = page.rect
    width, height = bounds.width, bounds.height
    # Assign global numbers before prioritising points over ranges. The same
    # page can contain both sizes even when its first visible row is #99.
    numbers = {pin.id: n for n, pin in enumerate(pins, first_number)}
    radii = {key: pin_radius_pt(n) + 0.5 for key, n in numbers.items()}
    largest = max(radii.values(), default=0)
    highlights = [fitz.Rect(rect) for pin in pins if pin.selection for rect in pin.selection.rects]
    # Word boxes let a second marker use the other side of a short table cell
    # instead of masking the line immediately above it. No image data needed.
    words = []
    if highlights:
        rotation = display_matrix(page)
        words = [fitz.Rect(word[:4]) * rotation for word in page.get_text("words")]

    def clamp(x, y, radius):
        return (max(radius, min(x, width - radius)),
                max(radius, min(y, height - radius)))

    # The cell side bounds every possible collision distance, including
    # the #99/#100 transition and the gap between rectangular PDF links.
    # More distant cells can never veto a candidate. Keep the exact test
    # and the order of the search so screen and PDF positions stay identical.
    cell = 2 * largest + 1
    occupied: dict[tuple[int, int], list[tuple[float, float, float]]] = {}

    def free(x, y, radius):
        col, row = int(x / cell), int(y / cell)
        for i in (col, col - 1, col + 1):
            for j in (row, row - 1, row + 1):
                for px, py, other in occupied.get((i, j), ()):
                    gap = radius + other + 1
                    if abs(x - px) < gap and abs(y - py) < gap:
                        return False
        return True

    for pin in sorted(pins, key=lambda item: item.selection is not None):
        radius = radii[pin.id]
        spacing = radius + largest + 1
        if pin.selection:
            x, y = selection_anchor(pin.selection, numbers[pin.id])
            x0, y0, x1, _ = pin.selection.rects[0]
            preferred = [(x, y), (x, y0), (x0, y0 - radius), (x0 + radius, y0 - radius)]
            if x1 - x0 <= spacing:
                preferred.extend([(x1 + radius, y), (x1 + radius, y0),
                                  (x1 + radius, y0 + radius / 2)])
        else:
            x, y = pin.pdf_x, pin.pdf_y
            preferred = [(x, y)]
        x, y = clamp(x, y, radius)
        choice = None
        for cx, cy in preferred:
            cx, cy = clamp(cx, cy, radius)
            if not free(cx, cy, radius):
                continue
            if pin.selection and any(_distance(box, cx, cy) < radius ** 2 for box in highlights):
                continue
            if choice is None:
                choice = cx, cy
            if not pin.selection or all(_distance(box, cx, cy) >= radius ** 2 for box in words):
                choice = cx, cy
                break
        if choice is None:
            # Only expand as far as necessary. Never jump to a line margin.
            # On a saturated page the original position remains the last resort.
            rings = min(len(positions) + 1, int(max(width, height) / spacing) + 1)
            for cx, cy in _nearby_positions(x, y, spacing, rings):
                cx, cy = clamp(cx, cy, radius)
                if free(cx, cy, radius):
                    choice = cx, cy
                    break
        px, py = positions[pin.id] = choice or (x, y)
        occupied.setdefault((int(px / cell), int(py / cell)), []).append((px, py, radius))
    return positions
