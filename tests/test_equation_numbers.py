"""One amsmath equation sequence per comment, through rendering and cache hits."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import fitz

from packages.review import pdfcompose, preview, texrender
from packages.review.project import Project
from packages.review.record import new_comment_pin


FIRST = r"\begin{align}p(w)&=\exp(-\|w\|_1)\end{align}"
LAST = r"""\begin{align}
p(w)&=\exp(-\sum_i w_i) \nonumber \\
    &=\prod_i\exp(-w_i) \nonumber \\
    &=\prod_i p(w_i)
\end{align}"""
COMMENT = "最初の式\n" + FIRST + "\n" + r"ここで $w_i$ は非負なので" + "\n" + LAST


class EquationNumberTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cache = patch.object(texrender, "default_cache_dir", return_value=tmp.name)
        cache.start()
        self.addCleanup(cache.stop)

    def test_preview_cache_and_position_after_edit(self):
        parts = preview.render_parts(COMMENT, 2)
        self.assertFalse([p.error for p in parts if p.error])
        self.assertEqual([p.segment.source for p in parts if p.image], [FIRST, "$w_i$", LAST])
        # Reuse each exact source in different positions. Matching image
        # bytes verify that the preview consumed the right artifact.
        counter = texrender.EquationCounter()
        texrender.render_formula(FIRST, counter=counter)
        second = texrender.render_formula_image(LAST, scale=2, counter=counter)
        self.assertEqual(counter.value, 2)
        self.assertEqual(parts[-1].image.tobytes(), second.tobytes())
        alone = preview.render_parts(LAST, 2)[0].image
        self.assertNotEqual(alone.tobytes(), second.tobytes())
        with patch.object(texrender, "_compile", side_effect=AssertionError("cache miss")):
            again = preview.render_parts(COMMENT, 2)
            self.assertEqual(again[-1].image.tobytes(), second.tobytes())
            blocks, errors = pdfcompose.build_comment_blocks(COMMENT, 440)
            self.assertFalse(errors)
            displays = [b["run"]["value"] for b in blocks if b["kind"] == "display"]
            self.assertEqual([a.equation_end for a in displays], [1, 2])
            self.assertEqual([a.source for a in displays], [FIRST, LAST])
        for i, artifact in enumerate(displays, 1):
            with fitz.open(artifact.pdf_path) as doc:
                self.assertEqual(doc[0].get_text().splitlines().count(f"({i})"), 1)

    def test_multiline_matrices_manual_tags_starred_and_repeated_sources(self):
        counter = texrender.EquationCounter()
        for raw, expected in [
            (FIRST, 1),
            (FIRST, 2),
            (r"\begin{align*}a&=1\\b&=2\end{align*}", 2),
            (r"\begin{align}x&=\begin{pmatrix}1\\2\end{pmatrix}\\y&=2\notag\\z&=3\end{align}", 4),
            (r"\begin{gather}a=b\tag{A}\\c=d\end{gather}", 5),
            (r"\begin{equation}\begin{split}x&=a\\&=b\end{split}\end{equation}", 6),
            (r"\begin{multline}a+b\\=c\end{multline}", 7),
            (r"\begin{alignat}{1}x&=1\end{alignat}", 8),
            (r"\begin{flalign}x&=2&&\end{flalign}", 9),
            (FIRST, 10),
        ]:
            with self.subTest(formula=raw, number=expected):
                artifact = texrender.render_formula(raw, counter=counter)
                self.assertEqual(counter.value, expected)
                with fitz.open(artifact.pdf_path) as doc:
                    text = doc[0].get_text()
                    if "align*" in raw:
                        self.assertNotIn("(", text)
                    else:
                        self.assertIn(f"({expected})", text)
                    if r"\tag" in raw:
                        self.assertIn("(A)", text)

    def test_failure_retry_and_missing_cached_counter(self):
        counter = texrender.EquationCounter(3)
        with self.assertRaises(texrender.TeXRenderError):
            texrender.render_formula(r"\begin{align}\unknowncommand\end{align}", counter=counter)
        self.assertEqual(counter.value, 3)
        with patch.object(texrender, "_required_width", side_effect=[450, None]):
            artifact = texrender.render_formula(FIRST, counter=counter)
        self.assertEqual(counter.value, 4)
        # A readable PDF without the counter is not a usable display cache.
        with fitz.open() as doc:
            doc.new_page().insert_text((30, 50), "old cache")
            doc.save(artifact.pdf_path)
        counter.value = 3
        rebuilt = texrender.render_formula(FIRST, counter=counter)
        self.assertEqual(counter.value, 4)
        with fitz.open(rebuilt.pdf_path) as doc:
            self.assertIn("(4)", doc[0].get_text())

    def test_save_reopen_and_both_layouts_restart_per_comment(self):
        paper = self.root / "paper.pdf"
        with fitz.open() as doc:
            doc.new_page()
            doc.save(paper)
        project = Project.from_pdf(paper)
        project.record.comments = [new_comment_pin(0, 80, 90, COMMENT),
                                   new_comment_pin(0, 80, 170, FIRST)]
        work = self.root / "sample.rps"
        project.save(work)
        project = Project.load(work)
        self.assertEqual(project.record.comments[0].text, COMMENT)
        for mode in (True, False):
            output = self.root / f"{mode}.pdf"
            self.assertIsNone(project.publish(output, two_up=mode))
            with fitz.open(output) as doc:
                spans = [span for page in doc for block in page.get_text("dict")["blocks"]
                         for line in block.get("lines", []) for span in line["spans"]]
                tags = [s["text"].strip() for s in spans if s["text"].strip() in ("(1)", "(2)", "(3)")]
                self.assertEqual(tags, ["(1)", "(2)", "(1)"])
                copy = "\n".join(s["text"] for s in spans if "cour" in s["font"].lower())
                self.assertNotIn("setcounter", copy)
                self.assertNotIn("ReviewPapersEquation", copy)
                self.assertEqual(["".join(src.split()) for src in texrender.math_sources(copy)],
                                 ["".join(src.split()) for src in (FIRST, "$w_i$", LAST, FIRST)])
