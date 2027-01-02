"""A small, non-executing subset of LaTeX text styles for review comments.

Identify math first. Only scan text between formulas for balanced markup;
neither braces in TeX nor transformations for display affect source offsets.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
import unicodedata
from typing import Iterator

from packages.review import texrender


@dataclass(frozen=True)
class Face:
    family: str = "body"
    bold: bool = False
    shape: str = "up"
    reduced: bool = False  # a lowercase letter rendered as a small capital

    def visible(self, text: str) -> str:
        return text.upper() if self.reduced else text

    def apply(self, name: str, japanese: bool) -> Face:
        if name == "normal":
            return BODY
        if name == "emph":
            if japanese:
                return replace(self, bold=not self.bold)
            return replace(self, shape="up" if self.shape in ("it", "sl") else "it")
        if name in ("bf", "md"):
            return replace(self, bold=name == "bf")
        if name in ("rm", "sf", "tt"):
            family = {"rm": "mincho", "sf": "gothic", "tt": "fixed"}.get(name, name) if japanese else name
            return replace(self, family=family)
        # An italic Japanese glyph is a slanted form of the current family.
        # Do not let a Latin italic font pick an unrelated CJK fallback.
        shape = {"it": "sl", "sc": "up"}.get(name, name) if japanese else name
        return replace(self, shape=shape)


BODY = Face()


@dataclass(frozen=True)
class Segment(texrender.CommentSegment):
    face: Face = BODY
    # A formula after hidden delimiters still selects its exact raw input.
    start: int | None = None


_COMMAND = re.compile(r"(?<!\\)(?P<slashes>\\+)(?:text(?P<style>rm|sf|tt|bf|md|it|sl|sc|up|normal)|(?P<em>emph))[ \t]*\{")
_TOKEN = re.compile(_COMMAND.pattern + r"|\\[{}]|[{}]")
# Spaces and Latin punctuation follow the surrounding Latin typeface.
_JAPANESE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\ufe30-\ufe4f\uff01-\uffef\U00020000-\U000323af]")


def has_markup(text: str) -> bool:
    """Conservative test for old work files, including incomplete examples."""
    if not isinstance(text, str) or not _COMMAND.search(text):
        return False
    if "$" not in text and r"\begin" not in text:
        return True
    try:
        return any(p.kind == "text" and _COMMAND.search(p.source)
                   for p in texrender.parse_comment(text))
    except texrender.TeXSyntaxError:
        return True


def _actions(text: str, ranges: list[tuple[int, int]]) -> dict[int, tuple[int, str]]:
    """Plan paired edits first. Unfinished and empty commands stay readable.

    An action has an exclusive end and either a style name, a pop (empty)
    or a literal escape. Use a stack instead of recursion for pasted input.
    """
    stack: list[re.Match[str] | None] = []
    actions = {}
    literal_depth = None
    for first, last in ranges:
        for match in _TOKEN.finditer(text, first, last):
            if match["slashes"]:
                stack.append(match)
                if literal_depth is None and len(match["slashes"]) % 2 == 0:
                    literal_depth = len(stack)
            elif match[0] == "{":
                stack.append(None)
            elif match[0] == "}" and stack:
                opener = stack.pop()
                if literal_depth is not None:
                    if len(stack) < literal_depth:
                        literal_depth = None
                        pos = opener.start()
                        actions[pos] = (pos + 1, "escape")
                elif opener and match.start() > opener.end():
                    pos = opener.end("slashes") - 1
                    actions[pos] = (opener.end(), opener["style"] or "emph")
                    actions[match.start()] = (match.end(), "")
    return actions


def _runs(text: str, latin: Face, japanese: Face) -> Iterator[Segment]:
    if latin == japanese and latin.shape != "sc":
        yield Segment("text", text, latin)
        return
    small = replace(latin, reduced=True)
    start = 0
    current = None
    for index, char in enumerate(text):
        face = japanese if _JAPANESE.match(char) else latin
        if face.shape == "sc" and char.islower() and "LATIN" in unicodedata.name(char, ""):
            face = small
        if current is not None and face != current:
            yield Segment("text", text[start:index], current)
            start = index
        current = face
    if current is not None:
        yield Segment("text", text[start:], current)


def parse(text: str, formatted: bool = True) -> list[Segment]:
    parts = texrender.parse_comment(text)
    if not formatted or not _COMMAND.search(text):
        return [Segment(p.kind, p.source) for p in parts]

    ranges = []
    offset = 0
    for part in parts:
        end = offset + len(part.source)
        if part.kind == "text":
            ranges.append((offset, end))
        offset = end

    # Interleave markup and opaque formulas in their original order.
    actions = _actions(text, ranges)
    if not actions:
        return [Segment(p.kind, p.source) for p in parts]
    stack = [(BODY, BODY)]
    result = []
    offset = 0
    for part in parts:
        end = offset + len(part.source)
        if part.kind != "text":
            result.append(Segment(part.kind, part.source, start=offset))
        else:
            cursor = offset
            for pos in range(offset, end):
                if pos not in actions:
                    continue
                if pos > cursor:
                    result.extend(_runs(text[cursor:pos], *stack[-1]))
                cursor, name = actions[pos]
                if not name:
                    stack.pop()
                elif name != "escape":
                    latin, japanese = stack[-1]
                    stack.append((latin.apply(name, False), japanese.apply(name, True)))
            if cursor < end:
                result.extend(_runs(text[cursor:end], *stack[-1]))
        offset = end
    # Do not turn an otherwise nonempty comment into a blank PDF entry.
    if not any(p.source.strip() for p in result):
        return [Segment(p.kind, p.source) for p in parts]
    return result


def summary(text: str, formatted: bool) -> str:
    """Single-font list rows keep math source and omit styling delimiters."""
    if not formatted or not has_markup(text):
        return text
    try:
        return "".join(s.source for s in parse(text))
    except texrender.TeXSyntaxError:
        return text
