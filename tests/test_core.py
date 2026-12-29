from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import fitz

from packages.review import pdfcompose, texrender
from packages.review.project import Project
from packages.review.record import ReviewRecord, new_comment_pin, sorted_pins
from packages.review.reportpdf import (
    LINK_VIEW_PADDING,
    PIN_RADIUS,
    generate_comment_pdf,
)


class ManuscriptTests(unittest.TestCase):
    def test_selected_pdf_keeps_full_filename_stem_across_save_and_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            for stem in ("原稿.卒論_v1", "原稿.卒論_v2"):
                with self.subTest(stem=stem):
                    path = Path(directory) / f"{stem}.pdf"
                    with fitz.open() as doc:
                        doc.new_page()
                        doc.save(path)
                    project = Project.from_pdf(path)
                    # A different work file name must not rename the manuscript.
                    work = Path(directory) / f"添削_{stem}.rps"
                    project.save(work)
                    record = Project.load(work).record
                    self.assertEqual((record.target_id, record.target_name), (stem, stem))
                    self.assertEqual(record.pdf_relpath, path.name)


class RecordTests(unittest.TestCase):
    def test_pin_reading_order(self):
        pins = [
            new_comment_pin(1, 20, 20, "third"),
            new_comment_pin(0, 200, 100, "second"),
            new_comment_pin(0, 20, 100, "first"),
        ]
        self.assertEqual([pin.text for pin in sorted_pins(pins)], ["first", "second", "third"])


