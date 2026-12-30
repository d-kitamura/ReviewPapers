"""Keep glyph measurement, fallback and actual PDF text in agreement."""

from __future__ import annotations

from functools import lru_cache
from itertools import groupby
import os
from pathlib import Path
import sys

import fitz

from packages.review.errors import UserError

FONT_SIZE = 11
CODE_FONT_SIZE = 9
_C_BLACK = (0, 0, 0)
FONT_NAME = "JaFont"


def find_japanese_font() -> str | None:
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


FONT_FILE = find_japanese_font()


@lru_cache(maxsize=1)
def helvetica() -> fitz.Font:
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


def check_glyphs(text: str) -> None:
    for char in dict.fromkeys(text):
        code = ord(char)
        if (not char.isprintable() and not char.isspace()
                or _needs_fallback(char, FONT_FILE)
                and not helvetica().has_glyph(code, fallback=True)):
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


def draw_text(page: fitz.Page, x: float, y: float, text: str,
          fontsize: float = FONT_SIZE, color: tuple = _C_BLACK, *,
          bold: bool = False) -> None:
    check_glyphs(text)
    options = {"fontsize": fontsize, "color": color}
    if FONT_FILE:
        options.update(fontname=FONT_NAME, fontfile=FONT_FILE)
    else:
        options["fontname"] = "helv"
    if bold:
        options.update(render_mode=2, border_width=0.018, fill=color)
    for fallback, chars in groupby(text, lambda c: _needs_fallback(c, FONT_FILE)):
        run = "".join(chars)
        if fallback:
            writer = fitz.TextWriter(page.rect)
            writer.append((x, y), run, font=helvetica(), language="ja", fontsize=fontsize)
            writer.write_text(page, color=color)
            if any(ord(c) > 0xFFFF for c in run):
                _actual_text(page, run)
        else:
            page.insert_text((x, y), run, **options)
        x += text_width(run, fontsize)


@lru_cache(maxsize=1)
def _mono_font() -> fitz.Font:
    return fitz.Font("cour")


class CommentFonts:
    """Give comment text an exact Unicode mapping without changing its glyphs.

    Identity-H uses a glyph ID as a character code. Several Unicode characters
    can share that ID, so a single inverse map cannot distinguish e.g. '-' and
    '‑'. Use a second Type0 dictionary only on collisions. The descendant font,
    glyph program and widths stay shared. Never edit an imported paper font.
    """

    def __init__(self, doc: fitz.Document):
        self.doc = doc
        self.maps: list[dict[int, str]] = []
        self.refs: list[int] = []
        self._page = None
        self._installed = set()

    def _index(self, char: str) -> int:
        glyph = _font_metrics(FONT_FILE).has_glyph(ord(char))
        for index, mapping in enumerate(self.maps):
            if mapping.setdefault(glyph, char) == char:
                return index
        self.maps.append({glyph: char})
        return len(self.maps) - 1

    def _install(self, page: fitz.Page, index: int) -> str:
        name = f"RPText{index}"
        if self._page != page.xref:
            self._page = page.xref
            self._installed.clear()
        if index not in self._installed:
            base = page.insert_font(fontname=FONT_NAME, fontfile=FONT_FILE)
            if index == len(self.refs):
                ref = self.doc.get_new_xref()
                self.doc.update_object(ref, self.doc.xref_object(base))
                self.refs.append(ref)
            # A second review may already contain RPText in an imported form.
            # Install our reference in the listing page's own resource scope.
            m = fitz.mupdf
            pdf = m.pdf_document_from_fz_document(self.doc.this)
            resources = m.pdf_page_resources(m.pdf_page_from_fz_page(page.this))
            fonts = m.pdf_dict_gets(resources, "Font")
            m.pdf_dict_puts(fonts, name, m.pdf_new_indirect(pdf, self.refs[index], 0))
            self._installed.add(index)
        return name

    def draw(self, page: fitz.Page, x: float, y: float, text: str) -> None:
        # Keep the existing fallback for symbols outside the Japanese font.
        def face(char):
            if not FONT_FILE or _needs_fallback(char, FONT_FILE):
                return None
            return self._index(char)

        for index, group in groupby(text, face):
            run = "".join(group)
            if index is None:
                draw_text(page, x, y, run)
            else:
                page.insert_text((x, y), run, fontsize=FONT_SIZE, color=_C_BLACK,
                                 fontname=self._install(page, index))
            x += text_width(run, FONT_SIZE)

    def finish(self) -> None:
        """Write only the codes actually used, once per resource per export."""
        for index, ref in enumerate(self.refs):
            entries = [f"<{cid:04X}> <{ord(char):04X}>" for cid, char in sorted(self.maps[index].items())]
            lines = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
                     "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
                     f"/CMapName /RPText{index}-UCS def", "/CMapType 2 def",
                     "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
            for start in range(0, len(entries), 100):
                batch = entries[start:start + 100]
                lines.extend([f"{len(batch)} beginbfchar", *batch, "endbfchar"])
            lines.extend(["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end", ""])
            cmap = self.doc.get_new_xref()
            self.doc.update_object(cmap, "<<>>")
            self.doc.update_stream(cmap, "\n".join(lines).encode("ascii"))
            self.doc.xref_set_key(ref, "ToUnicode", f"{cmap} 0 R")


def _literal_font(char: str) -> fitz.Font:
    # The built-in one-byte Courier encoding turns non-Latin text into dots.
    # Keep ASCII (including backslashes, spaces and _) in the monospace font.
    mono = _mono_font()
    if char.isascii() or mono.has_glyph(ord(char)):
        return mono
    if FONT_FILE and _font_metrics(FONT_FILE).has_glyph(ord(char)):
        return _font_metrics(FONT_FILE)
    return mono  # TextWriter can select a fallback for other math symbols.


@lru_cache(maxsize=1024)
def _visible_char(char: str) -> str:
    if char.isascii() or _literal_font(char).has_glyph(ord(char), fallback=True):
        return char
    return f"[U+{ord(char):04X}]"


def literal_width(char: str) -> float:
    return _literal_font(char).text_length(_visible_char(char), fontsize=FONT_SIZE)


def literal_line(page: fitz.Page, x: float, y: float, text: str,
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


@lru_cache(maxsize=1)
def _font_metrics(path: str) -> fitz.Font:
    return fitz.Font(fontfile=path)


def text_width(text: str, fontsize: float) -> float:
    return sum(character_width(char, fontsize) for char in text)


def character_width(character: str, fontsize: float = FONT_SIZE) -> float:
    font = (_font_metrics(FONT_FILE) if FONT_FILE and not _needs_fallback(character, FONT_FILE)
            else helvetica())
    return font.glyph_advance(ord(character)) * fontsize
