"""Parse TeX fragments in comments and render them safely with Tectonic.

Supported syntax is deliberately small:

* ``$...$`` for inline mathematics
* ``\\begin{align}...\\end{align}``
* ``\\begin{align*}...\\end{align*}``

The original comment text remains the source of truth. Rendered formula PDFs are
content-addressed cache files that can always be regenerated.
"""

from __future__ import annotations

import errno
import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import fitz
from PIL import Image

from packages.review.cancellation import ExportCancelled, checkpoint
from packages.review.errors import UserError, space_error

SegmentKind = Literal["text", "inline_math", "display_math"]
_RENDERER_VERSION = "2"
# Do not reuse align PDFs that predate the painted-bounds check.
_DISPLAY_RENDERER_VERSION = "display-2"
_TEX_PT_TO_PDF = 72 / 72.27
# In the fixed 10pt Computer Modern setup, fontdimen22 of the symbol
# font places the math axis 2.5 TeX points above the baseline.
_AXIS_HEIGHT = 2.5 * _TEX_PT_TO_PDF
_ALIGN_START_RE = re.compile(r"\\begin\{(align\*?)\}")
_FORBIDDEN_RE = re.compile(
    r"\\(?:documentclass|usepackage|input|include|includegraphics|write18|write|"
    r"openin|openout|read|catcode|csname|newcommand|renewcommand|providecommand|"
    r"def|gdef|edef|xdef|let|futurelet|special|loop)\b",
    re.IGNORECASE,
)


class TeXSyntaxError(ValueError):
    """Raised when a comment contains unsupported or incomplete TeX markup."""


class TeXRenderError(RuntimeError):
    """Raised when Tectonic cannot render a valid formula fragment."""


class TeXEnvironmentError(TeXRenderError, UserError):
    """An installation or cache problem that editing the equation cannot fix."""


@dataclass(frozen=True)
class CommentSegment:
    kind: SegmentKind
    source: str


@dataclass(frozen=True)
class FormulaArtifact:
    source: str
    pdf_path: str
    width: float
    height: float


def _is_escaped(text: str, position: int) -> bool:
    backslashes = 0
    index = position - 1
    while index >= 0 and text[index] == "\\":
        backslashes += 1
        index -= 1
    return backslashes % 2 == 1


def _append_text(segments: list[CommentSegment], value: str) -> None:
    # parse_comment passes all text between consecutive formulas at once.
    if value:
        segments.append(CommentSegment("text", value))


def parse_comment(text: str) -> list[CommentSegment]:
    """Split a comment into ordinary text, inline math, and align blocks."""
    segments: list[CommentSegment] = []
    text_start = 0
    index = 0
    while index < len(text):
        align_match = _ALIGN_START_RE.match(text, index)
        if align_match:
            _append_text(segments, text[text_start:index])
            environment = align_match.group(1)
            end_marker = rf"\end{{{environment}}}"
            end = text.find(end_marker, align_match.end())
            if end < 0:
                raise TeXSyntaxError(f"{end_marker} が見つかりません。")
            end += len(end_marker)
            source = text[index:end]
            validate_formula_source(source, display=True)
            segments.append(CommentSegment("display_math", source))
            index = end
            text_start = index
            continue

        if text[index] == "$" and not _is_escaped(text, index):
            if index + 1 < len(text) and text[index + 1] == "$":
                raise TeXSyntaxError("$$...$$ は未対応です。align* 環境を使用してください。")
            _append_text(segments, text[text_start:index])
            end = index + 1
            while end < len(text):
                if text[end] == "$" and not _is_escaped(text, end):
                    break
                end += 1
            if end >= len(text):
                raise TeXSyntaxError("インライン数式を閉じる $ が見つかりません。")
            source = text[index:end + 1]
            validate_formula_source(source, display=False)
            segments.append(CommentSegment("inline_math", source))
            index = end + 1
            text_start = index
            continue
        index += 1

    _append_text(segments, text[text_start:])
    return segments


def validate_formula_source(source: str, *, display: bool) -> None:
    if len(source) > 5000:
        raise TeXSyntaxError("1つの数式は5000文字以内にしてください。")
    forbidden = _FORBIDDEN_RE.search(source)
    if forbidden:
        raise TeXSyntaxError(f"コメント内では {forbidden.group(0)} を使用できません。")

    if display:
        start = _ALIGN_START_RE.fullmatch(source[:source.find("}") + 1])
        if not start:
            raise TeXSyntaxError("表示数式は align または align* 環境で記述してください。")
        environment = start.group(1)
        inner = source[start.end(): -len(rf"\end{{{environment}}}")]
    else:
        inner = source[1:-1]
    if re.search(r"\\begin\{|\\end\{", inner):
        raise TeXSyntaxError("数式環境の入れ子は現在サポートしていません。")


