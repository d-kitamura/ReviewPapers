"""Literal search over manuscript text and confirmed comment sources.

All match offsets refer to the original text, never the normalized search key.
Only the active PDF hit needs geometry. Keep the index free of image data,
MuPDF objects and Tk objects so matching can run on a worker.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import Event
import unicodedata

import fitz

from packages.review.geometry import display_matrix
from packages.review.record import CommentPin, sorted_pins


@dataclass(frozen=True)
class Source:
    page: int
    text: str
    pin_id: str | None = None
    number: int | None = None


@dataclass(frozen=True)
class Match:
    source: Source
    start: int
    end: int

    def excerpt(self, context: int = 24) -> tuple[str, str, str]:
        """Return three literal parts for a single-line, highlighted snippet."""
        text = self.source.text
        left, right = max(0, self.start - context), min(len(text), self.end + context)
        before = ("…" if left else "") + text[left:self.start]
        after = text[self.end:right] + ("…" if right < len(text) else "")
        return before, text[self.start:self.end], after


def comment_sources(pins: list[CommentPin]) -> list[Source]:
    # Snapshot the text and stable ID, not a live pin or the rendered equation.
    return [Source(pin.page, pin.text, pin.id, number)
            for number, pin in enumerate(sorted_pins(pins), start=1)]


def _lines(page: fitz.Page):
    # Use the same character stream for indexing and navigation. In particular,
    # get_text("text") and "rawdict" need not agree on the location of spaces.
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            yield [char for span in line["spans"] for char in span["chars"]]


def page_source(page: fitz.Page) -> Source:
    text = "\n".join("".join(c["c"] for c in line) for line in _lines(page))
    return Source(page.number, text)


def match_rects(page: fitz.Page, match: Match) -> list[tuple[float, float, float, float]]:
    """Return one displayed-page rectangle per line, including rotated pages."""
    rotation = display_matrix(page)
    rects = []
    offset = 0
    for line in _lines(page):
        bounds = fitz.Rect()
        for char in line:
            if offset >= match.end:
                break
            offset += len(char["c"])
            if offset > match.start and not char["c"].isspace():
                bounds |= fitz.Rect(char["bbox"])
        if not bounds.is_empty and not bounds.is_infinite:
            visible = (bounds * rotation) & page.rect
            if not visible.is_empty:
                rects.append(tuple(visible))
        if offset >= match.end:
            break
        offset += 1  # newline inserted by page_source
    return rects


def selection_query(text: str) -> str:
    """Flatten a selection for the single-line entry, using the index's wrap rules."""
    lines = text.splitlines()
    if not lines:
        return ""
    parts = [lines[0]]
    for before, after in zip(lines, lines[1:]):
        if not (_japanese(before[-1:]) and _japanese(after[:1])):
            parts.append(" ")
        parts.append(after)
    return "".join(parts).strip()


def _fold(text: str) -> tuple[str, list[int]]:
    # A ligature or case fold may produce multiple characters. Record their
    # common source position so a match never shifts the next highlight.
    chars = []
    offsets = []
    skip = 0
    for i, original in enumerate(text):
        if i < skip:
            continue
        # Japanese line wraps normally have no word separator. English
        # wraps and explicit spaces are treated as one space.
        if (original == "\n" and 0 < i < len(text) - 1
                and _japanese(text[i - 1]) and _japanese(text[i + 1])):
            continue
        if original.isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                offsets.append(i)
            continue
        # Half-width voiced kana can occupy two characters (e.g. ｶﾞ).
        # Compose the mark with its base before comparing it with ガ.
        if i + 1 < len(text) and text[i + 1] in "\uff9e\uff9f\u3099\u309a":
            original += text[i + 1]
            skip = i + 2
        folded = unicodedata.normalize("NFKC", original).casefold()
        chars.append(folded)
        offsets.extend([i] * len(folded))
    return "".join(chars).rstrip(), offsets


def _japanese(char: str) -> bool:
    return ("\u3040" <= char <= "\u30ff" or "\u3400" <= char <= "\u9fff"
            or "\uf900" <= char <= "\ufaff")


def find_all(query: str, sources: list[Source], cancel: Event | None = None) -> list[Match]:
    """One result per non-overlapping occurrence, in page and source order."""
    needle, _ = _fold(query)
    if not needle:
        return []
    hits = []
    for source in sorted(sources, key=lambda item: (item.page, item.pin_id is not None)):
        if cancel is not None and cancel.is_set():
            return []
        haystack, indices = _fold(source.text)
        pos = 0
        while (start := haystack.find(needle, pos)) != -1:
            pos = start + len(needle)
            first, end = indices[start], indices[pos - 1] + 1
            if end < len(source.text) and source.text[end] in "\uff9e\uff9f\u3099\u309a":
                end += 1
            hits.append(Match(source, first, end))
            while pos < len(haystack) and indices[pos] < end:
                pos += 1
    return hits
