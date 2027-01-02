"""Keep glyph measurement, fallback and actual PDF text in agreement."""

from __future__ import annotations

from functools import lru_cache
from itertools import groupby
import os
from pathlib import Path
import sys

import fitz

from packages.review.errors import UserError
from packages.review.textstyle import BODY, Face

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


def _mincho_file() -> str | None:
    if getattr(sys, "frozen", False):
        path = Path(sys._MEIPASS) / "HaranoAjiMincho-Regular.otf"
        return str(path) if path.is_file() else None
    return next((path for path in (r"C:\Windows\Fonts\yumin.ttf", r"C:\Windows\Fonts\msmincho.ttc")
                 if os.path.isfile(path)), None)


MINCHO_FILE = _mincho_file()


@lru_cache(maxsize=128)
def _latin_font(face: Face) -> str:
    # The native italic shape and a mechanically slanted upright face differ.
    family = face.family
    if family == "body" and face.shape == "it":
        family = "rm"
    fonts = {"rm": ("tiro", "tibo", "tiit", "tibi"),
             "tt": ("cour", "cobo", "coit", "cobi"),
             "sf": ("helv", "hebo", "heit", "hebi")}
    return fonts.get(family, fonts["sf"])[int(face.bold) + 2 * int(face.shape == "it")]


@lru_cache(maxsize=8192)
def _resource(char: str, face: Face) -> str:
    if face != BODY and (char.isascii() or face.reduced and char.upper().isascii()):
        return _latin_font(face)
    if face.family == "mincho":
        if not MINCHO_FILE and getattr(sys, "frozen", False):
            raise UserError("明朝体がありません。配布ZIPをフォルダごと展開し直してください。")
        if MINCHO_FILE and not _needs_fallback(char, MINCHO_FILE):
            return "RPMincho"
    return FONT_NAME


def _size(face: Face) -> float:
    return FONT_SIZE * (.8 if face.reduced else 1)


def _stretch(face: Face) -> float:
    # Courier advances by 0.6 em. Match two Latin cells to one Japanese cell.
    return 5 / 6 if face.family == "tt" else 1


@lru_cache(maxsize=16384)
def styled_width(char: str, face: Face) -> float:
    resource = _resource(char, face)
    visible = face.visible(char)
    if resource == FONT_NAME:
        return text_width(visible, _size(face))
    if resource == "RPMincho":
        return _font_metrics(MINCHO_FILE).glyph_advance(ord(char)) * _size(face)
    return fitz.get_text_length(visible, fontname=resource, fontsize=_size(face)) * _stretch(face)


def install_style(page: fitz.Page, face: Face, text: str) -> None:
    """Register fonts before importing a manuscript with its own font aliases."""
    for name in sorted({_resource(c, face) for c in text}):
        if name == "RPMincho":
            page.insert_font(fontname=name, fontfile=MINCHO_FILE)
        elif name != FONT_NAME:
            page.insert_font(fontname=name)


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


class _UnicodeFont:
    """Give comment text an exact Unicode mapping without changing its glyphs.

    Identity-H uses a glyph ID as a character code. Several Unicode characters
    can share that ID, so a single inverse map cannot distinguish e.g. '-' and
    '‑'. Use a second Type0 dictionary only on collisions. The descendant font,
    glyph program and widths stay shared. Never edit an imported paper font.
    """

    def __init__(self, doc: fitz.Document, path: str, resource: str, prefix: str):
        self.doc = doc
        self.path, self.resource, self.prefix = path, resource, prefix
        self.maps: list[dict[int, str]] = []
        self.refs: list[int] = []
        self._page = None
        self._installed = set()

    def _index(self, char: str) -> int:
        glyph = _font_metrics(self.path).has_glyph(ord(char))
        for index, mapping in enumerate(self.maps):
            if mapping.setdefault(glyph, char) == char:
                return index
        self.maps.append({glyph: char})
        return len(self.maps) - 1

    def _install(self, page: fitz.Page, index: int) -> str:
        name = f"{self.prefix}{index}"
        if self._page != page.xref:
            self._page = page.xref
            self._installed.clear()
        if index not in self._installed:
            base = page.insert_font(fontname=self.resource, fontfile=self.path)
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

    def install(self, page: fitz.Page, char: str) -> str:
        return self._install(page, self._index(char))

    def finish(self) -> None:
        """Write only the codes actually used, once per resource per export."""
        for index, ref in enumerate(self.refs):
            entries = [f"<{cid:04X}> <{ord(char):04X}>" for cid, char in sorted(self.maps[index].items())]
            lines = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
                     "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
                     f"/CMapName /{self.prefix}{index}-UCS def", "/CMapType 2 def",
                     "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
            for start in range(0, len(entries), 100):
                batch = entries[start:start + 100]
                lines.extend([f"{len(batch)} beginbfchar", *batch, "endbfchar"])
            lines.extend(["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end", ""])
            cmap = self.doc.get_new_xref()
            self.doc.update_object(cmap, "<<>>")
            self.doc.update_stream(cmap, "\n".join(lines).encode("ascii"))
            self.doc.xref_set_key(ref, "ToUnicode", f"{cmap} 0 R")


class CommentFonts:
    """Keep styled letters selectable, sharing each Japanese font across pages."""

    def __init__(self, doc: fitz.Document):
        self.body = _UnicodeFont(doc, FONT_FILE, FONT_NAME, "RPText") if FONT_FILE else None
        self.mincho = _UnicodeFont(doc, MINCHO_FILE, "RPMincho", "RPMText") if MINCHO_FILE else None

    def finish(self) -> None:
        for font in (self.body, self.mincho):
            if font:
                font.finish()

    def draw(self, page: fitz.Page, x: float, y: float, text: str, face: Face = BODY) -> None:
        def resource(char):
            name = _resource(char, face)
            if name == FONT_NAME:
                if not self.body or _needs_fallback(char, FONT_FILE):
                    return None
                return self.body.install(page, char)
            if name == "RPMincho":
                return self.mincho.install(page, char)
            return name

        for name, group in groupby(text, resource):
            run = "".join(group)
            if name is None:
                draw_text(page, x, y, face.visible(run), fontsize=_size(face), bold=face.bold)
            else:
                japanese = name.startswith("RP")
                options = {}
                if japanese and face.bold:
                    options.update(render_mode=2, border_width=.032, fill=_C_BLACK)
                slant = face.shape == "sl" or (japanese and face.shape == "it")
                stretch = 1 if japanese else _stretch(face)
                if slant or stretch != 1:
                    matrix = fitz.Matrix(stretch, 0, .22 if slant else 0, 1, 0, 0)
                    options["morph"] = (fitz.Point(x, y), matrix)
                page.insert_text((x, y), face.visible(run), fontsize=_size(face),
                                 color=_C_BLACK, fontname=name, **options)
                if face.reduced:
                    _actual_text(page, run)
            x += (text_width(run, FONT_SIZE) if face == BODY
                  else sum(styled_width(char, face) for char in run))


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


@lru_cache(maxsize=2)
def _font_metrics(path: str) -> fitz.Font:
    return fitz.Font(fontfile=path)


def text_width(text: str, fontsize: float) -> float:
    return sum(character_width(char, fontsize) for char in text)


def character_width(character: str, fontsize: float = FONT_SIZE) -> float:
    font = (_font_metrics(FONT_FILE) if FONT_FILE and not _needs_fallback(character, FONT_FILE)
            else helvetica())
    return font.glyph_advance(ord(character)) * fontsize