def math_sources(text: str) -> list[str]:
    return [segment.source for segment in parse_comment(text) if segment.kind != "text"]


def default_cache_dir() -> str:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        root = Path(os.environ["LOCALAPPDATA"]) / "ReviewPapers" / "tex-cache"
    else:
        root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "ReviewPapers" / "tex-cache"
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


def inline_scale(body_size: float) -> float:
    """Match the surrounding em, in PDF points or in screen pixels."""
    # standalone defaults to 10 TeX points (72.27/in); PDF uses 72/in.
    # Scaling each bounding box to a fixed height would shrink sums and
    # fractions and enlarge a lone x. Leave TeX's script ratios intact.
    return body_size / (10 * _TEX_PT_TO_PDF)


def inline_baseline(scale: float) -> float:
    """Distance down from the cached math axis to TeX's text baseline."""
    return _AXIS_HEIGHT * scale


def _document_source(formula_source: str, width: int | None = None) -> str:
    if formula_source.startswith("$"):
        # Keep the math axis (the middle of "=") at the center of the PDF.
        # Each consumer can then align the baseline to its own body font.
        # Measure once and grow only the shorter side, never scale the glyphs.
        formula_source = "\n".join([
            r"\newsavebox{\rpbox}",
            r"\newdimen\rpaxis",
            r"\setbox\rpbox=\hbox{" + formula_source + "}",
            r"\rpaxis=\fontdimen22\textfont2",
            r"\ifdim\ht\rpbox>\dimexpr\dp\rpbox+2\rpaxis\relax",
            r"  \dp\rpbox=\dimexpr\ht\rpbox-2\rpaxis\relax",
            r"\else",
            r"  \ht\rpbox=\dimexpr\dp\rpbox+2\rpaxis\relax",
            r"\fi",
            r"\noindent\usebox{\rpbox}%",
        ])
    return "\n".join([
        r"\documentclass[preview,border=2pt]{standalone}",
        r"\usepackage{amsmath}",
        r"\usepackage{amssymb}",
        r"\usepackage{bm}",
        r"\pagestyle{empty}",
        *([rf"\setlength{{\textwidth}}{{{width}bp}}"] if width else []),
        r"\begin{document}",
        formula_source,
        r"\end{document}",
        "",
    ])


def _compiler(cache: Path) -> tuple[list[str], dict[str, str] | None]:
    """Keep the portable edition independent of PATH, Pixi and user TeX settings."""
    if getattr(sys, "frozen", False):
        resources = Path(sys._MEIPASS)
        executable = resources / "tectonic.exe"
        bundle = resources / "review-math.zip"
        font_config = resources / "fonts.conf"
        for path in (executable, bundle, font_config):
            if not path.is_file():
                # Never try an online bundle or another executable on this PC.
                raise TeXEnvironmentError(
                    f"{path.name} がありません。配布ZIPをフォルダごと展開し直してください。")
        env = os.environ.copy()
        env["TECTONIC_CACHE_DIR"] = str((cache / "tectonic").resolve())
        env["FONTCONFIG_FILE"] = str(font_config)
        env.pop("FONTCONFIG_PATH", None)
        # A plain drive letter is parsed as a URL scheme by Tectonic.
        # A file URI also handles spaces and Japanese names.
        return [str(executable), "-X", "compile", "--untrusted", "--only-cached",
                "--bundle", bundle.as_uri()], env

    executable = shutil.which("tectonic")
    if not executable:
        raise TeXEnvironmentError(
            "Tectonicが見つかりません。ReviewPapersフォルダで pixi install を実行してください。"
        )
    return [executable, "-X", "compile", "--untrusted"], None


# Use commands that work with the bundled preamble. Never silently rewrite
# a student's source (e.g. a Greek letter followed by another command letter).
_TEX_ALTERNATIVES = {
    **dict(zip("αβγδεζηθικλμνξπρστυφχψω",
               r"\alpha \beta \gamma \delta \epsilon \zeta \eta \theta \iota \kappa \lambda "
               r"\mu \nu \xi \pi \rho \sigma \tau \upsilon \phi \chi \psi \omega".split())),
    **dict(zip("ΓΔΘΛΞΠΣΥΦΨΩ", r"\Gamma \Delta \Theta \Lambda \Xi \Pi \Sigma \Upsilon \Phi \Psi \Omega".split())),
    "≤": r"\leq", "≥": r"\geq", "≠": r"\neq", "≃": r"\simeq", "≈": r"\approx",
    "∞": r"\infty", "∑": r"\sum", "∫": r"\int", "∂": r"\partial", "∇": r"\nabla",
    "×": r"\times", "÷": r"\div", "±": r"\pm", "−": "-", "→": r"\to", "∈": r"\in",
    "ℝ": r"\mathbb{R}", "ℂ": r"\mathbb{C}", "ℤ": r"\mathbb{Z}", "ℕ": r"\mathbb{N}",
}


