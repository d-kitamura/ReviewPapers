"""Nested math must retain the exact TeX source through preview and export."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import fitz

from packages.review import preview, texrender
from packages.review.project import Project
from packages.review.record import new_comment_pin
from packages.review.texlines import source_lines


NORM = r"""\begin{align*}
|z| &= \left\|
\begin{bmatrix}
\mathrm{Re}(z) \\
\mathrm{Im}(z)
\end{bmatrix}
\right\|_2
\end{align*}"""
CASES = r"""\begin{align}
f(t) &= \begin{cases}
\begin{pmatrix}t\\0\end{pmatrix} & t\ge 0\\
\begin{pmatrix}0\\-t\end{pmatrix} & t<0
\end{cases}
\end{align}"""
INLINE = r"$A=\left(\begin{smallmatrix}1&0\\0&1\end{smallmatrix}\right)$"


class EnvironmentTests(unittest.TestCase):
    def test_outer_delimiters_define_selection_and_number_of_images(self):
        src = "前" + INLINE + NORM + CASES + "後"
        parts = texrender.parse_comment(src)
        self.assertEqual([p.kind for p in parts],
                         ["text", "inline_math", "display_math", "display_math", "text"])
        self.assertEqual(texrender.math_sources(src), [INLINE, NORM, CASES])
        self.assertEqual("".join(p.source for p in parts), src)

    def test_row_separator_comment_escapes_and_repeated_environment(self):
        src = (r"$\begin {matrix}\% & \$\\\begin{matrix}a\end{matrix}"
               "% $ \\end{matrix}\n" r"& b\end {matrix}$")
        self.assertEqual(texrender.math_sources(src), [src])
        self.assertEqual(texrender.math_sources(r"\\begin{align}文章 \$"), [])
        for env in ("equation", "align", "gather", "multline", "flalign", "alignat"):
            for suffix in ("", "*"):
                name = env + suffix
                formula = rf"\begin{{{name}}}x\end{{{name}}}"
                self.assertEqual(texrender.math_sources(formula * 2), [formula, formula])

    def test_unbalanced_or_unsupported_environments_stop_before_compilation(self):
        for src, detail in [
            (r"\begin{align*}\begin{cases}x\end{align*}", r"\end{cases}"),
            (r"$\begin{bmatrix}x\end{pmatrix}$", r"\end{bmatrix}"),
            (r"$\begin{array}{cc}1&2$", r"\end{array}"),
            (r"$x\end{array}$", r"\begin{array}"),
            (r"\begin{align}\begin{matrix}1", r"\end{matrix}"),
            (r"\begin{align}\begin{align*}x\end{align*}\end{align}", "align*"),
            (r"$\begin{split}x\end{split}$", "split"),
            (r"$\begin{figure}x\end{figure}$", "figure"),
            (r"$\begin {document}x\end {document}$", "document"),
            (r"$\begin{cases", "環境名"),
            (r"$\begin{matrix}\input{x}\end{matrix}$", r"\input"),
        ]:
            with self.subTest(src=src):
                for check in (texrender.parse_comment, texrender.render_formula):
                    with self.assertRaises(texrender.TeXSyntaxError) as error:
                        check(src)
                    self.assertIn(detail, str(error.exception))

    def test_length_and_direct_rendering_limits(self):
        src = "$" + "x" * 4998 + "$"
        self.assertEqual(texrender.math_sources("前" + src + "後"), [src])
        for invalid in ("$" + "x" * 4999 + "$", "$$x$$", INLINE + "$y$", NORM + "x"):
            with self.assertRaises(texrender.TeXSyntaxError):
                texrender.render_formula(invalid)

    def test_source_wrap_keeps_environment_tokens_intact(self):
        for token in (r"\begin{pmatrix}", r"\end{cases}", r"\begin{equation*}", r"\end {alignedat}"):
            for offset in range(1, len(token)):
                src = "a" * (24 - offset) + token + "b"
                lines = source_lines(src, 24)
                self.assertIn(token, "\n".join(lines))
                self.assertEqual("".join(lines), src)

    def test_tectonic_math_structures(self):
        formulas = [
            r"$\begin{matrix}1\end{matrix}\begin{Bmatrix}2\end{Bmatrix}"
            r"\begin{vmatrix}3\end{vmatrix}\begin{Vmatrix}4\end{Vmatrix}$",
            r"$\left\{\begin{array}{rl}x+y&=1\\x-y&=2\end{array}\right.$",
            r"\begin{equation*}\begin{split}a&=b\\&=c\end{split}\end{equation*}",
            r"\begin{gather*}\begin{aligned}a&=b\\c&=d\end{aligned}\\"
            r"\begin{gathered}x\\y\end{gathered}\\"
            r"\begin{alignedat}{2}a&=b&c&=d\end{alignedat}\end{gather*}",
            r"$\sum_{\begin{subarray}{c}i>0\\j>0\end{subarray}}x_{ij}$",
        ]
        with tempfile.TemporaryDirectory() as cache:
            for formula in formulas:
                with self.subTest(formula=formula):
                    self.assertGreater(texrender.render_formula_image(formula, cache).height, 5)

    def test_preview_save_reopen_and_copy_both_pdf_layouts(self):
        text = "行列 " + INLINE + "\n" + NORM + "\n" + CASES
        with tempfile.TemporaryDirectory() as tmp, patch.object(texrender, "default_cache_dir", return_value=tmp):
            parts = preview.render_parts(text, 2)
            self.assertEqual([p.segment.source for p in parts if p.image], [INLINE, NORM, CASES])
            root = Path(tmp)
            with fitz.open() as doc:
                doc.new_page()
                doc.save(root / "test.pdf")
            project = Project.from_pdf(root / "test.pdf")
            project.record.comments.append(new_comment_pin(0, 120, 150, text))
            project.save(root / "test.rps")
            reopened = Project.load(root / "test.rps")
            self.assertEqual(reopened.record.comments[0].text, text)
            for two_up in (True, False):
                out = root / "review.pdf"
                self.assertIsNone(reopened.publish(out, two_up=two_up))
                with fitz.open(out) as pdf:
                    lines = [s["text"] for page in pdf for b in page.get_text("dict")["blocks"]
                             for line in b.get("lines", []) for s in line["spans"]
                             if "cour" in s["font"].lower()]
                copied = texrender.math_sources("\n".join(lines))
                self.assertEqual(["".join(s.split()) for s in copied],
                                 ["".join(s.split()) for s in (INLINE, NORM, CASES)])
                for src in copied:
                    texrender.render_formula(src)