class TeXRenderingTests(unittest.TestCase):
    def test_parser_preserves_inline_and_align_sources(self):
        comment = (
            "ここで，$\\bm{x}_{ij}=\\bm{A}_i\\bm{s}_{ij}$である。\n"
            "\\begin{align*}\n"
            "\\mathbb{E}[\\bm{x}] &= \\bm{0}.\n"
            "\\end{align*}"
        )
        segments = texrender.parse_comment(comment)
        self.assertEqual(
            [segment.kind for segment in segments],
            ["text", "inline_math", "text", "display_math"],
        )
        self.assertEqual(
            texrender.math_sources(comment),
            [
                "$\\bm{x}_{ij}=\\bm{A}_i\\bm{s}_{ij}$",
                "\\begin{align*}\n"
                "\\mathbb{E}[\\bm{x}] &= \\bm{0}.\n"
                "\\end{align*}",
            ],
        )

    def test_adjacent_formulas_preserve_literal_dollars_and_omit_empty_text(self):
        display = r"\begin{align*}z &= x+y\end{align*}"
        comment = r"金額は\$5。$x$$y$" + display + "です。"
        segments = texrender.parse_comment(comment)
        self.assertEqual([(s.kind, s.source) for s in segments], [
            ("text", r"金額は\$5。"), ("inline_math", "$x$"), ("inline_math", "$y$"),
            ("display_math", display), ("text", "です。"),
        ])

    def test_parser_rejects_incomplete_and_unsafe_tex(self):
        with self.assertRaises(texrender.TeXSyntaxError):
            texrender.parse_comment("数式 $x_i")
        with self.assertRaises(texrender.TeXSyntaxError):
            texrender.parse_comment(r"$\input{secret}$")

    def test_inline_x_pixels_align_with_and_without_scripts(self):
        formulas = ("$x$", "$x_1=x_2-1$", r"$x^{\mathrm{T}}$", "$x_{i_j}$", "$x^{2^3}$")
        with tempfile.TemporaryDirectory() as cache:
            for dpi in (96, 120, 144, 168, 192, 216, 240):
                scale = texrender.inline_scale(11 * dpi / 72)
                with self.subTest(dpi=dpi):
                    positions = []
                    for source in formulas:
                        image = texrender.render_formula_image(source, cache, scale=scale)
                        self.assertEqual(image.height % 2, 0)
                        # Inspect the first x only. Stop before its scripts.
                        left = image.crop((0, 0, int(6.5 * scale), image.height))
                        ink = left.convert("L").point(lambda v: 255 if v < 160 else 0)
                        _, top, _, bottom = ink.getbbox()
                        positions.append((top - image.height // 2, bottom - image.height // 2))
                    self.assertEqual(len(set(positions)), 1, positions)

    def test_tectonic_renders_bm_mathbb_and_align(self):
        source = (
            "\\begin{align*}\n"
            "\\bm{x}_{ij} &= \\bm{A}_i\\bm{s}_{ij},\\\\\n"
            "\\mathbb{E}[\\bm{x}] &= \\bm{0}.\n"
            "\\end{align*}"
        )
        with tempfile.TemporaryDirectory() as cache:
            artifact = texrender.render_formula(source, cache)
            self.assertTrue(os.path.exists(artifact.pdf_path))
            self.assertGreater(artifact.width, 20)
            self.assertGreater(artifact.height, 20)
            image = texrender.render_formula_image(source, cache, scale=2)
            self.assertGreater(image.width, 40)
            self.assertGreater(image.height, 40)


class ReportPdfTests(unittest.TestCase):
    def test_inline_vector_equation_and_single_x_share_pdf_baselines(self):
        formulas = [r"$\bm{x}=[x_1, x_2]^\mathrm{T}$", "$x_1=x_2-1$", "$x$",
                    r"$\bm{x}=[x_1, x_2]$"]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "original.pdf"
            with fitz.open() as doc:
                doc.new_page()
                doc.save(source)
            record = ReviewRecord("sample", "sample", source.name)
            text = "これは" + "と".join(formulas) + "です。"
            record.comments.append(new_comment_pin(0, 100, 100, text))
            for two_up in (True, False):
                out = source.with_name(f"review-{two_up}.pdf")
                with patch.object(texrender, "default_cache_dir", return_value=directory):
                    generate_comment_pdf(record, str(source), str(out), "Test", two_up=two_up)
                with fitz.open(out) as pdf:
                    page = pdf[-1]
                    spans = [s for b in page.get_text("dict")["blocks"]
                             for line in b.get("lines", []) for s in line["spans"]]
                    # Compare actual math glyph origins, excluding the literal
                    # source, which is printed in a separate monospace block.
                    for glyph, size, minimum in (("x", 11, 7), ("1", 7.7, 3)):
                        ys = [s["origin"][1] for s in spans
                              if glyph in s["text"] and abs(s["size"] - size) < 0.05]
                        self.assertGreaterEqual(len(ys), minimum)
                        self.assertLess(max(ys) - min(ys), 0.02)
                    body = next(s["origin"][1] for s in spans if "これは" in s["text"])
                    for glyph in ("x", "1"):
                        origins = [s["origin"][1] for s in spans
                                   if s["text"].strip() == glyph and abs(s["size"] - 11) < 0.05
                                   and s["origin"][0] > page.rect.width * (0.5 if two_up else 0.1)]
                        self.assertTrue(origins, glyph)
                        for origin in origins:
                            self.assertAlmostEqual(origin, body, delta=0.02)
                    for formula in formulas:
                        self.assertIn(formula, page.get_text())

    def test_inline_bounds_fit_the_line_after_width_and_height_limits(self):
        for width, height in ((30, 22), (500, 60), (20, 900)):
            artifact = texrender.FormulaArtifact("$x$", "example.pdf", width, height)
            with patch.object(texrender, "render_formula", return_value=artifact):
                blocks, errors = pdfcompose.build_comment_blocks("$x$", 100)
            self.assertFalse(errors)
            line = blocks[0]
            run = line["runs"][0]
            center = line["height"] / 2
            top = center - run["height"] / 2 + run["offset"]
            self.assertGreaterEqual(top, 0)
            self.assertLessEqual(top + run["height"], line["height"])
            self.assertLessEqual(line["height"], pdfcompose.LIST_HEIGHT)
            self.assertAlmostEqual(run["offset"] + texrender.inline_baseline(run["height"] / height),
                                   pdfcompose.BODY_BASELINE)

    def test_pdf_inline_matches_body_but_align_and_subscripts_keep_tex_proportions(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "input.pdf"
            with fitz.open() as doc:
                doc.new_page()
                doc.save(source_path)
            record = ReviewRecord("sample", "sample", source_path.name)
            comment = r"変数 $x_1$ と $x$。式は次のとおり。\begin{align*}z &= 1\end{align*}"
            record.comments.append(new_comment_pin(0, 100, 100, comment))
            for two_up in (True, False):
                out = Path(directory) / f"{two_up}.pdf"
                with patch.object(texrender, "default_cache_dir", return_value=directory):
                    generate_comment_pdf(record, str(source_path), str(out), "Test", two_up=two_up)
                with fitz.open(out) as pdf:
                    page = pdf[-1]
                    spans = [span for block in page.get_text("dict")["blocks"]
                             for line in block.get("lines", []) for span in line["spans"]]
                    xs = [s["size"] for s in spans if s["text"].strip() == "x"]
                    self.assertEqual(len(xs), 2)
                    for size in xs:
                        self.assertAlmostEqual(size, 11, delta=0.05)
                    self.assertTrue(any(s["text"] == "1" and 7.5 < s["size"] < 8 for s in spans))
                    self.assertTrue(any(s["text"].strip() == "z" and 12 < s["size"] < 12.3 for s in spans))
                    self.assertIn("$x_1$", page.get_text())

    def test_generated_pdf_has_comment_page_source_page_and_links(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path = os.path.join(directory, "source.pdf")
            output_path = os.path.join(directory, "output.pdf")
            source = fitz.open()
            source.new_page(width=595, height=842).insert_text((72, 72), "Dummy paper")
            source.save(source_path)
            source.close()

            record = ReviewRecord("Student_v1", "Student_v1", "source.pdf")
            tex_comment = "ここで，$\\bm{x}_{ij}=\\bm{A}_i\\bm{s}_{ij}$である。"
            record.comments.append(new_comment_pin(0, 120, 160, tex_comment))
            cache = os.path.join(directory, "tex-cache")
            with patch("packages.review.texrender.default_cache_dir", return_value=cache):
                generate_comment_pdf(record, source_path, output_path, "Review comments", two_up=False)

            with fitz.open(output_path) as result:
                self.assertEqual(len(result), 2)
                self.assertGreaterEqual(len(result[1].get_links()), 1)
                self.assertGreaterEqual(len(result[0].get_links()), 1)
                self.assertIn(r"$\bm{x}_{ij}=\bm{A}_i\bm{s}_{ij}$", result[1].get_text())
                self.assertGreaterEqual(len(result[1].get_xobjects()), 1)

                comment_link = result[1].get_links()[0]
                pin_link = result[0].get_links()[0]
                self.assertAlmostEqual(
                    comment_link["to"].y,
                    160 - PIN_RADIUS - LINK_VIEW_PADDING,
                )
                self.assertAlmostEqual(
                    pin_link["to"].y,
                    comment_link["from"].y0 - LINK_VIEW_PADDING,
                )

                source_boxes = [
                    drawing["rect"] for drawing in result[1].get_drawings()
                    if drawing.get("fill")
                    and all(abs(channel - 0.95) < 0.01 for channel in drawing["fill"])
                ]
                self.assertEqual(len(source_boxes), 1)
                for link in result[1].get_links():
                    self.assertFalse(link["from"].intersects(source_boxes[0]))

                pin_drawings = [
                    drawing for drawing in result[0].get_drawings()
                    if drawing.get("fill")
                    and tuple(round(channel, 1) for channel in drawing["fill"])
                    == (1.0, 0.9, 0.2)
                ]
                self.assertEqual(len(pin_drawings), 1)
                self.assertAlmostEqual(pin_drawings[0]["fill_opacity"], 0.5)


if __name__ == "__main__":
    unittest.main()