def _check_typesetting(source: str) -> None:
    # Tectonic can succeed with missing glyphs. Check each *math* fragment
    # before consulting even a cache produced by an older application.
    chars = list(dict.fromkeys(c for c in source if not c.isascii()))
    if not chars:
        return
    hints = []
    for char in chars[:8]:
        command = _TEX_ALTERNATIVES.get(char)
        label = char if char.isprintable() else f"U+{ord(char):04X}"
        hints.append(f"「{label}」→ {command}" if command else f"「{label}」")
    raise TeXRenderError(
        "数式内で直接入力した文字が欠ける可能性があります。\n"
        + "　".join(hints) + ("　ほか" if len(chars) > len(hints) else "")
        + "\n数式は半角英数字とTeXコマンドで書き、日本語は数式の外に移してください。")


def _compile(args: list[str], *, timeout: int, **options) -> subprocess.CompletedProcess:
    """Drain both pipes while allowing a long Tectonic run to be cancelled."""
    checkpoint()
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options) as process:
        deadline = time.monotonic() + timeout
        try:
            while True:
                checkpoint()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    stdout, stderr = process.communicate(timeout=min(0.15, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            # Only this formula's process owns the temporary directory. Reap
            # it and its pipe readers before TemporaryDirectory cleans it up.
            process.kill()
            process.communicate()
            raise
        checkpoint()
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def _run_compiler(command: list[str], environment: dict[str, str] | None, tex_path: Path,
                  output_dir: Path, timeout_seconds: int) -> None:
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        completed = _compile(
            [*command, "--outdir", str(output_dir), str(tex_path)],
            cwd=str(tex_path.parent),
            env=environment,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired as exc:
        raise TeXEnvironmentError("数式のコンパイルが時間切れになりました。") from exc
    except OSError as exc:
        if space_error(exc):
            raise
        raise TeXEnvironmentError("数式処理を起動できませんでした。実行権限とインストール先をご確認ください。") from exc
    if completed.returncode != 0 or not (output_dir / "formula.pdf").exists():
        diagnostics = (completed.stderr or "") + "\n" + (completed.stdout or "")
        if space_error(diagnostics):
            raise OSError(errno.ENOSPC, "数式用の一時フォルダの空き容量が不足しています。")
        if re.search(r"permission denied|access is denied|os error (?:5|13)\b|アクセスが拒否",
                     diagnostics, re.I):
            raise TeXEnvironmentError("数式処理に必要なファイルの読み書き権限をご確認ください。")
        if re.search(r"(?:find|locate|determine) standard directories|standard directories for platform",
                     diagnostics, re.I):
            raise TeXEnvironmentError(
                "数式処理に必要な標準フォルダーが見つかりません。"
                "ユーザーの保存先設定とアクセス権を確認し、もう一度お試しください。")
        if completed.returncode <= 0 or not diagnostics.strip():
            raise TeXEnvironmentError("数式処理が完了しませんでした。もう一度お試しください。")
        # Do not expose raw compiler output, which can include local paths.
        for diagnostic, hint in (("undefined control sequence", "未定義のTeXコマンドがあります。"),
                                 ("missing }", "閉じ波括弧 } が不足しています。"),
                                 ("missing $", "数式の開始と終了を確認してください。"),
                                 ("double subscript", "下付き文字が重複しています。"),
                                 ("double superscript", "上付き文字が重複しています。")):
            if diagnostic in diagnostics.lower():
                raise TeXRenderError(hint)
        raise TeXRenderError("数式を組版できません。コマンドと括弧の対応を確認してください。")
    # A successful process exit does not guarantee a complete formula.
    diagnostics = (completed.stderr or "") + "\n" + (completed.stdout or "")
    if re.search(r"missing character:|there is no .+ in font ", diagnostics, re.I):
        raise TeXRenderError("数式に表示できない文字があります。TeXコマンドに置き換えてください。")


def _required_width(page: fitz.Page, ink: fitz.Rect) -> int | None:
    # Numbered align can retain the default width even with longer rows.
    # Keep room for the number when amsmath lays out the second pass.
    if ink.x0 < 0 or ink.y0 < 0 or ink.y1 > page.rect.height:
        raise TeXRenderError("数式の一部が表示範囲を超えています。式を分割してください。")
    if ink.x1 > page.rect.width:
        return int(ink.x1) + 60
    return None


def _inspect_formula(path: Path, display: bool) -> tuple[float, float, int | None]:
    """Apply the same acceptance criteria to compiler output and older cache hits."""
    try:
        with fitz.open(path) as doc:
            if not doc.is_pdf or doc.needs_pass or doc.is_repaired or len(doc) != 1:
                raise TeXEnvironmentError("数式の出力が正常な1ページのPDFではありません。再度お試しください。")
            page = doc[0]
            rect = page.rect
            if rect.is_empty or rect.is_infinite or not all(map(math.isfinite, rect)):
                raise TeXEnvironmentError("数式の用紙サイズが不正です。もう一度お試しください。")
            ink = fitz.Rect()
            for kind, bounds in page.get_bboxlog():
                if kind != "ignore-text":
                    ink |= fitz.Rect(bounds)
            if ink.is_empty:
                raise TeXRenderError("数式の表示内容が空です。")
            return rect.width, rect.height, _required_width(page, ink) if display else None
    except (TeXRenderError, OSError, MemoryError, ExportCancelled):
        raise
    except Exception as exc:
        raise TeXEnvironmentError("数式の出力を読み取れません。もう一度お試しください。") from exc


def render_formula(source: str, cache_dir: str | None = None,
                   timeout_seconds: int = 240) -> FormulaArtifact:
    """Compile one formula to a tightly cropped vector PDF and cache it."""
    display = source.startswith(r"\begin{align")
    validate_formula_source(source, display=display)
    _check_typesetting(source)
    cache = Path(cache_dir or default_cache_dir())
    # Avoid reusing a Pixi preview in a fresh portable installation.
    if getattr(sys, "frozen", False):
        cache = cache / "offline-v1"
    cache.mkdir(parents=True, exist_ok=True)
    version = _DISPLAY_RENDERER_VERSION if display else _RENDERER_VERSION
    digest = hashlib.sha256((version + "\0" + source).encode("utf-8")).hexdigest()
    cached_pdf = cache / f"{digest}.pdf"

    if cached_pdf.exists():
        try:
            width, height, retry_width = _inspect_formula(cached_pdf, display)
        except (TeXRenderError, FileNotFoundError, fitz.FileNotFoundError):
            # Rebuild in this call. Never unlink a file another window may
            # have already replaced with a newly validated copy.
            pass
        else:
            if retry_width is None:
                return FormulaArtifact(source, str(cached_pdf), width, height)

    with tempfile.TemporaryDirectory(prefix="reviewpapers-tex-") as temporary:
        temporary_path = Path(temporary)
        tex_path = temporary_path / "formula.tex"
        output_dir = temporary_path / "out"
        output_dir.mkdir()
        generated_pdf = output_dir / "formula.pdf"
        command, environment = _compiler(cache)
        width = None
        for _ in range(2):
            generated_pdf.unlink(missing_ok=True)
            tex_path.write_text(_document_source(source, width), encoding="utf-8")
            _run_compiler(command, environment, tex_path, output_dir, timeout_seconds)
            page_width, page_height, width = _inspect_formula(generated_pdf, display)
            if width is None:
                break
        else:
            raise TeXRenderError("数式が用紙の幅に収まりません。行を分けてください。")
        descriptor, temporary_cache_name = tempfile.mkstemp(
            prefix=f"{digest}.", suffix=".tmp.pdf", dir=cache)
        os.close(descriptor)
        temporary_cache = Path(temporary_cache_name)
        try:
            shutil.copy2(generated_pdf, temporary_cache)
            os.replace(temporary_cache, cached_pdf)
        finally:
            temporary_cache.unlink(missing_ok=True)
    return FormulaArtifact(source, str(cached_pdf), page_width, page_height)


def render_formula_image(source: str, cache_dir: str | None = None,
                         scale: float = 2.5) -> Image.Image:
    artifact = render_formula(source, cache_dir)
    matrix = fitz.Matrix(scale, scale)
    inline = source.startswith("$")
    if inline:
        # Tk centers images by whole pixels. Reserve equal halves about the
        # math axis, then snap the common baseline once. Rounding the page
        # height alone can make identical letters land on adjacent pixels.
        half = artifact.height * scale / 2
        axis = inline_baseline(scale)
        matrix.f = (math.ceil(half) - half) + (round(axis) - axis)
    with fitz.open(artifact.pdf_path) as document:
        pixmap = document[0].get_pixmap(matrix=matrix, alpha=False)
    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    if inline:
        # MuPDF may start at y = -1 or 1 after translation. Only the
        # standalone page's 2pt white border can cross the target bounds.
        height = 2 * math.ceil(half)
        if pixmap.y or image.height != height:
            padded = Image.new("RGB", (image.width, height), "white")
            padded.paste(image, (0, pixmap.y))
            return padded
    return image
